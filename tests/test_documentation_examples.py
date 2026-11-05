"""Check actual published snippets without credentials, CLI calls, or sockets.

Every Python block/script is syntax/import checked. Selected runnable blocks are
executed verbatim; fragments receive explicit model/client/fixture context. This
is not a claim of live-org acceptance for every documented operation.
"""

import ast
from dataclasses import dataclass
import importlib
import json
from pathlib import Path
import re
import socket
import subprocess
import textwrap

import httpx
import pytest

import sf_toolkit
import sf_toolkit.auth
from sf_toolkit import AsyncSalesforceClient, SalesforceClient, SObject
from sf_toolkit.auth import SalesforceToken
from sf_toolkit.data.fields import IdField, TextField
from sf_toolkit.data.query_builder import select
from tests.userinfo_fixture import userinfo_payload


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Snippet:
    path: str
    line: int
    source: str

    @property
    def location(self):
        return f"{self.path}:{self.line}"


def snippets():
    paths = [ROOT / "README.md", *sorted((ROOT / "docs/source").glob("*.rst"))]
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        text = path.read_text()
        if path.suffix == ".md":
            for match in re.finditer(
                r"^```(?:python|py)\n(.*?)^```", text, re.M | re.S
            ):
                yield Snippet(relative, text[: match.start()].count("\n") + 2, match[1])
            continue
        lines = text.splitlines()
        for index, line in enumerate(lines):
            directive = re.match(
                r"^(\s*)\.\. (?:code-block|code):: (?:python|py)\s*$", line
            )
            if not directive:
                continue
            start = index + 1
            while start < len(lines) and (
                not lines[start].strip() or lines[start].lstrip().startswith(":")
            ):
                start += 1
            end = start
            indent = len(directive[1])
            while end < len(lines) and (
                not lines[end].strip()
                or len(lines[end]) - len(lines[end].lstrip()) > indent
            ):
                end += 1
            yield Snippet(
                relative, start + 1, textwrap.dedent("\n".join(lines[start:end]))
            )
    for path in sorted((ROOT / "examples").glob("*.py")):
        yield Snippet(path.relative_to(ROOT).as_posix(), 1, path.read_text())


SNIPPETS = list(snippets())


def example(path, marker):
    matches = [item for item in SNIPPETS if item.path == path and marker in item.source]
    assert len(matches) == 1, (path, marker)
    return matches[0]


def execute(item, context=None):
    namespace = {"__name__": "__main__", **(context or {})}
    exec(compile(item.source, item.location, "exec"), namespace)
    return namespace


@pytest.mark.parametrize("item", SNIPPETS, ids=lambda item: item.location)
def test_documented_python_compiles_and_toolkit_imports_exist(item):
    # Top-level await is deliberately allowed for async-function fragments.
    compile(item.source, item.location, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    for node in ast.walk(ast.parse(item.source)):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("sf_toolkit")
        ):
            module = importlib.import_module(node.module)
            for name in node.names:
                assert name.name == "*" or hasattr(module, name.name), (
                    item.location,
                    node.module,
                    name.name,
                )


class Account(SObject):
    Id = IdField()
    Name = TextField()
    Industry = TextField()
    Description = TextField()


