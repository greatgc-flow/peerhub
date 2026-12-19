"""Default tests are hermetic; live provider access requires an explicit marker."""
import itertools
import os
import re
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Mapping
from uuid import uuid4

import pytest
from xdist import is_xdist_worker

from peerhub.core import load_limits
from peerhub.extensions.adapters.cli_runtime import PEER_ENV
from peerhub.extensions.adapters.registry import SPECS

_CHECKOUT = Path(__file__).resolve().parents[1]
_SCRATCH_ENV = "PEERHUB_TEST_SCRATCH"


def _is_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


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
            if _is_reparse(info):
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


def _remove_scratch_child(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if _is_reparse(info):
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_DIRECTORY:
            path.rmdir()
        else:
            path.unlink()
        return
    if stat.S_ISDIR(info.st_mode):
        for entry in path.iterdir():
            _remove_scratch_child(entry)
        path.rmdir()
    else:
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
            path.chmod(info.st_mode | stat.S_IWRITE)
        path.unlink()


def _make_scratch_child(
    parent: Path, request: pytest.FixtureRequest, name: str = "test", *, create: bool = True,
) -> Path:
    child = parent / f"peerhub-{name}-{uuid4().hex}"
    if create:
        # A plain mkdir inherits the granted parent's ACL.
        os.mkdir(child)
    else:
        # Config-home tests expect an absent path until they write to it.
        try:
            child.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(child)
    request.addfinalizer(lambda: _leave_and_remove_scratch_child(child))
    return child


def _leave_and_remove_scratch_child(child: Path) -> None:
    # #759: a test's monkeypatch.chdir may still hold the cwd inside the child when this finalizer runs first;
    # Windows refuses to remove a process's working directory (WinError 32), so step out before removing.
    try:
        inside = Path.cwd().resolve().is_relative_to(child.resolve())
    except OSError:
        inside = False
    if inside:
        os.chdir(child.parent)
    _remove_scratch_child(child)


@pytest.fixture
def _scratch_parent(request: pytest.FixtureRequest) -> Path | None:
    if request.node.get_closest_marker("native_tmp_path") is not None:
        return None
    parent, _ = _test_scratch_parent(os.environ)
    return parent


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest, _scratch_parent: Path | None) -> Path:
    if _scratch_parent is not None:
        return _make_scratch_child(_scratch_parent, request)
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    name = re.sub(r"\W", "_", request.node.name)[:30]
    return factory.mktemp(name)


def _make_fixture_temp_dir(request: pytest.FixtureRequest, name: str) -> Path:
    parent: Path | None = request.getfixturevalue("_scratch_parent")
    if parent is not None:
        return _make_scratch_child(parent, request, name)
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    return factory.mktemp(name)


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_home: use the native provider's home during an opt-in local live test")
    config.addinivalue_line("markers", "native_tmp_path: use pytest's native temporary directory behavior")
    parent, _ = _test_scratch_parent(os.environ)
    if parent is None:
        return

    child = parent / f"peerhub-pytest-{uuid4().hex}"
    os.mkdir(child)
    config.add_cleanup(lambda: _remove_scratch_child(child))
    basetemp = child / "basetemp"
    os.mkdir(basetemp)
    # Cache the inherited-ACL directory so pytest does not recreate it with mode 0o700.
    config._tmp_path_factory._basetemp = basetemp  # pyright: ignore[reportPrivateUsage]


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
def _patient_reaper_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loaded host can be slow to start the reaper helper; only tests of the wait itself should see its real bound (#1241)."""
    from peerhub.extensions import bridge_ledger

    monkeypatch.setattr(bridge_ledger, "_REAPER_READY_SECONDS", 120.0)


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
def _no_host_codex_rules(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the host's Codex execpolicy rules out of the cx pre-launch guard."""
    if any(request.node.get_closest_marker(mark) for mark in ("live", "canary")):
        return
    monkeypatch.setenv("CODEX_HOME", str(Path(tempfile.gettempdir()) / "peerhub-tests-no-codex-home"))


@pytest.fixture(autouse=True)
def _fake_cx_sandbox_enters_the_workspace(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-cx-workspace-cwd: fake CLIs cannot answer the Windows sandbox cwd probe, so it reports the workspace;
    tests of the probe itself carry `real_cx_cwd`."""
    if any(request.node.get_closest_marker(mark) for mark in ("live", "canary", "real_cx_cwd")):
        return
    monkeypatch.setattr("peerhub.extensions.adapters.cx._sandbox_cwd", lambda base, workspace, *args: workspace)


@pytest.fixture(autouse=True)
def _fake_cli_supports_the_cc_gate(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """#676: a cc launch with the Bash gate checks for Claude Code 2.1.295+ (hook onFailure). Fake CLIs report a
    supported version; tests of the check itself patch `_settings_cli_version` again."""
    if any(request.node.get_closest_marker(mark) for mark in ("live", "canary", "real_cli_version")):
        return
    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget

    monkeypatch.setattr(CliRuntimeTarget, "_settings_cli_version", lambda self, base, env, san: "2.1.346")


@pytest.fixture(autouse=True)
def _isolate_env_db(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PEERHUB_DB", raising=False)


_DISCOVERY_SUFFIXES = ((".peerhub", "core.db"), (".peerhub", "config", "models.toml"))


def bound_discovery_root(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bound upward store and workspace-config discovery to `root`."""
    resolved_root = root.resolve()
    orig_is_file = Path.is_file

    def bounded_is_file(self: Path) -> bool:
        parts = self.parts
        if any(parts[-len(suffix):] == suffix for suffix in _DISCOVERY_SUFFIXES):
            try:
                if not self.resolve().is_relative_to(resolved_root):
                    return False
            except OSError:
                return False
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", bounded_is_file)


@pytest.fixture
def bound_discovery_to_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep upward store/config discovery inside tmp_path so ancestor .peerhub files cannot leak in."""
    bound_discovery_root(tmp_path, monkeypatch)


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
    parent: Path | None = request.getfixturevalue("_scratch_parent") if "tmp_path" in request.fixturenames else None
    if parent is not None:
        home = _make_scratch_child(parent, request, "config-home", create=False)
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
    """No test reads a real Claude config folder: the lead reader sees one temporary folder with an empty sessions
    folder (#376 test 18, #948). The folder is made on first use, so tests that never read leads create none."""
    made: list[str] = []

    def empty_lead_dirs(env: object, registered: object = ()) -> list[str]:
        if not made:
            folder = _make_fixture_temp_dir(request, "lead-dirs")
            os.makedirs(os.path.join(folder, "sessions"), exist_ok=True)
            made.append(str(folder))
        return list(made)

    monkeypatch.setattr("peerhub.extensions.lead_sessions.lead_dirs", empty_lead_dirs)
    # No CLI run registers a Claude folder in the config home (#1056); registry tests bind the real function first.
    monkeypatch.setattr("peerhub.extensions.lead_registry.record", lambda env, **kw: False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)  # CLI subprocesses fall back to ~/.claude under the test home


@pytest.fixture(autouse=True)
def _record_catalog_ids(request: pytest.FixtureRequest, record_property: Callable[[str, object], None]) -> None:
    for marker in request.node.iter_markers("catalog_id"):
        record_property("catalog_id", marker.args[0])
