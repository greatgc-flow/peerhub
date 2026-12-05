"""Pin complete monitor snapshots at the CLI boundary."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from peerhub import _console, _version
from peerhub.cli import app, monitor, store_select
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


def snapshot(monkeypatch: pytest.MonkeyPatch, output: str, detail: str) -> str:
    width, tty = OUTPUTS[output]
    stream = SnapshotStream(tty)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stream)
        patch.setattr(_console, "_console_mode", lambda: None)
        patch.setattr(_console, "enable_vt", lambda: tty)
        patch.setattr(_console.FrameOutput, "width", staticmethod(lambda: width))
        patch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (width, 37)))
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
    key = f"{output}-{'expand' if detail == 'expand' else 'compact'}"
    assert snapshot(monkeypatch, output, detail).encode("utf-8") == expected[key].encode("utf-8")
