"""Status-line quota display and account isolation."""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from peerhub.cli.statusline_cmd import run_statusline_draw
from peerhub.core.peer_kinds import QUOTA_ACCOUNT_SCOPE_PREFIX, quota_account_scope
from peerhub.extensions import monitor_system
from peerhub.extensions.diag_quota import quota_verdict
from peerhub.extensions.observation_model import EvidenceState, Observation, ResourcePool
from peerhub.extensions.quota_capture import quota_refresh_lock
from tests.communication.harness.observation import ObservationHarness

FIVE_HOUR = "quota:cc:C-5H"
WEEK = "quota:cc:C-7D"

StatuslineDraw = Callable[[Path, dict[str, object]], tuple[str, float]]


@pytest.fixture
def draw(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> StatuslineDraw:
    monkeypatch.setattr(monitor_system, "host_readings", dict)
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda **_: {})

    def run(db: Path, envelope: dict[str, object]) -> tuple[str, float]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(envelope)))
        start = time.monotonic()
        assert run_statusline_draw(["--db", str(db), "statusline", "--glyphs", "ascii"]) == 0, (
            "prerequisite failed: status-line draw was unsuccessful")
        elapsed = time.monotonic() - start
        line = capsys.readouterr().out.strip()
        assert line, "prerequisite failed: status-line did not flush a frame"
        return line, elapsed

    return run


def _cc_scope(root: Path, identity: str) -> str:
    root.mkdir(exist_ok=True)
    (root / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": identity}}), encoding="utf-8")
    scope = quota_account_scope("cc", env={"CLAUDE_CONFIG_DIR": str(root)})
    assert scope and scope.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX), (
        "prerequisite failed: the scratch login does not resolve to an account scope")
    return scope


def _seed_quota(harness: ObservationHarness, pool: str, scope: str, reserve: float, now: int) -> None:
    harness.obs.register_resource_pool(ResourcePool(resource_pool_id=pool, provider="cc", kind="QUOTA"))
    timestamp = datetime.fromtimestamp(now - 10, timezone.utc).isoformat()
    payload = {
        "account_scope": scope, "quota_capture_id": f"complete-{reserve}", "capture_complete": True,
        "remaining_fraction": reserve, "window_started_at": now - 600, "resets_at": now + 600,
    }
    observation = Observation(
        observation_id=f"{pool}-{reserve}", subject_ref="cc", kind="quota", source="claude_cli_usage",
        resource_pool_ref=pool, observed_at=timestamp, captured_at=timestamp,
        state=EvidenceState.MEASURED, payload=payload,
    )
    harness.obs.persist(observation)
    verdict, _ = quota_verdict({**payload, "source": observation.source, "state": observation.state,
                                "observed_at": timestamp, "captured_at": timestamp},
                               account_scope=scope, now=datetime.fromtimestamp(now, timezone.utc), max_age_s=300)
    assert verdict == "available", "prerequisite failed: complete probe control is not a usable verdict"


def test_passive_append_and_held_claim_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, draw: StatuslineDraw,
) -> None:
    harness = ObservationHarness(tmp_path / "owner-store")
    db = Path(harness.db_path)
    previous = tmp_path / "first-login"
    other = tmp_path / "second-login"
    scopes = (_cc_scope(previous, "fixture-account-a"), _cc_scope(other, "fixture-account-b"))
    assert scopes[0] != scopes[1], "prerequisite failed: account controls resolve to the same scope"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(previous))
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", str(other))
    now = int(time.time())
    _seed_quota(harness, FIVE_HOUR, scopes[0], .71, now)
    _seed_quota(harness, WEEK, scopes[0], .39, now)
    _seed_quota(harness, FIVE_HOUR, scopes[1], .52, now)
    before = harness.obs_rows()
    with harness.obs.read_tx() as conn:
        assert {row["resource_pool_ref"] for row in conn.execute(
            "SELECT resource_pool_ref FROM observations WHERE subject_ref = 'cc'"
        )} == {FIVE_HOUR, WEEK}, "prerequisite failed: initialized store did not return its registered pools"

    limits = {"five_hour": {"used_percentage": 37, "resets_at": now + 600}}
    envelope = {"session_id": "fixture-session-a", "rate_limits": limits}
    monkeypatch.setenv("COLUMNS", "100")
    with closing(sqlite3.connect(db, timeout=0)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        line, _ = draw(db, envelope)
        assert "71%" in line and "52%" not in line and "63%" not in line
        assert harness.obs_rows() == before, "prerequisite failed: a draw wrote through an active SQLite writer"
    draw(db, {"rate_limits": limits})
    assert harness.obs_rows() == before, "prerequisite failed: missing session identity appended passive evidence"

    # A probe-only override points at another account. A runtime root can also be reused for a new login.
    assert _cc_scope(previous, "fixture-replacement") != scopes[0], (
        "prerequisite failed: changing login under the same runtime root kept the old account scope")
    line, _ = draw(db, envelope)
    assert "71%" not in line and "52%" not in line and "39%" not in line
    assert harness.obs_rows() == before, "prerequisite failed: an old session wrote as the replacement login"
    assert _cc_scope(previous, "fixture-account-a") == scopes[0], (
        "prerequisite failed: restoring the fixture login did not restore its account scope")
    with quota_refresh_lock(db, wait=False) as acquired:
        assert acquired, "prerequisite failed: could not hold the fixture refresh claim"
        line, _ = draw(db, envelope)
        assert "71%" in line and "39%" in line and "52%" not in line
    assert harness.obs_rows() == before

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))
    line, _ = draw(db, {**envelope, "session_id": "fixture-session-b"})
    assert "52%" in line and "71%" not in line and "39%" not in line

    from peerhub.cli import statusline_cmd

    args = argparse.Namespace(glyphs="ascii", color="never", max_lines=1)
    cue = statusline_cmd.draw_statusline(args, stdin=io.StringIO(json.dumps(envelope)),
                                        env={"COLUMNS": "80"}, deadline=0)
    assert cue == "peerhub: busy"
    assert harness.obs_rows() == before
