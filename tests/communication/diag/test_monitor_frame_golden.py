"""Pin complete monitor snapshots at the CLI boundary."""
from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

import pytest

from peerhub import _console, _version
from peerhub.cli import app, monitor, store_select
from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS, cell_width
from peerhub.cli.monitor_quota_view import POOLS_CAP
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.extensions import monitor_read_model
from peerhub.extensions.diag import DiagnosticReport, Section
from tests.communication.diag.test_monitor_activity_view import ask, pool
from tests.communication.diag.test_monitor_expand_rich import detail_payload
from tests.communication.diag.test_monitor_plain_golden import GOLDEN_GUIDE_URL, PROFILES, _payload

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "monitor" / "frames.json"
OUTPUTS = {"pipe": (100, False), "tty80": (80, True), "tty100": (100, True)}
SYSTEM = {"version": "0.0.1.dev0", "ram_free_gb": 6.6, "ram_total_gb": 32, "cpu_busy_pct": 33,
          "disk_free_gb": 260, "disk_total_gb": 1900, "gpu_status": "partial",
          "gpus": [{"index": 0, "name": "Mock GPU", "utilization_pct": 72, "vram_used_mib": 8192, "vram_total_mib": 12288},
                   {"index": 1, "name": "Mock GPU", "utilization_pct": None, "vram_used_mib": 2048, "vram_total_mib": 16384}]}
TOKEN_ROWS = [{"profile": "cx.effort", "usable_pct": None, "usable": 0, "failed": 0,
               "tokens": {"model": "gpt-6.2-sol", "input_tokens": 35_000_000, "output_tokens": 120_000,
                          "cache_read_pct": 91, "cache_write_tokens": 1_200_000, "cache_hits": 47, "asks": 52,
                          "uses": 3, "fresh_in": 3_000_000}}]


class SnapshotStream(io.StringIO):
    encoding = "utf-8"

    def __init__(self, tty: bool) -> None:
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def snapshot(monkeypatch: pytest.MonkeyPatch, output: str, detail: str, *, height: int = 37, vt: bool | None = None,
             dashboard: bool = False) -> str:
    width, tty = OUTPUTS[output]
    stream = SnapshotStream(tty)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stream)
        patch.setattr(_console, "_console_mode", lambda: None)
        patch.setattr(_console, "enable_vt", lambda: tty if vt is None else vt)
        patch.setattr(_console.FrameOutput, "width", staticmethod(lambda: width))
        patch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (width, height)))
        patch.setattr(_version, "__version__", "0.0.1.dev0")
        patch.setenv("TERM", "xterm")
        patch.setenv("PEERHUB_GUIDE_URL", GOLDEN_GUIDE_URL)
        for name in ("NO_COLOR", "FORCE_COLOR", "COLORTERM", "PEERHUB_NO_LINKS", "PEERHUB_MONITOR_TEXT",
                     "PEERHUB_MONITOR_VIEW", "PEERHUB_DB"):
            patch.delenv(name, raising=False)
        patch.setattr(app, "select_store", lambda *a, **kw: store_select.StoreSelection("fixture.db", "explicit"))
        patch.setattr(store_select, "report_missing_store", lambda *a, **kw: False)
        patch.setattr(store_select, "select_store", lambda *a, **kw: store_select.StoreSelection("fixture.db", "default"))
        patch.setattr(monitor, "_profile_fingerprints", lambda *_: ())
        profiles = PROFILES
        if dashboard:
            rate = {"model": "mock-cx", "input": 50, "cached": 2.5, "output": 250, "unit": "credits",
                    "checked": "2025-01-01", "source": "https://example.test/pricing"}
            bench = {"checked": "2026-10-26", "model": "mock-cx", "effort": "medium", "task": "Parser review",
                     "score": "115/115", "score_pct": 100, "seconds": 22, "cost": .04, "evidence": "bench/parser"}
            profiles = [{**profile, "rate": rate, "bench": bench, "cost_effort": "medium",
                         "_cost_mapping": {"pools": profile["fields"]["pools"]["value"], "mapping": "verified",
                                           "tier": "standard"}}
                        if profile["profile"] in {"cc.effort", "cx.effort"} else profile for profile in profiles]
            patch.setattr("peerhub.extensions.dispatch_policy.WorkspacePact.configured", lambda: None)
        patch.setattr(monitor, "_cached_profiles", lambda *_: profiles)
        patch.setattr(monitor, "_monitor_exclusions", lambda *_: "")
        patch.setattr(monitor, "_usable_rows", lambda *_: TOKEN_ROWS if dashboard else [])
        payload = detail_payload()
        if dashboard:
            payload["groups"]["system"] = {"status": "OK", "data": SYSTEM}
            payload["groups"]["context"]["data"]["actors"] = [
                {"role": "peer", "label": "cx review", "state": "resumed", "used_tokens": 80000,
                 "limit_tokens": 200000, "binding": {"model": "mock-cx"}},
            ]
            quota = payload["groups"]["capacity"]["data"]["observations"]
            items = [{**row, "subject_ref": row["peer_id"], "resource_pool_ref": row["pool_ref"],
                      "payload": {**row["last_measurements"], "resets_at": row["resets_at"]}}
                     for row in quota if row["state"] == "MEASURED" and row["last_measurements"]]
            report = DiagnosticReport("OK", payload["read_at"], {}, {
                "observations": Section("observations", "OK", {"items": items}),
                "resource_pools": Section("resource_pools", "OK", {"pools": []})})
            patch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: report)
        patch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: payload)
        options = [] if detail == "default" else [f"--{detail}"]
        assert app.main(["--db", "fixture.db", "monitor", "--snapshot", "--group", "all", *options]) == 0
    return stream.getvalue()