@pytest.fixture
def offline_examples(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError(
            "Documentation examples must not use live networking or CLI processes"
        )

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(subprocess, "run", denied)
    requests = []
    job_columns = ["Id", "Name", "Industry"]

    def handler(request):
        nonlocal job_columns
        requests.append(request)
        path = request.url.path
        if path == "/services/oauth2/userinfo":
            return httpx.Response(200, json=userinfo_payload())
        if path.rstrip("/") == "/services/data":
            return httpx.Response(
                200,
                json=[
                    {"version": "66.0", "label": "Test", "url": "/services/data/v66.0"}
                ],
            )
        if path.endswith("/describe"):
            return httpx.Response(200, json={"label": "Account", "fields": []})
        if path.endswith("/query/"):
            if "FROM Contacts" in request.url.params["q"]:
                return httpx.Response(
                    200,
                    json={
                        "done": True,
                        "totalSize": 1,
                        "records": [
                            {
                                "Name": "Acme Corp",
                                "Contacts": {
                                    "records": [
                                        {"LastName": "Doe", "Assets": {"records": []}}
                                    ]
                                },
                            }
                        ],
                    },
                )
            record = {
                "Id": "001000000000001AAA",
                "Name": "Acme Corp",
                "Industry": "Technology",
                "Description": "Example",
            }
            columns = (
                request.url.params["q"]
                .split(" FROM ")[0]
                .removeprefix("SELECT ")
                .split(", ")
            )
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "totalSize": 1,
                    "records": [
                        {key: value for key, value in record.items() if key in columns}
                    ],
                },
            )
        if (
            path.endswith("/sobjects/Account")
            and "/composite/" not in path
            and request.method == "POST"
        ):
            return httpx.Response(
                201, json={"id": "001000000000001AAA", "success": True}
            )
        if "/composite/sobjects/" in path:
            payload = json.loads(request.content)
            return httpx.Response(
                200,
                json=[
                    {
                        key: value
                        for key, value in {
                            "Id": identifier,
                            "Name": "Acme Corp",
                            "Industry": "Technology",
                            "Description": "Example",
                        }.items()
                        if key in payload["fields"]
                    }
                    for identifier in payload["ids"]
                ],
            )
        if "/jobs/query" in path:
            if path.endswith("/results"):
                locator = request.url.params.get("locator")
                row = {
                    "Id": "001000000000002AAA" if locator else "001000000000001AAA",
                    "Name": "Second" if locator else "Acme Corp",
                    "Industry": "Technology",
                    "Description": "Example",
                }
                csv_body = (
                    ",".join(job_columns)
                    + "\n"
                    + ",".join(row[key] for key in job_columns)
                    + "\n"
                )
                return httpx.Response(
                    200,
                    text=csv_body,
                    headers={"Sforce-Locator": "null" if locator else "next-page"},
                )
            if request.method == "POST":
                query = json.loads(request.content)["query"]
                job_columns = (
                    query.split(" FROM ")[0].removeprefix("SELECT ").split(", ")
                )
            return httpx.Response(
                200,
                json={
                    "id": "750000000000001AAA",
                    "object": "Account",
                    "state": "JobComplete",
                    "columnDelimiter": "COMMA",
                    "lineEnding": "LF",
                    "operation": "query",
                },
            )
        if path.endswith("/metadata/deployRequest"):
            return httpx.Response(
                200,
                json={
                    "id": "0Af000000000001AAA",
                    "deployResult": {
                        "done": True,
                        "details": {"componentFailures": []},
                    },
                },
            )
        raise AssertionError(
            f"Unexpected mocked example request: {request.method} {path}"
        )

    def fake_cli_login(*args, **kwargs):
        alias = kwargs.get("alias_or_username", args[0] if args else None)
        assert alias is None or isinstance(alias, str), (
            "CLI aliases must be text or None"
        )

        def login():
            return SalesforceToken(httpx.URL("https://org.example"), "synthetic-token")
            yield  # Match the real login-factory generator contract.

        return login

    original_sync_init = SalesforceClient.__init__
    original_async_init = AsyncSalesforceClient.__init__

    def sync_init(self, *args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        original_sync_init(self, *args, **kwargs)

    def async_init(self, *args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        original_async_init(self, *args, **kwargs)

    monkeypatch.setattr(sf_toolkit, "cli_login", fake_cli_login)
    monkeypatch.setattr(sf_toolkit.auth, "cli_login", fake_cli_login)
    monkeypatch.setattr(
        importlib.import_module("sf_toolkit.auth.login_lazy"),
        "cli_login",
        fake_cli_login,
    )
    monkeypatch.setattr(SalesforceClient, "__init__", sync_init)
    monkeypatch.setattr(AsyncSalesforceClient, "__init__", async_init)
    return requests, handler, SalesforceClient, AsyncSalesforceClient


@pytest.mark.parametrize(
    "path,marker",
    [
        ("README.md", "from sf_toolkit.io import select, save"),
        ("docs/source/client.rst", "Available API versions:"),
        ("docs/source/client.rst", "if __name__ =="),
    ],
)
def test_complete_client_examples_execute_against_mocked_salesforce(
    offline_examples, path, marker
):
    requests, _, _, _ = offline_examples
    execute(example(path, marker))
    assert any(request.url.path.endswith("/query/") for request in requests)


@pytest.mark.parametrize(
    "path,marker",
    [
        (
            "docs/source/sobjects.rst",
            "account.PrimaryContact__r.Birthdate == date(1990, 4, 12)",
        ),
        ("docs/source/sobjects.rst", 'default=["A", "C"]'),
        ("docs/source/sobjects.rst", "default=date.today"),
        ("docs/source/metadata.rst", 'assert failure.problem == "Missing dependency"'),
        ("docs/source/metadata.rst", '"_connection": "provider data"'),
        ("docs/source/metadata.rst", "class StrictResult"),
        ("docs/source/query.rst", "# Simple equality condition"),
        ("docs/source/query.rst", "# Combine conditions with AND logic"),
        (
            "docs/source/query.rst",
            "from sf_toolkit.data.query_builder import AND, OR, EQ, GT",
        ),
        ("docs/source/query.rst", "class AccountIndustry"),
        ("docs/source/query.rst", "from sf_toolkit.data.query_builder import Order"),
        ("docs/source/advanced.rst", "class DecimalField"),
    ],
)
def test_model_and_query_examples_execute_verbatim(offline_examples, path, marker):
    context = {
        "SObject": SObject,
        "TextField": TextField,
        "IdField": IdField,
        "select": select,
        "Account": Account,
    }
    result = execute(example(path, marker), context)
    if marker == "class AccountIndustry":
        assert str(result["query"]).startswith(
            "SELECT Industry FROM Account GROUP BY Industry"
        )


def test_query_copy_identity_example(offline_examples):
    _, _, client_factory, _ = offline_examples
    with client_factory(login=sf_toolkit.cli_login()):
        execute(
            example("docs/source/query.rst", "record_list[index] is original"),
            {"select": select, "Account": Account},
        )


def test_bulk_async_main_example_executes_verbatim(offline_examples):
    execute(
        example("docs/source/bulk_api.rst", 'cli_login("my-org-alias")'),
        {"select": select, "Account": Account},
    )


@pytest.mark.parametrize(
    "path", ["examples/nested_query.py", "examples/nested_query copy.py"]
)
def test_nested_query_scripts_execute_against_mocked_salesforce(offline_examples, path):
    execute(example(path, "This file demonstrates"))


def test_bulk_upsert_documentation_declares_the_external_id_field():
    from sf_toolkit.data.fields import serialize_object

    item = example("docs/source/bulk_api.rst", "# Create a list of accounts")
    model_definition = next(
        node for node in ast.parse(item.source).body if isinstance(node, ast.ClassDef)
    )
    context = {"SObject": SObject, "IdField": IdField, "TextField": TextField}
    exec(
        compile(
            ast.Module(body=[model_definition], type_ignores=[]), item.location, "exec"
        ),
        context,
    )
    record = context["Account"](Name="Example", ExternalId__c="EXT-1")
    assert serialize_object(record) == {"Name": "Example", "ExternalId__c": "EXT-1"}


def test_blob_documentation_distinguishes_file_paths_and_literal_text(
    offline_examples, tmp_path, monkeypatch
):
    from sf_toolkit.data.fields import BlobData

    monkeypatch.chdir(tmp_path)
    (tmp_path / "myfile.pdf").write_bytes(b"synthetic file bytes")
    context = execute(example("docs/source/blobfield.rst", "class Document"))
    context["doc"] = context["Document"](Name="Example")
    execute(example("docs/source/blobfield.rst", "file_obj = io.BytesIO"), context)
    with context["doc"].Body as content:
        assert content == b"File content"
    with BlobData("./myfile.pdf") as content:
        assert content == b"./myfile.pdf"
    with BlobData(tmp_path / "myfile.pdf") as content:
        assert content == b"synthetic file bytes"


@pytest.mark.asyncio
async def test_implicit_async_query_documentation_example(offline_examples):
    _, _, sync_factory, async_factory = offline_examples
    with sync_factory(login=sf_toolkit.cli_login()):
        async with async_factory(login=sf_toolkit.cli_login()):
            context = execute(example("docs/source/query.rst", "async def foo()"))
            await context["foo"]()


@pytest.mark.asyncio
async def test_advanced_batch_example_uses_supported_helpers(offline_examples):
    _, _, sync_factory, async_factory = offline_examples
    ids = ["001000000000001AAA", "001000000000002AAA"]
    item = example("docs/source/advanced.rst", "def on_chunk_processed")
    with sync_factory(login=sf_toolkit.cli_login()) as sync_client:
        async with async_factory(login=sf_toolkit.cli_login()) as async_client:
            context = {
                "Account": Account,
                "account_ids": ids,
                "many_ids": ids,
                "sync_client": sync_client,
                "async_client": async_client,
            }
            code = compile(
                item.source, item.location, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
            )
            await eval(code, context)
            assert len(context["accounts"]) == 2
            assert not sync_client.is_closed
            assert not async_client.is_closed


def test_bulk_job_status_example_uses_public_job_interface(offline_examples):
    from sf_toolkit.data.bulk import BulkApiQueryJob

    _, _, client_factory, _ = offline_examples
    with client_factory(login=sf_toolkit.cli_login()) as client:
        context = execute(
            example("docs/source/bulk_api.rst", "BulkQueryResult has no _job"),
            {
                "client": client,
                "BulkApiQueryJob": BulkApiQueryJob,
                "select": select,
                "Account": Account,
            },
        )
        assert context["job"].state == "JobComplete"
        records = context["result"].as_list()
        assert [record.Name for record in records] == ["Acme Corp", "Second"]
        assert list(context["result"]) == records


def test_raw_metadata_example_and_conversion(offline_examples, tmp_path):
    _, _, client_factory, _ = offline_examples
    archive = tmp_path / "metadata.zip"
    archive.write_bytes(b"synthetic metadata archive")
    with client_factory(login=sf_toolkit.cli_login()) as client:
        context = execute(
            example("docs/source/metadata.rst", "encoded = json.dumps(response)"),
            {"client": client, "archive_path": archive},
        )
        assert context["message"] == "No component failures"
        result = execute(
            example("docs/source/metadata.rst", "typed = response.as_model()"), context
        )
        assert result["typed"].deployResult.done is True


@pytest.mark.asyncio
async def test_bulk_early_break_example_stops_after_100_without_read_ahead(
    offline_examples,
):
    requests, original_handler, _, client_factory = offline_examples
    context = execute(
        example("docs/source/bulk_api.rst", "async def first_100_account_ids"),
        {"SObject": SObject, "IdField": IdField, "select": select},
    )
    csv_requests = []

    def handler(request):
        if request.url.path.endswith("/results"):
            csv_requests.append(request)
            # More than 100 rows in the first page: the exact documented loop
            # must break without starting a request for the next page.
            assert "locator" not in request.url.params
            csv_rows = (
                "Id\n" + "\n".join(f"001{index:015d}" for index in range(105)) + "\n"
            )
            return httpx.Response(
                200, text=csv_rows, headers={"Sforce-Locator": "unfetched"}
            )
        return original_handler(request)

    async with client_factory(
        login=sf_toolkit.cli_login(), transport=httpx.MockTransport(handler)
    ) as client:
        ids = await context["first_100_account_ids"](client)
        assert ids == [f"001{index:015d}" for index in range(100)]
        assert len(csv_requests) == 1
    assert any(
        request.method == "POST"
        and json.loads(request.content)["query"] == "SELECT Id FROM Account"
        for request in requests
        if "/jobs/query" in request.url.path
    )


@pytest.mark.asyncio
async def test_bulk_query_streaming_and_repeat_iteration(offline_examples):
    _, _, _, client_factory = offline_examples
    async with client_factory(login=sf_toolkit.cli_login()) as client:
        result = await select(Account).execute_bulk_async(connection=client)
        assert result.done is False
        first_iterator = aiter(result)
        first = await anext(first_iterator)
        records = await result.as_list_async()
        assert records[0] is first
        assert [record.Name for record in records] == ["Acme Corp", "Second"]
        assert result.done is True
        assert list(result) == records


@pytest.mark.asyncio
async def test_bulk_result_page_obeys_python_async_iterator_protocol(offline_examples):
    from sf_toolkit.data.bulk import ResultPage

    _, _, _, client_factory = offline_examples
    async with client_factory(login=sf_toolkit.cli_login()) as client:
        page = ResultPage(
            connection=client.connection_name,
            sobject_type=Account,
            url=httpx.URL("/services/data/v66.0/jobs/query/750000000000001AAA/results"),
        )
        records = [record async for record in page]
        assert [record.Name for record in records] == ["Acme Corp"]
