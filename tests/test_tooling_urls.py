from typing import ClassVar

import httpx
import pytest

from sf_toolkit.auth.types import SalesforceToken
from sf_toolkit.client import AsyncSalesforceClient, SalesforceClient
from sf_toolkit.data.fields import IdField, TextField
from sf_toolkit.data.sobject import SObject
from sf_toolkit.io.api import (
    delete,
    delete_async,
    fetch,
    fetch_async,
    save_insert,
    save_insert_async,
    save_update,
    save_update_async,
)


@pytest.fixture
def token():
    return SalesforceToken(httpx.URL("https://example.salesforce.com"), "test-token")


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", [SalesforceClient, AsyncSalesforceClient])
@pytest.mark.parametrize("api_version", [65, 66])
async def test_tooling_sobjects_url(token, client_type, api_version):
    client = client_type(token=token, api_version=api_version)
    try:
        assert client.tooling_url == f"/services/data/v{api_version}.0/tooling"
        assert client.tooling_sobjects_url == (
            f"/services/data/v{api_version}.0/tooling/sobjects"
        )
        assert client.sobjects_url == f"/services/data/v{api_version}.0/sobjects"
    finally:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


@pytest.fixture
def flow_type():
    class Flow(SObject, api_name="Flow", tooling=True):
        Id: ClassVar[IdField] = IdField()
        Description: ClassVar[TextField] = TextField()

    return Flow


@pytest.fixture
def tooling_transport():
    """Capture actual HTTP request paths without contacting Salesforce."""
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(
                200, json={"Id": "301000000000001", "Description": "Test"}
            )
        if request.method == "POST":
            return httpx.Response(
                201, json={"id": "301000000000001", "success": True, "errors": []}
            )
        return httpx.Response(204)

    return httpx.MockTransport(handler), requests


def test_tooling_record_request_paths(token, flow_type, tooling_transport):
    transport, requests = tooling_transport
    client = SalesforceClient(token=token, api_version=66, transport=transport)
    try:
        fetched = fetch(flow_type, "301000000000001", sf_client=client)
        assert fetched.Id == "301000000000001"

        record = flow_type(Description="Created")
        save_insert(record, sf_client=client)
        assert record.Id == "301000000000001"

        record.Description = "Updated"
        save_update(record, sf_client=client)
        delete(record, sf_client=client)
        assert record.Id is None

        assert requests == [
            ("GET", "/services/data/v66.0/tooling/sobjects/Flow/301000000000001"),
            ("POST", "/services/data/v66.0/tooling/sobjects/Flow"),
            ("PATCH", "/services/data/v66.0/tooling/sobjects/Flow/301000000000001"),
            ("DELETE", "/services/data/v66.0/tooling/sobjects/Flow/301000000000001"),
        ]
    finally:
        client.close()


@pytest.mark.asyncio
async def test_tooling_record_request_paths_async(token, flow_type, tooling_transport):
    transport, requests = tooling_transport
    client = AsyncSalesforceClient(token=token, api_version=66, transport=transport)
    try:
        fetched = await fetch_async(flow_type, "301000000000001", sf_client=client)
        assert fetched.Id == "301000000000001"

        record = flow_type(Description="Created")
        await save_insert_async(record, sf_client=client)
        assert record.Id == "301000000000001"

        record.Description = "Updated"
        await save_update_async(record, sf_client=client)
        await delete_async(record, sf_client=client)
        assert record.Id is None

        assert requests == [
            ("GET", "/services/data/v66.0/tooling/sobjects/Flow/301000000000001"),
            ("POST", "/services/data/v66.0/tooling/sobjects/Flow"),
            ("PATCH", "/services/data/v66.0/tooling/sobjects/Flow/301000000000001"),
            ("DELETE", "/services/data/v66.0/tooling/sobjects/Flow/301000000000001"),
        ]
    finally:
        await client.aclose()
