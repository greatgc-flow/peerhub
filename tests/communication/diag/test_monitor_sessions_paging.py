"""Retained-only pages bind continuations to the selected store and view."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.communication.bridge_helpers import bseed
from tests.communication.harness.bridge import BridgeHarness

pytestmark = [pytest.mark.unit, pytest.mark.diag]


def _retained_source(harness: BridgeHarness) -> str:
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    return render_monitor_frame(harness.db_path, ["activity", "context"], read_at=harness.clock.now(),
                                human=True)["_retained_session_source"]


def test_retained_page_read_is_scoped_and_continues_once(tmp_path: Path) -> None:
    from peerhub.extensions.monitor_sessions import RetainedSessionScope, read_retained_page

    harness = BridgeHarness(tmp_path / "workspace")
    bseed(harness)
    other = BridgeHarness(tmp_path / "foreign")
    bseed(other)
    now = harness.clock.now()
    with harness.cs.transaction() as conn:
        conn.executemany(
            "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
            "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at,workspace_generation) "
            "VALUES (?,?,'b','cc',?,?,'fp','{}',1,?,?,?,?)",
            [(f"{stream}-{index:03}", stream, f"external-{index}", index + 1,
              "ACTIVE" if index >= 3 else "LOST", now - 400, now - 401, harness.ws.generation())
             for stream, total in (("owned", 108), ("outside", 20)) for index in range(total)]
            + [("fresh", "owned", "fresh-external", 109, "ACTIVE", now - 5, now - 10, harness.ws.generation())]
            + [("wrong-lineage", "owned", "foreign-external", 110, "ACTIVE", now - 400, now - 401, "foreign")],
        )

    source = _retained_source(harness)
    scope = RetainedSessionScope(harness.db_path, read_at=now, source=source, stream_id="owned", peer_id="b")
    first = read_retained_page(scope)
    assert (len(first.actors), first.total, first.lost) == (100, 108, 3)
    assert first.next_cursor is not None
    second = read_retained_page(scope, first.next_cursor)
    assert (len(second.actors), second.total, second.lost, second.next_cursor) == (8, 108, 3, None)
    assert {row["handle"] for row in first.actors + second.actors} == {f"owned-{n:03}" for n in range(108)}
    assert {row["liveness"] for row in first.actors + second.actors} == {"lost", "retained"}

    with pytest.raises(ValueError, match="selected"):
        read_retained_page(RetainedSessionScope(other.db_path, read_at=now, source=_retained_source(other),
                                               stream_id="owned", peer_id="b"),
                           first.next_cursor)
    with pytest.raises(ValueError, match="selected"):
        read_retained_page(RetainedSessionScope(harness.db_path, read_at=now, source=source,
                                               stream_id="outside", peer_id="b"),
                           first.next_cursor)
    Path(harness.db_path).with_name("workspace.generation").write_text("new-lineage", encoding="utf-8")
    with pytest.raises(ValueError, match="selected"):
        read_retained_page(scope, first.next_cursor)


@pytest.mark.parametrize("change", ["generation", "database"])
def test_first_retained_page_rejects_store_changed_after_frame(tmp_path: Path, change: str) -> None:
    from peerhub.extensions.monitor_sessions import RetainedSessionScope, read_retained_page

    harness = BridgeHarness(tmp_path / "workspace")
    bseed(harness)
    db = Path(harness.db_path)
    scope = RetainedSessionScope(db, read_at=harness.clock.now(), source=_retained_source(harness))
    if change == "generation":
        db.with_name("workspace.generation").write_text("another-generation", encoding="utf-8")
    else:
        replacement = BridgeHarness(tmp_path / "replacement")
        bseed(replacement)
        Path(replacement.db_path).replace(db)
    with pytest.raises(ValueError, match="selected"):
        read_retained_page(scope)
