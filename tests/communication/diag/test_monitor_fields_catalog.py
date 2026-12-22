"""docs/monitor-fields.md against the real output of `monitor --snapshot` and `diag --plan --json`, on one seeded store."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import pytest

from peerhub.cli import monitor
from peerhub.cli.app import main
from peerhub.cli.monitor_legend import FRAME_SECTIONS
from peerhub.extensions import monitor_system, profile_stats
from peerhub.extensions.observation_model import EvidenceState, Observation
from peerhub.extensions.usage_normalization import normalize_provider_usage
from tests.communication.diag.test_monitor_328 import Store
from tests.communication.diag.test_monitor_329 import account
from tests.communication.diag.test_monitor_activity import (  # noqa: F401  (db is a fixture)
    NOW, caller, claim, db, delivery, iso)
from tests.communication.diag.test_monitor_leads import reader, session
from tests.communication.diag.test_monitor_recent_store import finished, session_row
from tests.communication.fakes.runtime import NativeRuntimeTarget
from tests.communication.harness.bridge import BridgeHarness
from tests.communication.harness.clock import ManualClock
from tests.communication.helpers import req

pytestmark = [pytest.mark.integration, pytest.mark.diag]

CATALOG = Path(__file__).resolve().parents[3] / "docs" / "monitor-fields.md"
PLAN_TABLE = "diag --plan --json"
WHEN = "(when present"
_OUTPUTS: dict[str, str] = {}  # the seeded runs, made once by whichever test asks first


def _seed(db_path: str, root: Path) -> None:
    store = Store(root)  # the same workspace as `db`
    for peer in ("user", "cc", "cx"):
        store.h.create_peer({"peer_id": peer})
    for peer, pool, left, source in (
            ("cc", "C-5H", 0.7, "claude_cli_usage"), ("cc", "C-7D", 0.624125, "claude_cli_usage"),
            ("ag", "G-5H", 0.9, "agy_cli_usage"), ("ag", "G-7D", 0.8, "agy_cli_usage")):
        store.measured(peer, pool, age=20, remaining=left, source=source, evidence_ref=f"probe:{peer}:usage")
    store.add("cc", "F-7D", "MEASURED", age=20, source="claude_cli_usage", evidence_ref="probe:cc:usage",
              remaining_fraction=0.81, resets_at=NOW + 90000, window_started_at=NOW - 90000,
              facts_report={"status": "ok", "reasons": [], "checks": {}, "check_dates": {}, "checked_at": None})
    codex = {"source": "codex_app_server", "evidence_ref": "probe:cx:app-server"}
    store.add("cx", "X-7D", "MEASURED", age=7200, remaining_fraction=0.5, window_started_at=NOW - 90000,
              resets_at=NOW + 500000, **codex)  # with the next row: an early restart
    store.measured("cx", "X-7D", age=20, remaining=0.0, **codex)
    stamp = iso(NOW - 30)
    store.obs.persist(Observation(
        observation_id="credit", subject_ref="cx", kind="reset_credit", resource_pool_ref=None, source=codex["source"],
        state=EvidenceState("MEASURED"), observed_at=stamp, captured_at=stamp,
        payload={"available_count": 1, "nearest_expires_at": NOW + 86400}))
    account(store, "cc", plan="pro", plan_status="reported", login_token_expires_at=int(NOW + 3600),
            login_expiry_status="reported", auth_method="claude.ai")
    _deliver(root, iso(NOW - 45))  # before the raw rows: the Bridge numbers its own

    done = finished(db_path, "s-done")
    session_row(db_path, "s-done", "cc", 2, delivery_id=done)
    claim(db_path, "s-run", "cc")
    delivery(db_path, "s-run", "cc", caller_detail=caller(host="other-host"))  # no process probe: stays running
    claim(db_path, "s-bad", "cx", expires=NOW - 60)
    delivery(db_path, "s-bad", "cx", certainty="TERMINAL", terminal_at=iso(NOW - 60), result={"error": "boom"},
             caller_detail=caller())


def _deliver(root: Path, created_at: str) -> None:
    """One delivery through the Bridge: execution scopes, usage telemetry and a bound session."""
    live = BridgeHarness(root / "ws", ManualClock(NOW - 45))
    live.create_stream({"stream_id": "s-live", "members": ["user", "cc"]})
    binding = "cc.standard/claude-haiku-5-5/default"
    live.append_record(req(body="Summarize the fixture", author="user", stream="s-live", key="ask:live", kind="prompt",
                           created_at=created_at, targets=["cc"],
                           metadata={"runtime_kind": "cc", "binding": binding, "session_selector": "fresh"}))
    runtime = NativeRuntimeTarget(binding=binding, native=True)
    runtime.session_binding = lambda: {"profile": "cc.standard", "model": "claude-haiku-5-5", "effort": "high",
                                       "writable": False}
    runtime.runtime_kind = "cc"
    reported = {"input_tokens": 1000, "output_tokens": 250, "cache_read_input_tokens": 500,
                "cache_creation_input_tokens": 100}
    telemetry = {"schema_version": 1, "scope": "session_cumulative", "source": "cc.result.usage", "reported": reported,
                 "normalized": normalize_provider_usage("cc", reported), "coverage": {"state": "MEASURED", "reason": None}}
    runtime.script_deliver(("started", "s-live"), ("terminal", {
        "response": "fixture reply", "vendor_session": {"id": "native-s-live"}, "provider_telemetry": telemetry}))
    assert live.delivery_cycle("cc", "s-live", runtime).status == "delivered"


def _fix_host(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Freeze the clock and replace host readings, so the output does not depend on this machine."""
    monkeypatch.setattr("time.time", lambda: NOW)
    monkeypatch.setattr(profile_stats, "datetime", type("Clock", (datetime,), {
        "now": classmethod(lambda cls, tz=None: datetime.fromtimestamp(NOW, tz))}))
    monkeypatch.setenv("COLUMNS", "200")  # wide enough for every column
    monkeypatch.chdir(root)  # no workspace config from the checkout
    ram = type("Ram", (), {"available": 12.34 * 1024**3, "total": 32 * 1024**3})
    monkeypatch.setattr(psutil, "virtual_memory", lambda: ram)
    monkeypatch.setattr(psutil, "cpu_percent", lambda **_: 7.0)
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {
        "gpu_status": "ok", "gpu_observed_at": NOW, "gpu_reason": None,
        "gpus": [{"index": 0, "name": "g", "utilization_pct": 5, "vram_used_mib": 1024, "vram_total_mib": 8192}]})
    monkeypatch.setattr(monitor, "_lead_reader", reader([session(
        cache_read_tokens=90000, cache_write_tokens=2000, output_tokens=500, session_start_tokens=20000)]))


