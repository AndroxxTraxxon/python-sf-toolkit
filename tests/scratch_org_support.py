"""Scratch-org test lifecycle. Never falls back to the default target org.

CLI output can contain credentials, including create/display results. Capture it
in memory and expose only fixed errors, command names, and generated aliases.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4
import warnings

import httpx

from sf_toolkit.auth import SalesforceLogin, SalesforceToken
from sf_toolkit.auth.origins import https_origin

API_VERSION = 66
METADATA_TYPE = "Toolkit_Setting__mdt"
METADATA_RECORD = "Toolkit_Setting.LiveCheck"
APEX_CLASSES = {False: "ToolkitScratchSync", True: "ToolkitScratchAsync"}
META = "http://soap.sforce.com/2006/04/metadata"


class ScratchOrgError(RuntimeError):
    """Credential-safe lifecycle/authentication failure."""


@dataclass(frozen=True)
class SalesforceCLI:
    executable: str
    project: Path

    def run(self, *args, timeout=180):
        env = {
            key: value
            for key, value in os.environ.items()
            if "color" not in key.casefold()
        }
        env.update(
            SF_AUTOUPDATE_DISABLE="true",
            SF_DISABLE_TELEMETRY="true",
            SF_USE_PROGRESS_BAR="false",
        )
        command = " ".join(args[:3])
        try:
            result = subprocess.run(
                [self.executable, *args, "--json"],
                cwd=self.project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ScratchOrgError(
                f"Salesforce CLI could not complete {command}; output omitted"
            ) from None
        try:
            output = json.loads(result.stdout)
        except ValueError:
            raise ScratchOrgError(
                f"Salesforce CLI returned invalid JSON for {command}; output omitted"
            ) from None
        if (
            not isinstance(output, dict)
            or result.returncode
            or output.get("status") != 0
        ):
            code = (
                output.get("name", "unknown") if isinstance(output, dict) else "unknown"
            )
            if not isinstance(code, str) or not re.fullmatch(
                r"[A-Za-z0-9_.-]{1,80}", code
            ):
                code = "unknown"
            raise ScratchOrgError(
                f"Salesforce CLI failed during {command} ({code}); output omitted"
            )
        return output.get("result")


def resolve_dev_hub(cli: SalesforceCLI, explicit: str | None) -> str:
    if explicit:
        return explicit
    configured = cli.run("config", "get", "target-dev-hub")
    if isinstance(configured, list):
        for entry in configured:
            if entry.get("key") == "target-dev-hub" and entry.get("value"):
                return entry["value"]
    listing = cli.run("org", "list")
    hubs = [
        org
        for org in listing.get("nonScratchOrgs", [])
        if org.get("isDevHub") and org.get("connectedStatus") == "Connected"
    ]
    if len(hubs) != 1:
        raise ScratchOrgError(
            "Specify --dev-hub: expected exactly one connected authenticated Dev Hub"
        )
    target = hubs[0].get("alias") or hubs[0].get("username")
    if not isinstance(target, str) or not target:
        raise ScratchOrgError(
            "Authenticated Dev Hub has no usable target; specify --dev-hub"
        )
    return target


def prepare_project(project: Path):
    """Create source only in pytest's temporary project, never the checkout."""

    def write(relative, content):
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    write(
        "sfdx-project.json",
        json.dumps(
            {
                "packageDirectories": [{"path": "force-app", "default": True}],
                "namespace": "",
                "sourceApiVersion": f"{API_VERSION}.0",
            }
        ),
    )
    prefix = "force-app/main/default"
    write(
        f"{prefix}/objects/{METADATA_TYPE}/{METADATA_TYPE}.object-meta.xml",
        f"""<?xml version="1.0" encoding="UTF-8"?>
<CustomObject xmlns="{META}">
    <label>Toolkit Setting</label><pluralLabel>Toolkit Settings</pluralLabel>
    <visibility>Public</visibility>
</CustomObject>""",
    )
    write(
        f"{prefix}/objects/{METADATA_TYPE}/fields/Enabled__c.field-meta.xml",
        f"""<?xml version="1.0" encoding="UTF-8"?>
<CustomField xmlns="{META}">
    <fullName>Enabled__c</fullName><defaultValue>false</defaultValue>
    <label>Enabled</label><type>Checkbox</type>
</CustomField>""",
    )
    write(
        f"{prefix}/customMetadata/{METADATA_RECORD}.md-meta.xml",
        f"""<?xml version="1.0" encoding="UTF-8"?>
<CustomMetadata xmlns="{META}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
    <label>Live Check</label><protected>false</protected>
    <values><field>Enabled__c</field><value xsi:type="xsd:boolean">true</value></values>
</CustomMetadata>""",
    )
    for name in APEX_CLASSES.values():
        write(f"{prefix}/classes/{name}.cls", f"public class {name} {{}}\n")
        write(
            f"{prefix}/classes/{name}.cls-meta.xml",
            f"""<?xml version="1.0" encoding="UTF-8"?>
<ApexClass xmlns="{META}"><apiVersion>{API_VERSION}.0</apiVersion><status>Active</status></ApexClass>""",
        )


