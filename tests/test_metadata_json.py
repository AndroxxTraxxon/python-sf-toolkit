"""Automatic model hydration and an explicit, non-coercing raw JSON path."""

from copy import deepcopy
from datetime import datetime, timezone
import json

import httpx
import pytest

from sf_toolkit import NO_REPLAY, SalesforceClient, serialize_snapshot
from sf_toolkit.auth import SalesforceToken
from sf_toolkit.data.fields import (
    FieldConfigurableObject,
    ListField,
    ReferenceField,
    TextField,
    serialize_object,
)
from sf_toolkit.json_data import JsonObject, JsonView
from sf_toolkit.resources.metadata import (
    CodeLocation,
    DeployDetails,
    DeployMessage,
    DeployOptions,
    DeployRequest,
    DeployResponse,
    DeployResult,
    MetadataResource,
)


JSON_VALUES = [
    None,
    False,
    True,
    0,
    -7,
    1.25,
    10**80,
    "text",
    "",
    [],
    [1, None, False, "text", [2], {"nested": [True, {}]}],
    {},
    {"missing-vs-null": None},
    {
        "get": "data",
        "items": [1],
        "as_model": None,
        "__dict__": {"private": True},
        "_connection": "data",
        "_model": {"data": True},
        "_values": [3],
        "self": False,
        "typed": [None],
    },
    {
        "deployResult": {
            "done": "not-a-boolean",
            "status": {"future": [1]},
            "details": [{"arbitrary": None}],
        }
    },
]


@pytest.mark.parametrize("value", JSON_VALUES)
def test_explicit_raw_metadata_json_round_trip_supports_arbitrary_shapes(value):
    original = deepcopy(value)
    response = DeployRequest.from_json(value, typed=False)
    assert response == original
    assert json.loads(json.dumps(response)) == original
    assert serialize_snapshot(response) == original
    assert value == original
    if isinstance(value, dict):
        assert isinstance(response, dict)
        assert set(response.keys()) == set(original.keys())
        assert response.get("absent", "fallback") == "fallback"
        assert "absent" not in response
        assert ("_model" in response) == ("_model" in original)


def test_explicit_raw_mode_keeps_nested_dictionary_syntax_working():
    payload = {
        "deployResult": {
            "details": {
                "componentFailures": [
                    {
                        "problem": "Missing dependency",
                        "futureField": {"anything": [1, None, True]},
                    }
                ]
            }
        }
    }
    response = DeployRequest.from_json(payload, typed=False)
    failure = response.deployResult.details.componentFailures[0]
    assert type(failure) is dict
    assert failure.get("problem", "fallback") == "Missing dependency"
    assert "problem" in failure
    assert (
        json.loads(json.dumps(response.deployResult.details.componentFailures))
        == payload["deployResult"]["details"]["componentFailures"]
    )
    response.deployResult["Future"] = {"value": None}
    assert response["deployResult"]["Future"] == {"value": None}
    assert serialize_snapshot(response)["deployResult"]["Future"] == {"value": None}


def test_missing_and_explicit_null_are_not_conflated():
    response = DeployRequest.from_json({"deployResult": {"success": None}}, typed=False)
    assert response.deployResult.get("done", "absent") == "absent"
    assert "done" not in response.deployResult
    assert response.deployResult.get("success", "absent") is None
    assert serialize_snapshot(response) == {"deployResult": {"success": None}}


def test_attribute_views_do_not_replace_or_copy_dictionary_aliases():
    response = DeployRequest.from_json(
        {"deployResult": {"done": False, "details": {"future": None}}}, typed=False
    )
    alias = response.get("deployResult")
    view = response.deployResult
    assert response["deployResult"] is alias
    alias["done"] = True
    assert view.done is True
    view["done"] = None
    assert alias["done"] is None
    del view["details"]["future"]
    assert response["deployResult"]["details"] == {}
    assert json.loads(json.dumps(response)) == {
        "deployResult": {"done": None, "details": {}}
    }
    assert serialize_snapshot(view) == alias


