import os
from shutil import which
from uuid import uuid4

import pytest
import pytest_asyncio

from sf_toolkit import AsyncSalesforceClient, SalesforceClient
from sf_toolkit.auth import cli_login
from tests.scratch_org_support import (
    API_VERSION,
    SalesforceCLI,
    prepare_project,
    provision_scratch_org,
    resolve_dev_hub,
)


@pytest.fixture(scope="session")
def scratch_org(pytestconfig, tmp_path_factory):
    if not pytestconfig.getoption("--scratch-org"):
        pytest.skip(
            "Pass --scratch-org and --with-integration to create a disposable live org"
        )
    if os.environ.get("PYTEST_XDIST_WORKER"):
        pytest.fail(
            "Run scratch-org tests without xdist; parallel workers consume extra scratch-org quota"
        )
    executable = which("sf")
    if not executable:
        pytest.fail("Salesforce CLI (sf) is required for scratch-org tests")
    project = tmp_path_factory.mktemp("sf-toolkit-scratch")
    prepare_project(project)
    cli = SalesforceCLI(executable, project)
    hub = resolve_dev_hub(cli, pytestconfig.getoption("--dev-hub"))
    with provision_scratch_org(cli, hub) as org:
        yield org


@pytest_asyncio.fixture(params=[SalesforceClient, AsyncSalesforceClient])
async def scratch_client(request, scratch_org):
    client = request.param(
        login=cli_login(scratch_org.username, scratch_org.cli.executable),
        api_version=API_VERSION,
        max_retries=0,
        timeout=60,
        connection_name=f"scratch-test-{uuid4().hex}",
    )
    if isinstance(client, AsyncSalesforceClient):
        async with client:
            if client._userinfo.organization_id[:15] != scratch_org.org_id[:15]:
                pytest.fail(
                    "Refusing test writes: authenticated org differs from the newly created scratch org"
                )
            yield client
    else:
        with client:
            if client._userinfo.organization_id[:15] != scratch_org.org_id[:15]:
                pytest.fail(
                    "Refusing test writes: authenticated org differs from the newly created scratch org"
                )
            yield client
