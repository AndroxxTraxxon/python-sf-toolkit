import inspect

import httpx
import pytest
import pytest_asyncio
from lxml import etree

from sf_toolkit import AsyncSalesforceClient, NO_REPLAY, SalesforceClient
from sf_toolkit._retry import AsyncRetryTransport, RetryTransport
from sf_toolkit.auth import SalesforceToken
from sf_toolkit.resources.metadata_soap import (
    META,
    SOAP,
    XSI,
    MetadataRecord,
    MetadataResponseError,
    MetadataSoapFault,
)


def envelope(operation, content):
    return (
        f'<s:Envelope xmlns:s="{SOAP}" xmlns:m="{META}" xmlns:xsi="{XSI}">'
        f"<s:Body><m:{operation}Response>{content}</m:{operation}Response></s:Body></s:Envelope>"
    ).encode()


def read_response(name="AppGlobal"):
    return envelope(
        "readMetadata",
        f"""
        <m:result><m:records xsi:type="m:ExtlClntAppGlobalOauthSettings">
          <m:fullName>{name}</m:fullName><m:certificate>old-certificate</m:certificate>
          <m:consumerSecret>synthetic-secret</m:consumerSecret>
          <m:unknownSetting enabled="true" xmlns:q="urn:future-schema" xsi:type="q:FutureSetting"><m:nested xsi:type="m:UnknownType">preserve-me</m:nested></m:unknownSetting>
        </m:records></m:result>""",
    )


def record(name="AppGlobal", metadata_type="ExtlClntAppGlobalOauthSettings"):
    return MetadataRecord(
        metadata_type,
        etree.fromstring(
            f'<m:records xmlns:m="{META}"><m:fullName>{name}</m:fullName><m:certificate>old</m:certificate></m:records>'
        ),
    )


@pytest_asyncio.fixture(params=[SalesforceClient, AsyncSalesforceClient])
async def exchange(request):
    sent, responses = [], []

    def handler(req):
        sent.append(req)
        assert responses, "Unexpected HTTP request"
        return responses.pop(0)

    client = request.param(
        token=SalesforceToken(httpx.URL("https://org.example"), "session-secret"),
        api_version=66,
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )
    yield client, sent, responses
    if isinstance(client, AsyncSalesforceClient):
        await client.aclose()
    else:
        client.close()


async def invoke(resource, method, *args):
    result = getattr(resource, method)(*args)
    return await result if inspect.isawaitable(result) else result


@pytest.mark.asyncio
async def test_read_modify_update_preserves_unknown_xml(exchange):
    client, sent, responses = exchange
    responses.append(httpx.Response(200, content=read_response()))
    records = await invoke(
        client.metadata, "read", "ExtlClntAppGlobalOauthSettings", "AppGlobal"
    )
    assert len(records) == 1
    original = records[0]
    updated = original.copy()
    updated.set("certificate", "new-certificate")
    assert original.get("certificate") == "old-certificate"
    assert "synthetic-secret" not in repr(updated)
    responses.append(
        httpx.Response(
            200,
            content=envelope(
                "updateMetadata",
                """
        <m:result><m:fullName>AppGlobal</m:fullName><m:success>true</m:success></m:result>""",
            ),
        )
    )
    results = await invoke(client.metadata, "update", updated)
    assert results[0].success is True
    assert results[0].full_name == "AppGlobal"
    assert results[0].errors == ()
    assert len(sent) == 2
    for request in sent:
        assert str(request.url) == "https://org.example/services/Soap/m/66.0"
        assert request.extensions["sf_toolkit.request_policy"] == NO_REPLAY
        assert "Authorization" not in request.headers
        xml = etree.fromstring(request.content)
        assert (
            xml.findtext(
                f"{{{SOAP}}}Header/{{{META}}}SessionHeader/{{{META}}}sessionId"
            )
            == "session-secret"
        )
    xml = etree.fromstring(sent[1].content)
    node = xml.find(f"{{{SOAP}}}Body/{{{META}}}updateMetadata/{{{META}}}metadata")
    assert node.findtext(f"{{{META}}}certificate") == "new-certificate"
    assert node.findtext(f"{{{META}}}consumerSecret") == "synthetic-secret"
    assert node.find(f"{{{META}}}unknownSetting").get("enabled") == "true"
    assert node.findtext(f"{{{META}}}unknownSetting/{{{META}}}nested") == "preserve-me"
    unknown = node.find(f"{{{META}}}unknownSetting")
    assert (
        unknown.nsmap[unknown.get(f"{{{XSI}}}type").split(":")[0]]
        == "urn:future-schema"
    )
    nested = unknown.find(f"{{{META}}}nested")
    assert nested.nsmap[nested.get(f"{{{XSI}}}type").split(":")[0]] == META
    prefix, name = node.get(f"{{{XSI}}}type").split(":")
    assert node.nsmap[prefix] == META
    assert name == "ExtlClntAppGlobalOauthSettings"
    assert updated.element.tag == f"{{{META}}}records"


