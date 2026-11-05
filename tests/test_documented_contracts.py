"""Offline regressions for capabilities promised by the public guides."""

import asyncio
from datetime import datetime

import httpx
import pytest

from sf_toolkit import AsyncSalesforceClient, SObject, cli_login
from sf_toolkit.auth import SalesforceToken
from sf_toolkit.auth import cli_login as auth_cli_login
from sf_toolkit.data.fields import (
    DateTimeField,
    FieldConfigurableObject,
    MultiPicklistField,
    MultiPicklistValue,
    TextField,
)
from sf_toolkit.data.query_builder import select
from sf_toolkit.exceptions import (
    SalesforceApiError,
    SalesforceError,
    SalesforceRefusedRequest,
)
from sf_toolkit.io import fetch_list_async
from tests.userinfo_fixture import userinfo_payload


class Example(SObject, connection="documented-contracts"):
    Name = TextField()
    CreatedDate = DateTimeField()


def test_documented_import_names_preserve_existing_objects():
    assert cli_login is auth_cli_login
    assert SalesforceApiError is SalesforceError
    assert issubclass(SalesforceRefusedRequest, SalesforceApiError)


@pytest.mark.parametrize("default", [["A", "C"], "A;C", MultiPicklistValue("A;C")])
def test_multipicklist_defaults_hydrate_validate_and_do_not_share_selections(default):
    class Record(FieldConfigurableObject):
        Choices = MultiPicklistField(options=["A", "B", "C"], default=default)

    first, second = Record(), Record()
    assert isinstance(first.Choices, MultiPicklistValue)
    assert first.Choices.values == second.Choices.values == ["A", "C"]
    assert first.Choices is not second.Choices
    first.Choices.values.append("B")
    assert second.Choices.values == ["A", "C"]
    assert Record().Choices.values == ["A", "C"]
    assert Record(Choices=None).Choices is None
    assert Record(Choices="").Choices.values == []


@pytest.mark.parametrize(
    "default", [[], "", lambda: "", lambda: MultiPicklistValue("")]
)
def test_empty_and_callable_multipicklist_defaults(default):
    class Record(FieldConfigurableObject):
        Choices = MultiPicklistField(default=default)

    assert isinstance(Record().Choices, MultiPicklistValue)
    assert Record().Choices.values == []


@pytest.mark.parametrize(
    "default", [["Invalid"], "Invalid", MultiPicklistValue("Invalid")]
)
def test_invalid_multipicklist_default_selections_rejected_at_declaration(default):
    with pytest.raises(ValueError):
        MultiPicklistField(options=["A"], default=default)


@pytest.mark.parametrize("default", [[1], [None], 42, False, {}])
def test_invalid_multipicklist_default_types_rejected(default):
    with pytest.raises(TypeError):
        MultiPicklistField(default=default)


def client_for(handler):
    return AsyncSalesforceClient(
        token=SalesforceToken(httpx.URL("https://org.example"), "synthetic-token"),
        api_version=66,
        connection_name="documented-contracts",
        transport=httpx.MockTransport(handler),
    )


def bootstrap(request):
    if request.url.path == "/services/oauth2/userinfo":
        return httpx.Response(200, json=userinfo_payload())
    if request.url.path.rstrip("/") == "/services/data":
        return httpx.Response(
            200,
            json=[{"version": "66.0", "label": "Test", "url": "/services/data/v66.0"}],
        )
    return None


def query_page(names, *, done, next_url=None):
    result = {
        "totalSize": 4,
        "done": done,
        "records": [
            {"Name": name, "CreatedDate": "2026-11-05T12:34:56.000Z"} for name in names
        ],
    }
    if next_url:
        result["nextRecordsUrl"] = next_url
    return httpx.Response(200, json=result)


