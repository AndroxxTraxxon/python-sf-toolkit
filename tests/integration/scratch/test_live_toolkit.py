"""Real provider acceptance, confined to a newly created one-day scratch org."""

import inspect
from typing import ClassVar

import pytest

from sf_toolkit import AsyncSalesforceClient, SObject
from sf_toolkit.data.fields import IdField, TextField
from sf_toolkit.io.api import delete, delete_async, fetch, fetch_async
from tests.scratch_org_support import APEX_CLASSES, METADATA_RECORD

pytestmark = [pytest.mark.integration, pytest.mark.scratch_org, pytest.mark.asyncio]
META = "http://soap.sforce.com/2006/04/metadata"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
XSD = "http://www.w3.org/2001/XMLSchema"


class ApexClass(SObject, api_name="ApexClass", tooling=True):
    Id: ClassVar[IdField] = IdField()
    Body: ClassVar[TextField] = TextField()


async def resolve(result):
    return await result if inspect.isawaitable(result) else result


def metadata_values(record):
    values = {}
    for node in record.element.findall(f"{{{META}}}values"):
        value = node.find(f"{{{META}}}value")
        assert value is not None
        declared_type = value.get(f"{{{XSI}}}type", "")
        prefix, _, local_type = declared_type.rpartition(":")
        namespace = value.nsmap.get(prefix or None)
        values[node.findtext(f"{{{META}}}field")] = (namespace, local_type, value.text)
    return values


async def test_custom_metadata_read_copy_update(scratch_client):
    records = await resolve(
        scratch_client.metadata.read("CustomMetadata", METADATA_RECORD)
    )
    assert len(records) == 1
    original = records[0]
    before = metadata_values(original)
    assert before["Enabled__c"][:2] == (XSD, "boolean")
    assert before["Enabled__c"][2] in {"true", "1"}
    changed = original.copy()
    changed.set("label", "Toolkit live round trip")
    results = await resolve(scratch_client.metadata.update(changed))
    assert len(results) == 1
    assert results[0].success, (
        "Salesforce rejected the disposable Custom Metadata update"
    )
    try:
        updated = (
            await resolve(
                scratch_client.metadata.read("CustomMetadata", METADATA_RECORD)
            )
        )[0]
        assert updated.get("label") == "Toolkit live round trip"
        assert metadata_values(updated) == before
        assert original.get("label") != changed.get("label")
    finally:
        restored = await resolve(scratch_client.metadata.update(original))
        assert len(restored) == 1 and restored[0].success


async def test_missing_custom_metadata_record(scratch_client):
    records = await resolve(
        scratch_client.metadata.read("CustomMetadata", "Toolkit_Setting.DoesNotExist")
    )
    assert records == []


async def test_tooling_fetch_and_delete_seeded_apex_class(scratch_client):
    asynchronous = isinstance(scratch_client, AsyncSalesforceClient)
    name = APEX_CLASSES[asynchronous]
    query = f"SELECT Id FROM ApexClass WHERE Name = '{name}'"
    response = await resolve(
        scratch_client.get(f"{scratch_client.tooling_url}/query/", params={"q": query})
    )
    rows = response.json()["records"]
    assert len(rows) == 1
    record_id = rows[0]["Id"]
    load = fetch_async if asynchronous else fetch
    remove = delete_async if asynchronous else delete
    record = await resolve(load(ApexClass, record_id, sf_client=scratch_client))
    assert record.Id == record_id
    assert name in record.Body
    await resolve(remove(record, sf_client=scratch_client))
    assert record.Id is None
    response = await resolve(
        scratch_client.get(f"{scratch_client.tooling_url}/query/", params={"q": query})
    )
    assert response.json()["records"] == []
