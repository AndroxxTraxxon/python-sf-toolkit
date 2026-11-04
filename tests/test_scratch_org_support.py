import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

from lxml import etree
import pytest

from tests.scratch_org_support import (
    API_VERSION,
    META,
    METADATA_RECORD,
    SalesforceCLI,
    ScratchOrgError,
    prepare_project,
    provision_scratch_org,
    resolve_dev_hub,
)

ORG_ID = "00D000000000001AAA"
USERNAME = "scratch-test@example.com"


def fake_cli(*results):
    return SimpleNamespace(run=Mock(side_effect=results))


def test_scratch_session_uses_explicit_targets_and_one_day_expiration():
    cli = fake_cli({"orgId": ORG_ID, "username": USERNAME}, {"id": ORG_ID}, {}, {})
    with provision_scratch_org(cli, "authenticated-hub") as org:
        assert org.org_id == ORG_ID
        assert org.username == USERNAME
        assert org.alias.startswith("sf-toolkit-test-")
    create, display, deploy, delete = [call.args for call in cli.run.call_args_list]
    assert create[:3] == ("org", "create", "scratch")
    assert create[create.index("--target-dev-hub") + 1] == "authenticated-hub"
    assert create[create.index("--duration-days") + 1] == "1"
    assert "--set-default" not in create
    assert display == ("org", "display", "--target-org", USERNAME)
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
        {},
    )
    with pytest.raises(RuntimeError):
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


def test_seed_deployment_refused_if_identity_changes():
    cli = fake_cli(
        {"orgId": ORG_ID, "username": USERNAME}, {"id": "00D000000000002AAA"}, {}
    )
    with pytest.raises(ScratchOrgError, match="identity"):
        with provision_scratch_org(cli, "hub"):
            pytest.fail("must not yield")
    assert all(
        call.args[:2] != ("project", "deploy") for call in cli.run.call_args_list
    )
    assert cli.run.call_args.args[:3] == ("org", "delete", "scratch")


def test_ambiguous_creation_attempts_only_generated_alias_cleanup():
    cli = fake_cli(
        ScratchOrgError("create timeout"), ScratchOrgError("alias not found")
    )
    with pytest.warns(RuntimeWarning, match="pending creation"):
        with pytest.raises(ScratchOrgError, match="timeout"):
            with provision_scratch_org(cli, "hub"):
                pytest.fail("must not yield")
    target = cli.run.call_args.args[4]
    assert target.startswith("sf-toolkit-test-")


def test_failed_cleanup_is_not_silently_ignored():
    cli = fake_cli(
        {"orgId": ORG_ID, "username": USERNAME},
        {"id": ORG_ID},
        {},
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
