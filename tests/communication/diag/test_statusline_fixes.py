"""Statusline draws share monitor data and have a hard deadline."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import build_parser, statusline_cmd
from peerhub.cli.statusline_install import _write_with_backup, install_statusline  # pyright: ignore[reportPrivateUsage]
from peerhub.extensions import monitor_system


def test_install_detects_save_during_staging_and_does_not_clobber_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = tmp_path / "settings.json"
    original = b'{"a": 1}\n'
    settings.write_bytes(original)
    concurrent = b'{"a": 2}\n'

    import os as _os
    real_fdopen = _os.fdopen

    mutated = False

    def race_fdopen(fd: int, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated
        handle = real_fdopen(fd, *args, **kwargs)
        if not mutated:
            mutated = True
            # Simulate another writer saving settings.json while temp file is being staged
            settings.write_bytes(concurrent)
        return handle

    monkeypatch.setattr("peerhub.cli.statusline_install.os.fdopen", race_fdopen)
    rc, msg = install_statusline(settings, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 2 and "changed" in msg.lower()
    assert settings.read_bytes() == concurrent

    # Missing file created concurrently before publish must not be clobbered
    new_settings = tmp_path / "new-settings.json"
    ok, detail = _write_with_backup(new_settings, None, b'{"statusLine": {}}\n', lambda: __import__("datetime").datetime(2026, 12, 25, 1, 0, 0, 0))
    # Above used our race_fdopen on new_settings (already mutated=True so no race). Now trigger race:
    assert ok or "changed" in detail
    target2 = tmp_path / "new-settings-2.json"
    mutated = False

    def race_create(fd: int, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated
        handle = real_fdopen(fd, *args, **kwargs)
        if not mutated:
            mutated = True
            target2.write_bytes(b'{"other": true}\n')
        return handle

    monkeypatch.setattr("peerhub.cli.statusline_install.os.fdopen", race_create)
    ok2, detail2 = _write_with_backup(target2, None, b'{"statusLine": {}}\n', lambda: __import__("datetime").datetime(2026, 12, 25, 1, 0, 0, 0))
    assert not ok2 and "changed" in detail2.lower()
    assert target2.read_bytes() == b'{"other": true}\n'


def test_guard_fails_when_draw_swallows_real_probe_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.communication.diag.conftest import forbid_host_probes

    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: "nvidia-smi")
    with pytest.MonkeyPatch.context() as patch:
        calls = forbid_host_probes(patch)
        for probe in (monitor_system.psutil.cpu_percent, monitor_system.psutil.virtual_memory, monitor_system.probe_gpus):
            with pytest.raises(AssertionError, match="real host probe:"):
                probe()
        patch.setattr(monitor_system, "_load_nvml", lambda: None)
        with pytest.raises(AssertionError, match="real host probe: nvidia-smi"):
            monitor_system.probe_gpus()
        assert calls == ["cpu_percent", "virtual_memory", "NVML", "nvidia-smi"]


@pytest.mark.parametrize("gpu_state", ["ready", "late", "failed"])
def test_draw_samples_host_beside_store(gpu_state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    drained = threading.Event()
    reading_store = threading.Event()
    timeout_values: list[float] = []

    def sample_host() -> dict[str, Any]:
        if not reading_store.wait(1):
            raise AssertionError("store read never overlapped the CPU sample")
        return {"cpu_busy_pct": 17, "ram_free_gb": 2.5}

    def probe(*, timeout: float) -> dict[str, Any]:
        timeout_values.append(timeout)
        try:
            if not reading_store.wait(1):
                raise AssertionError("store read never overlapped the GPU probe")
            if gpu_state == "late":
                release.wait(5)
            if gpu_state == "failed":
                raise OSError("fixture probe failure")
            return {"gpus": [{"index": 0, "utilization_pct": 23, "vram_used_mib": 1024, "vram_total_mib": 4096}]}
        finally:
            drained.set()

    def read_frame(db: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        reading_store.set()
        return {"counts": {"running": 2}}, []

    monkeypatch.setattr(monitor_system, "host_readings", sample_host)
    monkeypatch.setattr(monitor_system, "probe_gpus", probe)
    args = build_parser().parse_args(["statusline", "--glyphs", "ascii"])
    try:
        out = statusline_cmd.draw_statusline(
            args, stdin=io.BytesIO(b'{"model":{"id":"Example"}}'),
            env={"COLUMNS": "120", "NO_COLOR": ""}, store_selector=lambda _: Path(__file__),
            frame_reader=read_frame,
        )
    finally:
        release.set()
    assert drained.wait(1) and timeout_values == [0.5]
    assert all(field in out for field in ("Example", "RUN 2", "CPU 17%", "RAM 2.5G free"))
    assert ("GPU0 23% 1/4G" in out) == (gpu_state == "ready")
    assert out.isascii()


def test_draw_counts_only_the_stdin_session_in_existing_activity_read(monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3
    from contextlib import closing

    from peerhub.extensions import caller, monitor_activity, monitor_read_model

    monkeypatch.setattr(caller, "host_id", lambda: "fixture-host")
    monkeypatch.setattr(caller, "pid_namespace", lambda: "fixture-ns")
    monkeypatch.setenv(caller.SESSION_ENV, "other")
    monkeypatch.setenv(caller.OWNER_ENV, "shared-owner")
    monkeypatch.setattr(monitor_system, "host_readings", lambda: {})
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {})
    monkeypatch.setattr("peerhub.cli.monitor.store_profiles", lambda _: ([], None, None))
    monkeypatch.setattr(monitor_activity, "_workspace_generation", lambda _: ("fixture-gen", None))

    def project(_conn: sqlite3.Connection, row: sqlite3.Row, _now: float, **_: object) -> dict[str, Any]:
        ended = row["delivery_id"] == 5
        return {"state": "ok" if ended else "run", "peer": "cx", "lead": None, "superseded": False,
                "elapsed_s": 1, "ended_at": 1 if ended else None, "alive": None,
                "_delivery": row["delivery_id"], "_local_lead": False}

    def raw(session: str, host: str = "fixture-host") -> str:
        return json.dumps({"v": 1, "host": host, "ns": "fixture-ns", "session": session, "owner": "shared-owner"})

    reads: list[str] = []

    def activity_rows(conn: sqlite3.Connection, *_: object) -> list[sqlite3.Row]:
        reads.append("activity")
        return conn.execute(
            """WITH asks(delivery_id, is_detail, caller_detail) AS
                   (VALUES (1, 1, ?), (2, 0, ?), (3, 1, ?), (4, 1, ?), (5, 1, ?), (6, 1, NULL))
               SELECT *, delivery_id AS seq, 1 AS wsgen_match, 0 AS sup,
                      NULL AS claim_generation, NULL AS c_generation, 300 AS scope_total, 0 AS sup_total
               FROM asks""",
            (raw("self"), raw("self"), raw("other"), raw("self", "remote-host"), raw("self")),
        ).fetchall()

    def frame(db: str, groups: list[str], *, activity_reader: dict[str, object] | None = None,
              **_: object) -> dict[str, Any]:
        assert groups == ["capacity", "activity"]
        output: dict[str, Any] = {}
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            monitor_activity.read_activity_group(conn, db, 2, human=True, text_on=False, liveness=None,
                                                 process_probe=None, output=output, errors={}, reader=activity_reader)
        return {"groups": output, "read_at": 2}

    monkeypatch.setattr(monitor_activity, "_ask_row", project)
    monkeypatch.setattr(monitor_activity, "activity_rows", activity_rows)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", frame)
    args = build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "ascii"])
    for payload, expected in (
        (b'{"session_id":"self"}', "RUN 5 (mine 2)"),
        (b'{"session_id":"new-session"}', "RUN 5 (mine 0)"),
        (b'{"session_id":"invalid id"}', "RUN 5 cx"),
        (b"{}", "RUN 5 cx"),
    ):
        out = statusline_cmd.draw_statusline(args, stdin=io.BytesIO(payload), env={"COLUMNS": "120"},
                                             store_selector=lambda _: Path(__file__))
        assert out.startswith(expected)
    assert reads == ["activity"] * 4


def test_draw_reads_utf8_stdin_under_a_non_utf8_text_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor_system, "host_readings", lambda: {})
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {})
    args = build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "unicode"])
    raw = io.BytesIO('{"model":{"id":"Example 界"}}'.encode())
    with io.TextIOWrapper(raw, encoding="cp1252") as stream:
        assert statusline_cmd.draw_statusline(args, stdin=stream, env={"COLUMNS": "80"},
                                             store_selector=lambda _: None) == "Example 界"


def test_draw_discovers_from_session_without_process_and_explicit_db_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from peerhub.cli import store_select

    monkeypatch.setattr(monitor_system, "host_readings", lambda: {})
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {})
    calls: list[tuple[str, dict[str, Any]]] = []

    def select(db: str, **options: Any) -> Any:
        calls.append((db, options))
        return store_select.StoreSelection("missing-statusline-fixture.db", "explicit")

    monkeypatch.setattr(store_select, "select_store", select)
    for extra in ([], ["--db", "selected-fixture.db"]):
        args = build_parser().parse_args([*extra, "statusline"])
        if extra:
            args._explicit_db = args.db
        out = statusline_cmd.draw_statusline(args, env={"COLUMNS": "80"}, stdin=io.BytesIO(json.dumps({
            "workspace": {"current_dir": str(Path(__file__).parent)}, "model": {"id": "Fixture"},
        }).encode()), frame_reader=lambda _: pytest.fail("missing store was read"))
        assert out == "Fixture"
        assert not Path("missing-statusline-fixture.db").exists()
    assert [db for db, _ in calls] == [store_select.DEFAULT_DB_PATH, "selected-fixture.db"]
    assert all(options["allow_process"] is False and options["cwd"] == Path(__file__).parent for _, options in calls)
    assert calls[1][1]["discover"] is False


_SUBPROCESS_PREAMBLE = """
import os, subprocess, sys, time

