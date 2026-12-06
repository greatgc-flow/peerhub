"""Pin the test harness boundary between pure and disk-backed nodes."""
from __future__ import annotations

import builtins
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
_HOME_VARS = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")


def test_closure_rule(request: pytest.FixtureRequest) -> None:
    home = profiles.config_home()
    assert Path.home() == home
    assert Path(os.path.expanduser("~")) == home
    assert all(os.environ[name] == str(home) for name in _HOME_VARS)
    assert not home.exists()
    assert "PEERHUB_DB" not in os.environ
    assert "tmp_path_factory" not in request.fixturenames
    assert home.parent == Path(tempfile.gettempdir())
    assert home.name.startswith(f"peerhub-absent-{os.getpid()}-")
    assert load_limits.read_resources() == load_limits.ResourceSample(16 * 1024**3, 10.0, 8)
    assert common.which(sys.executable) is None


def test_closure_rule_with_path(tmp_path: Path) -> None:
    home = profiles.config_home()
    assert not home.exists()
    assert home.parent == tmp_path.parent


def test_closure_rule_with_factory(tmp_path_factory: pytest.TempPathFactory) -> None:
    home = profiles.config_home()
    assert not home.exists()
    assert home.parent == tmp_path_factory.getbasetemp()


@pytest.mark.usefixtures("tmpdir_factory")
def test_closure_rule_with_legacy_factory(request: pytest.FixtureRequest) -> None:
    home = profiles.config_home()
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    assert not home.exists()
    assert home.parent == factory.getbasetemp()


def test_home_writes_are_isolated(tmp_path: Path) -> None:
    home = profiles.config_home()
    assert home.parent == tmp_path.parent
    assert Path.home() == Path(os.path.expanduser("~")) == home
    home.mkdir()
    (Path.home() / "pathlib.txt").write_text("pathlib", encoding="utf-8")
    Path(os.path.expanduser("~/expanduser.txt")).write_text("expanduser", encoding="utf-8")
    assert (home / "pathlib.txt").read_text(encoding="utf-8") == "pathlib"
    assert (home / "expanduser.txt").read_text(encoding="utf-8") == "expanduser"


def _run_pilot() -> None:
    """Run only the named node in a child with the allocation and config read spies."""
    sentinels = {Path(arg).resolve() for arg in sys.argv[1:]}
    base_directory_calls = 0
    sentinel_reads = 0
    reports: list[pytest.TestReport] = []
    path_open = Path.open
    builtin_open = builtins.open

    def no_basetemp(factory: pytest.TempPathFactory) -> Path:
        nonlocal base_directory_calls
        base_directory_calls += 1
        raise AssertionError("unexpected base-directory allocation")

    def check_open(file: object) -> None:
        nonlocal sentinel_reads
        if not isinstance(file, (str, bytes, os.PathLike)):
            return
        path = Path(os.fsdecode(file))
        if path.name == "models.toml" and path.resolve() in sentinels:
            sentinel_reads += 1
            raise AssertionError("attempted to open a user-config sentinel")

    def watch_path_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        check_open(path)
        return path_open(path, *args, **kwargs)

    def watch_builtin_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        check_open(file)
        return builtin_open(file, *args, **kwargs)

    class Pilot:
        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_call(self, item: pytest.Item) -> None:
            assert "PEERHUB_DB" not in os.environ
            if sentinels:
                assert profiles.resolve_model_pools(_MODEL) == ["G-5H", "G-7D"]
                with pytest.MonkeyPatch.context() as fallback:
                    fallback.delenv("PEERHUB_CONFIG_HOME")
                    assert profiles.resolve_model_pools(_MODEL) == ["G-5H", "G-7D"]

        def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
            reports.append(report)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pytest.TempPathFactory, "getbasetemp", no_basetemp)
        patch.setattr(Path, "open", watch_path_open)
        patch.setattr(builtins, "open", watch_builtin_open)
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


@pytest.fixture(scope="session")
def launching_home_env() -> dict[str, str]:
    """Capture the launcher inputs before the function-scoped fixture replaces them."""
    return {key: os.environ[key] for key in _HOME_VARS if key in os.environ}


def test_user_config_poisoned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_property: Callable[[str, object], None],
    launching_home_env: dict[str, str],
) -> None:
    env = {key: value for key, value in os.environ.items() if key not in (*_HOME_VARS, "PEERHUB_CONFIG_HOME")}
    env.update(launching_home_env)
    inherited_sentinels = tuple(
        Path(root) / ".peerhub" / "config" / "models.toml" for root in set(launching_home_env.values()) if root
    )
    assert "sentinel_reads=0" in _pilot(dict(env), *inherited_sentinels)

    user = tmp_path / "user"
    appdata = tmp_path / "appdata"
    env.update(USERPROFILE=str(user), APPDATA=str(appdata), LOCALAPPDATA=str(appdata), XDG_CONFIG_HOME=str(appdata))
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
