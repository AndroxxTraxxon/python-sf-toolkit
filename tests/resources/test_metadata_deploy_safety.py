"""REST deployment submission must not replay even with renewable authentication."""

from uuid import uuid4

import httpx
import pytest

from sf_toolkit import NO_REPLAY, SalesforceClient
from sf_toolkit.auth import SalesforceToken
from sf_toolkit.exceptions import SalesforceError
from sf_toolkit.resources.metadata import DeployOptions, DeployRequest
from tests.userinfo_fixture import userinfo_payload


@pytest.mark.parametrize("initial_login", [False, True])
@pytest.mark.parametrize("expired_status", [401, 403])
def test_deploy_expired_session_never_replays(tmp_path, initial_login, expired_status):
    submissions, logins = [], []

    def login():
        logins.append(True)
        yield httpx.Request("POST", "https://login.example/token")
        return SalesforceToken(httpx.URL("https://org.example"), "fresh-token")

    def handler(request):
        if request.url.host == "login.example":
            return httpx.Response(200, json={})
        submissions.append(request)
        assert all(
            request.extensions.get(key) == value
            for key, value in NO_REPLAY.extensions.items()
        )
        if expired_status == 403:
            return httpx.Response(403, text="Bad_OAuth_Token")
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    archive = tmp_path / "metadata.zip"
    archive.write_bytes(b"synthetic metadata")
    client = SalesforceClient(
        connection_name=f"deploy-safety-{uuid4().hex}",
        api_version=66,
        login=login,
        token=None
        if initial_login
        else SalesforceToken(httpx.URL("https://org.example"), "expired-token"),
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )
    try:
        with pytest.raises(SalesforceError):
            client.metadata.deploy(archive, rollbackOnError=True)
        assert len(submissions) == 1
        assert len(logins) == int(initial_login)
    finally:
        client.close()


@pytest.mark.parametrize(
    "error_type", [httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
)
def test_deploy_ambiguous_transport_failure_has_no_replay(tmp_path, error_type):
    calls = []

    def handler(request):
        calls.append(request)
        assert all(
            request.extensions.get(key) == value
            for key, value in NO_REPLAY.extensions.items()
        )
        raise error_type("synthetic ambiguous submission")

    archive = tmp_path / "metadata.zip"
    archive.write_bytes(b"synthetic metadata")
    client = SalesforceClient(
        connection_name=f"deploy-transport-{uuid4().hex}",
        api_version=66,
        token=SalesforceToken(httpx.URL("https://org.example"), "test-token"),
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(error_type):
            client.metadata.deploy(archive, rollbackOnError=True)
        assert len(calls) == 1
    finally:
        client.close()


def test_deploy_can_be_deliberately_retried_after_explicit_session_refresh(tmp_path):
    submissions, logins = [], []

    def login():
        logins.append(True)
        yield httpx.Request("POST", "https://login.example/token")
        return SalesforceToken(httpx.URL("https://fresh.example"), "fresh-token")

    def handler(request):
        if request.url.host == "login.example":
            return httpx.Response(200, json={})
        if request.url.path == "/services/oauth2/userinfo":
            assert request.headers["Authorization"] == "Bearer fresh-token"
            return httpx.Response(200, json=userinfo_payload())
        submissions.append((request.url.host, request.headers["Authorization"]))
        assert request.extensions["sf_toolkit.request_policy"] == NO_REPLAY
        if request.headers["Authorization"] != "Bearer fresh-token":
            return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])
        return httpx.Response(200, json={"id": "0Af000000000001AAA"})

    archive = tmp_path / "metadata.zip"
    archive.write_bytes(b"synthetic metadata")
    client = SalesforceClient(
        api_version=66,
        login=login,
        token=SalesforceToken(httpx.URL("https://old.example"), "expired-token"),
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(SalesforceError):
            client.metadata.deploy(archive, rollbackOnError=True)
        assert submissions == [("old.example", "Bearer expired-token")]
        assert logins == []
        assert client.refresh_session() is None
        assert submissions == [("old.example", "Bearer expired-token")]
        result = client.metadata.deploy(archive, rollbackOnError=True)
        assert result.id == "0Af000000000001AAA"
        assert submissions == [
            ("old.example", "Bearer expired-token"),
            ("fresh.example", "Bearer fresh-token"),
        ]
        assert len(logins) == 1
    finally:
        client.close()


@pytest.mark.parametrize("failure", ["expired", "redirect", "transport"])
def test_quick_deploy_never_replays_validated_submission(failure):
    submissions, logins = [], []

    def login():
        logins.append(True)
        return SalesforceToken(httpx.URL("https://org.example"), "fresh")
        yield

    def handler(request):
        submissions.append(request)
        assert request.extensions["sf_toolkit.request_policy"] == NO_REPLAY
        if failure == "transport":
            raise httpx.ReadTimeout("ambiguous submission")
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "/services/replayed"})
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://org.example"), "expired"),
        login=login,
        api_version=66,
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )
    request = DeployRequest(
        _connection=client,
        id="0Af000000000001AAA",
        deployOptions=DeployOptions(checkOnly=True),
    )
    try:
        with pytest.raises(
            httpx.ReadTimeout if failure == "transport" else SalesforceError
        ):
            request.quick_deploy_validated()
        assert len(submissions) == 1
        assert logins == []
    finally:
        client.close()