def forbid(*args, **kwargs):
    os._exit(91)

subprocess.Popen = forbid

from peerhub.cli import main
from peerhub.cli import statusline_cmd
from peerhub.extensions import monitor_system

monitor_system.psutil.cpu_percent = forbid
monitor_system.psutil.virtual_memory = forbid
monitor_system.psutil.Process = forbid
monitor_system.psutil.process_iter = forbid
monitor_system.host_readings = lambda: {}
monitor_system.probe_gpus = lambda **kw: {}
"""


def test_short_gpu_timeout_kills_and_drains_its_child(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | float] = []

    class Child:
        def communicate(self, *, timeout: float) -> tuple[bytes, bytes]:
            calls.append(timeout)
            if len(calls) == 1:
                time.sleep(timeout)
                raise subprocess.TimeoutExpired("nvidia-smi", timeout)
            return b"", b""

        def kill(self) -> None:
            time.sleep(0.025)
            calls.append("kill")

    monkeypatch.setattr(monitor_system, "_load_nvml", lambda: None)
    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: "nvidia-smi")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Child())
    try:
        assert monitor_system.probe_gpus(timeout=0.5)["gpu_reason"] == "timeout"
        assert len(calls) == 3
        run_timeout, kill, drain_timeout = calls
        assert kill == "kill"
        assert isinstance(run_timeout, float) and run_timeout > 0
        assert isinstance(drain_timeout, float) and drain_timeout > 0
        assert run_timeout + drain_timeout < 0.5
    finally:
        result = monitor_system._gpu_in_flight
        assert result is not None
        result.result(timeout=1)


@pytest.mark.parametrize("state", [
    "closed", "stalled", "stalled-reconfigure", "stalled-store", "stalled-render", "late-collection",
    "stalled-stdin", "narrow", "tiny", "tiny-ascii",
])
def test_draw_deadline_and_stdout_failures_exit_zero(state: str) -> None:
    code = _SUBPROCESS_PREAMBLE + """
