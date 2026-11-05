import json
import subprocess
import traceback
from types import SimpleNamespace
from unittest.mock import Mock

from lxml import etree
import httpx
import pytest
import pytest_asyncio

from sf_toolkit import AsyncSalesforceClient, SalesforceClient

from tests.scratch_org_support import (
    API_VERSION,
    META,
    METADATA_RECORD,
    SalesforceCLI,
    ScratchOrg,
    ScratchOrgError,
    prepare_project,
    provision_scratch_org,
    resolve_dev_hub,
    scratch_org_login,
)

ORG_ID = "00D000000000001AAA"
USERNAME = "scratch-test@example.com"


@pytest.mark.parametrize("phase", ["identity", "delete"])
def test_cleanup_failure_preserves_sanitized_seed_error(phase):
    responses = [
        {"orgId": ORG_ID, "username": USERNAME},
        {"id": ORG_ID},
        ScratchOrgError("safe seed deployment failure"),
        ScratchOrgError("synthetic-secret-cleanup-diagnostic")
        if phase == "identity"
        else {"id": ORG_ID},
    ]
    if phase == "delete":
        responses.append(ScratchOrgError("synthetic-secret-cleanup-diagnostic"))
    cli = fake_cli(*responses)
    with pytest.raises(ScratchOrgError) as exc:
        with provision_scratch_org(cli, "hub"):
            pytest.fail("must not yield")
    rendered = "".join(traceback.format_exception(exc.value))
    assert "Earlier sanitized setup error: safe seed deployment failure" in rendered
    assert "synthetic-secret-cleanup-diagnostic" not in rendered


def test_cleanup_does_not_include_unsanitized_test_exception():
    cli = fake_cli(
        {"orgId": ORG_ID, "username": USERNAME},
        {"id": ORG_ID},
        {},
        ScratchOrgError("identity unavailable"),
    )
    with pytest.raises(ScratchOrgError) as exc:
        with provision_scratch_org(cli, "hub"):
            raise RuntimeError("synthetic-secret-test-diagnostic")
    assert "synthetic-secret-test-diagnostic" not in "".join(
        traceback.format_exception(exc.value)
    )


def fake_cli(*results):
    return SimpleNamespace(run=Mock(side_effect=results))


def login_details(**overrides):
    return {
        "id": ORG_ID,
        "status": "Active",
        "instanceUrl": "https://scratch.example",
        "accessToken": "synthetic-session",
        **overrides,
    }


@pytest_asyncio.fixture(params=[SalesforceClient, AsyncSalesforceClient])
async def scratch_login_client(request):
    clients = []

    def make(cli):
        sent = []

        def handler(req):
            sent.append(req)
            return httpx.Response(200, json={})

        org = ScratchOrg("sf-toolkit-test-synthetic", USERNAME, ORG_ID, cli)
        client = request.param(
            login=scratch_org_login(org),
            api_version=API_VERSION,
            transport=httpx.MockTransport(handler),
        )
        clients.append(client)
        return client, sent

    yield make
    for client in clients:
        if isinstance(client, AsyncSalesforceClient):
            await client.aclose()
        else:
            client.close()


async def authenticate(client):
    response = client.request("GET", "/local-check")
    return await response if isinstance(client, AsyncSalesforceClient) else response


@pytest.mark.asyncio
@pytest.mark.parametrize("redacted", [False, True])
async def test_scratch_login_uses_sanitized_cli_and_explicit_target(
    scratch_login_client, redacted
):
    details = login_details()
    if redacted:
        details["accessToken"] = "[REDACTED] use show-access-token"
    cli = fake_cli(details, {"accessToken": "synthetic-session"})
    client, sent = scratch_login_client(cli)
    cli.run.assert_not_called()
    assert (await authenticate(client)).status_code == 200
    assert len(sent) == 1
    assert sent[0].url.host == "scratch.example"
    assert sent[0].headers["Authorization"] == "Bearer synthetic-session"
    expected = [("org", "display", "--target-org", USERNAME)]
    if redacted:
        expected.append(
            ("org", "auth", "show-access-token", "-p", "--target-org", USERNAME)
        )
    assert [call.args for call in cli.run.call_args_list] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["display", "access-token"])
