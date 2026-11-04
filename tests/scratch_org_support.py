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
from uuid import uuid4
import warnings

API_VERSION = 66
METADATA_TYPE = "Toolkit_Setting__mdt"
METADATA_RECORD = "Toolkit_Setting.LiveCheck"
APEX_CLASSES = {False: "ToolkitScratchSync", True: "ToolkitScratchAsync"}
META = "http://soap.sforce.com/2006/04/metadata"


class ScratchOrgError(RuntimeError):
    """Credential-safe provisioning/deletion failure."""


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


@contextmanager
def provision_scratch_org(cli: SalesforceCLI, dev_hub: str):
    alias = f"sf-toolkit-test-{uuid4().hex[:12]}"
    created = False
    target = alias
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
        created = True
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
        details = cli.run("org", "display", "--target-org", target)
        actual_id = (
            details.get("id", details.get("orgId"))
            if isinstance(details, dict)
            else None
        )
        if not isinstance(actual_id, str) or actual_id[:15] != org_id[:15]:
            raise ScratchOrgError(
                "Refusing seed deployment: scratch-org identity does not match creation"
            )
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
        # Also attempt cleanup after an ambiguous create timeout/failure: only
        # this unique generated alias is ever targeted, never a default org.
        try:
            cli.run("org", "delete", "scratch", "--target-org", target, "--no-prompt")
        except ScratchOrgError:
            message = (
                f"Could not confirm scratch-org deletion for generated alias {alias}. "
                "Inspect sf org list and delete only that test scratch org; it expires in one day. "
                "An interrupted/pending creation may need sf org resume scratch first."
            )
            if created:
                raise ScratchOrgError(message) from None
            warnings.warn(message, RuntimeWarning, stacklevel=2)