from types import SimpleNamespace
from peerhub.cli import statusline_view
statusline_cmd.DRAW_DEADLINE_SECONDS = 0.6
state = sys.argv[1]
def stall(*args, **kwargs):
    time.sleep(30)
if state == "closed":
    sys.stdout.close()
elif state == "stalled-stdin":
    sys.stdin = SimpleNamespace(isatty=lambda: False, read=stall)
elif state in ("stalled", "stalled-reconfigure"):
    class Output:
        encoding = "utf-8"
        isatty = lambda self: False
        flush = lambda self: None
        write = stall if state == "stalled" else staticmethod(sys.stdout.write)
        reconfigure = stall if state == "stalled-reconfigure" else lambda *a, **kw: None
    sys.stdout = Output()
elif state == "stalled-render":
    statusline_view.render_statusline = stall
else:
    statusline_cmd._default_frame_reader = stall
os.environ["COLUMNS"] = {"narrow": "8", "tiny": "6", "tiny-ascii": "6"}.get(state, "80")
if state == "late-collection":
    draw = statusline_cmd._draw_with_status
    def start_late(*args, **kwargs):
        # Simulate the main thread resuming after its deadline, before collection begins.
        statusline_cmd.time = SimpleNamespace(monotonic=lambda: time.monotonic() + 1)
        return draw(*args, **kwargs)
    statusline_cmd._draw_with_status = start_late
