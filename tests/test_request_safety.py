"""Exercise auth policies through real sync/async clients, with no network."""

import asyncio

import httpx
import pytest
import pytest_asyncio

from sf_toolkit import AsyncSalesforceClient, NO_REPLAY, RequestPolicy, SalesforceClient
from sf_toolkit.auth import SalesforceOriginError, SalesforceToken


@pytest_asyncio.fixture(params=[SalesforceClient, AsyncSalesforceClient])
async def client_factory(request):
    clients = []

    def factory(handler, **kwargs):
        kwargs.setdefault(
            "token", SalesforceToken(httpx.URL("https://org.example"), "test-token")
        )
        client = request.param(
            api_version=66, transport=httpx.MockTransport(handler), **kwargs
        )
        clients.append(client)
        return client

    yield factory
    for client in clients:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


async def call(client, method="GET", url="/services/data/v66.0/limits", **kwargs):
    response = client.request(method, url, **kwargs)
    return await response if isinstance(client, AsyncSalesforceClient) else response


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://unrelated.example/path",
        "http://org.example/path",
        "https://org.example:444/path",
        "https://user@org.example/path",
        "https://org.example.attacker.example/path",
    ],
)
async def test_resource_origin_rejected_before_transport(client_factory, url):
    calls = []
    client = client_factory(lambda req: calls.append(req) or httpx.Response(200))
    with pytest.raises(SalesforceOriginError):
        await call(client, url=url)
    assert calls == []


@pytest.mark.asyncio
async def test_allowed_resource_origin_and_relative_paths(client_factory):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200)

    client = client_factory(
        handler, allowed_resource_origins=["https://files.example:443"]
    )
    await call(client)
    await call(client, url="https://files.example/resource")
    assert [req.url.host for req in calls] == ["org.example", "files.example"]
    assert all(req.headers["Authorization"] == "Bearer test-token" for req in calls)


@pytest.mark.parametrize(
    "origin",
    ["http://org.example", "https://org.example/path", "https://org.example?q=1"],
)
def test_invalid_trusted_origins(origin):
    from sf_toolkit.auth import SalesforceAuth

    with pytest.raises(SalesforceOriginError):
        SalesforceAuth(allowed_resource_origins=[origin])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy,replays", [(NO_REPLAY, False), (RequestPolicy(allow_retries=False), True)]
)
async def test_expired_session_policy(client_factory, policy, replays):
    calls = []

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return SalesforceToken(httpx.URL("https://org.example"), "new-token")

    def handler(req):
        calls.append(req.url.host)
        if req.url.host == "login.example":
            assert "Authorization" not in req.headers
            return httpx.Response(200, json={})
        if req.headers["Authorization"] == "Bearer new-token":
            return httpx.Response(200, json={})
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = client_factory(handler, login=login)
    response = await call(
        client, "POST", extensions=policy.extensions, response_status_raise=False
    )
    assert response.status_code == (200 if replays else 401)
    assert calls == (
        ["org.example", "login.example", "org.example"] if replays else ["org.example"]
    )


@pytest.mark.asyncio
async def test_no_replay_still_allows_initial_login(client_factory):
    calls = []

    def login():
        response = yield httpx.Request("POST", "https://login.example/token")
        assert response.json() == {"authenticated": True}
        return SalesforceToken(httpx.URL("https://org.example"), "new-token")

    def handler(req):
        calls.append(req.url.host)
        return httpx.Response(200, json={"authenticated": True})

    client = client_factory(handler, token=None, login=login)
    await call(client, "POST", extensions=NO_REPLAY.extensions)
    assert calls == ["login.example", "org.example"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"<html>unauthorized</html>", b"{}", b"[]", b"null"])
async def test_malformed_auth_error_does_not_refresh(client_factory, body):
    def login():
        pytest.fail("Unexpected login attempt")
        yield

    client = client_factory(lambda req: httpx.Response(401, content=body), login=login)
    response = await call(client, response_status_raise=False)
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_redirect_does_not_forward_bearer_token(client_factory):
    calls = []

    def handler(req):
        calls.append(req)
        if req.url.host == "org.example":
            return httpx.Response(
                302, headers={"Location": "https://unrelated.example/redirected"}
            )
        return httpx.Response(200)

    client = client_factory(handler, follow_redirects=True)
    await call(client)
    assert len(calls) == 2
    assert "Authorization" not in calls[1].headers