@pytest.mark.parametrize("output", OUTPUTS)
@pytest.mark.parametrize("detail", ["default", "compact", "expand"])
def test_snapshot_matches_baseline(monkeypatch, output, detail):
    screen = snapshot(monkeypatch, output, detail)
    assert_snapshot_matches_baseline(screen, output, detail)
    if output == "pipe":
        assert screen.splitlines()[1] == "DB explicit ok"
        assert "q quit" not in screen


def assert_snapshot_matches_baseline(actual: str, output: str, detail: str) -> None:
    expected = json.loads(GOLDEN.read_bytes())
    mode = "compact" if output == "pipe" and detail == "default" else detail
    key = f"{output}-{mode}"
    assert actual.encode("utf-8") == expected[key].encode("utf-8")


def assert_dashboard_rows_preserved(screen: str, baseline: str) -> None:
    def pool_rows(text: str) -> list[str]:
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("POOLS"))
        return [line for line in lines[start + 1:] if re.match(r"^ (?:cc|cx|ag|   `- ) +[A-Z0-9]+-\d+[HD] ", line)
                and ("#" in line or "=" in line or "--" in line)][:9]

    assert pool_rows(screen) == pool_rows(baseline)


def test_full_dashboard_fixture_pins_new_rows_only(monkeypatch):
    fixtures = json.loads(GOLDEN.read_bytes())
    screen = snapshot(monkeypatch, "pipe", "expand", dashboard=True)
    assert screen.encode("utf-8") == fixtures["full-dashboard"].encode("utf-8")
    assert screen.splitlines()[0].startswith("PeerHub 0.0.1.dev0 | 23:46Z")
    assert "[#########.] 91%" in screen and "47/52" in screen
    assert "80K/200K" in screen and "mock-cx" in screen and "8.0/12.0 GiB" in screen
    lines = screen.splitlines()
    system = next(i for i, line in enumerate(lines) if line.startswith("SYSTEM"))
    assert lines[system + 1].lstrip().startswith("DISK ")
    assert lines[system + 2].startswith("DECIDE")
    assert " NEXT   cc.effort" in screen and "COST " not in screen
    assert_dashboard_rows_preserved(screen, fixtures["pipe-expand"])


def test_compact_decision_snapshot_matches_golden(monkeypatch):
    screen = snapshot(monkeypatch, "pipe", "compact", dashboard=True)
    assert screen == json.loads(GOLDEN.read_bytes())["compact-dashboard"]
    assert "DECIDE" in screen and "COST " not in screen


def test_lead_cache_note_replaces_context_in_the_decision_block(monkeypatch):
    note = "LEAD abcd1234 210k, cache expired 40m ago: hand off, start fresh (next ~$1.68)"
    monkeypatch.setattr("peerhub.cli.diag_plan_view.lead_cache_line", lambda *_: note)
    normal = snapshot(monkeypatch, "pipe", "expand", dashboard=True)
    assert normal.count(" " + note) == 1 and " LEAD   ? context" not in normal
    short = snapshot(monkeypatch, "tty100", "default", height=16, dashboard=True)
    assert note not in short