@dataclass(frozen=True)
class ScratchOrg:
    alias: str
    username: str
    org_id: str
    cli: SalesforceCLI


def _verify_created_org(cli: SalesforceCLI, target: str, org_id: str):
    details = cli.run("org", "display", "--target-org", target)
    actual_id = (
        details.get("id", details.get("orgId")) if isinstance(details, dict) else None
    )
    if (
        not isinstance(actual_id, str)
        or not re.fullmatch(r"00D[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", actual_id)
        or actual_id[:15] != org_id[:15]
    ):
        raise ScratchOrgError("Scratch-org identity does not match creation")
    return details


def scratch_org_login(org: ScratchOrg) -> SalesforceLogin:
    """Authenticate only the created org, without exposing raw CLI failures."""

    def login():
        details = _verify_created_org(org.cli, org.username, org.org_id)
        if (
            details.get("connectedStatus") != "Connected"
            and details.get("status") != "Active"
        ):
            raise ScratchOrgError("Scratch org is not active; CLI output omitted")
        try:
            instance = httpx.URL(details.get("instanceUrl"))
            https_origin(instance)
        except (TypeError, ValueError, httpx.InvalidURL):
            raise ScratchOrgError(
                "Scratch login did not return a safe HTTPS instance; CLI output omitted"
            ) from None
        access_token = details.get("accessToken")
        if isinstance(access_token, str) and access_token.startswith("[REDACTED]"):
            result = org.cli.run(
                "org", "auth", "show-access-token", "-p", "--target-org", org.username
            )
            access_token = (
                result.get("accessToken") if isinstance(result, dict) else None
            )
        if (
            not isinstance(access_token, str)
            or not re.fullmatch(r"[!-~]+", access_token)
            or access_token.startswith("[REDACTED]")
        ):
            raise ScratchOrgError(
                "Scratch login did not return an access token; CLI output omitted"
            )
        return SalesforceToken(instance, access_token)
        yield  # SalesforceLogin is a generator, even without HTTP exchanges.

    return login


@contextmanager
def provision_scratch_org(cli: SalesforceCLI, dev_hub: str):
    alias = f"sf-toolkit-test-{uuid4().hex[:12]}"
    verified = False
    try:
        result = cli.run(
            "org",
            "create",
            "scratch",
            "--target-dev-hub",
            dev_hub,
            "--edition",
            "developer",
            "--alias",
            alias,
            "--duration-days",
            "1",
            "--no-namespace",
            "--no-track-source",
            "--wait",
            "10",
            timeout=750,
        )
        org_id = result.get("orgId") if isinstance(result, dict) else None
        if not isinstance(org_id, str) or not re.fullmatch(
            r"00D[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?", org_id
        ):
            raise ScratchOrgError("Scratch creation did not return a valid org ID")
        username = result.get("username")
        if not isinstance(username, str) or not re.fullmatch(
            r"[^@\s]+@[^@\s]+", username
        ):
            raise ScratchOrgError("Scratch creation did not return a valid username")
        target = username
        # Resolve the created username, not mutable aliases/defaults, and check
        # identity before even the seed deployment is allowed to write.
        _verify_created_org(cli, target, org_id)
        verified = True
        cli.run(
            "project",
            "deploy",
            "start",
            "--target-org",
            target,
            "--source-dir",
            "force-app",
            "--test-level",
            "NoTestRun",
            "--api-version",
            f"{API_VERSION}.0",
            "--wait",
            "10",
            timeout=750,
        )
        yield ScratchOrg(alias, username, org_id, cli)
    finally:
        primary_error = sys.exception()
        guidance = (
            f"Generated alias: {alias}. Inspect sf org list and independently verify "
            "the created test scratch org's identity before manual deletion; it expires in one day. "
            "An interrupted/pending creation may need sf org resume scratch first."
        )
        if not verified:
            # A unique alias alone is not proof of identity, especially after an
            # ambiguous creation failure. Preserve the setup error; never delete.
            warnings.warn(
                "Skipping automatic scratch-org deletion: created-org identity was not verified. "
                + guidance,
                RuntimeWarning,
                stacklevel=2,
            )
        else:
            # Even a username can resolve differently by teardown. Recheck the
            # creation ID immediately before permitting the destructive command.
            try:
                _verify_created_org(cli, target, org_id)
            except ScratchOrgError:
                error = ScratchOrgError(
                    "Refusing scratch-org deletion: created-org identity could not be verified. "
                    + guidance
                )
                if isinstance(primary_error, ScratchOrgError):
                    error.add_note(f"Earlier sanitized setup error: {primary_error}")
                raise error from None
            try:
                cli.run(
                    "org", "delete", "scratch", "--target-org", target, "--no-prompt"
                )
            except ScratchOrgError:
                error = ScratchOrgError(
                    "Could not confirm scratch-org deletion. " + guidance
                )
                if isinstance(primary_error, ScratchOrgError):
                    error.add_note(f"Earlier sanitized setup error: {primary_error}")
                raise error from None
