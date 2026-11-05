import json
from datetime import datetime, timezone

import pytest

from sf_toolkit import serialize_snapshot
from sf_toolkit.data.fields import (
    BlobData,
    BlobField,
    FieldConfigurableObject,
    FieldFlag,
    IdField,
    ListField,
    MultiPicklistField,
    RawField,
    ReferenceField,
    TextField,
    object_fields,
    serialize_object,
)
from sf_toolkit.resources.metadata import DeployResult


class Child(FieldConfigurableObject):
    Id = IdField(FieldFlag.readonly)
    Name = TextField()


class Parent(FieldConfigurableObject):
    Id = IdField(FieldFlag.readonly)
    Children = ListField(Child)
    Child = ReferenceField(py_type=Child)


def test_recursive_snapshot_keeps_readonly_unknown_and_write_formatter_does_not():
    with pytest.warns(UserWarning):
        child = Child(
            Id="005000000000001AAA", Name="Child", Future={"nested": [1, None]}
        )
    parent = Parent(Id="001000000000001AAA", Child=child, Children=[child])
    snapshot = serialize_snapshot(parent)
    assert snapshot["Id"] == parent.Id
    assert snapshot["Child"]["Id"] == child.Id
    assert snapshot["Children"][0]["Future"] == {"nested": [1, None]}
    assert json.loads(json.dumps(snapshot)) == snapshot
    payload = serialize_object(parent)
    assert "Id" not in payload
    assert payload["Child"] == {"Name": "Child"}
    assert payload["Children"] == [{"Name": "Child"}]
    assert "Future" not in serialize_snapshot(parent, include_unknown=False)["Child"]


def test_multipicklist_null_empty_and_mutable_selections():
    class Record(FieldConfigurableObject):
        Choices = MultiPicklistField(options=["A", "B", "C"])

    null = Record(Choices=None)
    assert serialize_object(null) == {"Choices": None}
    assert serialize_snapshot(null) == {"Choices": None}
    empty = Record(Choices="")
    assert serialize_object(empty) == {"Choices": ""}
    value = Record(Choices="A;B")
    value.Choices.values[:] = ["C", "B"]
    assert json.dumps(serialize_object(value)) == '{"Choices": "C;B"}'
    assert serialize_snapshot(value)["Choices"] == "C;B"
    value.Choices = value.Choices
    assert serialize_object(value, only_changes=True) == {"Choices": "C;B"}
    value.Choices.values.append("Invalid")
    with pytest.raises(ValueError):
        serialize_object(value)
    for invalid in (0, False, ["A"], {"A": True}):
        with pytest.raises(TypeError):
            Record(Choices=invalid)


