from concurrent.futures import ThreadPoolExecutor
import gzip
import inspect
from pathlib import Path
import subprocess
import sys
from threading import Event

import httpx
import pytest
import pytest_asyncio
from lxml import etree

from sf_toolkit import AsyncSalesforceClient, NO_REPLAY, SalesforceClient
from sf_toolkit._retry import AsyncRetryTransport, RetryTransport
from sf_toolkit.auth import SalesforceOriginError, SalesforceToken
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


@pytest.mark.parametrize("operation", ["read", "update"])
def test_soap_session_snapshot_survives_concurrent_refresh(monkeypatch, operation):
    checked, resume = Event(), Event()
    sent = []
    old = SalesforceToken(httpx.URL("https://old.example"), "old-session")
    fresh = SalesforceToken(httpx.URL("https://new.example:444"), "fresh-session")

    def login():
        yield httpx.Request("POST", "https://login.example/token")
        return fresh

    def handler(request):
        if request.url.path.startswith("/services/Soap/"):
            sent.append(request)
            payload = (
                read_response()
                if operation == "read"
                else envelope(
                    "updateMetadata",
                    "<m:result><m:fullName>AppGlobal</m:fullName>"
                    "<m:success>true</m:success></m:result>",
                )
            )
            return httpx.Response(200, content=payload)
        if request.url.host == "login.example":
            assert "Authorization" not in request.headers
            return httpx.Response(200, json={})
        if request.headers["Authorization"] == "Bearer fresh-session":
            assert request.url.host == fresh.instance.host
            return httpx.Response(200, json={})
        return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])

    client = SalesforceClient(
        token=old, login=login, api_version=66, transport=httpx.MockTransport(handler)
    )
    original_check = client.auth._check_resource_url

    def pause_after_check(url, token):
        original_check(url, token)
        if url.path.startswith("/services/Soap/"):
            checked.set()
            assert resume.wait(5), "Concurrent REST refresh did not finish"

    monkeypatch.setattr(client.auth, "_check_resource_url", pause_after_check)
    args = (
        ("ExtlClntAppGlobalOauthSettings", "AppGlobal")
        if operation == "read"
        else (record(),)
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(getattr(client.metadata, operation), *args)
            try:
                assert checked.wait(5), "SOAP construction did not reach its fence"
                assert client.get("/refresh").status_code == 200
                assert client.auth.token == fresh
            finally:
                resume.set()
            results = pending.result(timeout=5)
        assert results[0].full_name == "AppGlobal"
        assert len(sent) == 1
        request = sent[0]
        assert str(request.url) == "https://old.example/services/Soap/m/66.0"
        xml = etree.fromstring(request.content)
        assert (
            xml.findtext(
                f"{{{SOAP}}}Header/{{{META}}}SessionHeader/{{{META}}}sessionId"
            )
            == old.token
        )
        assert "Authorization" not in request.headers
        assert request.extensions["sf_toolkit.request_policy"] == NO_REPLAY
        assert str(client.base_url) == str(fresh.instance)
    finally:
        client.close()


@pytest.mark.asyncio
async def test_soap_validates_its_snapshot_after_shared_session_changes(
    exchange, monkeypatch
):
    client, sent, responses = exchange
    old = client.auth.token
    fresh = SalesforceToken(httpx.URL("https://new.example"), "fresh-session")
    original_check = client.auth._check_resource_url

    def change_session_before_check(url, token):
        client.auth.token = fresh
        client.handle_token_refresh(fresh)
        original_check(url, token)

    monkeypatch.setattr(client.auth, "_check_resource_url", change_session_before_check)
    responses.append(httpx.Response(200, content=read_response()))
    records = await invoke(
        client.metadata, "read", "ExtlClntAppGlobalOauthSettings", "AppGlobal"
    )
    assert records[0].full_name == "AppGlobal"
    assert len(sent) == 1
    assert sent[0].url.host == old.instance.host
    xml = etree.fromstring(sent[0].content)
    assert (
        xml.findtext(f"{{{SOAP}}}Header/{{{META}}}SessionHeader/{{{META}}}sessionId")
        == old.token
    )
    assert client.auth.token == fresh


@pytest.mark.asyncio
@pytest.mark.parametrize("instance", ["http://org.example", "https://user@org.example"])
async def test_soap_rejects_unsafe_session_snapshot(exchange, instance):
    client, sent, _ = exchange
    with pytest.raises(SalesforceOriginError):
        client.auth.token = SalesforceToken(httpx.URL(instance), "unsafe-session")
    # Also prove the SOAP boundary fences an unsafe constructor/private state.
    client.auth._token = SalesforceToken(httpx.URL(instance), "unsafe-session")
    with pytest.raises(SalesforceOriginError):
        await invoke(client.metadata, "read", "CustomObject", "Object__c")
    assert sent == []


def _resolved_type(node):
    prefix, _, local = node.get(f"{{{XSI}}}type").rpartition(":")
    return node.nsmap[prefix or None], local


async def _namespace_round_trip(client_type, default_namespace):
    """Run in a subprocess: a QName API regression must not crash pytest."""
    xsd = "http://www.w3.org/2001/XMLSchema"
    binding = f'xmlns="{META}"' if default_namespace else f'xmlns:m="{META}"'
    tag = "" if default_namespace else "m:"
    type_name = "CustomMetadata" if default_namespace else "m:CustomMetadata"
    payload = f"""
    <s:Envelope xmlns:s="{SOAP}" {binding} xmlns:xsi="{XSI}" xmlns:xsd="{xsd}"
                xmlns:alias="{META}">
      <s:Body><{tag}readMetadataResponse><{tag}result>
        <{tag}records xsi:type="{type_name}" xmlns:q="urn:record-only">
          <{tag}fullName>Settings.Enabled</{tag}fullName>
          <{tag}label>Before</{tag}label>
          <{tag}values xsi:type="q:Outer">
            <{tag}value xsi:type="xsd:boolean">true</{tag}value>
            <{tag}future xsi:type="alias:Future"/>
            <{tag}nested xmlns:q="urn:shadowed" xsi:type="q:Inner">
              <{tag}child xsi:type="q:Child"/>
            </{tag}nested>
            <{tag}sibling xsi:type="q:Sibling"/>
          </{tag}values>
        </{tag}records>
      </{tag}result></{tag}readMetadataResponse></s:Body>
    </s:Envelope>""".encode()
    sent = []

    def handler(request):
        sent.append(request.content)
        if len(sent) == 1:
            data = payload
        else:
            data = envelope(
                "updateMetadata",
                "<m:result><m:fullName>Settings.Enabled</m:fullName>"
                "<m:success>true</m:success></m:result>",
            )
        return httpx.Response(200, stream=httpx.ByteStream(data))

    def check_namespaces(node):
        assert _resolved_type(node) == (META, "CustomMetadata")
        values = node.find(f"{{{META}}}values")
        assert _resolved_type(values) == ("urn:record-only", "Outer")
        assert _resolved_type(values[0]) == (xsd, "boolean")
        assert _resolved_type(values[1]) == (META, "Future")
        assert _resolved_type(values[2]) == ("urn:shadowed", "Inner")
        assert _resolved_type(values[2][0]) == ("urn:shadowed", "Child")
        assert _resolved_type(values[3]) == ("urn:record-only", "Sibling")

    client = client_type(
        token=SalesforceToken(httpx.URL("https://org.example"), "session-secret"),
        api_version=66,
        transport=httpx.MockTransport(handler),
    )
    try:
        original = (
            await invoke(client.metadata, "read", "CustomMetadata", "Settings.Enabled")
        )[0]
        check_namespaces(original.element)
        updated = original.copy()
        check_namespaces(updated.element)
        updated.set("label", "After")
        results = await invoke(client.metadata, "update", updated)
        assert results[0].success
        xml = etree.fromstring(sent[1])
        node = xml.find(f"{{{SOAP}}}Body/{{{META}}}updateMetadata/{{{META}}}metadata")
        check_namespaces(node)
        assert node.findtext(f"{{{META}}}label") == "After"
        assert original.get("label") == "Before"
    finally:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


@pytest.mark.parametrize("client_name", ["SalesforceClient", "AsyncSalesforceClient"])
@pytest.mark.parametrize("default_namespace", [False, True], ids=["prefix", "default"])
def test_namespace_round_trip_subprocess(client_name, default_namespace):
    # Disable core dumps too: tests must never leave secret-bearing crash files.
    script = (
        "import asyncio, runpy\n"
        "try:\n"
        "    import resource\n"
        "except ImportError:\n"
        "    pass  # resource is unavailable on Windows\n"
        "else:\n"
        "    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        f"scope = runpy.run_path({str(Path(__file__).resolve())!r}); "
        f"asyncio.run(scope['_namespace_round_trip'](scope[{client_name!r}], "
        f"{default_namespace!r}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr


class TrackedStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.consumed = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.consumed += 1
            yield chunk

    async def __aiter__(self):
        for chunk in self:
            yield chunk

    def close(self):
        self.closed = True

    async def aclose(self):
        self.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "encoding", ["gzip", "gzip, gzip", "deflate", "br", "unknown", "identity, GZIP"]
)
async def test_encoded_unread_response_rejected_without_consuming(exchange, encoding):
    client, sent, responses = exchange
    client.metadata.max_response_bytes = 16
    payload = gzip.compress(b"x" * 512)
    if encoding == "gzip, gzip":
        payload = gzip.compress(payload)
    stream = TrackedStream([payload])
    response = httpx.Response(
        200, headers={"Content-Encoding": encoding}, stream=stream
    )
    assert not response.is_stream_consumed
    responses.append(response)
    with pytest.raises(MetadataResponseError, match="encoded"):
        await invoke(client.metadata, "read", "CustomMetadata", "Settings.Enabled")
    assert sent[0].headers["Accept-Encoding"] == "identity"
    assert stream.consumed == 0
    assert stream.closed
    assert response.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks", [[b"x" * 17, b"unread"], [b"x" * 8, b"x" * 9, b"unread"]]
)
async def test_raw_stream_limit_closes_before_reading_more(exchange, chunks):
    client, _, responses = exchange
    client.metadata.max_response_bytes = 16
    stream = TrackedStream(chunks)
    response = httpx.Response(200, stream=stream)
    responses.append(response)
    with pytest.raises(MetadataResponseError, match="size limit"):
        await invoke(client.metadata, "read", "CustomMetadata", "Settings.Enabled")
    assert stream.consumed == len(chunks) - 1
    assert stream.closed
    assert response.is_closed
    # The over-budget chunk is checked before modifying the resource buffer.
    data = bytearray(b"existing")
    with pytest.raises(MetadataResponseError, match="size limit"):
        client.metadata._append_response(data, b"x" * 9)
    assert data == b"existing"


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", [None, "identity", "Identity"])
async def test_identity_stream_at_exact_size_limit(exchange, encoding):
    client, _, responses = exchange
    payload = read_response()
    client.metadata.max_response_bytes = len(payload)
    stream = TrackedStream([payload[:100], payload[100:]])
    headers = {} if encoding is None else {"Content-Encoding": encoding}
    responses.append(httpx.Response(200, stream=stream, headers=headers))
    records = await invoke(
        client.metadata, "read", "ExtlClntAppGlobalOauthSettings", "AppGlobal"
    )
    assert records[0].full_name == "AppGlobal"
    assert stream.consumed == 2
    assert stream.closed


@pytest.mark.asyncio
async def test_buffered_decoded_response_still_rejects_encoding(exchange):
    client, _, responses = exchange
    response = httpx.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        content=gzip.compress(read_response()),
    )
    assert response.is_stream_consumed
    assert response.content == read_response()  # HTTPX already decoded upstream.
    responses.append(response)
    with pytest.raises(MetadataResponseError, match="encoded"):
        await invoke(
            client.metadata, "read", "ExtlClntAppGlobalOauthSettings", "AppGlobal"
        )
    assert response.is_closed