def test_typed_validation_is_automatic_and_explicit_raw_mode_retains_invalid_data():
    payload = {"done": "false", "status": "FutureStatus", "createdDate": "not-a-date"}
    with pytest.raises((TypeError, ValueError)):
        DeployResult.from_json(payload)
    raw = DeployResult.from_json(payload, typed=False)
    assert raw["done"] == "false"
    assert raw["createdDate"] == "not-a-date"
    with pytest.raises((TypeError, ValueError)):
        raw.as_model()
    assert raw["done"] == "false"
    typed = DeployResult.from_json(
        {"status": "FinalizingDeployFailed", "done": True, "success": False}
    )
    assert typed.status == "FinalizingDeployFailed"
    assert typed.done is True
    assert DeployResult(status="FutureStatus").status == "FutureStatus"


@pytest.mark.parametrize("value", JSON_VALUES)
def test_explicit_raw_deploy_helper_does_not_require_a_response_shape(tmp_path, value):
    archive = tmp_path / "metadata.zip"
    archive.write_bytes(b"synthetic")
    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://org.example"), "synthetic-token"),
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=json.dumps(value),
                headers={"Content-Type": "application/json"},
            )
        ),
    )
    try:
        response = client.metadata.deploy(archive, rollbackOnError=True, typed=False)
        assert response == value
        assert json.loads(json.dumps(response)) == value
    finally:
        client.close()


def test_current_status_defaults_to_hydration_and_supports_explicit_raw_mode():
    value = {
        "deployResult": {
            "status": "FinalizingDeployFailed",
            "done": True,
            "success": False,
        }
    }
    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://org.example"), "synthetic"),
        api_version=66,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=value)),
    )
    try:
        response = DeployRequest.from_json(
            {"id": "0Af000000000001AAA"}, connection=client
        )
        typed = response.current_status()
        assert isinstance(typed, DeployRequest)
        assert isinstance(typed.deployResult, DeployResult)
        assert typed.deployResult.status == "FinalizingDeployFailed"
        result = response.current_status(typed=False)
        assert isinstance(result, DeployResponse)
        assert result == value
        assert result.deployResult.status == "FinalizingDeployFailed"
        assert result.deployResult.get("done") is True
        assert isinstance(result.as_model(), DeployRequest)
        raw_source = DeployRequest.from_json(
            {"id": "0Af000000000001AAA"}, connection=client, typed=False
        )
        assert isinstance(raw_source.current_status(), DeployResponse)
        assert isinstance(raw_source.current_status(typed=True), DeployRequest)
    finally:
        client.close()


@pytest.mark.parametrize("value", JSON_VALUES)
def test_explicit_raw_current_status_does_not_require_a_response_shape(value):
    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://org.example"), "synthetic"),
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=json.dumps(value))
        ),
    )
    try:
        source = DeployRequest.from_json(
            {"id": "0Af000000000001AAA"}, connection=client
        )
        assert source.current_status(typed=False) == value
    finally:
        client.close()


def test_deployment_actions_validate_only_the_fields_they_need():
    calls = []
    client = SalesforceClient(
        token=SalesforceToken(httpx.URL("https://org.example"), "synthetic"),
        api_version=66,
        transport=httpx.MockTransport(
            lambda request: calls.append(request) or httpx.Response(200)
        ),
    )
    try:
        for value in ({"id": []}, {"url": {"future": "shape"}}, {"id": None}):
            raw = DeployRequest.from_json(value, connection=client, typed=False)
            assert raw == value
            with pytest.raises(ValueError):
                raw.current_status()
        assert calls == []
    finally:
        client.close()