async def test_scratch_login_cli_failures_are_redacted_through_clients(
    scratch_login_client, monkeypatch, tmp_path, phase
):
    marker = "synthetic-secret-access-token"
    outputs = []
    if phase == "access-token":
        outputs.append({"status": 0, "result": login_details(accessToken="[REDACTED]")})
    outputs.append({"status": 1, "name": "AuthError", "message": marker})
    run = Mock(
        side_effect=[
            SimpleNamespace(
                returncode=output["status"],
                stdout=json.dumps(output),
                stderr=marker,
            )
            for output in outputs
        ]
    )
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("tests.scratch_org_support.os.environ", {})
    client, sent = scratch_login_client(SalesforceCLI("/fake/sf", tmp_path))
    with pytest.raises(ScratchOrgError, match="output omitted") as exc:
        await authenticate(client)
    assert marker not in "".join(traceback.format_exception(exc.value))
    assert sent == []
    assert run.call_count == len(outputs)
    for call in run.call_args_list:
        args = call.args[0]
        assert args[args.index("--target-org") + 1] == USERNAME
        assert args[-1] == "--json"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "details",
    [
        None,
        {"id": "00D000000000002AAA"},
        login_details(status="synthetic-secret"),
        login_details(instanceUrl="https://synthetic-secret@scratch.example"),
        login_details(instanceUrl="http://scratch.example"),
        login_details(instanceUrl="https://scratch.example:synthetic-secret"),
        login_details(accessToken=None),
        login_details(accessToken=""),
        login_details(accessToken="synthetic-secret\n"),
        login_details(accessToken="synthetic-secret-\u00e9"),
    ],
)
async def test_scratch_login_rejects_invalid_details_without_transport(
    scratch_login_client, details
):
    client, sent = scratch_login_client(fake_cli(details))
    with pytest.raises(ScratchOrgError) as exc:
        await authenticate(client)
    assert "synthetic-secret" not in "".join(traceback.format_exception(exc.value))
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("revealed", [None, {}, {"accessToken": "[REDACTED]"}])
async def test_scratch_login_rejects_invalid_revealed_token(
    scratch_login_client, revealed
):
    client, sent = scratch_login_client(
        fake_cli(login_details(accessToken="[REDACTED]"), revealed)
    )
    with pytest.raises(ScratchOrgError, match="did not return an access token"):
        await authenticate(client)
    assert sent == []


def test_scratch_session_uses_explicit_targets_and_one_day_expiration():
    cli = fake_cli(
        {"orgId": ORG_ID, "username": USERNAME},
        {"id": ORG_ID},
        {},
        {"id": ORG_ID[:15]},
        {},
    )
    with provision_scratch_org(cli, "authenticated-hub") as org:
        assert org.org_id == ORG_ID
        assert org.username == USERNAME
        assert org.alias.startswith("sf-toolkit-test-")
    create, display, deploy, teardown_display, delete = [
        call.args for call in cli.run.call_args_list
    ]
    assert create[:3] == ("org", "create", "scratch")
    assert create[create.index("--target-dev-hub") + 1] == "authenticated-hub"
    assert create[create.index("--duration-days") + 1] == "1"
    assert "--set-default" not in create
    assert display == ("org", "display", "--target-org", USERNAME)
    assert teardown_display == display
    assert deploy[deploy.index("--target-org") + 1] == USERNAME
    assert deploy[deploy.index("--api-version") + 1] == f"{API_VERSION}.0"
    assert delete == (
        "org",
        "delete",
        "scratch",
        "--target-org",
        USERNAME,
        "--no-prompt",
    )


@pytest.mark.parametrize("phase", ["deployment", "test"])
def test_cleanup_after_setup_or_test_failure(phase):
    cli = fake_cli(
        {"orgId": ORG_ID, "username": USERNAME},
        {"id": ORG_ID},
        ScratchOrgError("deployment failed") if phase == "deployment" else {},
        {"id": ORG_ID},
        {},
    )
    with pytest.raises(RuntimeError, match=f"{phase} failed"):
        with provision_scratch_org(cli, "hub"):
            raise RuntimeError("test failed")
    assert cli.run.call_args.args == (
        "org",
        "delete",
        "scratch",
        "--target-org",
        USERNAME,
        "--no-prompt",
    )


@pytest.mark.parametrize(
    "details",
    [
        {"id": "00D000000000002AAA"},
        {"id": ORG_ID[:15] + "invalid"},
        {},
        ScratchOrgError("secret CLI output"),
    ],
)
def test_seed_deployment_refused_if_identity_changes(details):
    cli = fake_cli({"orgId": ORG_ID, "username": USERNAME}, details)
    with pytest.warns(RuntimeWarning, match="identity was not verified") as notices:
        with pytest.raises(ScratchOrgError):
            with provision_scratch_org(cli, "hub"):
                pytest.fail("must not yield")
    assert all(
        call.args[:2] not in {("project", "deploy"), ("org", "delete")}
        for call in cli.run.call_args_list
    )
    assert "Inspect sf org list" in str(notices[0].message)
    assert USERNAME not in str(notices[0].message)
    assert "secret CLI output" not in str(notices[0].message)


def test_ambiguous_creation_requires_manual_identity_verification():
    cli = fake_cli(ScratchOrgError("create timeout"))
    with pytest.warns(RuntimeWarning, match="pending creation"):
        with pytest.raises(ScratchOrgError, match="timeout"):
            with provision_scratch_org(cli, "hub"):
                pytest.fail("must not yield")
    cli.run.assert_called_once()
    assert cli.run.call_args.args[:3] == ("org", "create", "scratch")