@pytest.fixture
def outputs(db, tmp_path, monkeypatch, capsys) -> dict[str, str]:  # noqa: F811
    if not _OUTPUTS:
        _fix_host(monkeypatch, tmp_path)
        _seed(str(db), tmp_path)
        snapshot = ["monitor", "--snapshot", "--no-probe"]
        for name, args in (
                ("json", [*snapshot, "--group", "all", "--json"]),
                ("plain", [*snapshot, "--view", "plain"]),
                ("expanded", [*snapshot, "--group", "all", "--view", "plain", "--expand"]),
                ("plan", ["diag", "--plan", "--json"])):
            assert main(["--db", str(db), *args]) == 0, name
            _OUTPUTS[name] = capsys.readouterr().out
    return _OUTPUTS


def _tables() -> dict[int, tuple[str, list[list[str]]]]:
    """Each `## ` section with a table: its title and the rows as [item, terminal label, JSON path, meaning]."""
    tables: dict[int, tuple[str, list[list[str]]]] = {}
    title = ""
    for number, line in enumerate(CATALOG.read_text(encoding="utf-8").splitlines()):
        if line.startswith("## "):
            title = line[3:]
        elif line.startswith("| Item |"):
            tables[number] = (title, [])
        elif line.startswith("|") and tables and not line.startswith("|---"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            assert len(cells) == 4, line
            tables[max(tables)][1].append(cells)
    return tables


def _entries(column: int, *, plan: bool | None = None) -> dict[str, bool]:
    """The backticked names of one column, each with True when its cell says `(when present: ...)`."""
    found: dict[str, bool] = {}
    for title, rows in _tables().values():
        if plan is not None and plan != (title == PLAN_TABLE):
            continue
        for row in rows:
            cell = row[column]
            names, mark, condition = cell.partition(WHEN)
            if mark:
                assert re.match(r": \S.*\)$", condition), f"a mark needs its condition: {cell}"
            tokens = re.findall(r"`([^`]+)`", names)
            assert tokens or cell == "-", f"write `-` or a backticked name: {cell!r}"
            for token in tokens:
                found[token] = found.get(token, True) and bool(mark)
    return found


def _pattern(path: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\[\]|\{\}|[^.\[\]{}]+", path))


def _matches(pattern: tuple[str, ...], node: tuple[str, ...]) -> bool:
    return len(pattern) == len(node) and all(p == n or (p == "{}" and n != "[]") for p, n in zip(pattern, node))


def _walk(value: Any, node: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], bool]]:
    """Every node below `value` as (segments, is_leaf); an empty list or map is a leaf."""
    children = (list(value.items()) if isinstance(value, dict)
                else [("[]", item) for item in value] if isinstance(value, list) else [])
    found = [(node, not children)] if node else []
    for key, child in children:
        found.extend(_walk(child, (*node, key)))
    return found


