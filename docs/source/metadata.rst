Metadata API
============

.. contents::
   :local:
   :depth: 2

SF Toolkit Metadata API Resources
---------------------------------

SF Toolkit provides several Python classes and functions to interact with Salesforce Metadata API. These resources enable you to deploy metadata, manage deployment options, handle deployment statuses, and more.

DeployRequest
^^^^^^^^^^^^^

REST helpers return ``DeployRequest`` models by default. Declared fields validate
and hydrate automatically, including datetime fields, nested references, and
model lists. Unknown response fields are retained without type guessing.
Use ``typed=False`` explicitly when raw, schema-less JSON is needed instead.

**Methods**

- ``current_status(include_details=True, connection=None, *, typed=None)``
  Retrieves the current status of a deployment request. Optionally includes detailed deployment results.

- ``cancel(connection=None, *, typed=None)``
  Attempts to cancel the ongoing deployment request. Returns the updated deployment request status.

- ``quick_deploy_validated(connection=None, *, typed=None)``
  Initiates a quick deployment using a previously validated deployment request without further tests.

DeployOptions
^^^^^^^^^^^^^

The `DeployOptions` class specifies the various configuration options available for a deployment. These options include flag settings such as `allowMissingFiles`, `checkOnly`, `ignoreWarnings`, and many others configured at initiation.

DeployResult and DeployDetails
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

`DeployResult` and `DeployDetails` classes store and manage the results of a deployment operation, providing access to the statuses, counts of successes and failures, and individual component statuses derived from the deployment process.

RetrieveResult
^^^^^^^^^^^^^^

Leverage the `RetrieveResult` class to handle results from retrieve operations, which contain metadata file properties, the retrieve status, and messages related to the process.

RunTestsResult
^^^^^^^^^^^^^^

Use the `RunTestsResult` class to manage results from running tests as part of the deployment. This includes test successes, failures, and code coverage details.

CodeCoverageResult and CodeCoverageWarning
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

These classes provide interfaces to manage and retrieve information about code coverage following Apex tests, including uncovered code locations and coverage-related warnings.

Metadata Resource
^^^^^^^^^^^^^^^^^

The `MetadataResource` class exposes methods like `deploy` which allow for deploying ZIP archives via the Metadata API using a set of given deployment options.

REST ``deploy`` submissions use ``NO_REPLAY``: toolkit transport retries,
expired-session replay, and redirects are disabled even when enabled on the
client. Initial authentication is still allowed. An expired session fails the
submission instead of silently resending it; authenticate deliberately before a
new attempt. A timeout or connection loss can have an unknown outcome, so
reconcile the deployment before submitting again. This policy does not control
retries performed independently by custom transports or proxies.

**Example Usage**

.. code-block:: python

    # Instantiate your client
    client = SalesforceClient(...)

    # Path to your ZIP file containing metadata
    archive_path = Path('path/to/metadata.zip')

    # Initiating a deployment request
    deploy_request = client.metadata.deploy(
        archive_path,
        checkOnly=False,
        ignoreWarnings=True
    )

    # Alternatively, initiating a deployment request with explicit deploy options
    # This example achieves the same deploy request.
    deploy_options = DeployOptions(checkOnly=False, ignoreWarnings=True)
    deploy_request = client.metadata.deploy(archive_path, deploy_options)

    # Checking the status of a deployment request
    updated_deploy_request = deploy_request.current_status()
    print(updated_deploy_request.deployResult.status)

    # Canceling a deployment request
    deploy_request.cancel()

**References**


For more information, consult the Salesforce Metadata API documentation linked within the methods described.

Automatic hydration and raw JSON
--------------------------------

Choosing a Metadata model selects automatic recursive hydration. There is no
second conversion step: ``metadata.deploy()``, ``MetadataModel.from_json(value)``
and ``DeployRequest.from_json(value, connection=client)`` return hydrated models
by default. Declared fields use their field conversion/validation rules; invalid
declared values can raise during deserialization. Unless the selected model is
strict, undeclared provider fields are retained in ``additional_fields`` as
uncoerced data, including heterogeneous lists, objects, scalar values, and explicit
nulls. Unknown fields are not written back
by the normal API-write serializer.

.. code-block:: python

   from datetime import datetime
   from sf_toolkit.resources.metadata import DeployRequest, DeployMessage

   request = DeployRequest.from_json({
       "deployResult": {
           "createdDate": "2026-11-05T12:34:56.000Z",
           "details": {
               "componentFailures": [{"problem": "Missing dependency"}]
           },
           "futureData": {"mixed": [None, 42, "text"]},
       }
   })
   assert isinstance(request.deployResult.createdDate, datetime)
   failure = request.deployResult.details.componentFailures[0]
   assert isinstance(failure, DeployMessage)
   assert failure.problem == "Missing dependency"
   assert request.deployResult.additional_fields["futureData"]["mixed"] == [None, 42, "text"]