@pytest.mark.parametrize(
    "options", [None, [], "true", {"checkOnly": "true"}, {"checkOnly": 1}]
)
def test_raw_data_does_not_bypass_quick_deploy_precondition(options):
    response = DeployRequest.from_json({"deployOptions": options}, typed=False)
    with pytest.raises(ValueError, match="checkOnly"):
        response.quick_deploy_validated()


def test_metadata_from_json_recursively_hydrates_dates_and_nested_model_lists():
    payload = {
        "deployOptions": {"checkOnly": True},
        "deployResult": {
            "done": True,
            "success": False,
            "createdDate": "2026-11-05T12:34:56.000Z",
            "FutureRoot": [None, {"unknown": True}],
            "details": {
                "componentFailures": [
                    {
                        "problem": "Missing dependency",
                        "createdDate": "2026-11-05T12:34:56.000Z",
                        "FutureDetail": {"mixed": [False, 1, None]},
                    }
                ],
                "runTestResult": {
                    "codeCoverage": [
                        {"locationsNotCovered": [{"line": 12, "column": 3}]}
                    ]
                },
            },
        },
    }
    before = deepcopy(payload)
    request = DeployRequest.from_json(payload)
    assert isinstance(request, DeployRequest)
    assert isinstance(request.deployOptions, DeployOptions)
    assert request.deployOptions.checkOnly is True
    result = request.deployResult
    assert isinstance(result, DeployResult)
    assert result.createdDate == datetime(2026, 11, 5, 12, 34, 56, tzinfo=timezone.utc)
    assert isinstance(result.details, DeployDetails)
    failure = result.details.componentFailures[0]
    assert isinstance(failure, DeployMessage)
    assert failure.createdDate == result.createdDate
    location = result.details.runTestResult.codeCoverage[0].locationsNotCovered[0]
    assert isinstance(location, CodeLocation)
    assert location.line == 12
    snapshot = serialize_snapshot(request)
    assert snapshot["deployResult"]["FutureRoot"] == [None, {"unknown": True}]
    assert snapshot["deployResult"]["details"]["componentFailures"][0][
        "FutureDetail"
    ] == {"mixed": [False, 1, None]}
    assert payload == before


def test_deploy_defaults_to_recursive_hydration(mock_sf_client, mock_zip_file):
    mock_sf_client.post.return_value.json.return_value = {
        "id": "0Af000000000001AAA",
        "deployResult": {
            "createdDate": "2026-11-05T12:34:56.000Z",
            "details": {"componentSuccesses": [{"fullName": "Example"}]},
        },
    }
    result = MetadataResource(mock_sf_client).deploy(
        mock_zip_file, rollbackOnError=True
    )
    assert isinstance(result, DeployRequest)
    assert isinstance(result.deployResult.createdDate, datetime)
    assert isinstance(result.deployResult.details.componentSuccesses[0], DeployMessage)
    assert result._connection is mock_sf_client


@pytest.mark.parametrize(
    "operation", ["current_status", "cancel", "quick_deploy_validated"]
)
def test_deployment_actions_keep_hydrated_defaults_and_allow_raw_overrides(
    mock_sf_client, operation
):
    payload = {
        "deployResult": {
            "createdDate": "2026-11-05T12:34:56.000Z",
            "details": {"componentSuccesses": [{"fullName": "Example"}]},
        }
    }
    for method in ("get", "patch", "post"):
        response = getattr(mock_sf_client, method).return_value
        response.status_code = 202
        response.json.return_value = payload
    source = DeployRequest.from_json(
        {"id": "0Af000000000001AAA", "deployOptions": {"checkOnly": True}},
        connection=mock_sf_client,
    )
    action = getattr(source, operation)
    result = action()
    assert isinstance(result, DeployRequest)
    assert isinstance(result.deployResult.createdDate, datetime)
    assert isinstance(result.deployResult.details.componentSuccesses[0], DeployMessage)
    raw = action(typed=False)
    assert isinstance(raw, DeployResponse)
    assert raw == payload
    assert isinstance(raw["deployResult"]["createdDate"], str)


