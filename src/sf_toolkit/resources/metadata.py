import json
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, Unpack

from sf_toolkit.client import SalesforceClient

from ..data import fields
from ..request_policy import NO_REPLAY
from ..json_data import JsonObject
from .metadata_soap import MetadataSoapResource


class MetadataModel(fields.FieldConfigurableObject):
    """Retain future response fields for explicit snapshots, not API writes."""

    def __init__(self, /, **values):
        known = fields.object_fields(type(self))
        additional = type(self)._additional_values(values)
        previous = self.__dict__.get("additional_fields", {})
        self.additional_fields = {
            **previous,
            **additional,
        }
        super().__init__(
            **{name: value for name, value in values.items() if name in known}
        )

    @classmethod
    def _additional_values(cls, values):
        known = fields.object_fields(cls)
        additional = {
            name: value for name, value in values.items() if name not in known
        }
        if cls._strict_fields and additional:
            name = next(iter(additional))
            raise KeyError(f"Field {name} not defined for {cls.__qualname__}")
        return additional

    @classmethod
    def _from_mapping(cls, values, /, **constructor_args):
        known = fields.object_fields(cls)
        additional = cls._additional_values(values)
        # Never unpack provider keys into control parameters such as _connection.
        # The constructor still runs, recursively hydrating every declared field.
        record = cls(
            **{name: value for name, value in values.items() if name in known},
            **constructor_args,
        )
        record.additional_fields.update(additional)
        return record

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        extra = self.__dict__.get("additional_fields", {})
        if name in extra:
            return extra[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        extra = self.__dict__.get("additional_fields", {})
        if (
            not name.startswith("_")
            and name != "additional_fields"
            and name in extra
            and name not in fields.object_fields(type(self))
        ):
            extra[name] = value
            return
        super().__setattr__(name, value)

    @classmethod
    def from_json(cls, value, *, typed=True):
        """Hydrate declared fields by default; use typed=False for raw JSON."""
        if typed:
            if not isinstance(value, dict):
                raise TypeError("Typed metadata models require a JSON object")
            return cls._from_mapping(value)
        return JsonObject(value, model=cls) if isinstance(value, dict) else value


class DeployMessage(MetadataModel):
    """
    https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_deployresult.htm#deploymessage
    """

    changed = fields.CheckboxField()
    columnNumber = fields.IntField()
    componentType = fields.TextField()
    created = fields.CheckboxField()
    createdDate = fields.DateTimeField()
    deleted = fields.CheckboxField()
    fileName = fields.TextField()
    fullName = fields.TextField()
    id = fields.IdField()
    problem = fields.TextField()
    problemType = fields.PicklistField(options=["Warning", "Error"])
    success = fields.CheckboxField()


class FileProperties(MetadataModel):
    createdById = fields.IdField()
    createdByName = fields.TextField()
    createdDate = fields.DateTimeField()
    fileName = fields.TextField()
    fullName = fields.TextField()
    id = fields.IdField()
    lastModifiedById = fields.IdField()
    lastModifiedByName = fields.TextField()
    lastModifiedDate = fields.DateTimeField()
    manageableState = fields.PicklistField(
        options=[
            "beta",
            "deleted",
            "deprecated",
            "deprecatedEditable",
            "installed",
            "installedEditable",
            "released",
            "unmanaged",
        ]
    )
    namespacePrefix = fields.TextField()
    type = fields.TextField()


class RetrieveMessage(MetadataModel):
    fileName = fields.TextField()
    problem = fields.TextField()


class RetrieveResult(MetadataModel):
    done = fields.CheckboxField()
    errorMessage = fields.TextField()
    errorStatusCode = fields.TextField()
    fileProperties = fields.ListField(FileProperties)
    id = fields.IdField()
    message = fields.ListField(RetrieveMessage)
    status = fields.PicklistField(
        options=["Pending", "InProgress", "Succeeded", "Failed"]
    )
    zipFile = fields.BlobField()


class CodeLocation(MetadataModel):
    column = fields.IntField()
    line = fields.IntField()
    numExecutions = fields.IntField()
    time = fields.NumberField()


class CodeCoverageResult(MetadataModel):
    dmlInfo = fields.ListField(CodeLocation)
    id = fields.IdField()
    locationsNotCovered = fields.ListField(CodeLocation)
    methodInfo = fields.ListField(CodeLocation)
    name = fields.TextField()
    namespace = fields.TextField()
    numLocations = fields.IntField()
    soqlInfo = fields.ListField(CodeLocation)


class CodeCoverageWarning(MetadataModel):
    id = fields.IdField()
    message = fields.TextField()
    name = fields.TextField()
    namespace = fields.TextField()


class RunTestSuccess(MetadataModel):
    id = fields.IdField()
    methodName = fields.TextField()
    name = fields.TextField()
    namespace = fields.TextField()
    seeAllData = fields.CheckboxField()
    time = fields.NumberField()


class RunTestFailure(MetadataModel):
    id = fields.IdField()
    message = fields.TextField()
    methodName = fields.TextField()
    name = fields.TextField()
    namespace = fields.TextField()
    seeAllData = fields.CheckboxField()
    stackTrace = fields.TextField()
    time = fields.NumberField()
    type = fields.TextField()


class FlowCoverageResult(MetadataModel):
    elementsNotCovered = fields.ListField(str)
    flowId = fields.TextField()
    flowName = fields.TextField()
    flowNamespace = fields.TextField()
    numElements = fields.IntField()
    numElementsNotCovered = fields.IntField()
    processType = fields.TextField()


class FlowCoverageWarning(MetadataModel):
    flowId = fields.TextField()
    flowName = fields.TextField()
    flowNamespace = fields.TextField()
    message = fields.TextField()


class RunTestsResult(MetadataModel):
    apexLogId = fields.IdField()
    codeCoverage = fields.ListField(CodeCoverageResult)
    codeCoverageWarnings = fields.ListField(CodeCoverageWarning)
    flowCoverage = fields.ListField(FlowCoverageResult)
    flowCoverageWarnings = fields.ListField(FlowCoverageWarning)
    successes = fields.ListField(RunTestSuccess)
    failures = fields.ListField(RunTestFailure)
    numFailures = fields.IntField()
    numTestsRun = fields.IntField()
    totalTime = fields.NumberField()


class DeployDetails(MetadataModel):
    componentFailures = fields.ListField(DeployMessage)
    componentSuccesses = fields.ListField(DeployMessage)
    retrieveResult = fields.ReferenceField(py_type=RetrieveResult)
    runTestResult = fields.ReferenceField(py_type=RunTestsResult)


class DeployResult(MetadataModel):
    id = fields.IdField()
    canceledBy = fields.IdField()
    canceledByName = fields.TextField()
    checkOnly = fields.CheckboxField()
    completedDate = fields.DateTimeField()
    createdBy = fields.IdField()
    createdByName = fields.TextField()
    createdDate = fields.DateTimeField()
    details = fields.ReferenceField(py_type=DeployDetails)
    done = fields.StrictBooleanField()
    errorMessage = fields.TextField()
    errorStatusCode = fields.TextField()
    ignoreWarnings = fields.CheckboxField()
    lastModifiedDate = fields.DateTimeField()
    numberComponentErrors = fields.IntField()
    numberComponentsDeployed = fields.IntField()
    numberComponentsTotal = fields.IntField()
    numberTestErrors = fields.IntField()
    numberTestsCompleted = fields.IntField()
    numberTestsTotal = fields.IntField()
    runTestsEnabled = fields.CheckboxField()
    rollbackOnError = fields.CheckboxField()
    startDate = fields.DateTimeField()
    stateDetail = fields.TextField()
    # Response-side statuses are open strings. In particular the documented
    # finalization failure is FinalizingDeployFailed, not FinalizingFailed.
    status = fields.TextField()
    success = fields.StrictBooleanField()


class DeployOptionsDict(TypedDict):
    allowMissingFiles: NotRequired[bool]
    checkOnly: NotRequired[bool]
    ignoreWarnings: NotRequired[bool]
    purgeOnDelete: NotRequired[bool]
    rollbackOnError: NotRequired[bool]
    runTests: NotRequired[list[str]]
    singlePackage: NotRequired[bool]
    testLevel: NotRequired[
        Literal["NoTestRun", "RunSpecifiedTests", "RunLocalTests", "RunAllTestsInOrg"]
    ]


class DeployOptions(fields.FieldConfigurableObject):
    """
    Salesforce Deployment Options parameters:

    allowMissingFiles: bool
    autoUpdatePackage: bool
    checkOnly: bool
    ignoreWarnings: bool
    performRetrieve: bool
    purgeOnDelete: bool
    rollbackOnError: bool
    runAllTests: bool
    runTests: list[str]
    singlePackage: bool
    testLevel: Literal["NoTestRun", "RunSpecifiedTests", "RunLocalTests", "RunAllTestsInOrg"]

    "https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_rest_deploy.htm"
    """

    allowMissingFiles = fields.CheckboxField()
    autoUpdatePackage = fields.CheckboxField()
    checkOnly = fields.CheckboxField()
    ignoreWarnings = fields.CheckboxField()
    performRetrieve = fields.CheckboxField()
    purgeOnDelete = fields.CheckboxField()
    rollbackOnError = fields.CheckboxField()
    runAllTests = fields.CheckboxField()
    runTests = fields.ListField(str)  # type: ignore
    singlePackage = fields.CheckboxField()
    testLevel = fields.PicklistField(
        options=["NoTestRun", "RunSpecifiedTests", "RunLocalTests", "RunAllTestsInOrg"]
    )


class DeployRequest(MetadataModel):
    """
    Deploy Metadata with Apex Testing Using REST
    https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_rest_deploy.htm
    """

    id = fields.IdField()
    validatedDeployRequestId = fields.IdField()
    url = fields.TextField()
    deployResult = fields.ReferenceField(py_type=DeployResult)
    deployOptions = fields.ReferenceField(py_type=DeployOptions)

    def __init__(self, /, _connection: SalesforceClient | None = None, **fields):
        super().__init__(**fields)
        self._connection = _connection

    @classmethod
    def from_json(cls, value, *, connection=None, typed=True):
        """Hydrate deployment models, or explicitly retain raw JSON."""
        return _deployment_result(
            DeployResponse({}, connection=connection, model=cls),
            value,
            connection,
            typed,
        )

    def current_status(
        self,
        include_details: bool = True,
        connection: SalesforceClient | str | None = None,
        *,
        typed: bool | None = None,
    ) -> Any:
        """
        Get the current status of a deployment request
        https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_rest_deploy_checkstatus.htm
        """
        if connection is None and self._connection:
            connection = self._connection
        if not isinstance(connection, SalesforceClient):
            connection = SalesforceClient.get_connection(connection)
        url = _deployment_url(self, connection)
        params = {"includeDetails": True} if include_details else {}
        response = connection.get(url, params=params)
        return _deployment_result(self, response.json(), connection, typed)

    def cancel(
        self,
        connection: SalesforceClient | str | None = None,
        *,
        typed: bool | None = None,
    ) -> Any:
        """
        Cancel the deployment request
        https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_rest_deploy_cancel.htm
        """
        if connection is None and self._connection:
            connection = self._connection
        if not isinstance(connection, SalesforceClient):
            connection = SalesforceClient.get_connection(connection)
        url = _deployment_url(self, connection)
        response = connection.patch(url, json={"deployResult": {"status": "Canceling"}})
        if response.status_code != 202:
            raise ValueError("Deployment Failed to cancel")
        return _deployment_result(self, response.json(), connection, typed)

    def quick_deploy_validated(
        self,
        connection: SalesforceClient | str | None = None,
        *,
        typed: bool | None = None,
    ) -> Any:
        """
        Deploy a Recently Validated Component Set Without Tests
        https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_rest_deploy_recentvalidation.htm
        """
        options = self.deployOptions
        check_only = (
            options.get("checkOnly")
            if isinstance(options, dict)
            else getattr(options, "checkOnly", None)
        )
        if check_only is not True:
            raise ValueError(
                "Original deployOptions.checkOnly must be true to quick deploy"
            )
        identifier = _deployment_id(self.id)
        if connection is None and self._connection:
            connection = self._connection
        if not isinstance(connection, SalesforceClient):
            connection = SalesforceClient.get_connection(connection)
        url = _deployment_url(self, connection)
        response = connection.post(
            url,
            json={"validatedDeployRequestId": identifier},
            extensions=NO_REPLAY.extensions,
        )
        return _deployment_result(self, response.json(), connection, typed)


class DeployResponse(JsonObject):
    """Explicit raw deployment response with optional conversion to a model."""

    __slots__ = ("_connection",)

    def __init__(self, value, *, connection=None, model=DeployRequest):
        super().__init__(value, model=model)
        self._connection = connection

    def as_model(self):
        return _deployment_result(self, dict(self), self._connection, True)

    current_status = DeployRequest.current_status
    cancel = DeployRequest.cancel
    quick_deploy_validated = DeployRequest.quick_deploy_validated


def _deployment_result(source, value, connection, typed):
    schema = source._model if isinstance(source, DeployResponse) else type(source)
    if typed is None:
        typed = not isinstance(source, DeployResponse)
    if typed:
        if not isinstance(value, dict):
            raise TypeError("Typed deployment responses require a JSON object")
        return schema._from_mapping(value, _connection=connection)
    return (
        DeployResponse(value, connection=connection, model=schema)
        if isinstance(value, dict)
        else value
    )


def _deployment_url(source, connection):
    url = source.url
    if url is not None:
        if not isinstance(url, str) or not url:
            raise ValueError("Deployment operation requires a usable URL")
        return url
    identifier = _deployment_id(source.id)
    return f"{connection.metadata_url}/deployRequest/{identifier}"


def _deployment_id(identifier):
    if (
        not isinstance(identifier, str)
        or len(identifier) not in {15, 18}
        or not identifier.isascii()
        or not identifier.isalnum()
    ):
        raise ValueError("Deployment operation requires a usable ID")
    return identifier


class MetadataResource(MetadataSoapResource):
    def deploy(
        self,
        archive_path: Path,
        deploy_options: DeployOptions | None = None,
        *,
        typed: bool = True,
        **kwargs: Unpack[DeployOptionsDict],
    ) -> Any:
        """
        Request a deployment via the Metadata REST API
        https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_rest_deploy.htm

        Returns a recursively hydrated DeployRequest by default. Use typed=False
        to receive parsed JSON without model validation or conversion.

        Submission is never automatically retried, replayed after session refresh,
        or redirected. Initial authentication is allowed. Reconcile an unknown
        outcome before deliberately submitting again.
        """
        if deploy_options is None:
            assert kwargs, (
                "Must provide either deploy_options or deploy options as kwargs"
            )
            deploy_options = DeployOptions(**kwargs)
        else:
            assert not kwargs, "deploy_options cannot be provided with other kwargs"
        assert isinstance(archive_path, Path), (
            "archive_path must be an instance of pathlib.Path"
        )
        assert archive_path.suffix.casefold() == ".zip", "Must be a .zip archive"
        response = None
        with archive_path.open("rb") as archive_file:
            response = self.client.post(
                self.client.metadata_url + "/deployRequest",
                extensions=NO_REPLAY.extensions,
                files=[
                    (
                        "json",
                        (
                            None,
                            json.dumps(
                                fields.serialize_object(
                                    DeployRequest(deployOptions=deploy_options)
                                )
                            ),
                            "application/json",
                        ),
                    ),
                    ("file", (archive_path.name, archive_file, "application/zip")),
                ],
            )
        assert response is not None, "Did not receive response for Deploy Request."
        return _deployment_result(
            DeployResponse({}, connection=self.client),
            response.json(),
            self.client,
            typed,
        )