@pytest.mark.asyncio
async def test_no_replay_disables_redirects_even_when_client_enables_them(
    client_factory,
):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(307, headers={"Location": "/services/replayed"})

    client = client_factory(handler, follow_redirects=True)
    response = await call(
        client, "POST", extensions=NO_REPLAY.extensions, response_status_raise=False
    )
    assert response.status_code == 307
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "new_instance", ["https://org.example", "https://new.example:444"]
)
@pytest.mark.parametrize("alternate_origin", [False, True])
async def test_refresh_retargets_only_previous_instance_origin(
    client_factory, new_instance, alternate_origin
):
    calls, refreshed = [], []

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return SalesforceToken(httpx.URL(new_instance), "new-token")

    def handler(req):
        # Snapshot: auth reuses and mutates the original Request on replay.
        calls.append((req.url, dict(req.headers)))
        if req.url.host == "login.example":
            assert "Authorization" not in req.headers
            data, status = b"{}", 200
        elif req.headers["Authorization"] == "Bearer new-token":
            data, status = b"{}", 200
        else:
            data, status = b'[{"errorCode":"INVALID_SESSION_ID"}]', 401
        return httpx.Response(status, stream=httpx.ByteStream(data))

    client = client_factory(
        handler,
        login=login,
        token_refresh_callback=refreshed.append,
        allowed_resource_origins=["https://files.example"],
    )
    origin = "https://files.example" if alternate_origin else "https://org.example"
    path = "/services/data/v66.0/query?q=a%2Fb%20c&next=%25"
    response = await call(client, url=origin + path)
    assert response.status_code == 200
    expected_origin = origin if alternate_origin else new_instance
    assert [str(url) for url, _ in calls] == [
        origin + path,
        "https://login.example/token",
        expected_origin + path,
    ]
    assert calls[2][0].raw_path == calls[0][0].raw_path
    assert calls[0][1]["authorization"] == "Bearer test-token"
    assert calls[2][1]["authorization"] == "Bearer new-token"
    assert calls[2][1]["host"] == httpx.URL(expected_origin).netloc.decode("ascii")
    assert str(client.base_url) == new_instance
    assert refreshed == [SalesforceToken(httpx.URL(new_instance), "new-token")]
    # Subsequent relative requests use the callback's new base URL as well.
    await call(client)
    assert calls[-1][0].host == httpx.URL(new_instance).host
    assert calls[-1][0].port == httpx.URL(new_instance).port


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "new_instance", ["http://new.example", "https://user@new.example"]
)
async def test_refresh_rejects_unsafe_instance_change(client_factory, new_instance):
    calls = []

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return SalesforceToken(httpx.URL(new_instance), "new-token")

    def handler(req):
        calls.append(req.url.host)
        if req.url.host == "login.example":
            return httpx.Response(200, json={})
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = client_factory(handler, login=login)
    with pytest.raises(
        SalesforceOriginError, match="unsafe Salesforce instance change"
    ):
        await call(client)
    assert calls == ["org.example", "login.example"]
    assert client.auth.token.token == "test-token"
    assert str(client.base_url) == "https://org.example"


@pytest.mark.asyncio
async def test_instance_change_does_not_override_no_replay(client_factory):
    calls = []

    def login():
        pytest.fail("NO_REPLAY must not refresh even if the instance would change")
        yield
        return SalesforceToken(httpx.URL("https://new.example"), "new-token")

    def handler(req):
        calls.append(req.url)
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = client_factory(handler, login=login)
    response = await call(
        client, extensions=NO_REPLAY.extensions, response_status_raise=False
    )
    assert response.status_code == 401
    assert len(calls) == 1
    assert client.auth.token.token == "test-token"
    assert str(client.base_url) == "https://org.example"


