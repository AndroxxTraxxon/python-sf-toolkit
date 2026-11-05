"""Deterministic session-install boundaries, not timing-based stress tests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread
import traceback

import httpx
import pytest

from sf_toolkit import AsyncSalesforceClient, SalesforceClient
from sf_toolkit.apimodels import UserInfo
from sf_toolkit.auth import SalesforceIdentityError, SalesforceToken
from tests.userinfo_fixture import userinfo_payload


def test_threaded_install_keeps_token_and_routing_together():
    entered, release, second_attempt = Event(), Event(), Event()
    tokens = [
        SalesforceToken(httpx.URL("https://first.example"), "first"),
        SalesforceToken(httpx.URL("https://second.example"), "second"),
    ]
    calls = []

    def login():
        token = tokens[len(calls)]
        calls.append(token)
        return token
        yield

    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=userinfo_payload())
        ),
    )
    original_install = client.auth.session_callback
    original_snapshot = client.auth.session_snapshot

    def observe(token, info):
        original_install(token, info)
        if token == tokens[0]:
            entered.set()
            assert release.wait(5)

    def snapshot():
        if current_thread().name.endswith("_1"):
            second_attempt.set()
        return original_snapshot()

    client.auth.session_callback = observe
    client.auth.session_snapshot = snapshot
    try:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="session") as pool:
            first = pool.submit(client.refresh_session)
            try:
                assert entered.wait(5)
                second = pool.submit(client.refresh_session)
                assert second_attempt.wait(5)
                assert not second.done()
                assert calls == [tokens[0]]
            finally:
                release.set()
            first.result(timeout=5)
            second.result(timeout=5)
        assert client.auth.token == tokens[1]
        assert str(client.base_url) == "https://second.example"
        assert client.get("/after").status_code == 200
    finally:
        release.set()
        client.close()


def test_threaded_network_wait_does_not_hold_state_lock_or_overwrite_newer():
    pending, release = Event(), Event()
    tokens = [
        SalesforceToken(httpx.URL("https://first.example"), "first"),
        SalesforceToken(httpx.URL("https://second.example"), "second"),
    ]
    logins = []

    def login():
        token = tokens[len(logins)]
        logins.append(token)
        return token
        yield

    def handler(request):
        if request.url.host == "first.example":
            pending.set()
            assert release.wait(5)
        return httpx.Response(200, json=userinfo_payload())

    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(handler),
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.refresh_session)
            try:
                assert pending.wait(5)
                pool.submit(client.refresh_session).result(timeout=5)
                assert client.auth.token == tokens[1]
                assert str(client.base_url) == "https://second.example"
            finally:
                release.set()
            first.result(timeout=5)
        assert client.auth.token == tokens[1]
        assert str(client.base_url) == "https://second.example"
    finally:
        release.set()
        client.close()


def test_slow_user_notification_cannot_revert_newer_routing():
    notifying, installed_second, release = Event(), Event(), Event()
    tokens = [
        SalesforceToken(httpx.URL("https://first.example"), "first"),
        SalesforceToken(httpx.URL("https://second.example"), "second"),
    ]
    logins, notifications = [], []

    def login():
        token = tokens[len(logins)]
        logins.append(token)
        return token
        yield

    def notify(token):
        if token == tokens[0]:
            notifying.set()
            assert release.wait(5)
        notifications.append(token)

    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=userinfo_payload())
        ),
        token_refresh_callback=notify,
    )
    original = client.auth.session_callback

    def observe(token, info):
        original(token, info)
        if token == tokens[1]:
            installed_second.set()

    client.auth.session_callback = observe
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.refresh_session)
            try:
                assert notifying.wait(5)
                second = pool.submit(client.refresh_session)
                assert installed_second.wait(5)
                assert client.auth.token == tokens[1]
                assert str(client.base_url) == "https://second.example"
            finally:
                release.set()
            first.result(timeout=5)
            second.result(timeout=5)
        assert notifications == tokens
        assert str(client.base_url) == "https://second.example"
    finally:
        release.set()
        client.close()


@pytest.mark.asyncio
async def test_initial_login_cannot_replace_completed_explicit_renewal():
    pending, release = asyncio.Event(), asyncio.Event()
    tokens = [
        SalesforceToken(httpx.URL("https://stale.example"), "stale"),
        SalesforceToken(httpx.URL("https://fresh.example"), "fresh"),
    ]
    logins, notifications, sent = [], [], []

    def login():
        number = len(logins)
        logins.append(number)
        yield httpx.Request("POST", f"https://login.example/{number}")
        return tokens[number]

    async def handler(request):
        if request.url.host == "login.example":
            if request.url.path == "/0":
                pending.set()
                await release.wait()
            return httpx.Response(200, json={})
        sent.append((request.url.host, request.headers["Authorization"]))
        return httpx.Response(200, json=userinfo_payload())

    client = AsyncSalesforceClient(
        login=login,
        api_version=66,
        transport=httpx.MockTransport(handler),
        token_refresh_callback=notifications.append,
    )
    initial = asyncio.create_task(client.get("/resource"))
    try:
        async with asyncio.timeout(5):
            await pending.wait()
            await client.refresh_session()
            release.set()
            assert (await initial).status_code == 200
        assert client.auth.token == tokens[1]
        assert str(client.base_url) == "https://fresh.example"
        assert notifications == [tokens[1]]
        assert sent == [
            ("fresh.example", "Bearer fresh"),
            ("fresh.example", "Bearer fresh"),
        ]
    finally:
        release.set()
        initial.cancel()
        await asyncio.gather(initial, return_exceptions=True)
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", [SalesforceClient, AsyncSalesforceClient])
@pytest.mark.parametrize("changed", ["org", "user", "neither", "short-ids"])
async def test_verified_renewal_preserves_known_identity_and_updates_userinfo(
    client_type, changed
):
    previous = UserInfo(**userinfo_payload())
    response = userinfo_payload(name="Updated User")
    if changed == "org":
        response["organization_id"] = "00D000000000002AAA"
    elif changed == "user":
        response["user_id"] = "005000000000002AAA"
    elif changed == "short-ids":
        response["organization_id"] = response["organization_id"][:15]
        response["user_id"] = response["user_id"][:15]
    token = SalesforceToken(httpx.URL("https://fresh.example"), "fresh")

    def login():
        return token
        yield

    client = client_type(
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=response)
        ),
    )
    client._userinfo = previous
    try:
        if changed in {"org", "user"}:
            with pytest.raises(SalesforceIdentityError) as exc:
                result = client.refresh_session()
                if isinstance(client, AsyncSalesforceClient):
                    await result
            assert response["organization_id"] not in "".join(
                traceback.format_exception(exc.value)
            )
            assert client.auth.token.token == "old"
            assert str(client.base_url) == "https://old.example"
            assert client._userinfo is previous
        else:
            result = client.refresh_session()
            if isinstance(client, AsyncSalesforceClient):
                await result
            assert client.auth.token == token
            assert client._userinfo is not previous
            assert client._userinfo.name == "Updated User"
            assert client._userinfo.user_id == response["user_id"]
    finally:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", [SalesforceClient, AsyncSalesforceClient])
@pytest.mark.parametrize(
    "payload",
    [{}, None, userinfo_payload(user_id="bad"), userinfo_payload(org_id=None)],
)
async def test_renewal_requires_a_valid_userinfo_identity_without_mutating_session(
    client_type, payload
):
    def login():
        return SalesforceToken(httpx.URL("https://fresh.example"), "fresh")
        yield

    client = client_type(
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload)
        ),
    )
    try:
        with pytest.raises(ValueError, match="userinfo"):
            result = client.refresh_session()
            if isinstance(client, AsyncSalesforceClient):
                await result
        assert client.auth.token.token == "old"
        assert str(client.base_url) == "https://old.example"
        assert client._userinfo is None
    finally:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()
