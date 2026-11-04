"""Exercise auth policies through real sync/async clients, with no network."""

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
