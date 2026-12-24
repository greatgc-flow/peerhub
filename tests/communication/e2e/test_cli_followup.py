"""Public follow-up queue commands and the foreground drain (RT16 CLI, RT22).

Real file-backed stores and ask(); the provider is a fake runtime whose deliver calls
are the start count. Staging, listing, revising, cancelling and importing start nothing.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import followup_cmd
from peerhub.cli.app import main
from peerhub.core.models import utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions import ask as ask_module, caller, followup_delivery, run_worker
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


# --- `ask --deliver-followups` (#681, docs/design/followup-delivery-2026-12-22.md)

FLAG = "--deliver-followups"
# Options an injected runtime refuses; the recorder turns them into the fake's binding instead.
REFUSED_WITH_RUNTIME = ("profile", "add_dirs", "writable", "web", "silence_timeout_s",
                        "exclusive_writable_root", "read_dirs")
BOUND = ("model", "effort", "profile", "writable", "add_dirs", "web", "workspace")
PER_CALL = {"stream_id", "request_id", "timeout_s", "allow_heavy", "fresh", "session", "query_file", "probe_quota",
            "dry_run", "on_output", "on_stream_budget", "notice_alias", "claim_owner", "before_append", "on_invocation",
            "on_settled", "on_closed"}


class Flagged(World):
    """World whose asks record their options and bind the fake session to them, so a dropped option shows."""

    def __init__(self, tmp: Path, capsys: pytest.CaptureFixture[str], patch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp, capsys, patch)
        self.options: list[dict[str, Any]] = []
        self.entering: list[Callable[[], None] | None] = []  # per recorded call: a hook run before ask()
        self.changing: list[Callable[[dict[str, Any]], None] | None] = []  # per recorded call: edits its result
        self.turns = 0
        patch.setattr(ask_module, "ask", self._record)

    def _record(self, db: Any, peer: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        index = len(self.options)
        self.options.append(dict(kwargs))
        self.runtime.set_binding("|".join(str(kwargs.get(name)) for name in BOUND))
        if kwargs.get("writable"):
            kwargs.pop("expect_paths", None)
        for name in REFUSED_WITH_RUNTIME:
            kwargs.pop(name, None)
        if index < len(self.entering) and (hook := self.entering[index]):
            hook()
        result = self._ask(db, peer, prompt, **kwargs)
        if index < len(self.changing) and (edit := self.changing[index]):
            edit(result)
        return result

    def deliver(self, hook: Callable[[], object] | None = None, *end: tuple[Any, ...]) -> None:
        """Script the next provider turn: run `hook` in the middle of it, then end it."""
        self.turns += 1
        self.runtime.script_deliver(("started", f"t{self.turns}"), *([("call", hook)] if hook else []),
                                    *(end or (("terminal", {"response": "ok"}),)))

    def stage(self, text: str, key: str, stream: str = STREAM, peer: str | None = None) -> str:
        """Queue without the CLI, so a hook inside a running ask does not consume the captured output."""
        args = argparse.Namespace(db=str(self.db), stream=stream, prompt_file=self.prompt(text), request_id=key,
                                  peer=peer, allow_heavy=False)
        return followup_cmd._enqueue(args, followup_cmd.resolve_scope(str(self.db)))["queue_id"]

    def during(self, *keys: str) -> None:
        """Queue these entries while the next provider turn runs."""
        self.deliver(lambda: [self.stage(f"text {key}", key) for key in keys])

    def ask(self, *extra: str, stream: str = STREAM, prompt: str = "go", flag: bool = True) -> tuple[int, str, str]:
        return self.run("ask", PEER, prompt, "--stream", stream, *([FLAG] if flag else []), *extra)

    def states(self, stream: str = STREAM) -> list[str]:
        return [str(row[0]) for row in self.sql("SELECT state FROM followups WHERE stream = ? ORDER BY seq", stream)]


@pytest.fixture
def flagged(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> Flagged:
    monkeypatch.setenv(run_worker.ENABLE_ENV, "1")
    return Flagged(tmp_path, capsys, monkeypatch)


def followup_line(out: str) -> str:
    (line,) = [line for line in out.splitlines() if line.startswith("FOLLOWUP-RESULT ")]
    return line


def test_a_follow_up_queued_during_a_running_ask_is_delivered(flagged: Flagged) -> None:
    flagged.during("k1")
    code, out, err = flagged.ask()
    assert code == 0, err
    first, second = out.splitlines()
    assert first.startswith("ASK-RESULT ") and second.startswith("FOLLOWUP-RESULT status=delivered entries=1 id=")
    (batch, locator), = flagged.sql("SELECT batch_id, locator FROM followups")
    assert f" request=followup-{batch} reply={STREAM}@" in second and " ms=" in second
    command = json.loads(second.split(" next=", 1)[1])  # quoted as in ASK-RESULT
    assert command.startswith("peerhub --db ") and command.endswith(" --full")  # this run named --db explicitly
    assert f"Delivering 1 queued follow-up(s) on stream {STREAM} (request followup-{batch}). Keep this ID" in err
    assert (flagged.starts(), flagged.states()) == (3, ["delivered"]) and locator


def test_the_follow_up_keeps_the_ask_options_and_session(flagged: Flagged) -> None:
    writable = ("--writable", "--add-dir", str(flagged.tmp), "--model", "m", "--effort", "high", "--profile", "x",
                "--class", "implement", "--usage-phase", "work", "--expect-paths", "*.txt", "--max-output-bytes", "5000",
                "--timeout-seconds", "3600", "--author-peer", "lead", "--workspace", str(flagged.tmp))
    one_folder = ("--writable", "--exclusive-writable-root", str(flagged.tmp))
    read_input = ("--writable", "--read-dir", str(flagged.tmp))
    for number, extra in enumerate((writable, ("--web",), one_folder, read_input)):
        stream = f"opt{number}"
        flagged.options.clear()
        flagged.runtime.calls.clear()
        flagged.deliver(lambda stream=stream: flagged.stage("next", stream, stream))
        code, out, err = flagged.ask(*extra, stream=stream)
        assert code == 0 and "status=delivered" in followup_line(out), (out, err)
        first, second = ({k: v for k, v in call.items() if k not in PER_CALL} for call in flagged.options)
        assert first == second
        assert ("exclusive_writable_root" in second) == (extra is one_folder)  # never a wider grant than the ask had
        assert second.get("read_dirs") == ([str(flagged.tmp)] if extra is read_input else None)  # #997
        sessions = [call[1] for call in flagged.runtime.calls if call[0] == "deliver"]
        assert len(sessions) == 2 and sessions[0] == sessions[1]


def test_delivery_under_another_binding_than_an_earlier_one(flagged: Flagged) -> None:
    for number, model in enumerate(("m1", "m2")):
        flagged.during(f"k{number}")
        code, out, err = flagged.ask("--model", model)
        assert code == 0 and "status=delivered" in followup_line(out), (out, err)
    assert flagged.states() == ["delivered", "delivered"]


def test_one_batch_per_ask(flagged: Flagged) -> None:
    flagged.during("k1", "k2")
    flagged.during("k3")
    code, out, _ = flagged.ask()
    assert code == 0 and "status=delivered entries=2 " in followup_line(out)
    assert (flagged.starts(), flagged.states()) == (3, ["delivered", "delivered", "pending"])


def test_an_uncertain_ask_sends_nothing(flagged: Flagged) -> None:
    flagged.deliver(lambda: flagged.stage("next", "k1"), ("disconnect",))
    code, out, _ = flagged.ask()
    assert code == 1 and followup_line(out).startswith("FOLLOWUP-RESULT status=skipped reason=ask_not_ok next=")
    assert (flagged.starts(), flagged.states()) == (2, ["pending"])
    assert "held\\tpredecessor_uncertain" in repr(flagged.run("run", "work")[1])


def test_replaying_an_old_uncertain_request_leaves_newer_entries_pending(flagged: Flagged) -> None:
    flagged.deliver(None, ("timeout", 1, True))  # stranded with its process gone, so an operator may close it
    assert flagged.ask("--request-id", "old")[0] == 1
    (record,), = flagged.sql("SELECT record_id FROM records WHERE stream_id = ? AND idempotency_key LIKE '%old'", STREAM)
    abandon = ("monitor", "abandon", "--stream", STREAM, "--ask", str(record), "--apply", "--queue", "keep", "--cause", "x")
    closed = flagged.run(*abandon)
    assert closed[0] == 0, closed
    assert flagged.ask("--model", "newer", flag=False)[0] == 0
    flagged.stage("next", "k1")
    starts = flagged.starts()
    code, out, _ = flagged.ask("--request-id", "old")
    assert code == 1 and "status=skipped reason=ask_not_ok" in followup_line(out)
    assert (flagged.starts(), flagged.states()) == (starts, ["pending"])


def test_a_claim_held_by_another_owner_is_busy(flagged: Flagged) -> None:
    real = followup_delivery.deliver_next

    def claimed_elsewhere(*args: Any, **kwargs: Any) -> Any:
        ClaimStore(flagged.db, generation=Workspace(flagged.tmp).generation).acquire(PEER, STREAM, "other", 60)
        return real(*args, **kwargs)

    flagged.patch.setattr(followup_delivery, "deliver_next", claimed_elsewhere)
    flagged.during("k1")
    code, out, _ = flagged.ask()
    assert code == 0 and followup_line(out).startswith("FOLLOWUP-RESULT status=busy reason=stream_claimed next=")
    assert (flagged.starts(), flagged.states()) == (2, ["pending"])


def test_the_first_reply_is_out_before_the_follow_up_starts(flagged: Flagged) -> None:
    reply = flagged.tmp / "reply.txt"
    seen: list[tuple[str, str, bool]] = []

    def look() -> None:
        captured = flagged.capsys.readouterr()
        seen.append((captured.out, captured.err, reply.is_file()))

    flagged.entering = [None, look]
    flagged.during("k1")
    assert flagged.ask("--response-out", str(reply))[0] == 0
    ((out, err, written),) = seen
    assert out.startswith("ASK-RESULT ") and "Delivering 1 queued follow-up(s)" in err and written


def test_the_follow_up_claim_lasts_for_admission_and_the_worker_lease(flagged: Flagged) -> None:
    left: list[float] = []

    def look() -> None:
        (expires,), = flagged.sql("SELECT expires_at FROM bridge_claims WHERE stream_id = ? AND peer_id = ?", STREAM, PEER)
        left.append(float(expires) - time.time())

    flagged.entering = [None, look]
    flagged.during("k1")
    assert flagged.ask()[0] == 0
    assert len(left) == 1 and 170 < left[0] <= 180


def test_an_already_held_head_is_reported_and_starts_nothing(flagged: Flagged) -> None:
    flagged.stage("next", "k1")
    flagged.sql("UPDATE followups SET state = 'held', hold_reason = 'predecessor_unproven'")
    code, out, _ = flagged.ask()
    assert code == 0 and followup_line(out).startswith("FOLLOWUP-RESULT status=held reason=predecessor_unproven next=")
    assert flagged.starts() == 2


def test_another_peers_head_is_left_alone(flagged: Flagged) -> None:
    for argv in (("peer", "register", "--peer", "b"), ("stream", "create", "--stream", "pair", "--members", "user", PEER, "b")):
        assert flagged.run(*argv)[0] == 0
    flagged.stage("for b", "k1", "pair", "b")
    code, out, _ = flagged.ask(stream="pair")
    assert code == 0 and "status=skipped reason=other_peer" in followup_line(out)
    assert (flagged.starts(), flagged.states("pair")) == (2, ["pending"])


@pytest.mark.parametrize(("task_class", "prompt", "reason"), [
    ("review", "Read-only. No tools; answer in chat.", "no_tools_brief"), ("vote", "pick one", "vote")])
def test_a_no_tools_review_and_a_vote_send_nothing(flagged: Flagged, task_class: str, prompt: str, reason: str) -> None:
    flagged.during("k1")
    code, out, _ = flagged.ask("--class", task_class, prompt=prompt)
    assert code == 0 and f"status=skipped reason={reason}" in followup_line(out)
    assert (flagged.starts(), flagged.states()) == (2, ["pending"])


@pytest.mark.parametrize("recorded", [True, False])
def test_an_entry_behind_another_binding_does_not_get_this_asks_grant(flagged: Flagged, recorded: bool) -> None:
    if not recorded:  # a clean turn made outside ask() records no binding
        store = CoreStore(flagged.db)
        store.append_record(stream_id=STREAM, author_peer_id="user", kind="prompt", body="raw", targets=[PEER],
                            idempotency_key="raw-1", metadata={"session_selector": "latest"}, created_at=utc_now_iso())
        bridge = Bridge(store, ClaimStore(flagged.db, generation=Workspace(flagged.tmp).generation), owner_id="raw")
        assert bridge.delivery_cycle(PEER, STREAM, flagged.runtime).status == "delivered"
        flagged.sql("UPDATE bridge_claims SET expires_at = 0")
    flagged.stage("next", "k1")
    starts = flagged.starts()
    code, out, err = flagged.ask("--writable")
    assert code == 0 and "status=skipped reason=binding_changed" in followup_line(out), (out, err)
    assert (flagged.starts(), flagged.states()) == (starts + 1, ["pending"])


def test_a_denied_empty_follow_up_is_delivered_with_its_reason(flagged: Flagged) -> None:
    flagged.during("k1")
    flagged.deliver(None, ("terminal", {"response": "", "denied_actions": ["command"]}))
    code, out, _ = flagged.ask()
    line = followup_line(out)
    assert code == 0 and line.startswith("FOLLOWUP-RESULT status=delivered reason=denied_empty entries=1 ")
    assert " denied=command " in line and flagged.states() == ["delivered"]


@pytest.mark.parametrize("end", [("disconnect",), ("timeout",)])
def test_an_unsettled_follow_up_holds_its_entries(flagged: Flagged, end: tuple[str, ...]) -> None:
    flagged.patch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    reply = flagged.tmp / "reply.txt"
    flagged.during("k1")
    flagged.deliver(None, end)
    code, out, err = flagged.ask("--response-out", str(reply))
    assert code == 0 and "status=unsettled reason=" in followup_line(out), (out, err)
    assert err.splitlines()[-1] == "DONE" and reply.read_text(encoding="utf-8") == "ok"
    (queue_id, state, invocation), = flagged.sql("SELECT queue_id, state, invocation_id FROM followups")
    assert state == "held" and invocation is not None
    assert flagged.run("followup", "cancel", str(queue_id), "--expected-revision", "0")[0] == 3


# The floor is min(600 s, total / 2): 600 s of a total of 3600, and half of a total of 600.
@pytest.mark.parametrize(("total", "spent", "sent"), [(3600, 2900, True), (3600, 3100, False),
                                                      (600, 200, True), (600, 400, False)])
def test_the_follow_up_gets_only_the_time_left(flagged: Flagged, total: int, spent: int, sent: bool) -> None:
    offset, real = [0.0], time.monotonic
    flagged.patch.setattr(time, "monotonic", lambda: real() + offset[0])
    flagged.deliver(lambda: (flagged.stage("next", "k1"), offset.__setitem__(0, float(spent))))
    code, out, _ = flagged.ask("--timeout-seconds", str(total))
    assert code == 0
    if not sent:
        assert "status=skipped reason=time_limit" in followup_line(out) and flagged.starts() == 2
    else:
        assert "status=delivered" in followup_line(out)
        assert total - spent - 30 < flagged.options[1]["timeout_s"] <= total - spent


def test_an_empty_queue_changes_nothing(flagged: Flagged) -> None:
    def shape(text: str) -> str:
        return re.sub(r"(id=|ms=|@)\S+", r"\1_", text)

    plain = flagged.ask(stream="a", flag=False)
    opted = flagged.ask(stream="b")
    assert (plain[0], opted[0]) == (0, 0)
    assert shape(plain[1]).replace("=a@", "=b@") == shape(opted[1])
    assert flagged.sql("SELECT name FROM sqlite_master WHERE name = 'followups'") == []


CONFLICT = ("ask --deliver-followups cannot be combined with --json, --final-only, --receipt-only, --quiet, --dry-run "
            "or --host-check")


@pytest.mark.parametrize("extra", [("--json",), ("--final-only",), ("--receipt-only",), ("--quiet",), ("--dry-run",),
                                   ("--host-check", "h")])
def test_machine_outputs_are_refused_before_any_call(flagged: Flagged, extra: tuple[str, ...]) -> None:
    code, out, err = flagged.ask(*extra)
    assert code == 2 and CONFLICT in out + err
    assert flagged.starts() == 1 and flagged.options == []


def test_an_unidentified_caller_is_refused_before_any_call(flagged: Flagged) -> None:
    flagged.as_caller(None)
    code, out, err = flagged.ask()
    assert code == 2 and out.startswith("ASK-RESULT ") and "class=followup_caller_unidentified" in out
    assert "[followup_caller_unidentified] no session or owner token; a label is not an identity" in err
    assert "peerhub explain caller-ownership" in err
    assert flagged.starts() == 1 and flagged.options == []


def test_a_refused_follow_up_keeps_the_first_reply(flagged: Flagged) -> None:
    reply = flagged.tmp / "reply.txt"

    def refuse() -> None:
        raise RuntimeError("refused")

    flagged.entering = [None, refuse]
    flagged.during("k1")
    code, out, _ = flagged.ask("--response-out", str(reply))
    assert code == 0 and "status=refused reason=RuntimeError entries=1 request=followup-" in followup_line(out)
    assert reply.read_text(encoding="utf-8") == "ok" and flagged.states() == ["pending"]


def test_the_marker_follows_both_lines(flagged: Flagged) -> None:
    flagged.patch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    flagged.patch.setattr(sys, "stderr", sys.stdout)
    flagged.during("k1")
    code, out, _ = flagged.ask("--response-out", str(flagged.tmp / "reply.txt"))
    lines = [line.split(" ", 1)[0] for line in out.splitlines()]
    assert code == 0 and [line for line in lines if line in ("ASK-RESULT", "FOLLOWUP-RESULT", "DONE")] == [
        "ASK-RESULT", "FOLLOWUP-RESULT", "DONE"]


def test_an_error_after_a_good_ask_is_one_line(flagged: Flagged) -> None:
    flagged.patch.setenv("PEERHUB_TERMINAL_MARKER", "1")

    def broken(_db: str) -> Any:
        raise RuntimeError("queue unreadable")

    flagged.deliver(lambda: (flagged.stage("next", "k1"), flagged.patch.setattr(followup_cmd, "resolve_scope", broken)))
    code, out, err = flagged.ask()
    assert code == 0 and followup_line(out).startswith("FOLLOWUP-RESULT status=error reason=RuntimeError next=")
    assert err.splitlines()[-1] == "DONE"


def test_a_closed_stdout_after_the_first_reply_keeps_the_exit_code(flagged: Flagged) -> None:
    flagged.patch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    read, write = os.pipe()
    os.close(read)
    closed = os.fdopen(write, "w", encoding="utf-8")
    flagged.entering = [None, lambda: flagged.patch.setattr(sys, "stdout", closed)]
    flagged.during("k1")
    try:
        code, out, err = flagged.ask()
    finally:
        with contextlib.suppress(OSError):
            closed.close()
    assert code == 0 and out.startswith("ASK-RESULT ") and err.splitlines()[-1] == "DONE"
    assert flagged.states() == ["delivered"]


def test_a_follow_up_reports_its_safety_fields(flagged: Flagged) -> None:
    facts = {"cc_local_settings": "absent", "ag_command_denial": "denied", "ag_sandbox_bypass": ["curl x"],
             "ag_bypass_check": {"status": "unverified"}}
    flagged.changing = [None, lambda result: result.update(facts)]
    flagged.during("k1")
    code, out, _ = flagged.ask()
    assert code == 0
    assert (' cc_local_settings=absent ag_command_denial=denied ag_sandbox_bypass="curl x" '
            "ag_bypass_check=unverified ms=") in followup_line(out)


def test_replaying_a_delivered_request_sends_the_queued_entry(flagged: Flagged) -> None:
    assert flagged.ask("--request-id", "r1")[0] == 0
    flagged.stage("next", "k1")
    code, out, err = flagged.ask("--request-id", "r1")
    assert code == 0 and "status=delivered" in followup_line(out), (out, err)
    assert (flagged.starts(), flagged.states()) == (3, ["delivered"])


def test_a_dead_owners_batch_is_recovered_then_delivered(flagged: Flagged) -> None:
    class Killed(BaseException):
        pass

    def die(point: str) -> None:
        if point == "acquired":
            raise Killed

    assert flagged.ask()[0] == 0
    flagged.stage("next", "k1")
    scope = followup_cmd.resolve_scope(str(flagged.db))
    (generation,), = flagged.sql("SELECT created_at FROM streams WHERE stream_id = ?", STREAM)
    with pytest.raises(Killed):
        followup_delivery.deliver_next(flagged.db, scope, STREAM, PEER, stream_generation=str(generation), _fault=die)
    flagged.sql("UPDATE followup_batches SET evidence = json_set(evidence, '$.pid', 999999999)")
    flagged.sql("UPDATE bridge_claims SET expires_at = 0")
    assert flagged.states() == ["claimed"]
    code, out, err = flagged.ask()
    assert code == 0 and "status=delivered" in followup_line(out), (out, err)
    assert flagged.states() == ["delivered"]


def kill_the_follow_up(flagged: Flagged, *extra: str, reserved: bool) -> None:
    """Kill an ask before or during its follow-up turn, then make its owner and claim look gone."""
    class Killed(BaseException):
        pass

    def die() -> None:
        raise Killed

    flagged.during("k1")
    if reserved:
        flagged.deliver(die)
    else:
        flagged.entering = [None, die]
    with pytest.raises(Killed):
        flagged.ask(*extra)
    flagged.sql("UPDATE followup_batches SET evidence = json_set(evidence, '$.pid', 999999999)")
    flagged.sql("UPDATE bridge_claims SET expires_at = 0")
    assert flagged.states() == ["claimed"]
    flagged.capsys.readouterr()


def test_a_skipped_ask_still_releases_a_killed_follow_ups_batch(flagged: Flagged) -> None:
    kill_the_follow_up(flagged, reserved=False)
    code, out, err = flagged.ask("--class", "vote")
    assert code == 0 and followup_line(out).startswith("FOLLOWUP-RESULT status=skipped reason=vote next="), (out, err)
    assert flagged.states() == ["pending"]
    (queue_id,), = flagged.sql("SELECT queue_id FROM followups")
    assert flagged.run("followup", "cancel", str(queue_id), "--expected-revision", "0")[0] == 0


def test_a_batch_that_recovery_holds_is_reported_held(flagged: Flagged) -> None:
    same = ("--request-id", "r1", "--timeout-seconds", "1200")
    kill_the_follow_up(flagged, *same, reserved=True)
    offset, real = [0.0], time.monotonic
    flagged.patch.setattr(time, "monotonic", lambda: real() + offset[0])
    flagged.entering = [None, None, lambda: offset.__setitem__(0, 700.0)]  # too little time left for a follow-up
    code, out, err = flagged.ask(*same)  # the replay succeeds although the stream's newest turn is uncertain
    assert code == 0 and followup_line(out).startswith("FOLLOWUP-RESULT status=held reason="), (out, err)
    assert flagged.states() == ["held"]


def test_without_the_flag_a_queued_entry_stays_pending(flagged: Flagged) -> None:
    flagged.during("k1")
    code, out, _ = flagged.ask(flag=False)
    assert code == 0 and "FOLLOWUP" not in out
    assert (flagged.starts(), flagged.states()) == (2, ["pending"])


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