glyphs = "ascii" if state == "tiny-ascii" else "unicode"
raise SystemExit(main(["--db", "pyproject.toml", "statusline", "--glyphs", glyphs]))
"""
    started = time.monotonic()
    proc = subprocess.run([sys.executable, "-B", "-c", code, state], input=b'{"model":{"id":"Example"}}',
                          capture_output=True, timeout=8)
    assert proc.returncode == 0 and not proc.stderr, (proc.returncode, proc.stderr)
    expected = {"narrow": b"busy", "tiny": "b…".encode(), "tiny-ascii": b"b~", "closed": b"", "stalled": b"",
                "stalled-reconfigure": b""}.get(state, b"peerhub: busy")
    assert proc.stdout.strip() == expected
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("state", ["import-lock", "late-result"])
def test_busy_cue_does_not_reenter_collection_imports(state: str) -> None:
    code = _SUBPROCESS_PREAMBLE + """
import threading
from types import SimpleNamespace
os.environ["COLUMNS"] = "80"
statusline_cmd.DRAW_DEADLINE_SECONDS = .25
if sys.argv[1] == "import-lock":
    class StallImport:
        def find_spec(self, name, path=None, target=None):
            if name == "peerhub.cli.statusline_view":
                threading.Event().wait(2)
                os.write(2, b"collector import resumed")
    sys.meta_path.insert(0, StallImport())
else:
    collect = statusline_cmd._draw_with_status
    def late(*args, **kwargs):
        rendered, stalled = collect(*args, **kwargs)
        assert not stalled
        statusline_cmd.time = SimpleNamespace(monotonic=lambda: time.monotonic() + 1)
        def forbidden(*args, **kwargs):
            os._exit(92)
        statusline_cmd._busy_cue = forbidden
        return rendered, stalled
    statusline_cmd._draw_with_status = late
    statusline_cmd._collect = lambda *a, **kw: "obsolete frame"
