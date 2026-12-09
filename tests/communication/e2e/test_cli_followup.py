"""Public follow-up queue commands and the foreground drain (RT16 CLI, RT22).

Real file-backed stores and ask(); the provider is a fake runtime whose deliver calls
are the start count. Staging, listing, revising, cancelling and importing start nothing.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli.app import main
from peerhub.core.models import utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions import ask as ask_module, caller, run_worker
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimStore
from tests.communication.fakes import FakeRuntimeTarget
from tests.communication.package.test_followup_import import legacy_store

pytestmark = [pytest.mark.integration, pytest.mark.sqlite]

PEER, STREAM = "p", "s"
VIEW_KEYS = {"queue_id", "stream", "state", "seq", "allow_heavy", "hold_reason", "revision", "prompt_ref", "receipt_ref",
             "stream_generation", "anchor", "created_at", "updated_at", "batch_id", "invocation_id", "locator",
             "delivered_at", "legacy_note", "delivery", "next"}


class World:
    def __init__(self, tmp: Path, capsys: pytest.CaptureFixture[str], patch: pytest.MonkeyPatch) -> None:
        self.tmp, self.capsys, self.patch = tmp, capsys, patch
        self.db = tmp / "core.db"
        self.runtime = FakeRuntimeTarget()
        self.real_ask = ask_module.ask
        patch.setattr(ask_module, "ask", self._ask)
        self.as_caller("caller")
        self.first = ask_module.ask(self.db, PEER, "first turn", stream_id=STREAM, request_id="t0")
        assert self.first["status"] == "delivered"

    def _ask(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("runtime", self.runtime)
        kwargs.setdefault("workspace", self.tmp)
        return self.real_ask(*args, **kwargs)

    def as_caller(self, session: str | None) -> None:
        self.patch.setattr(caller, "detect_caller", lambda: {"session": session} if session else {})

    def starts(self) -> int:
        return sum(call[0] == "deliver" for call in self.runtime.calls)

    def prompt(self, text: str) -> str:
        path = self.tmp / f"prompt-{abs(hash(text))}.md"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run(self, *argv: str) -> tuple[int, str, str]:
        try:
            code = main(["--db", str(self.db), *argv])
        except SystemExit as exc:
            code = int(exc.code or 0)
        out = self.capsys.readouterr()
        return code, out.out, out.err

    def json(self, *argv: str, code: int = 0) -> Any:
        rc, out, err = self.run(*argv, "--json")
        assert rc == code, (argv, rc, err)
        return json.loads(out)

    def enqueue(self, text: str, key: str, *extra: str) -> str:
        return self.json("followup", STREAM, "--prompt-file", self.prompt(text), "--request-id", key, *extra)["queue_id"]

    def sql(self, query: str, *args: Any) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute(query, args).fetchall()
            conn.commit()
        return rows


@pytest.fixture
def world(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv(run_worker.ENABLE_ENV, "1")
    return World(tmp_path, capsys, monkeypatch)


def test_enqueue_is_idempotent_starts_nothing_and_the_drain_delivers_fifo(world: World) -> None:
    code, out, err = world.run("followup", STREAM, "--prompt-file", world.prompt("one"), "--request-id", "k1")
    queue_id, state, delivery = out.strip().split("\t")
    assert (code, err, state, delivery) == (0, "", "pending", "queued_worker_unavailable")
    receipt = world.json("followup", "enqueue", STREAM, "--prompt-file", world.prompt("one"), "--request-id", "k1")
    code, out, _ = world.run("followup", "--json", STREAM, "--prompt-file", world.prompt("one"), "--request-id", "k1")
    assert code == 0 and json.loads(out) == receipt
    assert set(receipt) == VIEW_KEYS | {"peer"} and receipt["queue_id"] == queue_id  # retry returns the same entry
    assert (receipt["anchor"], receipt["peer"], receipt["next"]) == (world.first["record_id"], PEER,
                                                                   "PEERHUB_RUN_WORKER=1 peerhub run work")
    code, _, err = world.run("followup", STREAM, "--prompt-file", world.prompt("changed"), "--request-id", "k1")
    assert code == 2 and err.startswith("[followup_conflict]")
    second = world.enqueue("two", "k2")
    page = world.json("followup", "list", STREAM)
    assert [e["queue_id"] for e in page["entries"]] == [queue_id, second] and page["next_after"] is None
    assert all("prompt" not in e for e in page["entries"])
    assert world.run("followup", "list", STREAM, "--after", str(page["entries"][0]["seq"]))[1].split("\t")[1] == second
    code, out, _ = world.run("diag", "health", "--stream", STREAM)
    assert code == 0 and "followups: 2 queued; head pending; next: PEERHUB_RUN_WORKER=1 peerhub run work" in out
    assert world.starts() == 1  # only the first turn: staging, listing and diag start nothing

    drained = world.json("run", "work")
    assert drained["runs_settled"] == 0
    (stream,) = drained["followups"]
    assert (stream["stream"], stream["peer"], [o["status"] for o in stream["outcomes"]]) == (STREAM, PEER, ["delivered", "idle"])
    assert world.starts() == 2  # one batch carried both entries
    assert world.json("followup", "list", STREAM)["entries"] == []
    history = world.json("followup", "list", STREAM, "--all")["entries"]
    assert [e["state"] for e in history] == ["delivered", "delivered"] and history[0]["locator"].startswith(f"{STREAM}@")
    shown = world.json("followup", "show", queue_id, "--full")
    assert (shown["prompt"], shown["delivery"], shown["next"]) == ("one", "delivered", f"peerhub result {shown['prompt_ref']}")
    code, out, _ = world.run("run", "work")
    assert (code, out) == (0, "runs_settled\t0\n") and world.starts() == 2


def test_revise_and_cancel_race_on_revision_and_foreign_ids_read_as_unknown(world: World) -> None:
    queue_id = world.enqueue("draft", "k1")
    revise = ("followup", "revise", queue_id, "--prompt-file", world.prompt("final"), "--request-id", "r1")
    assert world.run(*revise, "--expected-revision", "0") == (0, "1\n", "")
    assert world.json(*revise, "--expected-revision", "0") == {"queue_id": queue_id, "revision": 1}  # same revision key
    code, _, err = world.run("followup", "revise", queue_id, "--prompt-file", world.prompt("late"), "--request-id", "r2",
                             "--expected-revision", "0")
    assert code == 3 and err.startswith("[followup_revision_conflict] follow-up is pending at revision 1")
    assert world.run("followup", "cancel", queue_id, "--expected-revision", "0")[0] == 3
    assert world.json("followup", "show", queue_id, "--full")["prompt"] == "final"
    assert world.run("followup", "revise", queue_id, "--prompt-file", world.prompt("final"), "--request-id", "r3",
                     "--expected-revision", "1", "--allow-heavy") == (0, "2\n", "")
    assert world.json("followup", "show", queue_id)["allow_heavy"] is True  # each revision carries its own consent
    assert world.json("followup", "cancel", queue_id, "--expected-revision", "2") == {
        "queue_id": queue_id, "state": "cancelled", "revision": 2}
    assert world.run("followup", "cancel", queue_id, "--expected-revision", "2") == (0, f"{queue_id}\tcancelled\n", "")

    unknown = world.run("followup", "show", "0" * 32)
    world.as_caller("other")
    foreign = world.run("followup", "show", queue_id)
    assert unknown == foreign and foreign[0] == 1 and foreign[2].startswith("[followup_not_found]")
    assert world.run("followup", "cancel", queue_id, "--expected-revision", "2")[:2] == (1, "")
    assert world.json("followup", "list", STREAM, "--all") == {"stream": STREAM, "entries": [], "next_after": None}
    world.as_caller(None)
    code, _, err = world.run("followup", "list", STREAM)
    assert code == 2 and err.startswith("[followup_caller_unidentified]")
    assert world.starts() == 1


def test_empty_stream_anchors_no_turn_and_peer_selection_is_explicit(world: World) -> None:
    for argv in (("peer", "register", "--peer", "b"), ("stream", "create", "--stream", "fresh", "--members", "user", "b")):
        assert world.run(*argv)[0] == 0
    base = ("followup", "fresh", "--prompt-file", world.prompt("hello"), "--request-id")
    code, _, err = world.run(*base, "e1")
    assert code == 2 and err.startswith("[followup_peer_required]")
    code, _, err = world.run(*base, "e1", "--peer", PEER)
    assert code == 2 and err.startswith("[followup_peer_invalid]")
    receipt = world.json(*base, "e1", "--peer", "b", "--allow-heavy")
    assert (receipt["anchor"], receipt["allow_heavy"], receipt["state"]) == ("", True, "pending")
    code, _, err = world.run("followup", "missing", "--prompt-file", world.prompt("x"), "--request-id", "e2")
    assert code == 1 and err.startswith("[stream_not_found]")
    assert world.run("followup", "show", receipt["queue_id"])[1].startswith(f"queue_id: {receipt['queue_id']}\n")
    assert world.starts() == 1


def test_unproven_lineage_holds_with_an_explained_reason_and_no_start(world: World) -> None:
    queue_id = world.enqueue("after", "k1")
    store = CoreStore(world.db)
    store.append_record(stream_id=STREAM, author_peer_id="user", kind="prompt", body="raw", targets=[PEER],
                        idempotency_key="raw-1", metadata={"session_selector": "latest"}, created_at=utc_now_iso())
    bridge = Bridge(store, ClaimStore(world.db, generation=Workspace(world.tmp).generation), owner_id="raw")
    assert bridge.delivery_cycle(PEER, STREAM, world.runtime).status == "delivered"  # clean, but outside ask(): no lineage
    world.sql("UPDATE bridge_claims SET expires_at = 0")  # delivery_cycle leaves its claim to the lease
    code, out, _ = world.run("run", "work")
    assert code == 0 and f"{STREAM}\t{PEER}\theld\tpredecessor_unproven\t-" in out.splitlines()
    shown = world.json("followup", "show", queue_id)
    assert (shown["state"], shown["hold_reason"], shown["next"]) == ("held", "predecessor_unproven",
                                                                      "peerhub explain predecessor_unproven")
    code, out, _ = world.run("diag", "health", "--stream", STREAM, "--json")
    assert code == 0 and json.loads(out)["followups"]["head"]["reason"] == "predecessor_unproven"
    code, out, _ = world.run("explain", "predecessor_unproven")
    assert code == 0 and "peerhub followup show QUEUE_ID --full" in out
    assert world.starts() == 2  # the first turn and the direct ask; the held entry started nothing


def test_drain_is_gated_by_the_run_worker_switch(world: World) -> None:
    world.enqueue("queued", "k1")
    world.patch.delenv(run_worker.ENABLE_ENV)
    code, out, err = world.run("run", "work")
    assert (code, out) == (2, "") and err.startswith("[run_disabled]")
    assert world.json("followup", "list", STREAM)["entries"][0]["delivery"] == "queued_worker_unavailable"
    assert world.starts() == 1


def test_import_prints_the_report_holds_unproven_rows_and_is_idempotent(world: World) -> None:
    source = legacy_store(world.tmp / "legacy.db")
    code, out, err = world.run("followup", "import", str(source))
    assert code == 0 and not err
    assert out.splitlines()[-1] == "imported 6 new of 6; 4 held for owner reconciliation"
    assert out.splitlines()[0] == "q1\theld\tlegacy_import_unproven\tcreated"
    again = world.json("followup", "import", str(source))
    assert again["created"] == 0 and [e["queue_id"] for e in again["entries"]] == ["q1", "q2", "q3", "q4", "q5", "q6"]
    assert {e["hold_reason"] for e in again["entries"]} >= {"legacy_import_unproven", "legacy_import_claimed"}
    for reason in ("legacy_import_unproven", "legacy_import_claimed"):
        assert world.run("explain", reason)[0] == 0
    code, _, err = world.run("followup", "import", str(world.tmp / "absent.db"))
    assert code == 5 and err.startswith("[followup_import_source_missing]")
    assert world.starts() == 1


def test_entries_for_two_peers_on_one_stream_never_reach_the_wrong_peer(world: World) -> None:
    for argv in (("peer", "register", "--peer", "b"), ("peer", "register", "--peer", "c"),
                 ("stream", "create", "--stream", "pair", "--members", "user", "b", "c")):
        assert world.run(*argv)[0] == 0
    def enqueue(text: str, peer: str) -> tuple[int, str, str]:
        return world.run("followup", "pair", "--prompt-file", world.prompt(text), "--request-id", text, "--peer", peer)

    code, out, _ = enqueue("m1", "b")
    first = out.split("\t")[0]
    code, out, err = enqueue("m2", "c")
    assert (code, out) == (2, "") and err.startswith("[followup_peer_conflict] stream pair has open follow-ups for peer b")
    assert "next: peerhub followup list pair" in err
    assert enqueue("m1", "b")[1].split("\t")[0] == first  # a retry for the same peer still returns its entry
    code, out, _ = world.run("run", "work")
    assert code == 0 and out.splitlines()[1] == "pair\tb\tdelivered\t-\tbridge:2"
    assert world.sql("SELECT d.peer_id FROM followups f JOIN bridge_deliveries d ON d.record_id = f.prompt_ref") == [("b",)]
    assert enqueue("m2", "c")[0] == 0  # no open entry for b remains, so c may queue now
    assert world.starts() == 2


def test_unregistered_hold_reasons_point_to_show_and_diag_is_caller_scoped(world: World) -> None:
    queue_id = world.enqueue("x", "k1")
    for reason in ("RuntimeError", "pending_earlier_record"):  # recorded reasons without their own explain entry
        world.sql("UPDATE followups SET state = 'held', hold_reason = ?", reason)
        assert world.json("followup", "show", queue_id)["next"] == f"peerhub followup show {queue_id}"
    for session in ("other", None):  # another caller, or none, learns nothing about this caller's queue
        world.as_caller(session)
        code, out, _ = world.run("diag", "health", "--stream", STREAM, "--json")
        assert code == 0 and "followups" not in json.loads(out)
        assert "followups:" not in world.run("diag", "health", "--stream", STREAM)[1]


def test_drain_reports_stream_and_run_failures_and_keeps_its_summary(world: World) -> None:
    from peerhub.extensions import followup_delivery

    world.enqueue("x", "k1")

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom")

    world.patch.setattr(followup_delivery, "deliver_next", boom)
    world.patch.setattr(run_worker, "run_pending", boom)
    code, out, _ = world.run("run", "work")
    assert (code, out.splitlines()) == (1, ["runs_settled\t0\terror\tRuntimeError",
                                            f"{STREAM}\t{PEER}\terror\tRuntimeError\t-"])
    payload = world.json("run", "work", code=1)
    assert payload["runs_error"] == "RuntimeError" and payload["followups"][0]["outcomes"][-1]["status"] == "error"
    assert world.starts() == 1


def test_ask_routes_through_direct_ask_and_wakes_the_run_worker_only_when_entries_wait(world: World) -> None:
    wake = run_worker.Wake(world.tmp / "runs.wake")
    world.enqueue("queued", "k1")
    assert wake.mark() == 1  # the enqueue's own hint
    code, out, err = world.run("ask", PEER, "direct", "--stream", STREAM, "--request-id", "d1", "--json")
    assert code == 0 and json.loads(out)["status"] == "delivered", err
    assert "wake_error" not in json.loads(out) and wake.mark() == 2  # one hint for the waiting stream
    assert [e["state"] for e in world.json("followup", "list", STREAM)["entries"]] == ["pending"]  # the direct ask won
    assert world.starts() == 2
    assert [o["status"] for o in world.json("run", "work")["followups"][0]["outcomes"]] == ["delivered", "idle"]
    assert world.starts() == 3
    assert world.run("ask", PEER, "after", "--stream", STREAM, "--request-id", "d2", "--json")[0] == 0
    assert wake.mark() == 2  # nothing waits: no hint
    world.enqueue("again", "k2")
    assert wake.mark() == 3
    world.patch.delenv(run_worker.ENABLE_ENV)
    assert world.run("ask", PEER, "off", "--stream", STREAM, "--request-id", "d3", "--json")[0] == 0
    assert wake.mark() == 3  # detached runs off: no hint; the committed entry stays pending for the next scan
    assert [e["state"] for e in world.json("followup", "list", STREAM)["entries"]] == ["pending"]


def test_enqueue_wakes_the_run_worker_once_and_a_failed_wake_keeps_the_entry(world: World) -> None:
    wake = run_worker.Wake(world.tmp / "runs.wake")
    world.enqueue("one", "k1")
    assert wake.mark() == 1  # one hint per committed enqueue
    world.patch.delenv(run_worker.ENABLE_ENV)
    world.enqueue("two", "k2")
    assert wake.mark() == 1  # detached runs off: no hint
    world.patch.setenv(run_worker.ENABLE_ENV, "1")

    def locked(self: run_worker.Wake) -> None:
        raise OSError("wake file locked")

    world.patch.setattr(run_worker.Wake, "signal", locked)
    code, out, err = world.run("followup", STREAM, "--prompt-file", world.prompt("three"), "--request-id", "k3")
    assert (code, err, out.strip().split("\t")[1]) == (0, "", "pending")  # the committed entry outlives the hint
    assert [e["state"] for e in world.json("followup", "list", STREAM)["entries"]] == ["pending"] * 3
    assert world.starts() == 1