@pytest.mark.parametrize("payload", [None, [], [1, {}], 42, False, "text"])
def test_model_based_metadata_requires_an_object_unless_raw_mode_is_selected(payload):
    for model in (DeployResult, DeployRequest):
        with pytest.raises(TypeError, match="JSON object"):
            model.from_json(payload)
        assert model.from_json(payload, typed=False) == payload


@pytest.mark.parametrize("model", [DeployResult, DeployRequest])
@pytest.mark.parametrize("mode", ["constructor", "from_json", "as_model"])
@pytest.mark.parametrize("unknown", ["Future", "self"])
def test_strict_metadata_rejects_unknown_fields_across_typed_entry_points(
    model, mode, unknown
):
    class Strict(model, strict_fields=True):
        pass

    known = {"id": "0Af000000000001AAA"} if model is DeployRequest else {"done": False}
    payload = {**known, unknown: {"mixed": [None, 42, False]}}
    before = deepcopy(payload)
    with pytest.raises(KeyError, match=unknown):
        if mode == "constructor":
            Strict(**payload)
        elif mode == "from_json":
            Strict.from_json(payload)
        else:
            Strict.from_json(payload, typed=False).as_model()
    assert payload == before
    assert isinstance(Strict.from_json(known), Strict)
    # Explicit raw mode does not silently apply the model's strict policy.
    assert Strict.from_json(payload, typed=False) == payload


def test_strict_metadata_rejects_provider_connection_key_not_trusted_constructor_control(
    mock_sf_client,
):
    class StrictRequest(DeployRequest, strict_fields=True):
        pass

    source = StrictRequest(_connection=mock_sf_client, id="0Af000000000001AAA")
    assert source._connection is mock_sf_client
    payload = {"id": source.id, "_connection": "untrusted provider data"}
    with pytest.raises(KeyError, match="_connection"):
        StrictRequest.from_json(payload, connection=mock_sf_client)
    raw = StrictRequest.from_json(payload, connection=mock_sf_client, typed=False)
    assert raw._connection is mock_sf_client
    with pytest.raises(KeyError, match="_connection"):
        raw.as_model()


@pytest.mark.parametrize("wrapper", [JsonObject, JsonView])
@pytest.mark.parametrize("model", [DeployResult, DeployRequest])
def test_generic_json_views_use_safe_typed_metadata_conversion(wrapper, model):
    payload = {"self": None, "_connection": {"provider": True}}
    raw = wrapper(payload, model=model)
    typed = raw.as_model()
    assert isinstance(typed, model)
    assert typed.additional_fields == payload
    if model is DeployRequest:
        assert typed._connection is None
    assert dict(raw) == payload


@pytest.mark.parametrize("convert_raw", [False, True])
def test_deployment_json_reserved_keys_are_data_without_overriding_connection(
    mock_sf_client, convert_raw
):
    additional = {
        "self": False,
        "cls": [None],
        "_connection": {"provider": "data"},
        "_model": "data",
        "_values": [1],
        "_unknown_fields": None,
        "__dict__": {"future": True},
        "additional_fields": [None, 42],
        "typed": False,
        "connection": "data",
        "constructor_args": "data",
    }
    payload = {
        "id": "0Af000000000001AAA",
        "deployResult": {
            "done": False,
            "createdDate": "2026-11-05T12:34:56.000Z",
            "self": None,
            "_connection": ["nested provider data"],
        },
        **additional,
    }
    before = deepcopy(payload)
    result = DeployRequest.from_json(
        payload, connection=mock_sf_client, typed=not convert_raw
    )
    if convert_raw:
        result = result.as_model()
    assert result._connection is mock_sf_client
    assert result.additional_fields == additional
    assert isinstance(result.deployResult, DeployResult)
    assert isinstance(result.deployResult.createdDate, datetime)
    assert result.deployResult.additional_fields == {
        "self": None,
        "_connection": ["nested provider data"],
    }
    snapshot = serialize_snapshot(result)
    for name, value in additional.items():
        assert snapshot[name] == value
        assert name not in serialize_object(result)
    assert payload == before


