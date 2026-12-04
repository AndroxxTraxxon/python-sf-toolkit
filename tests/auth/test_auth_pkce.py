import base64
import hashlib
from urllib.parse import parse_qs

import httpx
import pytest

from sf_toolkit import AsyncSalesforceClient, SalesforceClient
from sf_toolkit.auth import PKCEAuthorization
from sf_toolkit.exceptions import SalesforceAuthenticationFailed
from sf_toolkit.request_policy import NO_REPLAY, request_policy

LOGIN_URL = "https://login.example"
REDIRECT_URI = "https://integration.example/callback"
INSTANCE_URL = "https://instance.example"
TOKEN_PAYLOAD = {
    "instance_url": INSTANCE_URL,
    "access_token": "access-token",
    "refresh_token": "refresh-token",
}


def make_attempt(**kwargs):
    return PKCEAuthorization(LOGIN_URL, "client-id", REDIRECT_URI, **kwargs)


def assert_exchange(request, authorization, *, secret=None):
    assert request.method == "POST"
    assert str(request.url) == f"{LOGIN_URL}/services/oauth2/token"
    assert "Authorization" not in request.headers
    assert request_policy(request) == NO_REPLAY
    data = parse_qs(request.content.decode())
    verifier = data.pop("code_verifier")[0]
    assert 43 <= len(verifier) <= 128
    digest = hashlib.sha256(verifier.encode()).digest()
    assert authorization["code_challenge"] == base64.urlsafe_b64encode(
        digest
    ).decode().rstrip("=")
    assert "code_verifier" not in authorization
    expected = {
        "grant_type": ["authorization_code"],
        "client_id": ["client-id"],
        "redirect_uri": [REDIRECT_URI],
        "code": ["callback-code"],
    }
    if secret is not None:
        expected["client_secret"] = [secret]
    assert data == expected


def test_pkce_code_exchange_and_sync_salesforce_session():
    attempt = make_attempt(scope="api refresh_token", client_secret="client-secret")
    url = attempt.authorization_url
    assert str(url.copy_with(query=None)) == f"{LOGIN_URL}/services/oauth2/authorize"
    assert url.params["response_type"] == "code"
    assert url.params["client_id"] == "client-id"
    assert url.params["redirect_uri"] == REDIRECT_URI
    assert url.params["scope"] == "api refresh_token"
    assert url.params["code_challenge_method"] == "S256"
    assert "client_secret" not in url.params
    other = make_attempt().authorization_url.params
    assert other["state"] != url.params["state"]
    assert other["code_challenge"] != url.params["code_challenge"]

    def exchange(request):
        assert_exchange(request, url.params, secret="client-secret")
        assert request.extensions["timeout"]["connect"] == 7.0
        return httpx.Response(200, json=TOKEN_PAYLOAD)

    with httpx.Client(
        transport=httpx.MockTransport(exchange), timeout=7.0, auth=("user", "password")
    ) as oauth:
        with pytest.raises(ValueError, match="state"):
            attempt.exchange(oauth, code="ignored", state="wrong-state")
        tokens = attempt.exchange(
            oauth, code="callback-code", state=url.params["state"]
        )
        with pytest.raises(ValueError, match="already been used"):
            attempt.exchange(oauth, code="callback-code", state=url.params["state"])
    assert tokens.refresh_token == "refresh-token"
    assert "access-token" not in repr(tokens)
    assert "refresh-token" not in repr(tokens)

    def resource(request):
        assert str(request.url) == f"{INSTANCE_URL}/services/data"
        assert request.headers["Authorization"] == "Bearer access-token"
        return httpx.Response(200, json=[])

    client = SalesforceClient(
        token=tokens.session, api_version=66, transport=httpx.MockTransport(resource)
    )
    try:
        assert client.get("/services/data").json() == []
    finally:
        client.close()


@pytest.mark.asyncio
async def test_pkce_code_exchange_and_async_salesforce_session():
    attempt = make_attempt()
    authorization = attempt.authorization_url.params

    async def exchange(request):
        assert_exchange(request, authorization)
        payload = {key: TOKEN_PAYLOAD[key] for key in ("instance_url", "access_token")}
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as oauth:
        tokens = await attempt.exchange_async(
            oauth, code="callback-code", state=authorization["state"]
        )
    assert tokens.refresh_token is None

    async def resource(request):
        assert str(request.url) == f"{INSTANCE_URL}/services/data"
        assert request.headers["Authorization"] == "Bearer access-token"
        return httpx.Response(200, json=[])

    client = AsyncSalesforceClient(
        token=tokens.session, api_version=66, transport=httpx.MockTransport(resource)
    )
    try:
        assert (await client.get("/services/data")).json() == []
    finally:
        await client.aclose()


def test_pkce_code_exchange_does_not_follow_redirects():
    attempt = make_attempt()
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(307, headers={"Location": "https://untrusted.example"})

    with httpx.Client(
        follow_redirects=True, transport=httpx.MockTransport(handler)
    ) as oauth:
        with pytest.raises(SalesforceAuthenticationFailed, match="307"):
            attempt.exchange(
                oauth,
                code="callback-code",
                state=attempt.authorization_url.params["state"],
            )
    assert calls == [httpx.URL(f"{LOGIN_URL}/services/oauth2/token")]


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"instance_url": INSTANCE_URL},
        {**TOKEN_PAYLOAD, "instance_url": "http://insecure.example"},
        {**TOKEN_PAYLOAD, "access_token": ""},
        {**TOKEN_PAYLOAD, "refresh_token": 123},
    ],
)
def test_pkce_exchange_rejects_invalid_response(payload):
    attempt = make_attempt()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport) as oauth:
        with pytest.raises(SalesforceAuthenticationFailed, match="Invalid Salesforce"):
            attempt.exchange(
                oauth,
                code="callback-code",
                state=attempt.authorization_url.params["state"],
            )


def test_pkce_exchange_can_only_be_attempted_once_after_transport_failure():
    attempt = make_attempt()

    def handler(request):
        raise httpx.ReadTimeout("Token response lost", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as oauth:
        state = attempt.authorization_url.params["state"]
        with pytest.raises(httpx.ReadTimeout):
            attempt.exchange(oauth, code="callback-code", state=state)
        with pytest.raises(ValueError, match="already been used"):
            attempt.exchange(oauth, code="callback-code", state=state)
