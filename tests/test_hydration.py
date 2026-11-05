"""Foundational model contracts must coexist with unknown-data preservation."""

from copy import deepcopy
from datetime import date, datetime, timezone

import httpx
import pytest

from sf_toolkit import SObject, serialize_snapshot
from sf_toolkit.data.fields import (
    DateField,
    DateTimeField,
    FieldConfigurableObject,
    ListField,
    MultiPicklistField,
    MultiPicklistValue,
    ReferenceField,
    TextField,
    serialize_object,
)
from sf_toolkit.data.sobject import SObjectList
from sf_toolkit.io import fetch, fetch_async


class Detail(FieldConfigurableObject):
    Name = TextField()
    Day = DateField()
    Timestamp = DateTimeField()
    Choices = MultiPicklistField(options=["A", "B"])


class NestedModel(FieldConfigurableObject):
    Primary = ReferenceField(py_type=Detail)
    Details = ListField(Detail)


class RelatedRecord(SObject):
    Day = DateField()
    Timestamp = DateTimeField()
    Choices = MultiPicklistField(options=["A", "B"])


class Record(SObject):
    Parent = ReferenceField(py_type=RelatedRecord)
    Children = ListField(RelatedRecord)


DETAIL = {
    "Day": "2026-11-05",
    "Timestamp": "2026-11-05T12:34:56.000Z",
    "Choices": "A;B",
    "Future": {
        "dateLookingString": "2026-11-05",
        "mixed": [None, False, 2, "three", {"explicitNull": None}],
    },
}


def assert_hydrated_detail(detail):
    assert type(detail.Day) is date
    assert detail.Day == date(2026, 11, 5)
    assert isinstance(detail.Timestamp, datetime)
    assert detail.Timestamp == datetime(2026, 11, 5, 12, 34, 56, tzinfo=timezone.utc)
    assert isinstance(detail.Choices, MultiPicklistValue)
    assert detail.Choices.values == ["A", "B"]
    assert detail.Future == DETAIL["Future"]
    assert type(detail.Future["dateLookingString"]) is str
    assert "missing" not in detail.Future["mixed"][-1]


def test_generic_models_hydrate_references_and_lists_recursively_without_opt_in():
    payload = {"Primary": deepcopy(DETAIL), "Details": [deepcopy(DETAIL)]}
    before = deepcopy(payload)
    with pytest.warns(UserWarning):
        model = NestedModel(**payload)
    assert isinstance(model.Primary, Detail)
    assert isinstance(model.Details[0], Detail)
    assert_hydrated_detail(model.Primary)
    assert_hydrated_detail(model.Details[0])
    assert payload == before
    assert serialize_snapshot(model)["Details"][0]["Future"] == DETAIL["Future"]
    assert "Future" not in serialize_object(model)["Details"][0]
    existing = Detail(Name="Already hydrated")
    assert NestedModel(Details=[existing]).Details[0] is existing


@pytest.mark.parametrize("query_result", [False, True])
def test_sobject_relationships_hydrate_dates_and_multipicklists(query_result):
    children = [deepcopy(DETAIL)]
    if query_result:
        children = {"records": children, "totalSize": 1, "done": True}
    with pytest.warns(UserWarning):
        record = Record(Parent=deepcopy(DETAIL), Children=children)
    assert isinstance(record.Parent, RelatedRecord)
    assert isinstance(record.Children, SObjectList)
    assert isinstance(record.Children[0], RelatedRecord)
    assert_hydrated_detail(record.Parent)
    assert_hydrated_detail(record.Children[0])


@pytest.mark.parametrize("relation", ["Primary", "Details"])
@pytest.mark.parametrize(
    "invalid",
    [
        {"Day": "not-a-date"},
        {"Timestamp": "not-a-timestamp"},
        {"Choices": "A;NotConfigured"},
        {"Choices": ["A"]},
        {"Name": {"not": "text"}},
    ],
)
def test_invalid_declared_fields_are_rejected_inside_references_and_lists(
    relation, invalid
):
    with pytest.raises((TypeError, ValueError)):
        NestedModel(**{relation: [invalid] if relation == "Details" else invalid})


@pytest.mark.parametrize("invalid", [None, 42, False, "text", [], NestedModel()])
def test_model_list_rejects_members_that_are_not_the_declared_model(invalid):
    with pytest.raises(TypeError):
        NestedModel(Details=[invalid])


def test_model_list_rejects_an_object_instead_of_an_array():
    with pytest.raises(TypeError):
        NestedModel(Details={"Day": "2026-11-05"})


def test_sobject_list_does_not_bypass_a_different_declared_member_schema():
    with pytest.raises(TypeError):
        NestedModel(Details=SObjectList([RelatedRecord()]))
    existing = SObjectList([RelatedRecord()])
    assert Record(Children=existing).Children is existing


def test_declared_field_presence_distinguishes_missing_from_explicit_null():
    missing = NestedModel()
    explicit_null = NestedModel(Primary=None, Details=None)
    assert missing.Primary is explicit_null.Primary is None
    assert serialize_object(missing) == {}
    assert serialize_object(explicit_null) == {"Primary": None, "Details": None}
    assert NestedModel(Details=[]).Details == []


def test_sync_fetch_returns_hydrated_relationships(mock_sf_client):
    mock_sf_client.get.return_value.json.return_value = {
        "Parent": deepcopy(DETAIL),
        "Children": {"records": [deepcopy(DETAIL)]},
    }
    with pytest.warns(UserWarning):
        record = fetch(Record, "001000000000001AAA", sf_client=mock_sf_client)
    assert_hydrated_detail(record.Parent)
    assert_hydrated_detail(record.Children[0])


@pytest.mark.asyncio
async def test_async_fetch_returns_hydrated_relationships(mock_async_client):
    mock_async_client.get.return_value = httpx.Response(
        200,
        json={
            "Parent": deepcopy(DETAIL),
            "Children": {"records": [deepcopy(DETAIL)]},
        },
    )
    with pytest.warns(UserWarning):
        record = await fetch_async(
            Record, "001000000000001AAA", sf_client=mock_async_client
        )
    assert_hydrated_detail(record.Parent)
    assert_hydrated_detail(record.Children[0])
