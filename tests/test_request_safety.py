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