Typed loaders and ``.as_model()`` keep provider data separate from constructor
controls, including inside references and model lists. Keys such as ``self`` and
``_connection`` remain unknown response data; they do not supply a client or
replace model internals. Use ``connection=client`` on ``DeployRequest.from_json``
to associate a trusted client, independently of any similarly named payload key:

.. code-block:: python

   from sf_toolkit.resources.metadata import DeployRequest

   request = DeployRequest.from_json({"self": None, "_connection": "provider data"})
   assert request._connection is None
   assert request.additional_fields == {"self": None, "_connection": "provider data"}

Direct ``DeployRequest(_connection=client, ...)`` construction retains its existing
trusted-control interface. For provider mappings, prefer
``DeployRequest.from_json(payload, connection=client)`` instead of unpacking an
untrusted mapping into that constructor.

Choose ``strict_fields=True`` on a Metadata model subclass to reject unknown
constructor/response fields with ``KeyError``. This policy also applies when that
model is selected by a nested reference/list or a raw view's ``.as_model()``.
Each nested model follows its own declared strict policy; strictness is not
implicitly imposed on other schemas. Explicit raw mode remains non-validating:

.. code-block:: python

   from sf_toolkit.resources.metadata import DeployResult

   class StrictResult(DeployResult, strict_fields=True):
       pass

   result = StrictResult.from_json({"done": False})
   assert result.done is False
   # StrictResult.from_json({"done": False, "futureData": 42}) raises KeyError.
   raw = StrictResult.from_json({"done": False, "futureData": 42}, typed=False)
   assert raw["futureData"] == 42
   # raw.as_model() raises KeyError too, without modifying raw.

For schema-less inspection, select ``typed=False``. Object bodies then use a
JSON-compatible ``DeployResponse`` dictionary; arrays, scalars, and null pass
through unchanged. Values are not validated or coerced, and absent keys remain
distinct from explicit null. Native dictionary access supports ``.get()``,
membership, and ``json.dumps()``:

.. code-block:: python

   import json

   response = client.metadata.deploy(
       archive_path, rollbackOnError=True, typed=False
   )
   details = response["deployResult"]["details"]
   failures = details.get("componentFailures", [])
   message = failures[0].get("problem", "No details") if failures else "No component failures"
   encoded = json.dumps(response)

Only in raw mode, ``response.deployResult.details.componentFailures`` returns a
list of unchanged dictionaries. Object-valued attribute access provides a mutable
mapping view over the same JSON tree; use dictionary access, ``dict(view)``, or
``serialize_snapshot`` when encoding a view itself. Colliding/private JSON key
names such as ``get`` and ``_connection`` remain data accessible with brackets.
The model-based path instead returns hydrated ``DeployMessage`` instances.

A raw response can subsequently be converted, with validation, if desired:

.. code-block:: python

   typed = response.as_model()

``from_json(..., typed=False)`` provides this explicit raw path for already parsed
JSON too. Action methods preserve the source mode by default: model-based
``DeployRequest`` actions return hydrated models, while explicitly raw
``DeployResponse`` actions return raw JSON. Override with their ``typed`` flag.
Actions still validate the fields they need before making a request. Status and
cancellation accept a usable URL without a separate ID. Quick deployment requires
both literal true ``deployOptions.checkOnly`` and a usable ``id`` (15 or 18 ASCII
alphanumeric characters), even when a URL is present. A URL-only handle must
receive its validation deployment ID before quick deployment; the URL is not
parsed or guessed to supply ``validatedDeployRequestId``. Missing/malformed IDs
raise ``ValueError`` before client resolution/authentication or submission.
Preserving arbitrary data is not permission to operate with malformed prerequisites.

Response status strings are open-ended rather than a closed enum; the documented
finalization-failure value is ``FinalizingDeployFailed``. Business logic should
validate the specific fields/states it depends on. A typed parsing failure after
a submission does not prove that the server rejected the write: reconcile before
resubmitting. For exact parsed JSON or inspection of malformed declared fields,
select raw mode explicitly rather than weakening the model schema. Hydrated
models are not native JSON dictionaries: use ``serialize_snapshot`` for private
audit JSON or the separate write formatter for API payloads.

REST quick deployment uses ``NO_REPLAY`` just like initial deployment submission.
An expired-session or ambiguous submission failure is not automatically resent;
use explicit session recovery and deliberate reconciliation/submission.

See :doc:`snapshots` for recursive readonly/unknown-field audit serialization,
newer deployment statuses, Flow coverage fields and strict completion booleans.

SOAP read and update
--------------------

