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

The `DeployRequest` class allows managing the status of a deployment request, canceling deployment, or quick deploying validated components.

**Methods**

- ``current_status(self, include_details: bool = True, connection: I_SalesforceClient | str | None = None) -> "DeployRequest"``
  Retrieves the current status of a deployment request. Optionally includes detailed deployment results.

- ``cancel(self, connection: I_SalesforceClient | str | None = None) -> "DeployRequest"``
  Attempts to cancel the ongoing deployment request. Returns the updated deployment request status.

- ``quick_deploy_validated(self, connection: I_SalesforceClient | str | None = None) -> "DeployRequest"``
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