def test_bounded_expand_keeps_decision_families_with_many_recent_asks(monkeypatch):
    payload = detail_payload()
    payload["groups"]["activity"]["data"]["asks"] = [ask("done", name=f"recent-{i}") for i in range(50)]
    monkeypatch.setattr(sys.modules[__name__], "detail_payload", lambda: payload)
    screen = re.sub(r"\x1b\[[0-9;]*m", "", snapshot(monkeypatch, "tty100", "expand", height=40, dashboard=True))
    assert "DECIDE" in screen and "cc * effort@medium" in screen and "cx   effort@medium" in screen
    assert "POOLS" in screen and "hidden" in screen


def test_golden_rejects_unrelated_pools_change(monkeypatch):
    baseline = json.loads(GOLDEN.read_bytes())["pipe-expand"]
    screen = snapshot(monkeypatch, "pipe", "expand", dashboard=True)
    assert_dashboard_rows_preserved(screen, baseline)
    lines = screen.splitlines(keepends=True)
    pool_row = next(i + 1 for i, line in enumerate(lines) if line.startswith("POOLS"))
    lines[pool_row], changed = re.subn(r"\d+(?=%)", "999", lines[pool_row], count=1)
    assert changed == 1
    with pytest.raises(AssertionError):
        assert_dashboard_rows_preserved("".join(lines), baseline)


@pytest.mark.parametrize("output", ["tty80", "tty100"])
@pytest.mark.parametrize("vt", [False, True])
def test_adaptive_frame_keeps_pools_open_before_running_and_recent(output, vt, monkeypatch):
    # #799: the frame without a key reader is the adaptive document; height is given back in the D1 order.
    # Owner 2026-12-12: POOLS is open by default, so every family stays and the blocks below give way.
    width, _ = OUTPUTS[output]
    screen = snapshot(monkeypatch, output, "default", height=19, vt=vt)
    plain = _console.ANSI_ESCAPE.sub("", screen)
    lines = plain.splitlines()
    assert len(lines) <= 17
    assert all(cell_width(line) < width for line in lines)
    assert all(pool in plain for pool in ("3P-7D", "3P-5H", "A-7D", "X-7D", "X-5H"))
    assert not any(re.match(r"\+\d+ pools", line) for line in lines)
    assert "rank-r1/ag" not in plain and "QUOTA " not in plain and "LEADS" not in plain
    assert re.match(r"\+\d+ rows hidden ", lines[-1]) and "Coverage" not in plain  # the coverage line gives way first


@pytest.mark.parametrize("pool_count", [6, POOLS_CAP + 2])
def test_adaptive_pools_claim_rows_before_recent(pool_count: int) -> None:
    asks = [ask("ok", name=f"done-{i:03}", age=60.0 * (i + 1), exact=True) for i in range(150)]
    observations = [pool("ag", "3P-7D", 0.0)]
    observations.extend(pool("ag", f"P{i}-7D", .75) for i in range(pool_count - 1))
    height = 50
    screen = render_grouped_frame(_payload(asks, observations), width=100, height=height, adaptive=True)
    lines = screen.splitlines()

    assert len(lines) <= height - FRAME_TRAILING_ROWS
    assert f"POOLS {pool_count}" in screen
    pool_rows = re.findall(r"(?m)^ ag (\S+-7D) ", screen)
    assert len(pool_rows) == pool_count  # POOLS is open past POOLS_CAP (owner 2026-12-12)
    assert len(set(pool_rows)) == len(pool_rows)
    assert pool_rows[-1] == "3P-7D"
    assert "RECENT 150" in screen and "done-000" not in screen and "done-149" not in screen
    assert not [line for line in lines if re.match(r"\+\d+ pools", line)]


def test_adaptive_order_follows_read_facts_and_survives_resize():
    payload = detail_payload()
    activity = payload["groups"]["activity"]["data"]
    capacity = payload["groups"]["capacity"]["data"]
    payload["selected_groups"] = ["activity", "capacity"]

    def ordered(width, height):
        screen = render_grouped_frame(payload, width=width, height=height, adaptive=True)
        ids = re.findall(r"(?<![0-9a-f])00000000000[1-4]", screen)
        pools = re.findall(r"(?m)^ (?:ag|cc|cx|   [└├]─) +(\S+)", screen.split("RUNNING", 1)[0])
        return pools, ids

    pools, asks = ordered(100, 50)
    assert pools == ["C-7D", "C-5H", "A-7D", "3P-7D", "3P-5H", "G-5H", "F-7D", "X-7D", "X-5H"]
    assert asks == [f"{i:012x}" for i in (4, 1, 2, 3)]
    activity["asks"].reverse()
    capacity["observations"].reverse()
    assert ordered(100, 50) == (pools, asks)
    payload["display_elapsed_seconds"] = 600  # fresh measurements age past their TTL
    aged_pools, aged_asks = ordered(100, 50)
    assert aged_pools == ["C-7D", "C-5H", "A-7D", "X-7D", "X-5H", "3P-7D", "3P-5H", "G-5H", "F-7D"]
    assert aged_asks == asks
    short_pools, short_asks = ordered(80, 15)
    assert short_pools == aged_pools[:len(short_pools)]
    assert short_asks == asks[:len(short_asks)]  # open POOLS may fill a short frame (owner 2026-12-12)
    payload.pop("display_elapsed_seconds")
    child = next(row for row in capacity["observations"] if str(row.get("pool_ref")).endswith("C-5H"))
    reading = {"remaining_fraction": 0.01}
    child.update(measurements=reading, last_measurements=reading)
    changed, _ = ordered(100, 50)
    parent = changed.index("C-7D")
    assert changed[parent:parent + 3] == ["C-7D", "C-5H", "A-7D"]