``client.metadata.read(metadata_type, *full_names)`` and
``client.metadata.update(*records)`` support the Metadata SOAP operations that
are not exposed through REST deployments. Both are available on sync and async
clients. REST ``deploy`` remains sync-only.

.. code-block:: python

   # Authenticate with a management identity authorized for this metadata type.
   records = client.metadata.read("CustomObject", "Example__c")
   if len(records) != 1:
       raise ValueError("Expected metadata component was not found")
   updated = records[0].copy()
   updated.set("description", "Reviewed description")
   results = client.metadata.update(updated)
   for result in results:
       if not result.success:
           # Errors expose status_code, message and fields explicitly. Messages
           # may be sensitive; do not send them to unrestricted logs.
           handle_metadata_failure(result.full_name, result.errors)

For an async client, await each call:

.. code-block:: python

   records = await client.metadata.read("CustomObject", "Example__c")
   results = await client.metadata.update(*records)

Read always returns a list; missing/nil components are omitted, so match records
using ``full_name`` rather than assuming positional correspondence. Each call
accepts 1–10 components of one type (up to 200 for ``CustomMetadata`` and
``CustomApplication``). Calls are not automatically split into multiple writes.

``MetadataRecord`` preserves the XML tree, including nested/unknown fields,
namespaces, QName-valued attributes and ordering. This includes default
namespaces, aliases inherited from the SOAP envelope or record, and locally
shadowed prefixes. Use ``get``/``set`` for scalar fields, ``copy`` for a deep copy,
and ``element`` for explicit nested XML edits.
New fields must be placed in Salesforce schema order; this is a schema-independent
adapter, not a generated WSDL model or a guarantee that every type supports CRUD.

``MetadataSaveResult`` exposes ``full_name``, ``success``, and ``errors``. Inspect
**every** result: HTTP 200 can contain failed components. SOAP faults raise
``MetadataSoapFault`` with ``code``, ``fault_message``, and ``status_code``;
invalid/oversized responses raise ``MetadataResponseError``. These classes are
in ``sf_toolkit.resources.metadata_soap``. Record/error repr and SOAP exception
messages omit secret-bearing payloads; accessing XML or error attributes is
explicit and should be treated as sensitive.

The resource uses the authenticated session and selected API version, logging
in/discovering a version if needed. Each envelope uses one session snapshot for
its endpoint, origin check, and session header, even if a concurrent REST request
refreshes the shared client's session or instance. SOAP envelopes contain an
explicit session header and are sent with automatic auth replay, redirects, and
toolkit transport retries disabled, for **reads as well as updates**. An expired
SOAP session raises a fault instead of automatically resending the envelope.
Call ``client.refresh_session()`` (await it on async clients) and retry reads
deliberately. Token-only clients need fresh credentials/new clients. Renewal
does not replay a failed SOAP call or deployment; another submission is always an
explicit caller decision. An update timeout has an unknown outcome and must be
reconciled before another write.

Responses are parsed with DTD/entity/network loading disabled. Requests advertise
``Accept-Encoding: identity``; responses with any non-identity
``Content-Encoding`` (including stacked encodings) raise ``MetadataResponseError``
before an unread response stream is consumed or decoded. Servers/proxies must
honor this uncompressed-response policy.

The default ``client.metadata.max_response_bytes`` is 10 MiB. Raw chunks are
checked against the remaining capacity **before** being appended to the resource's
response buffer, and streams are closed on errors. This bounds the response
buffer, not total process memory: a transport-provided chunk is already allocated,
conversion to bytes and the XML tree need additional memory, and a custom
transport or response hook may have already buffered/decompressed a response
before the resource sees it. Already-buffered identity responses are checked
before copying; an encoding header is still rejected even if a custom transport
already decoded the body. The resource cannot undo upstream allocations. Set the
limit appropriately, and avoid buffering/decoding hooks for untrusted responses.
Secret-bearing metadata is never written to files by the resource. Do not log
request/response bodies through HTTPX hooks or custom transports.

Preserving returned fields does **not** make a metadata update atomic or preserve
settings Salesforce does not expose. Callers remain responsible for permissions,
concurrent edits, production safeguards, and verification of the resulting state.

Local HTTPX tests establish request safety and XML round trips, not Salesforce
provider acceptance. The opt-in :doc:`testing` suite also checks real Custom
Metadata read/copy/update and missing-record behavior against a disposable
scratch org, using both clients. Other metadata types, provider ``fullName``
normalization and broader SOAP Accept-header negotiation still need targeted
provider validation; no universal response-shape or header compatibility is claimed.

References: `readMetadata <https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_readMetadata.htm>`_
and `updateMetadata <https://developer.salesforce.com/docs/atlas.en-us.api_meta.meta/api_meta/meta_updateMetadata.htm>`_.