def test_the_catalog_has_one_table_per_section_in_frame_order():
    titles = [title for title, _ in _tables().values()]
    assert titles == [*FRAME_SECTIONS.values(), "Envelope and groups", PLAN_TABLE]


def test_every_output_path_is_in_the_catalog(outputs):
    patterns = [_pattern(path) for path in _entries(2, plan=False)]
    leaves = {node for node, leaf in _walk(json.loads(outputs["json"])) if leaf}
    missing = sorted(".".join(node) for node in leaves if not any(_matches(p, node) for p in patterns))
    assert not missing, f"add to {CATALOG.name}: {missing}"
    keys = set(json.loads(outputs["plan"])) - set(_entries(2, plan=True))
    assert not keys, f"add to the `{PLAN_TABLE}` table: {sorted(keys)}"


def test_every_catalog_path_is_in_the_output_or_says_when(outputs):
    nodes = {node for node, _ in _walk(json.loads(outputs["json"]))}
    keys = {(key,) for key in json.loads(outputs["plan"])}
    wrong: list[str] = []
    for plan, present in ((False, nodes), (True, keys)):
        for path, when in _entries(2, plan=plan).items():
            if any(_matches(_pattern(path), node) for node in present) == when:
                wrong.append(f"{path}: {'marked but present' if when else 'absent and not marked'}")
    assert not wrong, wrong


def _label_pattern(label: str) -> str:
    return rf"(?<![A-Za-z]){re.escape(label)}(?![A-Za-z])"


def test_headings_and_columns_match_the_terminal_labels(outputs):
    labels = _entries(1)
    text = outputs["plain"] + outputs["expanded"]
    unknown: set[str] = set()
    for line in text.splitlines():
        heading = re.match(r"\s*(?:-- )?([A-Z]{2,}(?: details)?)(?=\s|$)", line)
        if heading is None:
            continue
        if heading[1] not in labels:
            unknown.add(heading[1])
        cells = re.split(r"\s{2,}", line.strip())
        if len(cells) >= 3:  # a table head: every word in it must be a catalog label
            rest = " ".join(word for word in " ".join(cells).split() if not any(c.isdigit() for c in word))
            for label in sorted(labels, key=len, reverse=True):
                rest = re.sub(_label_pattern(label), " ", rest)
            unknown.update(re.findall(r"[A-Za-z][\w@/()-]*", rest))
    assert not unknown, f"terminal headings or columns missing from {CATALOG.name}: {sorted(unknown)}"
    wrong = [f"{label}: {'marked but shown' if when else 'not shown and not marked'}"
             for label, when in labels.items() if bool(re.search(_label_pattern(label), text)) == when]
    assert not wrong, wrong


def _percent_left(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".") + "%"  # the catalog's LEFT rounding


def test_the_terminal_shows_the_json_values_rounded(outputs):
    frame = json.loads(outputs["json"])
    text = outputs["expanded"]

    rows = dict(re.findall(r"^\s+(?:\S\S |[a-z]{2} )([A-Z0-9]+-\w+)\s+(.+)$", text, re.M))
    pools = frame["decision"]["pools"]
    assert len(pools) == 6
    for pool in pools:
        state, _bar, left, pace = rows[pool["ref"].rsplit(":", 1)[1]].split()[:4]
        assert (state, left, pace.rstrip("!")) == (
            pool["state"], _percent_left(pool["left_pct"]), f"{pool['pace_pp']:+.2f}"), pool["ref"]

    activity = frame["groups"]["activity"]["data"]
    running = activity["counts"]["running"]
    assert f"| {running} running |" in text and re.search(rf"^RUNNING {running}\b", text, re.M)

    system = frame["groups"]["system"]["data"]
    assert f"RAM {system['ram_free_gb']:.1f}/{system['ram_total_gb']:.1f} GiB free" in text

    (lead,) = activity["leads"]
    assert f"{int(lead['session']['context_pct'])}% (" in text
    (ask,) = [a for a in activity["asks"] if a["session"] and a["session"]["context"]["percent"] is not None]
    assert re.search(rf"ctx \S+ {int(ask['session']['context']['percent'])}%", text)