@pytest.mark.asyncio
@pytest.mark.parametrize("alternate_origin", [False, True])
@pytest.mark.parametrize("no_replay", [False, True])
async def test_delayed_expired_response_reuses_concurrent_refresh(
    alternate_origin, no_replay
):
    started, release = asyncio.Event(), asyncio.Event()
    calls, refreshed = [], []
    origin = "https://files.example" if alternate_origin else "https://old.example"
    path = "/services/data/v66.0/query?q=a%2Fb%20c&next=%25"
    fresh = SalesforceToken(httpx.URL("https://new.example:444"), "fresh")

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return fresh

    async def handler(req):
        calls.append((req.url, dict(req.headers)))
        if req.url.host == "login.example":
            assert "Authorization" not in req.headers
            return httpx.Response(200, json={})
        if req.headers["Authorization"] == "Bearer fresh":
            return httpx.Response(200, json={})
        if req.url.raw_path == path.encode():
            started.set()
            await release.wait()
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = AsyncSalesforceClient(
        api_version=66,
        transport=httpx.MockTransport(handler),
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        token_refresh_callback=refreshed.append,
        allowed_resource_origins=["https://files.example"],
    )
    delayed = asyncio.create_task(
        client.request(
            "GET",
            origin + path,
            extensions=NO_REPLAY.extensions if no_replay else {},
            response_status_raise=False,
        )
    )
    try:
        async with asyncio.timeout(5):
            await started.wait()
            other = await client.request("GET", "/other")
            assert other.status_code == 200
            release.set()
            response = await delayed
        assert response.status_code == (401 if no_replay else 200)
        assert refreshed == [fresh]
        assert client.auth.token == fresh
        expected_origin = origin if alternate_origin else str(fresh.instance)
        expected = [
            (origin + path, "Bearer old", httpx.URL(origin).netloc.decode("ascii")),
        ]
        if not no_replay:
            expected.append(
                (
                    expected_origin + path,
                    "Bearer fresh",
                    httpx.URL(expected_origin).netloc.decode("ascii"),
                )
            )
        assert [
            (str(url), headers["authorization"], headers["host"])
            for url, headers in calls
            if url.raw_path == path.encode()
        ] == expected
        assert [url.host for url, _ in calls].count("login.example") == 1
    finally:
        release.set()
        delayed.cancel()
        await asyncio.gather(delayed, return_exceptions=True)
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("alternate_origin", [False, True])
@pytest.mark.parametrize("no_replay", [False, True])
async def test_migrated_replay_reselects_origin_scoped_cookies(
    client_factory, alternate_origin, no_replay
):
    old = "https://org.example"
    target = "https://files.example" if alternate_origin else old
    cookies = httpx.Cookies()
    cookies.set("old-cookie", "old-private", domain="org.example", path="/")
    cookies.set("new-cookie", "new-private", domain="new.example", path="/")
    cookies.set("file-cookie", "file-private", domain="files.example", path="/")
    calls = []

    def login():
        return SalesforceToken(httpx.URL("https://new.example"), "fresh")
        yield

    def handler(request):
        calls.append((request.url.host, request.headers.get("Cookie", "")))
        if request.headers["Authorization"] == "Bearer fresh":
            return httpx.Response(200)
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = client_factory(
        handler,
        login=login,
        cookies=cookies,
        allowed_resource_origins=["https://files.example"],
    )
    response = await call(
        client,
        url=target + "/services/data/v66.0/limits",
        extensions=NO_REPLAY.extensions if no_replay else {},
        response_status_raise=False,
    )
    assert len(calls) == (1 if no_replay else 2)
    if no_replay:
        assert response.status_code == 401
    elif alternate_origin:
        assert calls[1] == ("files.example", "file-cookie=file-private")
    else:
        assert calls[0] == ("org.example", "old-cookie=old-private")
        assert calls[1] == ("new.example", "new-cookie=new-private")
        assert "old-private" not in calls[1][1]
        await call(client)
        assert calls[2] == calls[1]


@pytest.mark.asyncio
async def test_same_origin_refresh_preserves_explicit_cookie(client_factory):
    calls = []

    def login():
        return SalesforceToken(httpx.URL("https://org.example"), "fresh")
        yield

    def handler(request):
        calls.append(request.headers.get("Cookie"))
        return httpx.Response(
            200 if request.headers["Authorization"] == "Bearer fresh" else 401,
            json=[{"errorCode": "INVALID_SESSION_ID"}],
        )

    client = client_factory(handler, login=login)
    await call(client, headers={"Cookie": "manual=same-origin-only"})
    assert calls == ["manual=same-origin-only", "manual=same-origin-only"]


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", [httpx.Client, httpx.AsyncClient])
async def test_standalone_auth_never_forwards_cookie_on_migration(client_type):
    from sf_toolkit.auth import SalesforceAuth

    calls = []

    def login():
        return SalesforceToken(httpx.URL("https://new.example"), "fresh")
        yield

    def handler(request):
        calls.append(dict(request.headers))
        return httpx.Response(
            200 if request.url.host == "new.example" else 401,
            json=[{"errorCode": "INVALID_SESSION_ID"}],
        )

    auth = SalesforceAuth(
        login=login,
        session_token=SalesforceToken(httpx.URL("https://old.example"), "old"),
    )
    client = client_type(auth=auth, transport=httpx.MockTransport(handler))
    try:
        response = client.get(
            "https://old.example/resource", headers={"Cookie": "private=old-only"}
        )
        if isinstance(client, httpx.AsyncClient):
            response = await response
        assert response.status_code == 200
        assert calls[0]["cookie"] == "private=old-only"
        assert "cookie" not in calls[1]
    finally:
        if isinstance(client, httpx.AsyncClient):
            await client.aclose()
        else:
            client.close()