def test_nested_references_and_model_lists_preserve_reserved_metadata_keys():
    class Holder(FieldConfigurableObject):
        Child = ReferenceField(py_type=DeployRequest)
        Children = ListField(DeployRequest)

    payload = {
        "self": 123,
        "_connection": "provider value",
        "deployResult": {"createdDate": "2026-11-05T12:34:56.000Z"},
    }
    holder = Holder(Child=deepcopy(payload), Children=[deepcopy(payload)])
    for child in (holder.Child, holder.Children[0]):
        assert isinstance(child, DeployRequest)
        assert child._connection is None
        assert child.additional_fields == {"self": 123, "_connection": "provider value"}
        assert isinstance(child.deployResult.createdDate, datetime)
    assert "_connection" not in serialize_object(holder)["Children"][0]
    assert serialize_snapshot(holder)["Child"]["_connection"] == "provider value"


def test_nested_strict_metadata_keeps_its_own_unknown_field_policy():
    class StrictResult(DeployResult, strict_fields=True):
        pass

    class Holder(FieldConfigurableObject):
        Child = ReferenceField(py_type=StrictResult)
        Children = ListField(StrictResult)

    for values in (
        {"Child": {"done": False, "self": 123}},
        {"Children": [{"done": False, "Future": 123}]},
    ):
        with pytest.raises(KeyError):
            Holder(**values)
    assert Holder(Children=[{"done": False}]).Children[0].done is False


def test_generic_model_conversion_preserves_self_key_and_constructor_behavior():
    class Record(FieldConfigurableObject):
        Name = TextField()

        def __init__(self, /, **values):
            self.constructor_called = True
            super().__init__(**values)

    for wrapper in (JsonObject, JsonView):
        with pytest.warns(UserWarning, match="self"):
            record = wrapper({"Name": "Known", "self": None}, model=Record).as_model()
        assert record.Name == "Known"
        assert record.constructor_called is True
        assert serialize_snapshot(record)["self"] is None


def test_reserved_unknown_fields_do_not_bypass_declared_field_validation():
    payload = {
        "done": "false",
        "self": {"mixed": [None, 42]},
        "_connection": "provider value",
    }
    raw = DeployResult.from_json(payload, typed=False)
    with pytest.raises(TypeError, match="JSON boolean"):
        DeployResult.from_json(payload)
    with pytest.raises(TypeError, match="JSON boolean"):
        raw.as_model()
    assert dict(raw) == payload


def test_initial_deploy_response_uses_safe_typed_conversion(
    mock_sf_client, mock_zip_file
):
    mock_sf_client.post.return_value.json.return_value = {
        "id": "0Af000000000001AAA",
        "self": None,
        "_connection": {"untrusted": True},
        "deployResult": {"done": False, "createdDate": "2026-11-05T12:34:56.000Z"},
    }
    result = MetadataResource(mock_sf_client).deploy(
        mock_zip_file, rollbackOnError=True
    )
    assert result._connection is mock_sf_client
    assert result.additional_fields == {
        "self": None,
        "_connection": {"untrusted": True},
    }
    assert isinstance(result.deployResult.createdDate, datetime)
    assert mock_sf_client.post.call_count == 1
    assert mock_sf_client.post.call_args.kwargs["extensions"] == NO_REPLAY.extensions


