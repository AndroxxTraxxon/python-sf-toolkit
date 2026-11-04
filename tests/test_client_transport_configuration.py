"""Constructor configuration must reach the real HTTPX connection pools."""

from importlib.util import find_spec
import ssl
from unittest.mock import Mock

import httpx
import pytest
import pytest_asyncio

from sf_toolkit import AsyncSalesforceClient, SalesforceClient
from sf_toolkit._retry import AsyncRetryTransport, RetryTransport
from sf_toolkit.auth import SalesforceToken


@pytest_asyncio.fixture(params=[SalesforceClient, AsyncSalesforceClient])
async def make_client(request):
    clients = []

    def make(**kwargs):
        client = request.param(
            token=SalesforceToken(httpx.URL("https://org.example"), "test-token"),
            connection_name=f"transport-config-{len(clients)}",
            **kwargs,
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
async def test_default_transport_keeps_exact_ssl_context_and_limits(make_client):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Deliberately empty trust store: silently using the default store is unsafe.
    assert context.cert_store_stats()["x509_ca"] == 0
    client = make_client(
        verify=context,
        limits=httpx.Limits(
            max_connections=1, max_keepalive_connections=0, keepalive_expiry=7
        ),
        trust_env=False,
        http1=False,
        timeout=13,
        follow_redirects=True,
    )
    assert isinstance(client._transport, (RetryTransport, AsyncRetryTransport))
    pool = client._transport._pool
    assert pool._ssl_context is context
    assert pool._ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert pool._ssl_context.check_hostname
    assert pool._ssl_context.cert_store_stats()["x509_ca"] == 0
    assert pool._max_connections == 1
    assert pool._max_keepalive_connections == 0
    assert pool._keepalive_expiry == 7
    assert not pool._http1
    assert not pool._http2
    assert client.trust_env is False
    assert client.timeout == httpx.Timeout(13)
    assert client.follow_redirects


@pytest.mark.asyncio
@pytest.mark.parametrize("verify", [True, False])
async def test_default_transport_verification_policy(make_client, verify):
    client = make_client(verify=verify, trust_env=False)
    context = client._transport._pool._ssl_context
    assert context.check_hostname is verify
    assert context.verify_mode == (ssl.CERT_REQUIRED if verify else ssl.CERT_NONE)
    assert bool(context.cert_store_stats()["x509_ca"]) is verify


@pytest.mark.asyncio
async def test_trust_env_reaches_default_transport(make_client, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "nonexistent-sf-toolkit-review-ca.pem")
    client = make_client(trust_env=False)
    assert client._transport._pool._ssl_context.cert_store_stats()["x509_ca"] > 0
    with pytest.raises(FileNotFoundError):
        make_client(trust_env=True)


@pytest.mark.asyncio
async def test_cert_reaches_default_transport(make_client):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_cert_chain = Mock()
    with pytest.warns(DeprecationWarning, match="cert="):
        client = make_client(
            verify=context, cert=("cert.pem", "key.pem"), trust_env=False
        )
    assert client._transport._pool._ssl_context is context
    context.load_cert_chain.assert_called_once_with("cert.pem", "key.pem")


@pytest.mark.asyncio
async def test_http2_reaches_default_transport(make_client):
    if find_spec("h2") is None:
        with pytest.raises(ImportError, match="http2=True"):
            make_client(http1=False, http2=True)
        return
    client = make_client(http1=False, http2=True)
    assert not client._transport._pool._http1
    assert client._transport._pool._http2


@pytest.mark.asyncio
async def test_explicit_transport_owns_its_configuration_and_lifecycle(make_client):
    class CustomTransport(httpx.MockTransport):
        closed = False

        def close(self):
            self.closed = True

        async def aclose(self):
            self.closed = True

    transport = CustomTransport(lambda req: httpx.Response(200))
    client = make_client(
        transport=transport,
        # Invalid paths must never be interpreted by a custom transport.
        verify="not-a-ca-file.pem",
        cert="not-a-client-cert.pem",
        limits=httpx.Limits(max_connections=1),
        trust_env=False,
        max_retries=17,
    )
    assert client._transport is transport
    assert not transport.closed
    if isinstance(client, AsyncSalesforceClient):
        assert (await client.get("/test")).status_code == 200
        await client.aclose()
    else:
        assert client.get("/test").status_code == 200
        client.close()
    assert transport.closed
