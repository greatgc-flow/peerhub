"""Default tests are hermetic; live provider access requires an explicit marker."""
import itertools
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Mapping, cast
from uuid import uuid4

import pytest
from xdist import is_xdist_worker

from peerhub.core import load_limits
from peerhub.extensions.adapters.cli_runtime import PEER_ENV
from peerhub.extensions.adapters.registry import SPECS

_CHECKOUT = Path(__file__).resolve().parents[1]
_SCRATCH_ENV = "PEERHUB_TEST_SCRATCH"


def _test_scratch_parent(env: Mapping[str, str]) -> tuple[Path | None, str | None]:
    value = env.get(_SCRATCH_ENV)
    if not value:
        return None, "scratch_unset"
    spec = SPECS.get(env.get(PEER_ENV, ""))
    if spec is None or spec.workspace_access != "write" or spec.read_only_isolation != "os_sandbox":
        return None, "scratch_inapplicable"

    parent = Path(value)
    if not parent.is_absolute() or ".." in parent.parts:
        return None, "scratch_invalid"
    try:
        # Inspect the original components before resolve() can hide a junction or symlink.
        for component in (*reversed(parent.parents), parent):
            info = component.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return None, "scratch_reparse"
            if not stat.S_ISDIR(info.st_mode):
                return None, "scratch_invalid"
        parent = parent.resolve(strict=True)
    except FileNotFoundError:
        return None, "scratch_missing"
    except (OSError, ValueError):
        return None, "scratch_invalid"
    if parent.is_relative_to(_CHECKOUT):
        return None, "scratch_in_repo"
    return parent, None


def _make_scratch_child(parent: Path, request: pytest.FixtureRequest) -> Path:
    child = parent / f"peerhub-test-{uuid4().hex}"
    # The grant comes from the caller. A plain mkdir inherits the parent's ACL.
    os.mkdir(child)
    request.addfinalizer(lambda: shutil.rmtree(child))
    return child


@pytest.fixture
def _scratch_test_path(request: pytest.FixtureRequest) -> Path | None:
    if request.node.get_closest_marker("native_tmp_path") is not None:
        return None
    parent, _ = _test_scratch_parent(os.environ)
    return None if parent is None else _make_scratch_child(parent, request)


def _test_tmp_path(request: pytest.FixtureRequest, scratch: Path | None) -> Path:
    if scratch is not None:
        return scratch
    return cast(Path, request.getfixturevalue("tmp_path"))


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest, _scratch_test_path: Path | None) -> Path:
    return _test_tmp_path(request, _scratch_test_path)


def _make_fixture_temp_dir(request: pytest.FixtureRequest, name: str) -> Path:
    scratch: Path | None = request.getfixturevalue("_scratch_test_path")
    if scratch is not None:
        child = scratch / name
        os.mkdir(child)
        return child
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    return factory.mktemp(name)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_home: use the native provider's home during an opt-in local live test")
    config.addinivalue_line("markers", "native_tmp_path: use pytest's native temporary directory behavior")


def pytest_collection_modifyitems(session: pytest.Session, items: list[pytest.Item]) -> None:
    if os.environ.get("PEERHUB_CI_SERIAL_TIMING") != "1":
        return
    if not (is_xdist_worker(session) or os.environ.get("PEERHUB_SHARD_INDEX") or os.environ.get("PEERHUB_CI_EXCLUDE_SERIAL_TIMING") == "1"):
        return
    timing = [item for item in items if item.get_closest_marker("serial_timing") is not None]
    if timing:
        deferred = set(timing)
        items[:] = [item for item in items if item not in deferred]
        session.config.hook.pytest_deselected(items=timing)


@pytest.fixture(autouse=True)
def _quiet_machine_resources(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if any(request.node.get_closest_marker(mark) for mark in ("real_resources", "live", "canary")):
        return
    sample = load_limits.ResourceSample(16 * 1024**3, 10.0, 8)
    monkeypatch.setattr(load_limits, "read_resources", lambda: sample)


@pytest.fixture(autouse=True)
def _isolate_probe_cache(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each test its own cache directory on first access."""
    from peerhub.extensions.adapters import common

    cache_path = common.probe_cache_path
    root: Path | None = None

    def isolated_cache_path(namespace: str, identity: common.CommandIdentity, env: Mapping[str, str]) -> Path:
        nonlocal root
        if root is None:
            root = _make_fixture_temp_dir(request, "provider-probes")
        return cache_path(namespace, identity, {**env, "PEERHUB_CONFIG_HOME": str(root)})

    monkeypatch.setattr(common, "probe_cache_path", isolated_cache_path)


@pytest.fixture(autouse=True)
def _no_real_peer_binaries_by_default(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if any(request.node.get_closest_marker(m) for m in ("slow", "e2e", "live", "canary")):
        return
    monkeypatch.setattr("peerhub.extensions.quota_probes.common.which", lambda name: None)


@pytest.fixture(autouse=True)
def _fake_instruction_app_server(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if any(request.node.get_closest_marker(mark) for mark in ("live", "canary")):
        return

    def unavailable(*args: object) -> None:
        raise OSError("No Codex app-server fixture configured")

    monkeypatch.setattr("peerhub.extensions.diag_instructions._spawn_cx", unavailable)


@pytest.fixture(autouse=True)
def _isolate_env_db(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PEERHUB_DB", raising=False)


_CONFIG_HOMES = itertools.count()


@pytest.fixture(autouse=True)
def _isolate_config_home(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests that write to their home must declare a real pytest temporary fixture."""
    real_home = (
        request.node.get_closest_marker("real_home") is not None
        and os.environ.get("PEERHUB_LIVE") == "1"
        and not os.environ.get("CI")
    )
    if real_home and any(request.node.get_closest_marker(mark) for mark in ("live", "canary")):
        return
    scratch = request.getfixturevalue("_scratch_test_path") if "tmp_path" in request.fixturenames else None
    if scratch is not None:
        home = scratch / "config-home"
    elif any(name in request.fixturenames for name in ("tmp_path", "tmp_path_factory", "tmpdir_factory")):
        factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
        home = factory.getbasetemp() / f"config-home-{next(_CONFIG_HOMES)}"
    else:
        root = Path(tempfile.gettempdir())
        while True:
            home = root / f"peerhub-absent-{os.getpid()}-{next(_CONFIG_HOMES)}"
            try:
                os.lstat(home)
            except FileNotFoundError:
                break

        def check_home_absent() -> None:
            try:
                os.lstat(home)
            except FileNotFoundError:
                return
            pytest.fail(f"Test created {home}; declare a temporary fixture")

        request.addfinalizer(check_home_absent)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))
    if not real_home:
        for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
            monkeypatch.setenv(name, str(home))


@pytest.fixture(autouse=True)
def _isolate_lead_dirs(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads a real Claude config folder: the lead reader sees one empty temporary folder (#376 test 18).
    The folder is made on first use, so tests that never read leads create no temporary folder."""
    made: list[str] = []

    def empty_lead_dirs(env: object) -> list[str]:
        if not made:
            made.append(str(_make_fixture_temp_dir(request, "lead-dirs")))
        return list(made)

    monkeypatch.setattr("peerhub.extensions.lead_sessions.lead_dirs", empty_lead_dirs)


@pytest.fixture(autouse=True)
def _record_catalog_ids(request: pytest.FixtureRequest, record_property: Callable[[str, object], None]) -> None:
    for marker in request.node.iter_markers("catalog_id"):
        record_property("catalog_id", marker.args[0])