@pytest.mark.asyncio
async def test_nil_records_are_omitted(exchange):
    client, _, responses = exchange
    responses.append(
        httpx.Response(
            200,
            content=envelope(
                "readMetadata", '<m:result><m:records xsi:nil="true"/></m:result>'
            ),
        )
    )
    assert await invoke(client.metadata, "read", "CustomObject", "Missing__c") == []


@pytest.mark.asyncio
async def test_soap_fault_is_structured_and_redacted(exchange):
    client, sent, responses = exchange
    fault = f'<s:Envelope xmlns:s="{SOAP}"><s:Body><s:Fault><faultcode>s:INVALID_SESSION_ID</faultcode><faultstring>sensitive-message</faultstring></s:Fault></s:Body></s:Envelope>'
    responses.append(httpx.Response(500, content=fault))
    with pytest.raises(MetadataSoapFault) as exc:
        await invoke(client.metadata, "update", record())
    assert exc.value.code == "s:INVALID_SESSION_ID"
    assert exc.value.fault_message == "sensitive-message"
    assert exc.value.status_code == 500
    assert "sensitive-message" not in str(exc.value)
    assert "sensitive-message" not in repr(exc.value)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_update_failure_results_are_explicit(exchange):
    client, _, responses = exchange
    responses.append(
        httpx.Response(
            200,
            content=envelope(
                "updateMetadata",
                """
      <m:result><m:fullName>AppGlobal</m:fullName><m:success>false</m:success>
      <m:errors><m:statusCode>INVALID_FIELD</m:statusCode><m:message>sensitive-field-value</m:message><m:fields>certificate</m:fields></m:errors></m:result>""",
            ),
        )
    )
    results = await invoke(client.metadata, "update", record())
    assert results[0].success is False
    assert results[0].errors[0].status_code == "INVALID_FIELD"
    assert results[0].errors[0].fields == ("certificate",)
    assert results[0].errors[0].message == "sensitive-field-value"
    assert "sensitive-field-value" not in repr(results)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b"<html>bad gateway secret</html>",
        b"not XML",
        b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><x>&xxe;</x>',
        envelope("updateMetadata", ""),
        envelope("readMetadata", ""),
        envelope(
            "readMetadata",
            "<m:result><m:records><m:fullName>wrong-name</m:fullName></m:records></m:result>",
        ),
        envelope(
            "readMetadata",
            '<m:result><m:records xsi:type="m:WrongType"><m:fullName>Object__c</m:fullName></m:records></m:result>',
        ),
        envelope(
            "readMetadata",
            "<m:result><m:records><m:fullName>Object__c</m:fullName><m:fullName>duplicate</m:fullName></m:records></m:result>",
        ),
    ],
)
async def test_invalid_soap_response_is_redacted(exchange, data):
    client, _, responses = exchange
    responses.append(httpx.Response(200, content=data))
    with pytest.raises(MetadataResponseError) as exc:
        await invoke(client.metadata, "read", "CustomObject", "Object__c")
    assert "bad gateway secret" not in str(exc.value)


