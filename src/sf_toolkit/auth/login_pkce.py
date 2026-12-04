"""Salesforce OAuth authorization-code exchange with PKCE."""

import base64
from dataclasses import dataclass
import hashlib
import hmac
import secrets
from threading import Lock
from urllib.parse import urlsplit

import httpx

from ..exceptions import SalesforceAuthenticationFailed
from ..request_policy import NO_REPLAY
from .origins import https_origin, trusted_origin
from .types import SalesforceToken


@dataclass(frozen=True, repr=False)
class PKCETokens:
    """Credentials returned by Salesforce after a PKCE code exchange."""

    session: SalesforceToken
    refresh_token: str | None


class PKCEAuthorization:
    """One OAuth authorization attempt with a generated S256 challenge and state.

    The application keeps this object with the initiating browser session and
    passes the code and state from its callback into exchange or exchange_async.
    """

    def __init__(
        self,
        login_url: str | httpx.URL,
        client_id: str,
        redirect_uri: str,
        *,
        scope: str | None = None,
        client_secret: str | None = None,
    ):
        self._login_url = httpx.URL(login_url)
        trusted_origin(self._login_url)

        redirect = urlsplit(redirect_uri)
        loopback = redirect.scheme == "http" and redirect.hostname in {
            "localhost",
            "127.0.0.1",
            "::1",
        }
        if (
            not (redirect.scheme == "https" or loopback)
            or not redirect.hostname
            or redirect.username is not None
            or "#" in redirect_uri
        ):
            raise ValueError("redirect_uri must be HTTPS or loopback HTTP")
        if not client_id.strip():
            raise ValueError("client_id must be non-empty")

        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._lock = Lock()
        verifier = secrets.token_urlsafe(32)
        self._verifier: str | None = verifier
        self._state = secrets.token_urlsafe(32)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": self._state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if scope:
            params["scope"] = scope
        self._authorization_url = self._login_url.copy_with(
            path="/services/oauth2/authorize", params=params
        )

    @property
    def authorization_url(self) -> httpx.URL:
        """The Salesforce URL to which the application redirects the browser."""
        return self._authorization_url

    def exchange(self, client: httpx.Client, *, code: str, state: str) -> PKCETokens:
        """Exchange the callback code with the caller's synchronous HTTPX client."""
        request = self._exchange_request(code, state)
        return self._parse_tokens(
            client.send(request, auth=None, follow_redirects=False)
        )

    async def exchange_async(
        self, client: httpx.AsyncClient, *, code: str, state: str
    ) -> PKCETokens:
        """Exchange the callback code with the caller's asynchronous HTTPX client."""
        request = self._exchange_request(code, state)
        response = await client.send(request, auth=None, follow_redirects=False)
        return self._parse_tokens(response)

    def _exchange_request(self, code: str, state: str) -> httpx.Request:
        if not isinstance(state, str) or not hmac.compare_digest(
            state.encode("utf-8"), self._state.encode("ascii")
        ):
            raise ValueError("OAuth state does not match the authorization attempt")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("OAuth authorization code is required")

        with self._lock:
            verifier = self._verifier
            if verifier is None:
                raise ValueError(
                    "This PKCE authorization attempt has already been used"
                )
            # A lost response can mean Salesforce already redeemed the code.
            self._verifier = None

        data = {
            "grant_type": "authorization_code",
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "code": code,
            "code_verifier": verifier,
        }
        if self._client_secret is not None:
            data["client_secret"] = self._client_secret
        return httpx.Request(
            "POST",
            self._login_url.copy_with(path="/services/oauth2/token"),
            headers={"Accept": "application/json"},
            data=data,
            extensions=NO_REPLAY.extensions,
        )

    @staticmethod
    def _parse_tokens(response: httpx.Response) -> PKCETokens:
        if response.status_code != 200:
            raise SalesforceAuthenticationFailed(
                response.status_code, "Salesforce rejected the PKCE token exchange"
            )
        try:
            payload = response.json()
            access_token = payload["access_token"]
            instance = payload["instance_url"]
            refresh_token = payload.get("refresh_token")
            if not isinstance(access_token, str) or not access_token.strip():
                raise ValueError
            if not isinstance(instance, str):
                raise ValueError
            instance_url = httpx.URL(instance)
            https_origin(instance_url)
            if refresh_token is not None and (
                not isinstance(refresh_token, str) or not refresh_token.strip()
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError, httpx.InvalidURL):
            raise SalesforceAuthenticationFailed(
                response.status_code, "Invalid Salesforce PKCE token response"
            ) from None

        return PKCETokens(SalesforceToken(instance_url, access_token), refresh_token)