raise SystemExit(main(["statusline", "--glyphs", "ascii"]))
"""
    proc = subprocess.run([sys.executable, "-B", "-c", code, state], input=b"{}",
                          capture_output=True, timeout=8)
    assert (proc.returncode, proc.stdout.strip(), proc.stderr) == (0, b"peerhub: busy", b"")


def test_statusline_resolves_relative_config_in_session_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.core import peer_kinds
    from peerhub.extensions import monitor_read_model

    workspace = Path.cwd() / "fixture-session-workspace"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "fixture-login")
    monkeypatch.setattr(monitor_system, "host_readings", dict)
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {})
    monkeypatch.setattr(peer_kinds, "_quota_auth_identity", lambda _kind, root, **_: root.as_posix())
    monkeypatch.setattr("peerhub.cli.monitor.store_profiles", lambda _: ([], None, None))
    observed: list[str | None] = []

    def frame(*args: Any, **kwargs: Any) -> dict[str, Any]:
        observed.append(kwargs["quota_scope"]("cc"))
        return {}

    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", frame)
    args = build_parser().parse_args(["statusline"])
    envelope = json.dumps({"workspace": {"current_dir": str(workspace)}})
    statusline_cmd.draw_statusline(args, stdin=io.StringIO(envelope), store_selector=lambda _: Path(__file__))
    assert observed == [peer_kinds.quota_account_scope("cc", config_root=workspace / "fixture-login")]


def test_draw_does_not_load_validators_or_unrelated_commands() -> None:
    code = _SUBPROCESS_PREAMBLE + """
from contextlib import redirect_stdout
from io import StringIO
import sqlite3
from peerhub.core.migrations import get_migration_registry
# Exercise the real read model using an in-memory store owned by this subprocess.
conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
for migration in get_migration_registry():
    migration.apply(conn)
sqlite3.connect = lambda *args, **kwargs: conn
with redirect_stdout(StringIO()) as out:
    assert main(["--db", "pyproject.toml", "statusline", "--peerhub-entry", "--glyphs", "ascii"]) == 0
assert "RUN 0" in out.getvalue(), out.getvalue()
bad = {"jsonschema", "peerhub.cli.ask_cmd", "peerhub.cli.batch_cmd", "peerhub.cli.diag_cmd",
       "peerhub.cli.observation_cmd", "peerhub.cli.run_cmd", "peerhub.cli.statusline_install",
       "peerhub.cli.update"} & sys.modules.keys()
assert not bad, bad
"""
    proc = subprocess.run([sys.executable, "-B", "-c", code], input=b"{}", capture_output=True, timeout=10)
    assert proc.returncode == 0, proc.stderr.decode()


def _draw_scoped_store_quota(glyphs: str, no_color: bool, failure: str = "", next_outcome: str = "") -> str:
    code = _SUBPROCESS_PREAMBLE + """
import sqlite3
from datetime import datetime, timezone
from peerhub.core import peer_kinds
from peerhub.extensions import observation
from peerhub.extensions.observation_model import EvidenceState, Observation

now = 2000000000
time.time = lambda: now
os.environ["COLUMNS"] = "80"
os.environ["CLAUDE_CONFIG_DIR"] = "fixture-login"
if sys.argv[2] == "True":
    os.environ["NO_COLOR"] = "1"
else:
    os.environ.pop("NO_COLOR", None)
peer_kinds._quota_auth_identity = lambda *a, **kw: "synthetic-subscription"
scope = peer_kinds.quota_account_scope("cc")
conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
conn.executescript(observation._DDL)
for trigger in observation._TRIGGERS:
    conn.execute(trigger)
for pool, reserve, age in [("C-7D", .06, 1200), ("C-5H", .72, 12)]:
    ref = f"quota:cc:{pool}"
    conn.execute("INSERT INTO resource_pools(resource_pool_id, provider, kind) VALUES(?,?,?)",
                 (ref, "cc", "QUOTA"))
    stamp = datetime.fromtimestamp(now - age, timezone.utc).isoformat()
    observation.ObservationStore.append(conn, Observation(
        observation_id=pool, subject_ref="cc", resource_pool_ref=ref, kind="quota", source="synthetic",
        state=EvidenceState.MEASURED, observed_at=stamp, captured_at=stamp,
        payload={"remaining_fraction": reserve, "account_scope": scope, "resets_at": now + 1000,
                 "evidence_ref": "probe:cc:usage",
                 "window_started_at": now - 1600}))