@pytest.mark.parametrize("width", [80, 100])
def test_adaptive_hidden_counts_a_wrapped_session_once(width):
    payload = {"status": "OK", "selected_groups": ["context"], "groups": {
        "context": {"status": "OK", "data": {"sessions": [
            {"peer_id": "cx", "context": {"state": "MEASURED", "percent": 36}},
            {"peer_id": "ag", "context": {"state": "UNKNOWN", "reason": "long provider status " * 12}},
        ]}},
    }}
    short = render_grouped_frame(payload, width=width, height=6, adaptive=True)
    tall = render_grouped_frame(payload, width=width, height=50, adaptive=True)
    assert "cx " in short and "long provider status" not in short
    assert short.splitlines()[-1] == "+1 row"  # the fold line counts the wrapped entry once
    assert sum("long provider status" in line for line in tall.splitlines()) > 1
    assert " hidden" not in tall


def test_adaptive_usable_and_account_problems_claim_space_before_detail():
    payload = detail_payload()
    payload["_usable_rows"] = [{"profile": "cx.effort", "usable_pct": 100, "usable": 3,
                                "failed": 0, "input_per_usable": 1200}]
    payload["selected_groups"] = ["activity", "capacity", "sessions"]
    payload["groups"]["capacity"]["data"]["accounts"] = [
        {"peer_id": "ag", "logged_in": True, "stored_state": "MEASURED"},
        {"peer_id": "cx", "logged_in": False, "stored_state": "MEASURED"},
    ]
    from peerhub.cli.monitor_view import document_rows

    rows = document_rows(payload, width=100, height=32)
    assert next(row for row in rows if row.id == "head:recent").fold == "closed"
    assert not any("cx login out" in row.text or "ag login ok" in row.text for row in rows)
    details = next(row.details for row in rows if row.id == "head:pools")
    assert any("cx login out" in line for line in details) and any("ag login ok" in line for line in details)


def test_adaptive_pool_tree_and_notes_fit_in_priority_order(monkeypatch):
    def frame(height):
        return _console.ANSI_ESCAPE.sub("", snapshot(monkeypatch, "tty100", "default", height=height))

    short, tall = frame(19), frame(37)
    assert "ATTN 2" in tall.splitlines()[0]
    assert not any(re.match(r"\+\d+ pools", line) for line in tall.splitlines())
    assert re.search(r"(?m)^ cc C-7D .*\n +└─ C-5H ", tall)
    assert re.search(r"(?m)^ ag A-7D .*~9m", tall)
    assert not re.search(r"\bAGE\b|\b10s\b", tall)
    assert tall.index("ag A-7D") < tall.index("ag 3P-7D") < tall.index("   └─ 3P-5H")
    for note in ("cx reset credits", "gap vs ", "monitor open ID"):
        assert note in tall and note not in short
    assert tall.index("000000000004") < tall.index("000000000001") < tall.index("monitor open ID") < tall.index("RECENT 4")


def test_short_adaptive_frame_keeps_an_overdue_run_visible() -> None:
    # Owner 2026-12-12: POOLS stays open, so a short printed frame counts RUNNING in its hint; a taller one shows it.
    payload = detail_payload()
    payload["selected_groups"] = ["activity", "capacity"]
    short = render_grouped_frame(payload, width=80, height=13, adaptive=True)
    assert re.search(r"(?m)^\+\d+ rows hidden", short)
    assert not any(re.match(r"\+\d+ pools", line) for line in short.splitlines())
    tall = render_grouped_frame(payload, width=80, height=24, adaptive=True)
    assert re.search(r"(?m)^.*overdue +000000000004\b", tall)
