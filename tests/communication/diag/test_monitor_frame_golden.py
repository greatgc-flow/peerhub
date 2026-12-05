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
from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.extensions import monitor_read_model
from tests.communication.diag.test_monitor_expand_rich import detail_payload
from tests.communication.diag.test_monitor_plain_golden import GOLDEN_GUIDE_URL, PROFILES

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "monitor" / "frames.json"
OUTPUTS = {"pipe": (100, False), "tty80": (80, True), "tty100": (100, True)}


class SnapshotStream(io.StringIO):
    encoding = "utf-8"

    def __init__(self, tty: bool) -> None:
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def snapshot(monkeypatch: pytest.MonkeyPatch, output: str, detail: str, *, height: int = 37, vt: bool | None = None) -> str:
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
        patch.setattr(monitor, "_cached_profiles", lambda *_: PROFILES)
        patch.setattr(monitor, "_monitor_exclusions", lambda *_: "")
        patch.setattr(monitor, "_usable_rows", lambda *_: [])
        patch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: detail_payload())
        options = [] if detail == "default" else [f"--{detail}"]
        assert app.main(["--db", "fixture.db", "monitor", "--snapshot", "--group", "all", *options]) == 0
    return stream.getvalue()


@pytest.mark.parametrize("output", OUTPUTS)
@pytest.mark.parametrize("detail", ["default", "compact", "expand"])
def test_snapshot_matches_baseline(monkeypatch, output, detail):
    expected = json.loads(GOLDEN.read_bytes())
    mode = "compact" if output == "pipe" and detail == "default" else detail
    key = f"{output}-{mode}"
    assert snapshot(monkeypatch, output, detail).encode("utf-8") == expected[key].encode("utf-8")


@pytest.mark.parametrize("output", ["tty80", "tty100"])
@pytest.mark.parametrize("vt", [False, True])
def test_adaptive_viewport_keeps_running_ids_and_recent(output, vt, monkeypatch):
    width, _ = OUTPUTS[output]
    screen = snapshot(monkeypatch, output, "default", height=19, vt=vt)
    plain = _console.ANSI_ESCAPE.sub("", screen)
    assert len(plain.splitlines()) <= 17
    assert all(cell_width(line) < width for line in plain.splitlines())
    assert all(f"{i:012x}" in plain for i in range(1, 5))
    assert all(pool in plain for pool in ("3P-7D", "A-7D", "X-5H"))
    assert "RECENT 4" in plain
    assert "QUOTA " not in plain
    assert re.search(r"^\+\d+ hidden: .+ \(--expand\)$", plain, re.MULTILINE)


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
    assert pools[:3] == ["X-7D", "X-5H", "3P-7D"]
    assert pools.index("3P-7D") < pools.index("A-7D")
    assert asks == [f"{i:012x}" for i in range(1, 5)]
    activity["asks"].reverse()
    capacity["observations"].reverse()
    payload["display_elapsed_seconds"] = 600  # fresh measurements age past their TTL
    assert ordered(100, 50) == (pools, asks)
    short_pools, short_asks = ordered(80, 15)
    assert short_pools == pools[:len(short_pools)]
    assert short_asks == asks
    payload.pop("display_elapsed_seconds")
    child = next(row for row in capacity["observations"] if str(row.get("pool_ref")).endswith("C-5H"))
    reading = {"remaining_fraction": 0.01}
    child.update(measurements=reading, last_measurements=reading)
    changed, _ = ordered(100, 50)
    assert changed[4:7] == ["C-7D", "C-5H", "A-7D"]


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
    assert short.endswith("+2 hidden: 1 detail, legends (--expand)\n")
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
    screen = render_grouped_frame(payload, width=100, height=27, adaptive=True)
    assert "usable 24h" in screen and "cx.effort 100%" in screen
    assert screen.index("usable 24h") < screen.index("RECENT 4") < screen.index("cx login out")
    assert "ag login ok" not in screen and "SESSIONS" not in screen


def test_adaptive_pool_tree_and_notes_fit_in_priority_order(monkeypatch):
    def frame(height):
        return _console.ANSI_ESCAPE.sub("", snapshot(monkeypatch, "tty100", "default", height=height))

    short, tall = frame(19), frame(37)
    assert re.search(r"(?m)^ cx X-7D .*\n +└─ X-5H +× out", tall)
    assert re.search(r"(?m)^ cc C-7D .*\n +└─ C-5H ", tall)
    assert re.search(r"(?m)^ ag A-7D .*~9m", tall)
    assert not re.search(r"\bAGE\b|\b10s\b", tall)
    assert tall.index("   └─ X-5H") < tall.index("ag 3P-7D") < tall.index("ag A-7D")
    for note in ("cx reset credits", "gap vs ", "monitor open ID"):
        assert note in tall and note not in short
    assert tall.index("000000000004") < tall.index("monitor open ID") < tall.index("RECENT 4")