@pytest.mark.asyncio
async def test_prepared_request_must_be_rebuilt_after_instance_migration(
    client_factory,
):
    calls = []

    def login():
        return SalesforceToken(httpx.URL("https://new.example"), "fresh")
        yield

    def handler(request):
        calls.append(request.url)
        return httpx.Response(
            200 if request.headers["Authorization"] == "Bearer fresh" else 401,
            json=[{"errorCode": "INVALID_SESSION_ID"}],
        )

    client = client_factory(handler, login=login)
    path = "/services/data/v66.0/query/?q=a%2Fb%20c"
    prepared = client.build_request("GET", path, extensions=NO_REPLAY.extensions)
    await call(client)
    before = len(calls)
    with pytest.raises(SalesforceOriginError):
        result = client.send(prepared)
        if isinstance(client, AsyncSalesforceClient):
            await result
    assert len(calls) == before
    rebuilt = client.build_request("GET", path, extensions=NO_REPLAY.extensions)
    result = client.send(rebuilt)
    if isinstance(client, AsyncSalesforceClient):
        result = await result
    assert result.status_code == 200
    assert calls[-1].host == "new.example"
    assert calls[-1].raw_path == prepared.url.raw_path
    assert rebuilt.extensions["sf_toolkit.request_policy"] == NO_REPLAY


@pytest.mark.parametrize("alternate_origin", [False, True])
@pytest.mark.parametrize("no_replay", [False, True])
def test_interleaved_sync_expired_response_reuses_refresh(alternate_origin, no_replay):
    calls, refreshed = [], []
    origin = "https://files.example" if alternate_origin else "https://old.example"
    fresh = SalesforceToken(httpx.URL("https://new.example:444"), "fresh")

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return fresh

    def handler(req):
        calls.append((req.url, dict(req.headers)))
        if req.url.host == "login.example":
            return httpx.Response(200, json={})
        if req.headers["Authorization"] == "Bearer fresh":
            return httpx.Response(200, json={})
        if req.url.path == "/delayed":
            assert client.request("GET", "/other").status_code == 200
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = SalesforceClient(
        api_version=66,
        transport=httpx.MockTransport(handler),
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        token_refresh_callback=refreshed.append,
        allowed_resource_origins=["https://files.example"],
    )
    try:
        response = client.request(
            "GET",
            origin + "/delayed",
            extensions=NO_REPLAY.extensions if no_replay else {},
            response_status_raise=False,
        )
        assert response.status_code == (401 if no_replay else 200)
        assert refreshed == [fresh]
        expected_origin = origin if alternate_origin else str(fresh.instance)
        assert [str(url) for url, _ in calls if url.path == "/delayed"] == [
            origin + "/delayed"
        ] + ([] if no_replay else [expected_origin + "/delayed"])
        assert [url.host for url, _ in calls].count("login.example") == 1
    finally:
        client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("alternate_origin", [False, True])
async def test_overlapping_logins_do_not_replace_completed_refresh(alternate_origin):
    started, release = asyncio.Event(), asyncio.Event()
    calls, refreshed = [], []
    login_count = 0
    origin = "https://files.example" if alternate_origin else "https://old.example"
    fresh = SalesforceToken(httpx.URL("https://new.example:444"), "fresh")

    def login():
        nonlocal login_count
        login_count += 1
        number = login_count
        yield httpx.Request("POST", f"https://login.example/token/{number}")
        return (
            SalesforceToken(httpx.URL("https://stale.example"), "stale")
            if number == 1
            else fresh
        )

    async def handler(req):
        calls.append((req.url, dict(req.headers)))
        if req.url.host == "login.example":
            assert "Authorization" not in req.headers
            if req.url.path == "/token/1":
                started.set()
                await release.wait()
            return httpx.Response(200, json={})
        if req.headers["Authorization"] == "Bearer fresh":
            return httpx.Response(200, json={})
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = AsyncSalesforceClient(
        api_version=66,
        transport=httpx.MockTransport(handler),
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        token_refresh_callback=refreshed.append,
        allowed_resource_origins=["https://files.example"],
    )
    delayed = asyncio.create_task(client.request("GET", origin + "/delayed"))
    try:
        async with asyncio.timeout(5):
            await started.wait()
            assert (await client.request("GET", "/other")).status_code == 200
            release.set()
            assert (await delayed).status_code == 200
        assert login_count == 2
        assert refreshed == [fresh]
        assert client.auth.token == fresh
        assert str(client.base_url) == str(fresh.instance)
        expected_origin = origin if alternate_origin else str(fresh.instance)
        assert [str(url) for url, _ in calls if url.path == "/delayed"] == [
            origin + "/delayed",
            expected_origin + "/delayed",
        ]
        assert all(url.host != "stale.example" for url, _ in calls)
        assert all(
            headers.get("authorization") != "Bearer stale" for _, headers in calls
        )
    finally:
        release.set()
        delayed.cancel()
        await asyncio.gather(delayed, return_exceptions=True)
        await client.aclose()