@pytest.mark.parametrize(
    "result",
    [None, {}, {"orgId": ORG_ID}, {"orgId": "invalid", "username": USERNAME}],
)
def test_unverified_creation_never_deletes(result):
    cli = fake_cli(result)
    with pytest.warns(RuntimeWarning, match="identity was not verified"):
        with pytest.raises(ScratchOrgError, match="creation did not return"):
            with provision_scratch_org(cli, "hub"):
                pytest.fail("must not yield")
    cli.run.assert_called_once()


@pytest.mark.parametrize(
    "details",
    [
        {"id": "00D000000000002AAA"},
        {"id": ORG_ID[:15] + "invalid"},
        {},
        ScratchOrgError("secret CLI output"),
    ],
)
def test_cleanup_refused_if_identity_drifts_or_cannot_be_verified(details):
    cli = fake_cli({"orgId": ORG_ID, "username": USERNAME}, {"id": ORG_ID}, {}, details)
    with pytest.raises(ScratchOrgError, match="Refusing scratch-org deletion") as exc:
        with provision_scratch_org(cli, "hub"):
            pass
    assert cli.run.call_args.args == ("org", "display", "--target-org", USERNAME)
    assert all(call.args[:2] != ("org", "delete") for call in cli.run.call_args_list)
    assert "Inspect sf org list" in str(exc.value)
    assert "expires in one day" in str(exc.value)
    assert "secret CLI output" not in str(exc.value)
    assert USERNAME not in str(exc.value)


def test_failed_cleanup_is_not_silently_ignored():
    cli = fake_cli(
        {"orgId": ORG_ID, "username": USERNAME},
        {"id": ORG_ID},
        {},
        {"id": ORG_ID},
        ScratchOrgError("secret CLI output"),
    )
    with pytest.raises(
        ScratchOrgError, match="Could not confirm scratch-org deletion"
    ) as exc:
        with provision_scratch_org(cli, "hub"):
            pass
    assert "secret CLI output" not in str(exc.value)


def test_dev_hub_resolution_never_uses_default_target_org():
    cli = fake_cli()
    assert resolve_dev_hub(cli, "explicit-hub") == "explicit-hub"
    cli.run.assert_not_called()
    cli = fake_cli([{"key": "target-dev-hub", "value": "configured-hub"}])
    assert resolve_dev_hub(cli, None) == "configured-hub"
    cli = fake_cli(
        [],
        {
            "nonScratchOrgs": [
                {
                    "alias": "ordinary-default",
                    "isDevHub": False,
                    "connectedStatus": "Connected",
                },
                {"alias": "only-hub", "isDevHub": True, "connectedStatus": "Connected"},
            ]
        },
    )
    assert resolve_dev_hub(cli, None) == "only-hub"


@pytest.mark.parametrize("count", [0, 2])
def test_ambiguous_dev_hubs_require_explicit_selection(count):
    cli = fake_cli(
        [],
        {
            "nonScratchOrgs": [{"isDevHub": True, "connectedStatus": "Connected"}]
            * count
        },
    )
    with pytest.raises(ScratchOrgError, match="--dev-hub"):
        resolve_dev_hub(cli, None)


@pytest.mark.parametrize(
    "stdout",
    [
        "secret-access-token",
        json.dumps({"status": 1, "name": "CLIError", "message": "secret-access-token"}),
    ],
)
def test_cli_errors_do_not_dump_output(monkeypatch, tmp_path, stdout):
    run = Mock(
        return_value=SimpleNamespace(
            returncode=1, stdout=stdout, stderr="secret-access-token"
        )
    )
    monkeypatch.setattr(subprocess, "run", run)
    cli = SalesforceCLI("/fake/sf", tmp_path)
    with pytest.raises(ScratchOrgError) as exc:
        cli.run("org", "list")
    assert "secret-access-token" not in str(exc.value)
    assert run.call_args.args[0] == ["/fake/sf", "org", "list", "--json"]
    assert run.call_args.kwargs["stdin"] == subprocess.DEVNULL


def test_temporary_seed_project_is_valid(tmp_path):
    prepare_project(tmp_path)
    project = json.loads((tmp_path / "sfdx-project.json").read_text())
    assert project["sourceApiVersion"] == f"{API_VERSION}.0"
    paths = list(tmp_path.rglob("*.xml"))
    assert len(paths) == 5
    for path in paths:
        assert etree.parse(str(path)).getroot().tag.startswith(f"{{{META}}}")
    assert (
        tmp_path
        / f"force-app/main/default/customMetadata/{METADATA_RECORD}.md-meta.xml"
    ).exists()