def test_metadata_snapshot_preserves_future_details_and_rejects_coerced_completion():
    value = DeployResult(
        status="FinalizingDeploy",
        done=False,
        success=False,
        FutureRoot={"time": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        details={
            "runTestResult": {
                "flowCoverage": [
                    {
                        "flowName": "Flow",
                        "elementsNotCovered": ["Decision", "Assignment"],
                    }
                ],
                "flowCoverageWarnings": [
                    {"flowName": "Flow", "message": "warning", "FutureWarning": 7}
                ],
                "FutureTests": 9,
            }
        },
    )
    snapshot = serialize_snapshot(value)
    assert snapshot["status"] == "FinalizingDeploy"
    assert snapshot["details"]["runTestResult"]["flowCoverage"][0][
        "elementsNotCovered"
    ] == ["Decision", "Assignment"]
    assert snapshot["details"]["runTestResult"]["FutureTests"] == 9
    assert (
        snapshot["details"]["runTestResult"]["flowCoverageWarnings"][0]["FutureWarning"]
        == 7
    )
    assert snapshot["FutureRoot"]["time"] == "2026-01-01T00:00:00+00:00"
    assert "FutureRoot" not in serialize_object(value)
    for field in ("done", "success"):
        for wrong in ("false", 0, 1, []):
            with pytest.raises(TypeError):
                DeployResult(**{field: wrong})
    assert DeployResult(status="Queued").status == "Queued"
    assert (
        DeployResult(status="FinalizingDeployFailed").status == "FinalizingDeployFailed"
    )


def test_snapshot_known_fields_win_collisions_without_serializing_unknown_objects():
    value = DeployResult(done=False)
    value.additional_fields["done"] = object()
    assert serialize_snapshot(value)["done"] is False


def test_snapshot_cycles_limits_nonfinite_and_opaque_values_are_rejected():
    value = []
    value.append(value)
    with pytest.raises(ValueError, match="cycle"):
        serialize_snapshot(value)
    with pytest.raises(ValueError, match="depth"):
        serialize_snapshot([[[1]]], max_depth=1)
    with pytest.raises(ValueError, match="finite"):
        serialize_snapshot(float("nan"))
    with pytest.raises(TypeError, match="string keys"):
        serialize_snapshot({1: "value"})

    class Secret:
        def __repr__(self):
            return "synthetic-secret"

    with pytest.raises(TypeError) as exc:
        serialize_snapshot(Secret())
    assert "synthetic-secret" not in str(exc.value)


def test_snapshot_never_reads_blob_files_or_reflects_private_attributes():
    class Record(FieldConfigurableObject):
        Body = BlobField()
        Raw = RawField()

    record = Record()
    record._private_token = "synthetic-secret"
    assert "_private_token" not in serialize_snapshot(record)
    record.Body = BlobData(b"synthetic binary")
    with pytest.raises(TypeError, match="Binary"):
        serialize_snapshot(record)


@pytest.mark.parametrize("nested", [False, True])
def test_sobject_blobs_are_rejected_without_opening_them(nested):
    from io import BytesIO
    from sf_toolkit import SObject

    class GuardedBytes(BytesIO):
        def read(self, *args, **kwargs):
            pytest.fail("Snapshot must not read binary content")

    class Content(SObject):
        Title = TextField()
        VersionData = BlobField()

    record = Content(Title="Audit", VersionData=BlobData(GuardedBytes(b"synthetic")))
    assert "VersionData" not in object_fields(type(record))
    with pytest.raises(TypeError, match="Binary"):
        serialize_snapshot({"nested": [record]} if nested else record)


@pytest.mark.parametrize("metadata", [False, True])
def test_reassigned_unknown_fields_snapshot_current_values(metadata):
    if metadata:
        record = DeployResult(done=False, Future="before")
    else:

        class Record(FieldConfigurableObject):
            Name = TextField()

        with pytest.warns(UserWarning):
            record = Record(Name="Known", Future="before")
    record.Future = {"after": [None, 42, False]}
    assert serialize_snapshot(record)["Future"] == record.Future
    assert "Future" not in serialize_object(record)
    record.Future = None
    assert "Future" in serialize_snapshot(record)
    assert serialize_snapshot(record)["Future"] is None


def test_nested_list_revival_is_automatic_with_an_explicit_raw_option():
    class Holder(FieldConfigurableObject):
        Items = ListField(Child)

    with pytest.warns(UserWarning):
        record = Holder(Items=[{"Name": "Child", "Future": [None, 1]}])
    assert isinstance(record.Items[0], Child)
    assert record.Items[0].Name == "Child"
    assert serialize_snapshot(record)["Items"][0]["Future"] == [None, 1]
    assert serialize_object(record) == {"Items": [{"Name": "Child"}]}

    class RawHolder(FieldConfigurableObject):
        Items = ListField(Child, typed_items=False)

    data = [{"Name": {"arbitrary": [None, 1]}, "Future": False}, None, 42, ["mixed"]]
    raw = RawHolder(Items=data)
    assert raw.Items is data
    assert json.loads(json.dumps(raw.Items)) == data
    with pytest.raises(TypeError):
        Holder(Items=[{"Name": {"not": "text"}}])


def test_unknown_reserved_json_names_cannot_overwrite_model_internals():
    class Record(FieldConfigurableObject):
        Name = TextField()

    with pytest.warns(UserWarning):
        record = Record(
            Name="Known",
            _values={"Name": "untrusted"},
            __dict__={"data": [None]},
            get="data",
        )
    assert record.Name == "Known"
    snapshot = serialize_snapshot(record)
    assert snapshot["_values"] == {"Name": "untrusted"}
    assert snapshot["__dict__"] == {"data": [None]}
    assert snapshot["get"] == "data"
    assert serialize_object(record) == {"Name": "Known"}
