"""#1314: the session sample is the newest stored sessions, and its pages visit each session once."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import app
from peerhub.extensions.monitor_read_model import SessionPageError, render_monitor_frame
from peerhub.extensions.monitor_sessions import session_scope_key
from tests.communication.bridge_helpers import bseed
from tests.communication.harness.bridge import BridgeHarness

pytestmark = [pytest.mark.unit, pytest.mark.diag, pytest.mark.platform_sensitive]

DEFAULT = ["overview", "activity", "peers", "execution", "sessions", "usage", "context", "capacity", "coverage", "system"]
SELECTIONS = {"default": DEFAULT, "activity-context": ["activity", "context"],
              "context": ["context"], "sessions-usage-context": ["sessions", "usage", "context"]}


def _add(harness: BridgeHarness, start: int, stop: int) -> None:
    """Each later session has a stream name that sorts after every earlier one."""
    with harness.cs.transaction() as conn:
        conn.executemany(
            "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
            "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at) "
            "VALUES (?,?,'a','codex',?,1,'fp','{}',1,'ACTIVE',100,100)",
            [(f"h-{i:03d}", f"stream-{i:03d}", f"e-{i}") for i in range(start, stop)])


@pytest.fixture()
def harness(tmp_path: Path) -> BridgeHarness:
    built = BridgeHarness(tmp_path / "workspace")
    bseed(built, peers=("a",), stream="s")
    _add(built, 0, 150)
    return built


def _page(harness: BridgeHarness, groups: list[str], **cursor: Any) -> tuple[list[str], str | None]:
    frame = render_monitor_frame(harness.db_path, groups, workspace=harness.workspace, **cursor)
    data = frame["groups"]["context"]["data"]
    return [row["handle"] for row in data["sessions"]], data["session_page"]["next_before"]


def _handles(newest: int, oldest: int) -> list[str]:
    return [f"h-{i:03d}" for i in range(newest, oldest - 1, -1)]


@pytest.mark.parametrize("groups", SELECTIONS.values(), ids=SELECTIONS)
def test_the_first_page_is_the_newest_sessions(harness: BridgeHarness, groups: list[str]) -> None:
    assert _page(harness, groups)[0] == _handles(149, 50)


@pytest.mark.parametrize("option", ["session_before", "session_after"])
@pytest.mark.parametrize("groups", [DEFAULT, ["context"]], ids=["default", "context"])
def test_a_session_added_between_pages_neither_repeats_nor_skips_an_older_one(
        harness: BridgeHarness, groups: list[str], option: str) -> None:
    first, cursor = _page(harness, groups)
    _add(harness, 150, 151)
    second, last = _page(harness, groups, **{option: cursor})
    assert first + second == _handles(149, 0) and last is None


def test_a_cursor_from_one_group_selection_continues_in_another(harness: BridgeHarness) -> None:
    _, cursor = _page(harness, ["context"])
    assert isinstance(cursor, str)
    assert _page(harness, DEFAULT, session_before=cursor)[0] == _handles(49, 0)


def test_an_older_cursor_and_a_foreign_cursor_are_refused(harness: BridgeHarness, tmp_path: Path) -> None:
    scope = session_scope_key(Path(harness.db_path).resolve(), harness.workspace)
    older = base64.urlsafe_b64encode(json.dumps([scope, "stream-050", "a", "h-050", 1]).encode()).decode()
    for groups in (DEFAULT, ["context"]):
        for cursor in (older, "51"):
            with pytest.raises(SessionPageError):
                _page(harness, groups, session_before=cursor)
    _, current = _page(harness, DEFAULT)
    other = BridgeHarness(tmp_path / "foreign")
    with pytest.raises(SessionPageError):
        render_monitor_frame(other.db_path, ["context"], session_before=current)


def test_an_integer_cursor_gets_the_cursor_error(harness: BridgeHarness, capsys: pytest.CaptureFixture[str]) -> None:
    code = app.main(["--db", str(harness.db_path), "monitor", "--snapshot", "--json", "--no-probe",
                     "--group", "context", "--session-before", "51"])
    assert code == 2 and "invalid_session_cursor" in capsys.readouterr().err