if reason := sys.argv[3]:
    stamp = datetime.fromtimestamp(now - 5, timezone.utc).isoformat()
    observation.ObservationStore.append(conn, Observation(
        observation_id="failure", subject_ref="cc", kind="quota", source="quota_probe:cc",
        state=EvidenceState.ERROR, observed_at=stamp, captured_at=stamp,
        payload={"condition": "probe_failed", "reason": reason, "account_scope": scope}))
if outcome := sys.argv[4]:
    foreign = outcome.startswith("foreign")
    next_scope = "account-v1:" + "b" * 64 if foreign else scope
    success = outcome.endswith("success")
    stamp = datetime.fromtimestamp(now - 1, timezone.utc).isoformat()
    facts = ({"remaining_fraction": .82, "resets_at": now + 1000, "window_started_at": now - 1600,
              "evidence_ref": "probe:cc:usage"} if success else {"condition": "probe_failed"})
    observation.ObservationStore.append(conn, Observation(
        observation_id="next", subject_ref="cc", kind="quota",
        resource_pool_ref="quota:cc:C-5H" if success else None, source="synthetic" if success else "quota_probe:cc",
        state=EvidenceState.MEASURED if success else EvidenceState.ERROR, observed_at=stamp, captured_at=stamp,
        payload={**facts, "account_scope": next_scope}))
sqlite3.connect = lambda *args, **kwargs: conn
raise SystemExit(main(["--db", "pyproject.toml", "statusline", "--peerhub-entry",
                       "--glyphs", sys.argv[1], "--color", "always", "--max-lines", "1"]))
