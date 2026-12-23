"""Quota-free fixtures for the public update commands."""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub import _console
from peerhub.cli.app import main
from peerhub.core.helper_python import MAIN_MODULE_CODE, helper_python
from peerhub.core.models import Peer
from peerhub.core.store import CoreStore, StoreReplacedError
from peerhub.core.workspace import Workspace
from peerhub.extensions.bridge_claims import _DDL as CLAIMS_DDL
from peerhub.extensions.bridge_registry import DDL as SESSION_DDL, POINTER_DDL
from peerhub.extensions.caller import host_id

_PLAN_TIME = datetime(2026, 11, 22, 1, 2, 3, tzinfo=UTC)
_POWERSHELL_STARTUP_TIMEOUT_S = 120


def test_update_requires_exactly_one_mode(capsys, monkeypatch):
    def unexpected_store(*args, **kwargs):
        pytest.fail("An invalid update invocation must not discover a store")

    monkeypatch.setattr("peerhub.cli.app.select_store", unexpected_store)
    for flags, message in ((["--check", "--plan"], "not allowed with argument"),):
        with pytest.raises(SystemExit) as error:
            main(["update", *flags])
        assert error.value.code == 2
        assert message in capsys.readouterr().err


def test_update_without_mode_defaults_to_check(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    fake_check(monkeypatch, offline=False)
    assert main(["update", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["versions"]["peerhub"]["latest"] == "9.0.0"


def test_update_help_scopes_exit_1_to_plan(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["update", "--help"])
    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "With --plan, exit 1 if asks are running" in help_text


def fake_check(monkeypatch, *, offline):
    from peerhub.cli import update
    from peerhub.extensions.adapters import common as adapter_common
    from peerhub.extensions.adapters import process
    from peerhub.extensions.quota_probes import common

    from peerhub.extensions.adapters.profiles import packaged_profile_layer

    catalog_model = packaged_profile_layer()["profiles"]["cx.effort"]["model"]
    calls = []
    monkeypatch.setattr(common, "real_command", lambda peer: [{"cx": "codex", "cc": "claude", "ag": "agy"}[peer]])
    monkeypatch.setattr(update.shutil, "which", lambda exe: exe if exe == "ant" else None)

    def run(argv, **kwargs):
        calls.append(tuple(argv))
        assert kwargs["stdin"] is None and 0 < kwargs["timeout_s"] <= 5
        assert 0 < kwargs["max_bytes"] <= 2 * 1024 * 1024
        output = {
            ("codex", "--version"): "codex-cli 0.172.0",
            ("claude", "--version"): "2.1.329 (Claude Code)",
            ("agy", "--version"): "",
            ("ant", "--version"): "ant 1.2.3",
            ("codex", "debug", "models", "--bundled"): json.dumps({"models": [{"slug": catalog_model}]}),
        }[tuple(argv)]
        return process.ProcessResult(pid=1, returncode=0 if output else 1, stdout=output.encode(), stderr=b"",
                                     timed_out=False, output_exceeded=False, duration_s=0)

    def fetch(request, *, timeout):
        assert 0 < timeout <= 3
        url = request.full_url
        assert url.startswith("https://") and ("/releases/latest" in url or url == "https://pypi.org/pypi/peerhub/json")
        if offline:
            raise TimeoutError("offline")
        if "pypi.org" in url:
            payload = {"info": {"version": "9.0.0"}}
        else:
            tag = "rust-v0.173.0" if "/openai/codex/" in url else "v1.2.3"
            payload = {"tag_name": tag}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(process, "run_bounded", run)
    monkeypatch.setattr(adapter_common, "run_bounded", run)
    monkeypatch.setattr(update, "urlopen", fetch)
    return calls


@pytest.mark.parametrize("offline", [True, False])
def test_check_versions_and_bundled_models(monkeypatch, capsys, offline, tmp_path):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    calls = fake_check(monkeypatch, offline=offline)
    assert main(["update", "--check", "--json"]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    report = json.loads(captured.out)
    versions = report["versions"]
    assert versions["peerhub"]["latest"] == (None if offline else "9.0.0")
    assert versions["codex"]["latest"] == (None if offline else "0.173.0")
    from peerhub.extensions.adapters.profiles import packaged_profile_layer
    defaults = packaged_profile_layer()
    packaged = defaults["observed_versions"]["cx"]
    assert versions["codex"]["packaged"] == packaged  # derived from the bundled defaults, not a literal
    assert versions["codex"]["installed"] == "0.172.0"
    assert versions["codex"]["differs_from_packaged"] is (packaged != "0.172.0")
    assert versions["codex"]["update_available"] is (None if offline else True)
    assert versions["agy"]["installed"] is None
    assert report["codex_models"]["missing"]["cx.standard"] == defaults["profiles"]["cx.standard"]["model"]
    assert "cx.effort" not in report["codex_models"]["missing"]
    assert report["codex_models"]["source"] == "bundled"
    assert set(calls) == {("codex", "--version"), ("claude", "--version"), ("agy", "--version"), ("ant", "--version"),
                          ("codex", "debug", "models", "--bundled")}


def test_check_caches_peerhub_latest_for_offline_diagnostics(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    fake_check(monkeypatch, offline=False)
    assert main(["update", "--check", "--json"]) == 0
    from peerhub.cli.update import latest_cache_path, read_latest_cache
    record = read_latest_cache(latest_cache_path())
    assert record == {"latest": "9.0.0", "checked_at": record["checked_at"]}


def seed_plan(conn, cwd, *, active):
    conn.executescript(CLAIMS_DDL + ";" + POINTER_DDL + ";" + SESSION_DDL[0] + ";")
    conn.executescript("""
        CREATE TABLE bridge_deliveries (
            delivery_id TEXT, stream_id TEXT, peer_id TEXT, external_session_id TEXT, session_generation INTEGER
        );
        CREATE TABLE bridge_evidence (
            seq INTEGER PRIMARY KEY, delivery_id TEXT, stream_id TEXT, peer_id TEXT, kind TEXT, detail TEXT
        );
    """)
    now = time.time()
    for idx, (stream, path, vendor) in enumerate([
        ("ready-stream", cwd, "vendor-id-1"),
        ("missing-cwd", None, "vendor-id-2"),
        ("missing-vendor", cwd, None),
    ], 1):
        handle, external = f"ps_{idx}", f"opaque-{idx}"
        conn.execute("INSERT INTO bridge_sessions VALUES (?, 'cx', ?, 1, ?)", (stream, handle, now))
        conn.execute(
            "INSERT INTO bridge_session_history (session_handle, stream_id, peer_id, runtime_kind, external_session_id, "
            "session_generation, adapter_fingerprint, binding, resumable, state, last_seen, vendor_session_id, "
            "context_watermark, created_at) VALUES (?, ?, 'cx', 'cx', ?, 1, 'fp', 'binding', 1, 'ACTIVE', ?, ?, 1, ?)",
            (handle, stream, external, now, vendor, now),
        )
        conn.execute("INSERT INTO bridge_deliveries VALUES (?, ?, 'cx', ?, 1)", (str(idx), stream, external))
        detail = dict(v=1, cwd=path, host=host_id(), tool="cc", session="lead-1", batch="batch-1")
        conn.execute("INSERT INTO bridge_evidence VALUES (?, ?, ?, 'cx', 'caller', ?)",
                     (idx, str(idx), stream, json.dumps(detail)))
    if active:
        conn.execute("INSERT INTO bridge_claims VALUES ('ready-stream', 'cx', 'owner', 1, ?, 60, 'ws')", (now + 60,))
    conn.commit()


def test_plan_snapshot():
    from peerhub.cli import update

    db = Path("test-update.db").resolve()
    with closing(sqlite3.connect(":memory:")) as conn:
        seed_plan(conn, str(db.parent), active=True)
        conn.execute("PRAGMA query_only=1")
        active = update._store_plan(conn, db, "ws")
        conn.rollback()
        idle = update._store_plan(conn, db, "replacement")
        assert not idle[0] and all(hint["kind"] != "stream" for hint in idle[1])
        conn.rollback()
        conn.execute("PRAGMA query_only=0")
        conn.execute("DELETE FROM bridge_claims")
        conn.commit()
        before = list(conn.iterdump())
        conn.execute("PRAGMA query_only=1")
        idle = update._store_plan(conn, db, None)
        assert list(conn.iterdump()) == before
    assert active == ([{"stream": "ready-stream", "peer": "cx"}], [])
    assert [(hint["kind"], hint["id"]) for hint in idle[1]] == [
        ("stream", "ready-stream"), ("lead", "lead-1"), ("batch", "batch-1"),
    ]
    assert "--session=ps_1" in idle[1][0]["hint"]
    assert "vendor-id-1" not in idle[1][0]["hint"]
    assert not db.exists()


@pytest.mark.parametrize("extra", [0, 2, 5])
def test_plan_text_limits_resume_hints_by_recency_and_json_keeps_all(tmp_path, monkeypatch, capsys, extra):
    from peerhub.cli import update

    monkeypatch.setattr(update, "_scan_upgrade_processes", lambda: ([], []))
    db = tmp_path / "core.db"
    caller = dict(v=1, cwd=str(tmp_path), host=host_id())
    other_hints = [
        ("lead", "lead-z"), ("lead", "lead-y"), ("batch", "batch-x"),
        ("lead", "lead-a"), ("batch", "batch-b"),
    ][:extra]
    with closing(sqlite3.connect(db)) as conn, conn:
        seed_plan(conn, str(tmp_path), active=False)
        for kind, name in other_hints:
            detail = dict(caller, tool="cc", session=name) if kind == "lead" else dict(caller, batch=name)
            conn.execute("INSERT INTO bridge_evidence VALUES (NULL, NULL, 'other', 'cx', 'caller', ?)",
                         (json.dumps(detail),))
        # A newer caller receipt on the same resumable stream makes its hint recent without duplicating it.
        conn.execute("INSERT INTO bridge_evidence VALUES (NULL, '1', 'ready-stream', 'cx', 'caller', ?)",
                     (json.dumps(caller),))
        if extra == 5:
            detail = dict(caller, tool="cc", session="lead-newest")
            conn.execute("INSERT INTO bridge_evidence VALUES (NULL, NULL, 'other', 'cx', 'caller', ?)",
                         (json.dumps(detail),))
            other_hints.append(("lead", "lead-newest"))

    argv = ["--db", str(db), "update", "--plan"]
    assert main([*argv, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    stream = ("stream", "ready-stream")
    expected_json = [stream]
    all_hints = [("lead", "lead-1"), ("batch", "batch-1"), *other_hints]
    for kind in ("lead", "batch"):
        expected_json.extend(sorted(hint for hint in all_hints if hint[0] == kind))
    assert [(row["kind"], row["id"]) for row in report["resume"]] == expected_json
    assert all(row.keys() == {"kind", "id", "hint"} for row in report["resume"])

    assert main(argv) == 0
    output = capsys.readouterr().out
    lines = [line for line in output.splitlines() if line.startswith("Resume ") and not line.startswith("Resume hints:")]
    hints = {(row["kind"], row["id"]): row["hint"] for row in report["resume"]}
    if len(expected_json) > 5:
        expected_text = [
            ("lead", "lead-newest"), stream, ("batch", "batch-b"), ("lead", "lead-a"), ("batch", "batch-x"),
        ]
        assert "Resume hints: 9 total (showing the 5 most recent; use --json for all)." in output
    else:
        expected_text = expected_json
        assert "Resume hints:" not in output
    assert lines == [f"Resume {kind} {name}: {hints[kind, name]}" for kind, name in expected_text]


def test_plan_missing_and_legacy_rows(capsys):
    from peerhub.cli import update

    db = Path("missing-update-fixture.db").resolve()
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE bridge_sessions (stream_id TEXT, external_session_id TEXT)")
        conn.execute("CREATE TABLE bridge_evidence (seq INTEGER, kind TEXT, detail TEXT)")
        conn.execute("INSERT INTO bridge_evidence VALUES (1,'caller','{}')")
        conn.commit()
        assert update._store_plan(conn, db, None) == ([], [])
    assert main(["--db", str(db), "update", "--plan", "--json"]) == 5
    output = capsys.readouterr()
    assert "[store_missing]" in output.err and not json.loads(output.out)["commands"]
    assert not db.exists()


def test_process_scan_classifies_invocations():
    from peerhub.cli.update import _process_command

    assert _process_command("python", ["python", "-m", "peerhub.cli", "--json", "--db", "ask", "monitor"]) == "peerhub monitor"
    assert _process_command("peerhub.exe", ["peerhub.exe", "--db=core.db", "ask", "cc", "private"]) == "peerhub ask"
    assert _process_command("peerhub.exe", ["peerhub.exe", "update", "--plan"]) is None
    assert _process_command("peerhub.exe", []) == "peerhub (arguments unavailable)"
    assert _process_command("node", ["node", "/usr/bin/codex.js", "exec"]) == "codex"


@pytest.fixture
def scan_process_id(monkeypatch):
    from peerhub.cli import update

    # The fake process table needs its own caller identity. A small real PID
    # in a test worker can otherwise collide with an unrelated sample row.
    caller_id = 100
    monkeypatch.setattr(update, "os", SimpleNamespace(**{**vars(os), "getpid": lambda: caller_id}))
    return caller_id


def test_process_scan_finds_the_target_launcher(monkeypatch, scan_process_id):
    from peerhub.cli import update

    launcher = Path.cwd() / "host" / "Scripts" / "peerhub.exe"
    other = Path.cwd() / "host-other" / "Scripts" / "peerhub.exe"
    python = launcher.with_name("python.exe")
    base_python = Path.cwd() / "Python" / "python.exe"

    def unreadable():
        raise update.psutil.AccessDenied()

    processes = [
        SimpleNamespace(pid=17, name=lambda: "peerhub.exe", exe=lambda: str(other), cmdline=lambda: [str(other), "ask"]),
        SimpleNamespace(pid=22, name=lambda: "peerhub.exe", exe=lambda: str(launcher),
                        cmdline=lambda: [str(launcher), "--version"]),
        SimpleNamespace(pid=23, name=lambda: "python.exe", exe=lambda: str(base_python),
                        cmdline=lambda: [str(python), "-m", "peerhub.cli", "ask"]),
        SimpleNamespace(pid=24, name=lambda: "python.exe", exe=lambda: str(python),
                        cmdline=lambda: [str(python), "-m", "http.server", "peerhub"]),
        SimpleNamespace(pid=25, name=lambda: "peerhub.exe", exe=unreadable, cmdline=unreadable),
        SimpleNamespace(pid=26, name=lambda: "python.exe", exe=lambda: str(python),
                        cmdline=lambda: [str(python), str(launcher.with_name("peerhub-script.py")), "monitor"]),
        SimpleNamespace(pid=27, name=unreadable, exe=lambda: str(launcher), cmdline=unreadable),
        SimpleNamespace(pid=28, name=unreadable, exe=unreadable, cmdline=unreadable),
        SimpleNamespace(pid=29, name=unreadable, exe=lambda: str(other.with_name("tool.exe")), cmdline=unreadable),
        SimpleNamespace(pid=scan_process_id, name=lambda: "peerhub.exe", exe=lambda: str(launcher),
                        cmdline=lambda: [str(launcher), "update", "--plan"]),
    ]
    monkeypatch.setattr(update.psutil, "process_iter", lambda: iter(processes))
    assert update.blocking_processes(launcher) == [
        {"pid": 22, "command": "peerhub.exe"}, {"pid": 23, "command": "peerhub ask"},
        {"pid": 25, "command": "peerhub (arguments unavailable)"},
        {"pid": 26, "command": "peerhub monitor"},
        {"pid": 27, "command": "peerhub (arguments unavailable)"},
        {"pid": 28, "command": "process name and executable unavailable"},
    ]
    assert update._scan_upgrade_processes(launcher)[1] == [
        {"pid": 17, "command": "peerhub ask"}, {"pid": 29, "command": "process name unavailable"},
    ]


@pytest.mark.parametrize("denied", [True, False])
@pytest.mark.usefixtures("scan_process_id")
def test_process_scan_blocks_target_python_without_arguments(monkeypatch, denied):
    from peerhub.cli import update

    launcher = Path.cwd() / "host" / "Scripts" / "peerhub.exe"
    python = launcher.with_name("python.exe")
    other = Path.cwd() / "other" / "Scripts" / "python.exe"

    def cmdline():
        if denied:
            raise update.psutil.AccessDenied()
        return []

    processes = [
        SimpleNamespace(pid=25, name=lambda: python.name, exe=lambda: str(python), cmdline=cmdline),
        SimpleNamespace(pid=26, name=lambda: other.name, exe=lambda: str(other), cmdline=cmdline),
    ]
    monkeypatch.setattr(update.psutil, "process_iter", lambda: iter(processes))
    assert update.blocking_processes(launcher) == [{"pid": 25, "command": "python (arguments unavailable)"}]


@pytest.mark.usefixtures("scan_process_id")
def test_plan_scopes_processes_to_its_installation(monkeypatch, capsys):
    from peerhub.cli import update

    target = Path.cwd() / "target"
    scripts = target / ("Scripts" if os.name == "nt" else "bin")
    foreign = scripts.parent.with_name("target-other") / scripts.name
    launcher = scripts / "peerhub.exe"
    db = Path.cwd() / "core.db"

    def process(pid, image, *args):
        return SimpleNamespace(pid=pid, name=lambda: image.name, exe=lambda: str(image),
                               cmdline=lambda: [str(image), *args])

    processes = [process(17, foreign / launcher.name, "ask"), process(18, foreign / "codex.exe"),
                 process(19, foreign / "claude.exe")]
    monkeypatch.setattr(update.sys, "prefix", str(target))
    ancestors = [SimpleNamespace(pid=18), SimpleNamespace(pid=20)]
    monkeypatch.setattr(update.psutil, "Process", lambda: SimpleNamespace(parents=lambda: ancestors))
    monkeypatch.setattr(update.psutil, "process_iter", lambda: iter(processes))
    monkeypatch.setattr(Path, "is_file", lambda path: path == db)
    monkeypatch.setattr(update, "_read_store_plan", lambda *_: ([], []))
    processes.append(process(20, launcher, "update", "--plan"))
    argv = ["--db", str(db), "update", "--plan"]
    assert main([*argv, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["processes"] == []
    assert report["informational_processes"] == [
        {"pid": 17, "command": "peerhub ask"}, {"pid": 18, "command": "codex"}, {"pid": 19, "command": "claude"},
    ]

    processes.append(process(22, launcher, "ask"))
    assert main(argv) == 1
    out = capsys.readouterr().out
    assert "Blocking process: PID 22 peerhub ask" in out
    assert "Other process: PID 17 peerhub ask" in out


@pytest.mark.parametrize("active", [True, False])
def test_plan_selected_store(tmp_path, monkeypatch, capsys, active):
    from peerhub.cli import update

    monkeypatch.setattr(update, "_scan_upgrade_processes", lambda: ([{"pid": 321, "command": "peerhub monitor"}], []))
    db = tmp_path / "spaced store.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        seed_plan(conn, str(tmp_path), active=active)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}

    code = main(["--db", str(db), "update", "--plan", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["processes"] == [{"pid": 321, "command": "peerhub monitor"}]
    if active:
        assert code == 1 and report["running_asks"] == [{"stream": "ready-stream", "peer": "cx"}]
        assert report["commands"] == []
    else:
        assert code == 0 and report["running_asks"] == []
        assert ".backup" in report["commands"][0]["command"]
        assert "upgrade peerhub" in report["commands"][1]["command"]
        assert "peerhub" in report["commands"][-1]["command"] and "monitor" in report["commands"][-1]["command"]
        assert [(hint["kind"], hint["id"]) for hint in report["resume"]] == [
            ("stream", "ready-stream"), ("lead", "lead-1"), ("batch", "batch-1"),
        ]
        assert "--session" in report["resume"][0]["hint"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize("shell", ["nt", "posix"])
def test_plan_prints_restore_after_backup(shell, monkeypatch, capsys):
    from peerhub.cli import update

    db = Path("a space [and 'quotes' and ’quotes’]") / "core.db"
    monkeypatch.setattr(update, "os", SimpleNamespace(name=shell))
    monkeypatch.setattr(_console, "os", SimpleNamespace(name=shell, environ=os.environ))
    clock = SimpleNamespace(time=_PLAN_TIME.timestamp)
    monkeypatch.setattr(update, "time", clock)
    monkeypatch.setattr(update, "_plan", lambda _: (
        dict(status="READY", db=str(db), running_asks=[], processes=[], informational_processes=[], commands=update._upgrade_commands(db),
             resume=[], next="Ready"), 0,
    ))
    argv = ["--db", str(db), "update", "--plan"]
    assert main([*argv, "--json"]) == 0
    commands = json.loads(capsys.readouterr().out)["commands"]
    backup, upgrade, *_ = commands
    restore = backup["restore"]
    health = update._python(helper_python(MAIN_MODULE_CODE, "--db", str(db), "diag", "health"))  # #1131: bound
    health_suffix = f"; if ($?) {{ {health} }}" if shell == "nt" else f" && {health}"
    assert restore["command"].startswith(update._python(helper_python("")).split(" -c ", 1)[0] + " -c ")
    assert restore["command"].endswith(health_suffix)
    assert "stop all clients" in restore["step"].lower()
    timestamp = _PLAN_TIME.strftime(update.UPDATE_BACKUP_TIMESTAMP_FORMAT)
    backup_path = str(db) + update.UPDATE_BACKUP_SUFFIX.format(timestamp=timestamp)
    paths = update._shell(str(db), backup_path)
    assert backup["command"].endswith(paths)
    assert restore["command"].removesuffix(health_suffix).endswith(paths)

    assert main(argv) == 0
    out = capsys.readouterr().out
    if shell == "nt":
        assert "retry the upgrade after closing blockers from this installation" in out
    lines = [line.strip() for line in out.splitlines()]
    idx = lines.index(backup["command"])
    assert lines[idx + 1:idx + 3] == [restore["step"], restore["command"]]
    assert idx + 3 < lines.index(upgrade["command"])


def test_update_plans_use_distinct_utc_backup_paths(monkeypatch):
    from peerhub.cli import update

    db = Path("core.db")
    moments = (_PLAN_TIME, _PLAN_TIME + timedelta(seconds=1))
    times = iter(moment.timestamp() for moment in moments)
    monkeypatch.setattr(update, "time", SimpleNamespace(time=lambda: next(times)))
    plans = [update._upgrade_commands(db)[0] for _ in moments]
    assert plans[0]["command"] != plans[1]["command"]
    for plan, moment in zip(plans, moments, strict=True):
        suffix = update.UPDATE_BACKUP_SUFFIX.format(timestamp=moment.strftime(update.UPDATE_BACKUP_TIMESTAMP_FORMAT))
        quoted_snapshot = update._shell(str(db) + suffix)
        assert plan["command"].endswith(quoted_snapshot)
        assert quoted_snapshot in plan["restore"]["command"]


def _windows_powershell() -> str:
    """The sandboxed release run strips PATH: find Windows PowerShell by its fixed system location when it is not on PATH."""
    found = shutil.which("powershell.exe")
    if found:
        return found
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _run_printed_python(command: str) -> subprocess.CompletedProcess[str]:
    is_windows = os.name == "nt"
    shell = ([_windows_powershell(), "-NoProfile", "-NonInteractive", "-Command", f"{command}; exit $LASTEXITCODE"]
             if is_windows else ["sh", "-c", command])
    # Cold Windows runners can spend well over 30 seconds starting PowerShell.
    # Keep the allowance local to this subprocess; the POSIX shell stays bounded at 30 seconds.
    timeout = _POWERSHELL_STARTUP_TIMEOUT_S if is_windows else 30
    return subprocess.run(shell, capture_output=True, text=True, timeout=timeout, check=False)


def test_printed_python_allows_cold_powershell_startup(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: kwargs)

    result = _run_printed_python("exit 0")

    assert result["timeout"] == 120


@pytest.mark.parametrize("db_name", ["core.db", "core.restore.tmp"])
def test_printed_backup_and_restore_replace_the_selected_store(tmp_path, monkeypatch, capsys, db_name):
    from peerhub.cli import update

    monkeypatch.setattr(update.psutil, "process_iter", lambda: iter(()))
    workspace = Workspace(tmp_path / "workspace [with 'quotes' and ’quotes’]")
    db = workspace.root / db_name
    store = CoreStore(db)
    original = store.register_peer(Peer(peer_id="saved", display_name="Before backup"))
    generation = workspace.generation()

    assert main(["--db", str(db), "update", "--plan", "--json"]) == 0
    backup = json.loads(capsys.readouterr().out)["commands"][0]
    separator = "; if ($?) { " if os.name == "nt" else " && "
    restore, delimiter, health = backup["restore"]["command"].partition(separator)
    assert delimiter and restore.startswith(update._python(helper_python("")).split(" -c ", 1)[0] + " -c ")

    result = _run_printed_python(backup["command"])
    assert result.returncode == 0, result.stderr
    (snapshot,) = workspace.root.glob(db.name + update.UPDATE_BACKUP_SUFFIX.format(timestamp="*"))
    backup_bytes = snapshot.read_bytes()
    assert CoreStore(snapshot, readonly=True).get_peer(original.peer_id) == original

    changed = store.register_peer(Peer(peer_id=original.peer_id, display_name="After backup"))
    assert changed != original
    rerun = _run_printed_python(backup["command"])
    assert rerun.returncode != 0 and "FileExistsError" in rerun.stderr
    assert snapshot.read_bytes() == backup_bytes

    result = _run_printed_python(restore)
    assert result.returncode == 0, result.stderr
    assert workspace.generation() != generation
    with pytest.raises(StoreReplacedError):
        store.get_peer(original.peer_id)
    assert CoreStore(db, readonly=True).get_peer(original.peer_id) == original
    assert snapshot.read_bytes() == backup_bytes
    checked = _run_printed_python(health.removesuffix(" }"))  # #1131: the bound health check starts and reads the store
    assert checked.stdout and "Traceback" not in checked.stderr, checked.stderr


def test_plan_reads_committed_wal(tmp_path, monkeypatch, capsys):
    from peerhub.cli import update

    monkeypatch.setattr(update.psutil, "process_iter", lambda: iter(()))
    db = tmp_path / "core.db"
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        seed_plan(writer, str(tmp_path), active=True)
        assert main(["--db", str(db), "update", "--plan", "--json"]) == 1
        report = json.loads(capsys.readouterr().out)
        assert report["running_asks"] == [{"stream": "ready-stream", "peer": "cx"}] and not report["commands"]


def test_the_plan_checks_store_health_before_the_monitor_restart(tmp_path, monkeypatch, capsys):
    from peerhub.cli import update

    monkeypatch.setattr(update.psutil, "process_iter", lambda: iter(()))
    db = Path(Workspace(tmp_path / "ws").root) / "core.db"
    CoreStore(db)
    assert main(["--db", str(db), "update", "--plan", "--json"]) == 0
    steps = [step["step"] for step in json.loads(capsys.readouterr().out)["commands"]]
    assert steps.index("Check the upgraded store.") < steps.index("Restart the monitor if you use it.")
    assert steps.index("Verify the upgraded CLI.") < steps.index("Check the upgraded store.")


def test_store_backup_and_bound_helpers_ignore_namesakes(tmp_path, monkeypatch):
    # #1131: no stdlib namesake in the cwd, PYTHONPATH or the launching source root is imported, and the upgrade scan
    # still recognizes a batch worker started through helper_python.
    from peerhub.cli import update

    marker, src = tmp_path / "imported", tmp_path / "src"
    (src / "peerhub").mkdir(parents=True)
    (src / "peerhub" / "__init__.py").write_text("BOUND = True\n", encoding="utf-8")
    (src / "sqlite3.py").write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    monkeypatch.chdir(src)
    monkeypatch.setenv("PYTHONPATH", str(src))
    db = tmp_path / "core.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE t (v)")
    printed: list[list[str]] = []
    monkeypatch.setattr(update, "_python", lambda argv: printed.append(argv) or "")
    update._upgrade_commands(db)
    _restore, _health, backup = printed
    subprocess.run(backup, check=True, capture_output=True, timeout=60)
    assert Path(backup[-1]).stat().st_size > 0 and not marker.exists()

    # A source checkout as the launching package: its root holds a stdlib namesake but never joins sys.path.
    bound = helper_python("import peerhub, sqlite3; print(peerhub.BOUND, sqlite3.__name__)")
    dirs = bound.index("-c") + 2
    bound[dirs] = json.dumps([str(src / "peerhub"), *json.loads(bytes.fromhex(bound[dirs]))[1:]]).encode().hex()
    done = subprocess.run(bound, capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["True", "sqlite3"], done.stderr
    assert not marker.exists() and not (src / "peerhub" / "__pycache__").exists()

    worker = [*helper_python(MAIN_MODULE_CODE), "--db", str(db), "ask", "cx"]
    assert update._python_runs_peerhub(worker, tmp_path)
    assert update._process_command("python", worker) == "peerhub ask"


def test_bound_helper_runs_no_startup_hooks(tmp_path, monkeypatch):
    # #1131: a .pth in a trusted dependency dir that exposes a checkout's sitecustomize.py, and a workspace
    # PYTHONUSERBASE whose user site is also on PYTHONPATH and sys.path (holding usercustomize.py and a psutil.py
    # namesake), never run; the helper still imports peerhub and the real dependencies.
    import site
    import sys
    import sysconfig

    from peerhub.core.helper_python import dependency_dirs

    real = sysconfig.get_paths()
    assert set(dependency_dirs()) <= {real["purelib"], real["platlib"]}
    # A helper that launches another (a batch worker starting the reaper) resolves the same dirs under -I -S.
    nested = subprocess.run(helper_python("import json; from peerhub.core.helper_python import dependency_dirs; "
                                          "print(json.dumps(dependency_dirs()))"),
                            capture_output=True, text=True, timeout=60)
    assert json.loads(nested.stdout) == dependency_dirs(), nested.stderr
    marker, checkout, deps, userbase = (tmp_path / name for name in ("imported", "checkout", "deps", "userbase"))
    hook = f"open({str(marker)!r}, 'a').close()\n"
    checkout.mkdir()
    deps.mkdir()
    (checkout / "sitecustomize.py").write_text(hook, encoding="utf-8")
    (deps / "editable.pth").write_text(f"{checkout}\n", encoding="utf-8")
    user_site = Path(sysconfig.get_path("purelib", f"{os.name}_user", vars={"userbase": str(userbase)}))
    user_site.mkdir(parents=True)
    (user_site / "usercustomize.py").write_text(hook, encoding="utf-8")
    (user_site / "psutil.py").write_text(hook, encoding="utf-8")
    monkeypatch.setenv("PYTHONUSERBASE", str(userbase))
    monkeypatch.setenv("PYTHONPATH", str(user_site))
    # The parent's user site is the workspace one, disabled but on sys.path: what a user-site launcher would forward.
    monkeypatch.setattr(site, "USER_SITE", str(user_site))
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
    monkeypatch.syspath_prepend(str(user_site))
    monkeypatch.syspath_prepend(str(deps))
    assert site.getusersitepackages() == str(user_site) and str(user_site) in sys.path
    monkeypatch.setattr(sysconfig, "get_paths", lambda: {**real, "purelib": str(deps)})
    argv = helper_python("import json, peerhub, psutil, pydantic, sys; "
                         "print(json.dumps([sys.flags.no_site, psutil.__file__, sys.path]))")
    passed = json.loads(bytes.fromhex(argv[argv.index("-c") + 2]))
    assert str(deps) in passed and str(user_site) not in passed  # only the interpreter's own site-packages
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    no_site, psutil_file, child_path = json.loads(done.stdout)
    assert no_site == 1 and not Path(psutil_file).is_relative_to(tmp_path)
    assert not any(Path(entry).is_relative_to(userbase) for entry in child_path if entry)
    assert not marker.exists()


def test_plan_ends_with_the_permission_self_check_and_the_lessons_catch_up():
    # #520: after an upgrade the plan has the AI recheck peer permissions and read only the changed lessons.
    from peerhub import __version__
    from peerhub.cli.update import _upgrade_commands

    steps = _upgrade_commands(Path("core.db"))
    commands = [step["command"] for step in steps]
    assert any(command.endswith("diag permissions --json") for command in commands)
    assert commands[-1].endswith(f"explain lessons --since {__version__}") or any(
        command.endswith(f"explain lessons --since {__version__}") for command in commands)