@pytest.mark.asyncio
async def test_implicit_async_query_iteration_follows_real_locators_and_hydrates():
    paths = []
    first_next = "/services/data/v66.0/query/provider-locator-73"
    second_next = "/services/data/v66.0/query/provider-locator-317"

    def handler(request):
        if response := bootstrap(request):
            return response
        paths.append(request.url.path)
        if request.url.path.endswith("/query/"):
            return query_page(["A", "B"], done=False, next_url=first_next)
        if request.url.path == first_next:
            # Empty intermediate pages must not terminate or break iteration.
            return query_page([], done=False, next_url=second_next)
        assert request.url.path == second_next
        return query_page(["C", "D"], done=True)

    async with client_for(handler):
        records = [record async for record in select(Example)]
        assert [record.Name for record in records] == ["A", "B", "C", "D"]
        assert all(isinstance(record.CreatedDate, datetime) for record in records)
    assert paths == ["/services/data/v66.0/query/", first_next, second_next]


@pytest.mark.asyncio
async def test_async_result_copies_share_pages_and_record_identity():
    calls = []

    async def handler(request):
        if response := bootstrap(request):
            return response
        calls.append(request.url.path)
        if request.url.path.endswith("/query/"):
            return query_page(
                ["A", "B"], done=False, next_url="/services/data/v66.0/query/locator-2"
            )
        return query_page(["C", "D"], done=True)

    async with client_for(handler):
        result = await select(Example).execute_async()

        async def collect():
            return [record async for record in result]

        first, second = await asyncio.gather(collect(), collect())
        assert [record.Name for record in first] == ["A", "B", "C", "D"]
        assert all(a is b for a, b in zip(first, second, strict=True))
        assert result.done is True
        assert list(result) == first
        assert (await result.as_list_async()).connection == "documented-contracts"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_early_async_query_break_leaves_no_read_ahead_tasks():
    calls = []

    def handler(request):
        if response := bootstrap(request):
            return response
        calls.append(request.url.path)
        return query_page(
            ["A", "B"], done=False, next_url="/services/data/v66.0/query/locator-2"
        )

    async with client_for(handler):
        result = await select(Example).execute_async()
        async for record in result:
            assert record.Name == "A"
            break
        assert result._async_tasks == []
    assert calls == ["/services/data/v66.0/query/"]


@pytest.mark.asyncio
async def test_failed_async_page_can_be_retried_without_skipping_records():
    page_calls = 0

    def handler(request):
        nonlocal page_calls
        if response := bootstrap(request):
            return response
        if request.url.path.endswith("/query/"):
            return query_page(
                ["A", "B"], done=False, next_url="/services/data/v66.0/query/locator-2"
            )
        page_calls += 1
        if page_calls == 1:
            return httpx.Response(403, json=[{"message": "Synthetic denial"}])
        return query_page(["C", "D"], done=True)

    async with client_for(handler):
        result = await select(Example).execute_async()
        iterator = aiter(result)
        assert (await anext(iterator)).Name == "A"
        assert (await anext(iterator)).Name == "B"
        with pytest.raises(SalesforceRefusedRequest):
            await anext(iterator)
        assert result._async_tasks == []
        assert (await anext(iterator)).Name == "C"
        assert (await anext(iterator)).Name == "D"
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", [False, True])
async def test_fetch_list_async_borrows_client_and_preserves_named_connection(opened):
    callbacks = []

    def handler(request):
        if response := bootstrap(request):
            return response
        if request.method == "POST":
            return httpx.Response(200, json=[{"Name": "Fetched"}])
        return httpx.Response(200, json={"still": "usable"})

    async def use(client):
        async def callback(response):
            callbacks.append(response.status_code)

        records = await fetch_list_async(
            Example,
            *("001000000000001AAA" for _ in range(2001)),
            sf_client=client,
            concurrency=2,
            on_chunk_received=callback,
        )
        assert len(records) == 2
        assert records.connection == client.connection_name
        assert callbacks == [200, 200]
        assert not client.is_closed
        assert (await client.get("/still-usable")).json() == {"still": "usable"}
        assert await fetch_list_async(Example, sf_client=client) == []

    client = client_for(handler)
    try:
        if opened:
            async with client:
                await use(client)
        else:
            await use(client)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_fetch_list_failure_does_not_close_caller_client():
    def handler(request):
        if response := bootstrap(request):
            return response
        return httpx.Response(403, json=[{"message": "Synthetic denial"}])

    async with client_for(handler) as client:
        with pytest.raises(SalesforceRefusedRequest):
            await fetch_list_async(Example, "001000000000001AAA", sf_client=client)
        assert not client.is_closed
