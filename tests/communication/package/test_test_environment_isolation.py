"""Pin the test harness boundary between pure and disk-backed nodes."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.core import load_limits
from peerhub.extensions.adapters import profiles
from peerhub.extensions.quota_probes import common

_REPO = Path(__file__).resolve().parents[3]
_PILOT = (
    "tests/communication/diag/test_diag_plan_load.py"
    "::test_failed_cpu_reads_stay_unknown_when_no_core_count_is_available"
)
_MODEL = "gemini-4-hydrogen-high"
_POISON = ["B27-SENTINEL"]


def test_closure_rule(request: pytest.FixtureRequest) -> None:
    home = profiles.config_home()
    assert not home.exists()
    assert "PEERHUB_DB" not in os.environ
    assert "tmp_path_factory" not in request.fixturenames
    assert home.parent == Path(tempfile.gettempdir())
    assert home.name.startswith(f"peerhub-absent-{os.getpid()}-")
    assert load_limits.read_resources() == load_limits.ResourceSample(16 * 1024**3, 10.0, 8)
    assert common.which(sys.executable) is None

    def still_absent() -> None:
        assert not home.exists()

    request.addfinalizer(still_absent)


def test_closure_rule_with_path(tmp_path: Path) -> None:
    home = profiles.config_home()
    assert not home.exists()
    assert home.parent == tmp_path.parent


def test_closure_rule_with_factory(tmp_path_factory: pytest.TempPathFactory) -> None:
    home = profiles.config_home()
    assert not home.exists()
    assert home.parent == tmp_path_factory.getbasetemp()


def _run_pilot() -> None:
    """Run only the named node in a child with the allocation and config read spies."""
    sentinels = {Path(arg).resolve() for arg in sys.argv[1:]}
    base_directory_calls = 0
    sentinel_reads = 0
    reports: list[pytest.TestReport] = []
    original_open = Path.open

    def no_basetemp(factory: pytest.TempPathFactory) -> Path:
        nonlocal base_directory_calls
        base_directory_calls += 1
        raise AssertionError("unexpected base-directory allocation")

    def watch_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal sentinel_reads
        if path.name == "models.toml" and path.resolve() in sentinels:
            sentinel_reads += 1
            raise AssertionError("attempted to open a user-config sentinel")
        return original_open(path, *args, **kwargs)

    class Pilot:
        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_call(self, item: pytest.Item) -> None:
            assert "PEERHUB_DB" not in os.environ
            if sentinels:
                assert profiles.resolve_model_pools(_MODEL) == ["G-5H", "G-7D"]

        def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
            reports.append(report)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pytest.TempPathFactory, "getbasetemp", no_basetemp)
        patch.setattr(Path, "open", watch_open)
        rc = pytest.main([_PILOT, "-q", "-p", "no:cacheprovider"], plugins=[Pilot()])
    print(f"base_directory_calls={base_directory_calls} sentinel_reads={sentinel_reads}")
    assert rc == 0
    assert [report.nodeid for report in reports if report.when == "call" and report.passed] == [_PILOT]
    assert base_directory_calls == sentinel_reads == 0


def _pilot(env: dict[str, str], *sentinels: Path) -> str:
    env.pop("PYTEST_ADDOPTS", None)
    env["PEERHUB_DB"] = "b27-poisoned-store.db"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c",
         "from tests.communication.package.test_test_environment_isolation import _run_pilot; _run_pilot()",
         *map(str, sentinels)],
        cwd=_REPO, env=env, capture_output=True, text=True, encoding="utf-8", timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_pure_case_without_temp() -> None:
    assert "base_directory_calls=0" in _pilot(dict(os.environ))


def test_user_config_poisoned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_property: Callable[[str, object], None],
) -> None:
    env = dict(os.environ)
    env.pop("PEERHUB_CONFIG_HOME", None)
    inherited = {Path.home(), *(Path(value) for key in ("USERPROFILE", "APPDATA") if (value := env.get(key)))}
    inherited_sentinels = tuple(root / ".peerhub" / "config" / "models.toml" for root in inherited)
    assert "sentinel_reads=0" in _pilot(dict(env), *inherited_sentinels)

    user = tmp_path / "user"
    appdata = tmp_path / "appdata"
    env.update(USERPROFILE=str(user), APPDATA=str(appdata))
    if os.name != "nt" or "HOME" in env:
        env["HOME"] = str(user)
    sentinels = tuple(root / ".peerhub" / "config" / "models.toml" for root in (user, appdata))
    for sentinel in sentinels:
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text(f'[exact_model_pools."{_MODEL}"]\npools = ["{_POISON[0]}"]\n', encoding="utf-8")
    with monkeypatch.context() as control:
        control.setenv("PEERHUB_CONFIG_HOME", str(sentinels[0].parent))
        assert profiles.resolve_model_pools(_MODEL) == _POISON

    assert "sentinel_reads=0" in _pilot(env, *sentinels)
    record_property("worker", os.environ.get("PYTEST_XDIST_WORKER", "serial"))
    record_property("sentinel_reads", 0)


def test_disk_fixture_stays_real(tmp_path_factory: pytest.TempPathFactory) -> None:
    first, second = (tmp_path_factory.mktemp("store") / "events.db" for _ in range(2))
    with closing(sqlite3.connect(first)) as writer, closing(sqlite3.connect(second)) as reader:
        for store in (writer, reader):
            store.execute("CREATE TABLE events (value TEXT)")
        writer.execute("INSERT INTO events VALUES ('first')")
        writer.commit()
        assert writer.execute("SELECT value FROM events").fetchall() == [("first",)]
        assert reader.execute("SELECT COUNT(*) FROM events").fetchone() == (0,)
    assert first.is_file() and second.is_file() and not first.samefile(second)
