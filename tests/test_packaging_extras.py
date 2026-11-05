"""Guard the JWT extra in lock-marker selection, not only wheel metadata."""

from pathlib import Path
import tomllib

from packaging.markers import Marker
import pytest

ROOT = Path(__file__).resolve().parents[1]
CRYPTO_STACK = {"cryptography", "bcrypt", "cffi", "pycparser"}


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_main_lock_markers_exclude_crypto_without_jwt(platform):
    packages = tomllib.loads((ROOT / "poetry.lock").read_text())["package"]
    for package in packages:
        if package["name"] not in CRYPTO_STACK or "main" not in package["groups"]:
            continue
        markers = package.get("markers", "")
        if isinstance(markers, dict):
            markers = markers.get("main", "")
        assert markers, f"{package['name']} is unconditional in the main lock group"
        assert not Marker(markers).evaluate({"extra": "", "sys_platform": platform}), (
            package["name"]
        )


@pytest.mark.parametrize(
    "groups,extras,expected",
    [
        ({"main"}, set(), set()),
        ({"main"}, {"jwt"}, CRYPTO_STACK),
        ({"main", "dev"}, {"jwt"}, CRYPTO_STACK),
    ],
)
def test_poetry_no_reresolve_installation_plan(groups, extras, expected):
    # Public CI installs Poetry before running pytest. Developers without the
    # build CLI still run the unconditional structural marker tests above.
    factory = pytest.importorskip("poetry.factory")
    locker_module = pytest.importorskip("poetry.packages.locker")
    transaction = pytest.importorskip("poetry.puzzle.transaction")
    env = pytest.importorskip("poetry.utils.env")
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    locker = locker_module.Locker(ROOT / "poetry.lock", data)
    root_package = factory.Factory().create_poetry(ROOT, disable_plugins=True).package
    operations = transaction.Transaction(
        [],
        locker.locked_packages(),
        root_package=root_package,
        marker_env=env.MockEnv(version_info=(3, 11, 9)).marker_env,
        groups=groups,
    ).calculate_operations(extras=extras)
    selected = {
        op.package.name
        for op in operations
        if not op.skipped and op.package.name in CRYPTO_STACK
    }
    assert selected == expected