@pytest.mark.parametrize(
    "operation", ["current_status", "cancel", "quick_deploy_validated"]
)
@pytest.mark.parametrize("convert_raw", [False, True])
def test_action_result_conversion_preserves_provider_keys_and_trusted_client(
    mock_sf_client, operation, convert_raw
):
    payload = {"self": 123, "_connection": "untrusted", "deployResult": {"done": False}}
    for method in ("get", "patch", "post"):
        response = getattr(mock_sf_client, method).return_value
        response.status_code = 202
        response.json.return_value = payload
    source = DeployRequest.from_json(
        {"id": "0Af000000000001AAA", "deployOptions": {"checkOnly": True}},
        connection=mock_sf_client,
        typed=not convert_raw,
    )
    result = getattr(source, operation)(typed=True)
    assert result._connection is mock_sf_client
    assert result.additional_fields == {"self": 123, "_connection": "untrusted"}
    assert result.deployResult.done is False


@pytest.mark.parametrize(
    "identifier", [None, "", "bad", "é" * 15, [], {}, 1, False, "!" * 18]
)
def test_raw_quick_deploy_requires_valid_id_even_when_url_is_usable(
    mock_sf_client, identifier
):
    source = DeployRequest.from_json(
        {
            "url": "/services/data/v66.0/metadata/deployRequest/0Af000000000001AAA",
            "id": identifier,
            "deployOptions": {"checkOnly": True},
        },
        connection=mock_sf_client,
        typed=False,
    )
    with pytest.raises(ValueError, match="usable ID"):
        source.quick_deploy_validated()
    mock_sf_client.post.assert_not_called()
    mock_sf_client.get.assert_not_called()


@pytest.mark.parametrize("identifier", [None, "é" * 15])
def test_typed_quick_deploy_requires_id_independently_of_url(
    mock_sf_client, identifier
):
    source = DeployRequest(
        _connection=mock_sf_client,
        url="/services/data/v66.0/metadata/deployRequest/0Af000000000001AAA",
        id=identifier,
        deployOptions={"checkOnly": True},
    )
    with pytest.raises(ValueError, match="usable ID"):
        source.quick_deploy_validated()
    mock_sf_client.post.assert_not_called()


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("operation", ["current_status", "cancel"])
def test_url_only_handles_still_work_for_operations_not_requiring_body_id(
    mock_sf_client, raw, operation
):
    url = "/services/data/v66.0/metadata/deployRequest/0Af000000000001AAA"
    for method in ("get", "patch"):
        response = getattr(mock_sf_client, method).return_value
        response.status_code = 202
        response.json.return_value = {"deployResult": {"done": False}}
    source = DeployRequest.from_json(
        {"url": url}, connection=mock_sf_client, typed=not raw
    )
    result = getattr(source, operation)()
    assert result.deployResult.done is False
    mock_sf_client.post.assert_not_called()


@pytest.mark.parametrize("typed", [False, True])
def test_url_only_quick_deploy_without_id_fails_before_client_resolution(typed):
    # No registered client is needed to reject malformed prerequisites.
    source = DeployRequest.from_json(
        {
            "url": "/services/data/v66.0/metadata/deployRequest/0Af000000000001AAA",
            "deployOptions": {"checkOnly": True},
        },
        typed=typed,
    )
    with pytest.raises(ValueError, match="usable ID"):
        source.quick_deploy_validated()


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("identifier", ["0Af000000000001", "0Af000000000001AAA"])
@pytest.mark.parametrize("with_url", [False, True])
def test_quick_deploy_sends_the_validated_id_once_with_no_replay(
    mock_sf_client, typed, identifier, with_url
):
    payload = {"id": identifier, "deployOptions": {"checkOnly": True}}
    if with_url:
        payload["url"] = f"/services/data/v66.0/metadata/deployRequest/{identifier}"
    source = DeployRequest.from_json(payload, connection=mock_sf_client, typed=typed)
    mock_sf_client.post.return_value.json.return_value = {"id": identifier}
    source.quick_deploy_validated()
    mock_sf_client.post.assert_called_once_with(
        payload.get("url", f"{mock_sf_client.metadata_url}/deployRequest/{identifier}"),
        json={"validatedDeployRequestId": identifier},
        extensions=NO_REPLAY.extensions,
    )