"""
    proc = subprocess.run([sys.executable, "-B", "-c", code, glyphs, str(no_color), failure, next_outcome], input=b"{}",
                          capture_output=True, encoding=None, timeout=8)
    assert proc.returncode == 0 and not proc.stderr
    return proc.stdout.decode("utf-8")


@pytest.mark.parametrize("glyphs", ["ascii", "unicode"])
@pytest.mark.parametrize("no_color", [False, True])
def test_draw_formats_verified_stale_store_warning(glyphs: str, no_color: bool) -> None:
    text = _draw_scoped_store_quota(glyphs, no_color)
    assert ("[" in text) is not no_color
    from peerhub._console import ANSI_ESCAPE
    from peerhub.cli.monitor_layout import cell_width

    _, quota = ANSI_ESCAPE.sub("", text).splitlines()
    assert cell_width(quota) <= 76 and quota.startswith("~12s  ")
    assert "!C " in quota and "6%?* ~20m" in quota and "C5H 72%" in quota
    assert quota.isascii() if glyphs == "ascii" else not quota.isascii()


@pytest.mark.parametrize("load_delay", [False, True])
def test_draw_peer_wide_failure_preserves_pool_age(load_delay: bool) -> None:
    from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY

    reason = QUOTA_PROBE_LOAD_DELAY if load_delay else "fixture_failure"
    quota = _draw_scoped_store_quota("ascii", True, reason).splitlines()[1]
    assert "6%?* ~20m" in quota
    if load_delay:
        assert quota.startswith("~12s  ") and "C5H 72%?*" not in quota
    else:
        assert not quota.startswith("~") and "C5H 72%?* ~12s" in quota


@pytest.mark.parametrize("outcome", ["foreign-success", "foreign-failure", "local-success"])
@pytest.mark.parametrize("load_delay", [False, True])
def test_draw_other_login_cannot_supersede_local_peer_failure(outcome: str, load_delay: bool) -> None:
    from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY

    reason = QUOTA_PROBE_LOAD_DELAY if load_delay else "fixture_failure"
    quota = _draw_scoped_store_quota("ascii", True, reason, outcome).splitlines()[1]
    if outcome == "local-success":
        assert quota.startswith("~1s  ") and "C5H 82%" in quota
    elif load_delay:
        assert quota.startswith("~12s  ") and "C5H 72%?*" not in quota
    else:
        assert "C5H 72%?* ~12s" in quota and not quota.startswith("~")


def test_seeded_quota_rows_share_monitor_order_pace_and_freshness(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.cli import monitor, monitor_format, monitor_view
    from peerhub.cli.monitor_layout import compact_age, paint_role
    from peerhub.core.quota_policy import format_pace
    from peerhub.extensions import monitor_read_model
    from tests.communication.diag.test_monitor_328 import Store

    store = Store(tmp_path)
    for name, remaining, age in (("F-5H", .9, 2), ("F-7D", .17, 2), ("Q-7D", .86, 2), ("T-7D", .08, 500)):
        store.add("cc", name, "MEASURED", age=age, remaining_fraction=remaining, evidence_ref="probe:cc:fixture",
                  resets_at=store.now + (30 if name.endswith("5H") else 7200),
                  window_started_at=store.now - (18000 if name.endswith("5H") else 3600), ttl_seconds=300)
    read = monitor_read_model.render_monitor_frame
    now = store.now
    reads: list[list[str]] = []

    def read_at(db: str, groups: list[str], *, human: bool, sample_system: bool,
                activity_reader: Any = None, quota_scope: Any = None) -> dict[str, Any]:
        reads.append(groups)
        assert human and not sample_system
        return read(db, groups, read_at=now, human=human, sample_system=sample_system,
                    activity_reader=activity_reader, quota_scope=quota_scope)

    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read_at)
    monkeypatch.setattr(monitor_system, "host_readings", lambda: {})
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {})
    args = build_parser().parse_args(["statusline", "--color", "always", "--glyphs", "ascii"])

    def draw() -> str:
        return statusline_cmd.draw_statusline(args, env={"COLUMNS": "240"}, stdin=io.BytesIO(b"{}"),
                                             stdout_encoding="ascii", store_selector=lambda _: Path(store.db))

    from peerhub._console import ANSI_ESCAPE

    output = draw()
    frame = read(str(store.db), ["capacity", "activity"], read_at=now, human=True, sample_system=False)
    frame["configured_profiles"] = monitor.store_profiles(store.db)[0]
    facts = monitor_view.frame_facts(monitor_view.prepare_payload(frame, view="plain", links=False))
    ordered = [row for row, _ in monitor_format.ordered_pools(facts.pools, pending=True)]
    names = monitor_format.pool_display_names(ordered)
    line = ANSI_ESCAPE.sub("", output).splitlines()[1]
    assert set(names) == {"F-5H", "F-7D", "Q-7D", "T-7D"}
    labels = [name.removesuffix("-7D").replace("-", "") for name in names]
    prefix, *entries = line.split("  ")
    assert prefix == "~2s"
    assert [entry.split()[0].removeprefix("!") for entry in entries] == labels
    for entry, row in zip(entries, ordered, strict=True):
        health = row["health"]
        pace = health["pace_pt"]
        value = f"{int(health['left_pct'] + 0.5)}%" + ("?" if pace is None else format_pace(pace, precision=0))
        if health["stale"]:
            assert entry == f"T ?* ~{compact_age(row['age_seconds'])}"
            assert paint_role(f"?* ~{compact_age(row['age_seconds'])}", "dim") in output
        else:
            assert entry.endswith(f" {value}")
    now += 31
    after = ANSI_ESCAPE.sub("", draw()).splitlines()[1]
    reset = next(cell for cell in after.split("  ") if cell.startswith("F5H "))
    assert reset == "F5H ?"
    assert reads == [["capacity", "activity"]] * 2


def test_duplicate_status_line_is_judged_at_the_top_level_only() -> None:
    from peerhub.cli.statusline_install import SettingsError, splice_statusline

    nested = b'{"other": {"statusLine": 1, "statusLine": 2}}'
    assert splice_statusline(nested, {"type": "command", "command": "x"}).startswith(b'{"other": {"statusLine": 1')
    with pytest.raises(SettingsError, match="duplicate statusLine"):
        splice_statusline(b'{"statusLine": 1, "statusLine": 2, "other": {}}', None)