@pytest.mark.asyncio
async def test_size_limit_and_redirect_are_not_followed(exchange):
    client, sent, responses = exchange
    client.metadata.max_response_bytes = 16
    responses.append(httpx.Response(200, content=read_response()))
    with pytest.raises(MetadataResponseError, match="size limit"):
        await invoke(client.metadata, "read", "CustomObject", "AppGlobal")
    responses.append(
        httpx.Response(307, headers={"Location": "https://unrelated.example/stolen"})
    )
    with pytest.raises(MetadataResponseError):
        await invoke(client.metadata, "update", record())
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_validation_happens_before_network(exchange):
    client, sent, _ = exchange
    for method, args in [
        ("read", ("CustomObject",)),
        ("read", ("Bad:Type", "name")),
        ("read", ("CustomObject", *[f"Object{i}" for i in range(11)])),
        ("read", ("CustomObject", "same", "same")),
        ("read", ("CustomObject", "")),
        ("update", ()),
        ("update", (record(), record())),
        ("update", (record(), record("Other", "CustomObject"))),
    ]:
        with pytest.raises(ValueError):
            await invoke(client.metadata, method, *args)
    assert sent == []


def test_record_scalar_validation_and_nil():
    value = record()
    value.set("certificate", None)
    assert value.get("certificate") is None
    value.set("certificate", "replacement")
    assert value.get("certificate") == "replacement"
    value.set("newField", "new-value")
    assert value.get("newField") == "new-value"
    assert value.get("missingField") is None
    etree.SubElement(value.element, f"{{{META}}}certificate")
    with pytest.raises(ValueError):
        value.set("certificate", "duplicate")


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", [SalesforceClient, AsyncSalesforceClient])
@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.ConnectError])
async def test_metadata_transport_never_retries(monkeypatch, client_type, failure):
    calls = []

    def send(self, request):
        calls.append(request)
        raise failure("unknown write outcome", request=request)

    async def asend(self, request):
        return send(self, request)

    monkeypatch.setattr(RetryTransport, "_send", send)
    monkeypatch.setattr(AsyncRetryTransport, "_asend", asend)
    client = client_type(
        token=SalesforceToken(httpx.URL("https://org.example"), "token"), api_version=66
    )
    try:
        with pytest.raises(failure):
            await invoke(client.metadata, "update", record())
        assert len(calls) == 1
    finally:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", [SalesforceClient, AsyncSalesforceClient])
async def test_metadata_bootstraps_login_and_version(client_type):
    from sf_toolkit.auth import client_credentials_flow_login

    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/services/oauth2/token":
            payload = (
                b'{"access_token":"fresh-token","instance_url":"https://org.example"}'
            )
        elif request.url.path == "/services/oauth2/userinfo":
            assert request.headers["Authorization"] == "Bearer fresh-token"
            payload = b"{}"
        elif request.url.path == "/services/data":
            payload = (
                b'[{"version":"66.0","label":"Test","url":"/services/data/v66.0"}]'
            )
        else:
            assert b"fresh-token" in request.content
            payload = read_response()
        # Unlike Response(content=...), an unread stream exercises real async
        # authentication response handling before token_login parses JSON.
        return httpx.Response(200, stream=httpx.ByteStream(payload))

    client = client_type(
        login=client_credentials_flow_login("key", "secret", "example.my"),
        transport=httpx.MockTransport(handler),
    )
    try:
        records = await invoke(
            client.metadata, "read", "ExtlClntAppGlobalOauthSettings", "AppGlobal"
        )
        assert records[0].full_name == "AppGlobal"
        assert calls == [
            "/services/oauth2/token",
            "/services/oauth2/userinfo",
            "/services/data",
            "/services/Soap/m/66.0",
        ]
    finally:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()
