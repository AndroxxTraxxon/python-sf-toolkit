"""Explicit renewal recovers no-replay operations without resubmitting them."""

import asyncio
import inspect

import httpx
from lxml import etree
import pytest
import pytest_asyncio

from sf_toolkit import AsyncSalesforceClient, NO_REPLAY, SalesforceClient
from sf_toolkit.auth import SalesforceOriginError, SalesforceToken
from sf_toolkit.exceptions import SalesforceError
from sf_toolkit.resources.metadata_soap import (
    META,
    SOAP,
    MetadataRecord,
    MetadataSoapFault,
)
from tests.userinfo_fixture import userinfo_payload


async def resolve(value):
    return await value if inspect.isawaitable(value) else value


@pytest_asyncio.fixture(params=[SalesforceClient, AsyncSalesforceClient])
async def make_client(request):
    clients = []

    def make(handler, **kwargs):
        kwargs.setdefault(
            "token", SalesforceToken(httpx.URL("https://old.example"), "expired")
        )
        client = request.param(
            api_version=66, transport=httpx.MockTransport(handler), **kwargs
        )
        clients.append(client)
        return client

    yield make
    for client in clients:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("instance", ["https://old.example", "https://fresh.example"])
async def test_explicit_refresh_recovers_without_automatic_write_replay(
    make_client, instance
):
    calls, logins, refreshed = [], [], []
    fresh = SalesforceToken(httpx.URL(instance), "fresh")

    def login():
        logins.append(True)
        yield httpx.Request("POST", "https://login.example/token")
        return fresh

    def handler(request):
        calls.append(
            (request.method, request.url.host, request.url.path, dict(request.headers))
        )
        if request.url.host == "login.example":
            return httpx.Response(200, json={})
        if request.headers["Authorization"] == "Bearer fresh":
            return httpx.Response(200, json=userinfo_payload())
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = make_client(handler, login=login, token_refresh_callback=refreshed.append)
    with pytest.raises(SalesforceError):
        await resolve(
            client.post("/write", json={"test": True}, extensions=NO_REPLAY.extensions)
        )
    assert len(calls) == 1 and not logins
    assert await resolve(client.refresh_session()) is None
    assert client.auth.token == fresh
    assert str(client.base_url) == instance
    assert refreshed == [fresh]
    assert [method for method, _, path, _ in calls if path == "/write"] == ["POST"]
    assert calls[-1][2] == "/services/oauth2/userinfo"
    assert calls[-1][1] == httpx.URL(instance).host
    assert "cookie" not in calls[-1][3]
    assert (
        await resolve(
            client.post("/write", json={"test": True}, extensions=NO_REPLAY.extensions)
        )
    ).status_code == 200
    assert [method for method, _, path, _ in calls if path == "/write"] == [
        "POST",
        "POST",
    ]


@pytest.mark.asyncio
async def test_token_only_refresh_refuses_without_network(make_client):
    calls = []
    client = make_client(lambda request: calls.append(request) or httpx.Response(200))
    with pytest.raises(ValueError, match="login method"):
        await resolve(client.refresh_session())
    assert calls == []
    assert client.auth.token.token == "expired"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["http", "unsafe-origin"])
async def test_failed_refresh_keeps_existing_session(make_client, failure):
    calls, refreshed = [], []

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return SalesforceToken(
            httpx.URL(
                "http://unsafe.example"
                if failure == "unsafe-origin"
                else "https://fresh.example"
            ),
            "fresh",
        )

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200 if request.url.host == "login.example" else 503, json={}
        )

    client = make_client(handler, login=login, token_refresh_callback=refreshed.append)
    with pytest.raises(
        SalesforceOriginError if failure == "unsafe-origin" else SalesforceError
    ):
        await resolve(client.refresh_session())
    assert client.auth.token.token == "expired"
    assert str(client.base_url) == "https://old.example"
    assert refreshed == []
    assert not any(request.url.host == "unsafe.example" for request in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["read", "update"])
async def test_soap_expiration_recovers_after_explicit_renewal(make_client, operation):
    sessions, logins = [], []
    fresh = SalesforceToken(httpx.URL("https://fresh.example"), "fresh")

    def login():
        logins.append(True)
        return fresh
        yield

    def handler(request):
        if request.url.path == "/services/oauth2/userinfo":
            assert request.url.host == "fresh.example"
            return httpx.Response(200, json=userinfo_payload())
        xml = etree.fromstring(request.content)
        session = xml.findtext(
            f"{{{SOAP}}}Header/{{{META}}}SessionHeader/{{{META}}}sessionId"
        )
        sessions.append((request.url.host, session))
        assert request.extensions["sf_toolkit.request_policy"] == NO_REPLAY
        if session == "expired":
            content = f'<s:Envelope xmlns:s="{SOAP}"><s:Body><s:Fault><faultcode>sf:INVALID_SESSION_ID</faultcode><faultstring>expired</faultstring></s:Fault></s:Body></s:Envelope>'
            return httpx.Response(500, content=content)
        result = (
            "<m:result><m:records><m:fullName>Probe__c</m:fullName><m:label>Probe</m:label></m:records></m:result>"
            if operation == "read"
            else "<m:result><m:fullName>Probe__c</m:fullName><m:success>true</m:success></m:result>"
        )
        content = f'<s:Envelope xmlns:s="{SOAP}" xmlns:m="{META}"><s:Body><m:{operation}MetadataResponse>{result}</m:{operation}MetadataResponse></s:Body></s:Envelope>'
        return httpx.Response(200, content=content)

    client = make_client(handler, login=login)
    record = MetadataRecord(
        "CustomObject",
        etree.fromstring(
            f'<records xmlns="{META}"><fullName>Probe__c</fullName><label>Probe</label></records>'
        ),
    )
    args = ("CustomObject", "Probe__c") if operation == "read" else (record,)
    with pytest.raises(MetadataSoapFault):
        await resolve(getattr(client.metadata, operation)(*args))
    assert sessions == [("old.example", "expired")] and not logins
    await resolve(client.refresh_session())
    result = await resolve(getattr(client.metadata, operation)(*args))
    assert result[0].full_name == "Probe__c"
    assert sessions == [("old.example", "expired"), ("fresh.example", "fresh")]
    assert len(logins) == 1


@pytest.mark.asyncio
async def test_explicit_renewal_does_not_overwrite_concurrent_refresh():
    started, release = asyncio.Event(), asyncio.Event()
    logins, refreshed = [], []
    first = SalesforceToken(httpx.URL("https://first.example"), "first")
    latest = SalesforceToken(httpx.URL("https://latest.example"), "latest")

    def login():
        logins.append(True)
        return first if len(logins) == 1 else latest
        yield

    async def handler(request):
        if request.url.path == "/services/oauth2/userinfo":
            started.set()
            await release.wait()
            return httpx.Response(200, json=userinfo_payload())
        return httpx.Response(
            200 if request.headers["Authorization"] == "Bearer latest" else 401,
            json=[{"errorCode": "INVALID_SESSION_ID"}],
        )

    client = AsyncSalesforceClient(
        token=SalesforceToken(httpx.URL("https://old.example"), "old"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(handler),
        token_refresh_callback=refreshed.append,
    )
    renewal = asyncio.create_task(client.refresh_session())
    try:
        async with asyncio.timeout(5):
            await started.wait()
            assert (await client.get("/other")).status_code == 200
            release.set()
            await renewal
        assert client.auth.token == latest
        assert str(client.base_url) == "https://latest.example"
        assert refreshed == [latest]
    finally:
        release.set()
        renewal.cancel()
        await asyncio.gather(renewal, return_exceptions=True)
        await client.aclose()
