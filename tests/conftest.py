"""Default tests are hermetic; live provider access requires an explicit marker."""
import itertools
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Mapping

import pytest
from xdist import is_xdist_worker

from peerhub.core import load_limits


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
            factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
            root = factory.mktemp("provider-probes")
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
    """No test reads the owner's real config home (models.toml, launch-option probe results).
    Tests that write to this home must declare a real pytest temporary fixture."""
    if any(request.node.get_closest_marker(mark) for mark in ("live", "canary")):
        return
    if "tmp_path" in request.fixturenames or "tmp_path_factory" in request.fixturenames:
        factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
        home = factory.getbasetemp() / f"config-home-{next(_CONFIG_HOMES)}"
    else:
        root = Path(tempfile.gettempdir())
        while True:
            home = root / f"peerhub-absent-{os.getpid()}-{next(_CONFIG_HOMES)}"
            try:
                home.lstat()
            except FileNotFoundError:
                break
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))


@pytest.fixture(autouse=True)
def _isolate_lead_dirs(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads a real Claude config folder: the lead reader sees one empty temporary folder (#376 test 18).
    The folder is made on first use, so tests that never read leads create no temporary folder."""
    made: list[str] = []

    def empty_lead_dirs(env: object) -> list[str]:
        if not made:
            factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
            made.append(str(factory.mktemp("lead-dirs")))
        return list(made)

    monkeypatch.setattr("peerhub.extensions.lead_sessions.lead_dirs", empty_lead_dirs)


@pytest.fixture(autouse=True)
def _record_catalog_ids(request: pytest.FixtureRequest, record_property: Callable[[str, object], None]) -> None:
    for marker in request.node.iter_markers("catalog_id"):
        record_property("catalog_id", marker.args[0])
