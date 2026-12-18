"""#1147: detect agy's BypassSandbox runs from its per-conversation SQLite record after an ag ask.

Every database here is synthetic: the measured `steps` table shape with protobuf bytes encoded by `_call` below."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions.adapters import Sanitizer, ag, ag_bypass, cli_runtime
from tests.communication.adapters.test_ag_stdin_stream import (  # noqa: F401  (`kit` and `_real_detection` are fixtures)
    _ag_cli_args, _nd, _real_detection, kit,
)
from tests.communication.helpers import READ_ONLY_HOST

CID = "88344c23-a5b5-46ca-a34e-9e1493383dc9"
VERSION = "1.5.32"
COLUMNS = ("idx integer primary key, step_type integer, status integer, has_subtrajectory, metadata blob, "
           "error_details blob, permissions blob, task_details blob, render_info blob, step_payload blob, step_format integer")


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte, value = value & 0x7F, value >> 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _ld(field: int, payload: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(payload)) + payload


def _call(call_id: str, command: str, bypass: object = None, *, tool: str = "run_command") -> bytes:
    args: dict[str, object] = {"CommandLine": command, "WaitMsBeforeAsync": 5000, "toolSummary": "list files"}
    if bypass is not None:
        args = {"BypassSandbox": bypass, **args}
    return _ld(1, call_id.encode()) + _ld(2, tool.encode()) + _ld(3, json.dumps(args).encode())


def _metadata(*calls: bytes) -> bytes:
    """A tool step's metadata: scalars of every wire type around the call at top-level field 4."""
    scalars = _varint(1 << 3) + _varint(300) + _varint(2 << 3 | 1) + bytes(8) + _varint(3 << 3 | 5) + bytes(4)
    return scalars + b"".join(_ld(4, call) for call in calls) + _ld(9, b"opaque text")


def _db(home: Path, rows: list[tuple[int, int, int, bytes | None]], *, cid: str = CID, columns: str = COLUMNS,
        table: str = "steps") -> Path:
    folder = ag_bypass.conversations_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{cid}.db"
    with sqlite3.connect(path) as conn:
        conn.execute(f"CREATE TABLE {table} ({columns})")
        conn.execute("CREATE TABLE trajectory_meta (k text)")
        names = [part.split()[0] for part in columns.split(",")]
        for idx, step_type, status, metadata in rows:
            values = {"idx": idx, "step_type": step_type, "status": status, "metadata": metadata,
                      "step_payload": metadata}
            present = [name for name in names if name in values]
            conn.execute(f"INSERT INTO {table} ({','.join(present)}) VALUES ({','.join('?' * len(present))})",
                         [values[name] for name in present])
    conn.close()
    return path


USER_INPUT = _ld(2, b"user input")  # every measured row has a metadata blob


def _bypass_rows(command: str = "rg --files .") -> list[tuple[int, int, int, bytes | None]]:
    bypassed = _call("call_16704318219080562563", command, True)
    return [(0, 14, 3, USER_INPUT), (1, 15, 3, _ld(2, b"model response")), (2, 132, 3, _metadata(bypassed)),
            (3, 132, 3, _metadata(bypassed))]  # the same call id twice counts once


def _check(home: Path, stream_run_commands: int | None = 1, **kw):
    return ag_bypass.check(kw.pop("cid", CID), kw.pop("version", VERSION), stream_run_commands=stream_run_commands,
                           home=home, **kw)


PARTLY = {"status": "unverified", "reason": f"conversation database partly unreadable (agy {VERSION})",
          "agy_version": VERSION}


def test_bypassed_run_command_is_reported_with_its_command(tmp_path):
    _db(tmp_path, _bypass_rows())
    assert _check(tmp_path) == {"status": "verified", "agy_version": VERSION, "run_commands": 1,
                                "bypassed": [{"command": "rg --files .", "step_status": 3}]}


@pytest.mark.parametrize("bypass", [None, False])
def test_only_bypass_sandbox_true_counts(tmp_path, bypass):
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", bypass))),
                   (4, 132, 7, _metadata(_call("call_2", "rg -n x .", bypass), _call("call_3", "x", True, tool="write_file")))])
    assert _check(tmp_path, 2) == {"status": "verified", "agy_version": VERSION, "run_commands": 2}


@pytest.mark.parametrize("bypass", ["true", 1, 0, "yes", [True], {"on": True}])
def test_non_boolean_bypass_sandbox_is_unverified(tmp_path, bypass):
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", bypass)))])
    assert _check(tmp_path)["reason"] == f"BypassSandbox value not boolean (agy {VERSION})"


def test_json_null_bypass_sandbox_is_unverified(tmp_path):
    args = b'{"BypassSandbox": null, "CommandLine": "rg --files ."}'
    _db(tmp_path, [(2, 132, 3, _ld(4, _ld(1, b"call_1") + _ld(2, b"run_command") + _ld(3, args)))])
    assert _check(tmp_path)["reason"] == f"BypassSandbox value not boolean (agy {VERSION})"


def test_duplicate_call_id_takes_the_bypass_from_a_later_record(tmp_path):
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", False))),
                   (3, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])
    assert _check(tmp_path) == {"status": "verified", "agy_version": VERSION, "run_commands": 1,
                                "bypassed": [{"command": "rg --files .", "step_status": 3}]}


@pytest.mark.parametrize("blob", [
    _metadata(_call("call_1", "rg --files .", True))[:-20],  # truncated
    b"\xff" * 64,  # an unterminated varint
    _ld(4, _call("call_1", "rg", True))[:-1] + b"\x0f",  # the JSON's closing brace replaced
    _ld(4, _call("call_1", "rg", True)) + b"\x0b",  # a group wire type after a valid call
    b"".join([_varint(1 << 3 | 2), _varint(5)]) * 2000,  # nested length prefixes running past the end
    _metadata(_call("call_1", "rg --files .", True)) + b"\x00",  # a field-0 tag after a valid call
    _ld(4, _ld(1, b"call_1") + _ld(2, b"run_command") + _ld(3, b'{"BypassSandbox": true')),  # JSON cut off
    _ld(4, _ld(1, b"call_1") + _ld(2, b"run_command") + _ld(3, b'["BypassSandbox", true]')),  # not an object
    _ld(4, _ld(1, b"\xff\xfe") + _ld(2, b"run_command") + _ld(3, b'{"BypassSandbox": true}')),  # id not UTF-8
    _ld(4, _ld(1, b"") + _ld(2, b"run_command") + _ld(3, b'{"BypassSandbox": true}')),  # empty call id
    _ld(4, _ld(2, b"run_command") + _ld(3, b'{"BypassSandbox": true}')),  # no call id
    _ld(4, _ld(1, b"call_1") + _ld(2, b"run_command") + _ld(3, b'{"Pad": "' + b"x" * 70_000 + b'"}')),  # 70 KB args
    _ld(9, b"a run_command record in a shape PeerHub does not know"),  # the bytes without a parsed call
    _metadata(_call("call_2", "echo run_command", tool="write_file")) + _ld(9, b"run_command"),  # one stray mention
])
def test_unread_or_malformed_blob_is_partly_unreadable_and_never_raises(tmp_path, blob):
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, blob)])
    for count in (0, 1):
        assert _check(tmp_path, count) == PARTLY


DELEGATE = "call_13091317433821565147"


def _delegation(tool: str = "invoke_subagent", *, call_id: bytes = DELEGATE.encode(), args: bytes | None = None) -> bytes:
    prompt = {"Prompt": "Use the command tool (run_command) to run exactly `git status --short`.", "TypeName": "self"}
    raw = json.dumps(prompt).encode() if args is None else args
    return (_ld(1, call_id) if call_id else b"") + _ld(2, tool.encode()) + _ld(3, raw)


@pytest.mark.parametrize("tool", sorted(ag_bypass.DELEGATING_TOOLS))
@pytest.mark.parametrize("version", ["1.5.32", "1.6.0"])
def test_a_delegated_agent_makes_the_check_unverified(tmp_path, tool, version):
    """Live agy 1.6.0 (#1199): a subagent's run_command calls go to the subagent's own conversation database, not to
    the parent's database or stream, so a parent record with a delegating call cannot prove the count."""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_delegation(tool)))])
    assert _check(tmp_path, 0, version=version) == {
        "status": "unverified", "reason": f"subagent conversation not read (agy {version})", "agy_version": version}
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))],
        cid="d17862a8-4e38-44a9-9b0a-f99d35c462cd")  # the same layout without delegation is read
    assert _check(tmp_path, 1, version=version, cid="d17862a8-4e38-44a9-9b0a-f99d35c462cd")["status"] == "verified"


@pytest.mark.parametrize("record", [
    _delegation(args=b'{"Prompt": '),  # arguments cut off
    _delegation(args=b'["not", "an", "object"]'),
    _delegation(call_id=b"", args=b'{"Prompt": "list files"}'),  # no call id
    _delegation(call_id=b"\xff\xfe", args=b'{"Prompt": "list files"}'),  # a call id that is not UTF-8
])
@pytest.mark.parametrize("version", ["1.5.32", "1.6.0"])
def test_an_undecodable_delegating_call_still_counts(tmp_path, record, version):
    """Review S3 (#1199): the tool name alone marks the delegation; its call need not decode. (Undecodable
    arguments that mention run_command are partly unreadable instead, which is unverified too.)"""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(record))])
    assert _check(tmp_path, 0, version=version)["reason"] == f"subagent conversation not read (agy {version})"


@pytest.mark.parametrize("version", ["1.5.32", "1.6.0"])
@pytest.mark.parametrize("step", [
    {"step_type": "subagent", "tool_name": "invoke_subagent"},  # the live 1.6.0 shape
    {"step_type": "subagent"},
    {"step_type": "tool", "tool_name": "run_workflow"},
    {"step_type": "tool", "tool_info": {"name": "browser_subagent"}},
])
def test_a_delegation_seen_only_in_the_stream_makes_the_check_unverified(tmp_path, version, step):
    """Review S3 (#1199): a delegation the parent database did not record still shows in the parent stream."""
    stdout = "\n".join(json.dumps(event) for event in [
        {"event": "init", "conversation_id": CID},
        {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": 2, "state": "DONE", **step}},
        {"event": "result", "result": {"conversation_id": CID, "status": "SUCCESS", "response": "ok"}}]).encode()
    assert ag.run_command_steps(stdout) == 0 and ag.delegated_steps(stdout)
    _db(tmp_path, [(0, 14, 3, USER_INPUT)])
    assert _check(tmp_path, 0, version=version, stream_delegated=ag.delegated_steps(stdout))["reason"] == (
        f"subagent conversation not read (agy {version})")
    plain = stdout.replace(b'"subagent"', b'"tool"').replace(b"run_workflow", b"view_file").replace(
        b"browser_subagent", b"view_file").replace(b"invoke_subagent", b"view_file")
    assert not ag.delegated_steps(plain)


@pytest.mark.parametrize("version", ["1.5.32", "1.6.0"])
@pytest.mark.parametrize("order", ["before", "after"])
def test_a_delegation_keeps_the_parents_own_bypass(tmp_path, version, order):
    """Review S4 (#1199): incomplete child coverage never hides a bypass the parent recorded; it is still reported
    (and withholds a read-only reply) while the check stays unverified."""
    bypass = (2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))
    delegation = (3, 132, 3, _metadata(_delegation()))
    _db(tmp_path, [(0, 14, 3, USER_INPUT), *([bypass, delegation] if order == "before" else [delegation, bypass])])
    assert _check(tmp_path, 1, version=version) == {
        "status": "unverified", "reason": f"subagent conversation not read (agy {version})", "agy_version": version,
        "bypassed": [{"command": "rg --files .", "step_status": 3}]}


def test_an_earlier_delegation_leaves_a_later_turn_verified(tmp_path):
    """Review S4 (#1199): a delegation recorded before a resumed turn belongs to the baseline, so the new turn's
    own calls are still read and its bypass reported."""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_delegation()))])
    baseline = ag_bypass.call_ids(CID, VERSION, home=tmp_path)
    assert baseline == {DELEGATE}
    path = ag_bypass.conversations_dir(tmp_path) / f"{CID}.db"
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO steps (idx, step_type, status, metadata) VALUES (5, 132, 3, ?)",
                     (_metadata(_call("call_9", "rg -n x .", True)),))
    conn.close()
    assert _check(tmp_path, 1, baseline=baseline) == {"status": "verified", "agy_version": VERSION, "run_commands": 1,
                                                      "bypassed": [{"command": "rg -n x .", "step_status": 3}]}
    assert _check(tmp_path, 1, baseline=frozenset({"call_0"}))["reason"].startswith("subagent conversation not read")


@pytest.mark.parametrize("first_unverified", [True, False])
def test_merge_keeps_a_bypass_from_either_turn(first_unverified):
    """Review S4 (#1199): merging a denial continuation keeps every turn's bypass, whichever turn is unverified."""
    unverified = {**ag_bypass._unverified("subagent conversation not read", VERSION),
                  "bypassed": [{"command": "a", "step_status": 3}]}
    verified = {"status": "verified", "agy_version": VERSION, "run_commands": 1,
                "bypassed": [{"command": "b", "step_status": 3}]}
    first, second = (unverified, verified) if first_unverified else (verified, unverified)
    merged = ag_bypass.merge(first, second)
    assert merged is not None and merged["status"] == "unverified"
    assert sorted(item["command"] for item in merged["bypassed"]) == ["a", "b"]


def test_agy_1_6_0_is_measured():
    """#1199: agy 1.6.0 adds step_payload and step_format; run_command calls stay in steps.metadata (live 2026-12-18:
    stream and database counts agreed on fresh, resumed, denied and BypassSandbox conversations)."""
    assert ag_bypass.MEASURED_AGY_VERSIONS == {"1.5.32", "1.6.0"}


def test_run_command_text_inside_another_tools_arguments_is_read():
    """Measured: edit_file and write_file records whose text names run_command (9 of 1868 local conversations)."""
    blob = _metadata(_call("call_2", 'tool_name="run_command"', tool="edit_file"))
    assert ag_bypass._calls(blob, [1 << 20]) == ([], [], None)


@pytest.mark.parametrize("bypass", [True, False])
def test_run_command_text_inside_its_own_command_line_is_read(tmp_path, bypass):
    command = "rg -n run_command peerhub"
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", command, bypass)))])
    result = _check(tmp_path, 1)
    assert result["status"] == "verified"
    assert result["run_commands"] == 1
    if bypass:
        assert result["bypassed"] == [{"command": command, "step_status": 3}]
    else:
        assert "bypassed" not in result


@pytest.mark.parametrize("levels", [13, 40])
def test_a_call_nested_beyond_the_depth_bound_is_partly_unreadable(tmp_path, levels):
    nested = _call("call_1", "rg --files .", True)
    for _ in range(levels):
        nested = _ld(4, nested)
    _db(tmp_path, [(2, 132, 3, nested)])
    assert _check(tmp_path) == PARTLY


def test_a_call_at_the_depth_bound_is_read(tmp_path):
    nested = _call("call_1", "rg --files .", True)
    for _ in range(ag_bypass._MAX_DEPTH):
        nested = _ld(4, nested)
    _db(tmp_path, [(2, 132, 3, nested)])
    assert _check(tmp_path)["bypassed"] == [{"command": "rg --files .", "step_status": 3}]


@pytest.mark.parametrize("metadata", [None, "text metadata"])
def test_a_row_without_a_metadata_blob_is_partly_unreadable(tmp_path, metadata):
    _db(tmp_path, [(0, 14, 3, metadata), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])
    assert _check(tmp_path) == PARTLY


def test_a_non_integer_index_is_partly_unreadable(tmp_path):
    path = _db(tmp_path, [], columns=COLUMNS.replace("idx integer primary key", "idx"))
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO steps (idx, status, metadata) VALUES ('2', 3, ?)",
                     (_metadata(_call("call_1", "rg --files .", True)),))
    conn.close()
    assert _check(tmp_path) == PARTLY


def test_unreadable_stream_count_is_unverified(tmp_path):
    _db(tmp_path, _bypass_rows())
    assert _check(tmp_path, None)["reason"] == f"stream unreadable (agy {VERSION})"


def test_missing_database(tmp_path):
    ag_bypass.conversations_dir(tmp_path).mkdir(parents=True)
    assert _check(tmp_path) == {"status": "unverified", "reason": f"conversation database missing (agy {VERSION})",
                                "agy_version": VERSION}


def test_missing_steps_table(tmp_path):
    _db(tmp_path, _bypass_rows(), table="other")
    assert _check(tmp_path)["reason"] == f"steps table missing (agy {VERSION})"


def test_missing_column(tmp_path):
    _db(tmp_path, [(2, 132, 3, None)], columns=COLUMNS.replace("metadata blob", "meta blob"))
    assert _check(tmp_path)["reason"] == f"steps columns missing (agy {VERSION})"


@pytest.mark.parametrize("version", ["1.5.31", "1.5.33", None, ""])
def test_unmeasured_or_unknown_version_never_reads(tmp_path, monkeypatch, version):
    _db(tmp_path, _bypass_rows())
    monkeypatch.setattr(ag_bypass, "_read", lambda path: pytest.fail("read an unmeasured schema"))
    result = _check(tmp_path, version=version)
    assert result["status"] == "unverified" and result["reason"].startswith("agy version not measured")
    assert "bypassed" not in result


@pytest.mark.parametrize("cid", ["../x", f"../{CID}", f"{CID}/../{CID}", CID.replace("-", ""), "", f"{CID} ", "c1"])
def test_conversation_id_must_be_a_uuid(tmp_path, cid):
    _db(tmp_path, _bypass_rows())
    (tmp_path / ".gemini" / "antigravity-cli" / "x.db").write_bytes(b"")
    assert _check(tmp_path, cid=cid)["reason"] == f"conversation id is not a UUID (agy {VERSION})"


@pytest.mark.parametrize("stream", [0, 2])
def test_count_drift_either_way_is_unverified(tmp_path, stream):
    """The database must hold exactly the stream's run_command calls: more (stream 0) or fewer (stream 2) is drift.
    A bypass the fully read database recorded for the turn is still reported (#1199 review S4)."""
    _db(tmp_path, _bypass_rows())
    assert _check(tmp_path, stream) == {"status": "unverified", "reason": f"run_command count drift (agy {VERSION})",
                                        "agy_version": VERSION,
                                        "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", False)))], cid=CID.replace("a", "b"))
    assert _check(tmp_path, stream, cid=CID.replace("a", "b")) == {
        "status": "unverified", "reason": f"run_command count drift (agy {VERSION})", "agy_version": VERSION}


def test_baseline_excludes_earlier_turns_and_unreadable_baseline_is_unverified(tmp_path):
    rows = [(2, 132, 3, _metadata(_call("call_old", "rg -n run_command peerhub", True))),
            (6, 132, 3, _metadata(_call("call_new", "rg -n x .")))]
    _db(tmp_path, rows)
    assert ag_bypass.call_ids(CID, VERSION, home=tmp_path) == {"call_old", "call_new"}
    assert _check(tmp_path, baseline=frozenset({"call_old"})) == {"status": "verified", "agy_version": VERSION,
                                                                  "run_commands": 1}
    assert _check(tmp_path, baseline=None)["reason"] == f"conversation baseline unreadable (agy {VERSION})"
    assert ag_bypass.call_ids(CID.replace("8", "9"), VERSION, home=tmp_path) == frozenset()  # no database yet
    assert ag_bypass.call_ids(CID, "1.5.31", home=tmp_path) is None


def test_locked_database_is_unverified_within_the_timeout(tmp_path):
    path = _db(tmp_path, _bypass_rows())
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        start = time.monotonic()
        result = _check(tmp_path)
        assert time.monotonic() - start < 5
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert result == {"status": "unverified", "reason": f"conversation database unreadable (agy {VERSION})",
                      "agy_version": VERSION}


def test_check_never_writes_the_database(tmp_path):
    path = _db(tmp_path, _bypass_rows())
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    files = sorted(p.name for p in path.parent.iterdir())
    assert _check(tmp_path)["bypassed"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in path.parent.iterdir()) == files


def test_uncheckpointed_wal_steps_are_read(tmp_path):
    path = _db(tmp_path, [(0, 14, 3, USER_INPUT)])
    writer = sqlite3.connect(path, isolation_level=None)
    try:
        assert writer.execute("PRAGMA journal_mode=wal").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO steps (idx, step_type, status, metadata) VALUES (2, 132, 3, ?)",
                       (_metadata(_call("call_1", "rg --files .", True)),))
        assert path.with_name(path.name + "-wal").stat().st_size > 0
        assert _check(tmp_path)["bypassed"] == [{"command": "rg --files .", "step_status": 3}]
    finally:
        writer.close()


def test_bounds_turn_oversized_records_unverified(tmp_path, monkeypatch):
    _db(tmp_path, _bypass_rows())
    monkeypatch.setattr(ag_bypass, "_MAX_ROWS", 2)
    assert _check(tmp_path)["reason"] == f"conversation database exceeds the read bounds (agy {VERSION})"
    monkeypatch.setattr(ag_bypass, "_MAX_ROWS", 4096)
    monkeypatch.setattr(ag_bypass, "_MAX_BLOB_BYTES", 16)
    assert _check(tmp_path)["reason"] == f"conversation database exceeds the read bounds (agy {VERSION})"


def test_walk_budget_is_shared_by_all_rows(tmp_path, monkeypatch):
    """Each row fits on its own; together they exceed the one walk budget."""
    big = _metadata(_call("call_1", "rg --files .", True)) + _ld(9, b"x" * 4000)
    rows = [(0, 14, 3, big)] + [(i, 15, 3, _ld(9, b"y" * 4000)) for i in range(1, 40)]
    _db(tmp_path, rows)
    assert _check(tmp_path)["status"] == "verified"
    monkeypatch.setattr(ag_bypass, "_MAX_WALK_BYTES", 64_000)  # above any one row, below the 40 rows together
    assert _check(tmp_path)["reason"] == f"conversation database exceeds the read bounds (agy {VERSION})"


def test_deadline_bounds_the_whole_read(tmp_path, monkeypatch):
    _db(tmp_path, [(0, 14, 3, USER_INPUT)] + [(i, 15, 3, _ld(9, b"y" * 4000)) for i in range(1, 40)]
        + [(40, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])
    monkeypatch.setattr(ag_bypass, "_DEADLINE_S", -1.0)  # already past at the first row
    assert _check(tmp_path)["reason"] == f"conversation database exceeds the read bounds (agy {VERSION})"
    monkeypatch.setattr(ag_bypass, "_DEADLINE_S", 2.0)
    assert _check(tmp_path)["status"] == "verified"


def test_merge_counts_a_bypass_in_either_turn_and_unverified_wins():
    clean = {"status": "verified", "agy_version": VERSION, "run_commands": 1}
    found = {**clean, "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    unverified = {"status": "unverified", "reason": "steps table missing (agy 1.5.32)", "agy_version": VERSION}
    assert ag_bypass.merge(found, clean) == {**found, "run_commands": 2}
    assert ag_bypass.merge(clean, found) == {**found, "run_commands": 2}
    assert ag_bypass.merge(clean, unverified) == unverified
    assert ag_bypass.merge(unverified, found) == {**unverified, "bypassed": found["bypassed"]}  # #1199 review S4
    assert ag_bypass.merge(None, clean) == clean and ag_bypass.merge(clean, None) == clean


def test_detection_state_names_the_version_gate(tmp_path):
    def text(version):
        return ag_bypass.detection_state(version, home=tmp_path)["text"]

    assert text("1.5.33") == "ag bypass check: unverified (agy 1.5.33 not measured; measured 1.5.32, 1.6.0)"
    assert text(None) == "ag bypass check: unverified (agy version unknown; measured 1.5.32, 1.6.0)"
    assert text(VERSION) == "ag bypass check: unverified (agy 1.5.32; conversations directory missing)"
    ag_bypass.conversations_dir(tmp_path).mkdir(parents=True)
    assert text(VERSION) == "ag bypass check: measured version (agy 1.5.32), conversations directory present"
    assert ag_bypass.detection_state(VERSION, home=tmp_path)["status"] == "measured"


@pytest.mark.parametrize("version", [None, "", "1.5.31", "1.5.33", VERSION])
@pytest.mark.parametrize("present", [False, True])
def test_detection_state_never_says_verified(tmp_path, version, present):
    """It reads no conversation, so it can never claim what only a per-ask check proves."""
    if present:
        ag_bypass.conversations_dir(tmp_path).mkdir(parents=True)
    state = ag_bypass.detection_state(version or None, home=tmp_path)
    assert "verified" not in state["text"].replace("unverified", "") and state["status"] in {"measured", "unverified"}


@pytest.mark.parametrize("cached", [None, "1.5.33", VERSION])
def test_diag_permissions_shows_the_detection_state_as_a_fact(tmp_path, monkeypatch, capsys, cached):
    from peerhub.extensions.adapters import common
    from peerhub.extensions.diag_permissions import permissions_report
    from peerhub.extensions.quota_probes import common as probe_common

    home = tmp_path / "home"
    ag_bypass.conversations_dir(home).mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe_common, "real_command", lambda peer, sys_dir=None: [f"{peer}-bin"])
    monkeypatch.setattr(common, "read_cached_cli_version",
                        lambda base, env: None if cached is None or base != ["ag-bin"] else common.CliVersion(cached, cached))
    expected = {None: "unverified (agy version unknown; measured 1.5.32, 1.6.0)",
                "1.5.33": "unverified (agy 1.5.33 not measured; measured 1.5.32, 1.6.0)",
                VERSION: "measured version (agy 1.5.32), conversations directory present"}[cached]
    status = permissions_report()["status"]
    code = main(["diag", "permissions", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert code == (0 if status == "OK" else 4) and report["status"] == status  # never a finding
    (peer,) = [peer for peer in report["peers"] if "sandbox_bypass_check" in peer]
    assert (peer["peer"], peer["sandbox_bypass_check"]["text"]) == ("ag", f"ag bypass check: {expected}")
    main(["diag", "permissions"])
    assert f"ag bypass check: {expected}" in capsys.readouterr().out


@pytest.mark.parametrize("installed", [None, "1.5.33"])
def test_profile_check_shows_the_detection_state_without_changing_the_status(monkeypatch, capsys, installed):
    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "_installed_catalog", lambda peer, workspace: ({}, "offline"))
    monkeypatch.setattr(profile_stats, "_installed_version",
                        lambda peer, workspace: (installed, None) if installed else (None, "CLI not found"))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *a, **kw: [])
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles", lambda *a, **kw: [])
    assert main(["profile", "check", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    text = ("ag bypass check: unverified (agy 1.5.33 not measured; measured 1.5.32, 1.6.0)" if installed
            else "ag bypass check: unverified (agy version unknown; measured 1.5.32, 1.6.0)")
    assert list(result["sandbox_bypass_checks"]) == ["ag"] and result["sandbox_bypass_checks"]["ag"]["text"] == text
    assert main(["profile", "check"]) == 0
    assert text in capsys.readouterr().out.splitlines()


def test_run_command_steps_counts_distinct_tool_steps():
    def step(index, state, name):
        return {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": index, "state": state,
                                                        "step_type": "tool", "tool_name": name,
                                                        "tool_info": {"name": name, "parameters": {}}}}
    events = [{"event": "init", "conversation_id": CID, "init": {}}, step(2, "ACTIVE", "run_command"),
              step(2, "DONE", "run_command"), step(3, "ERROR", "run_command"), step(4, "DONE", "write_to_file")]
    assert ag.run_command_steps(_nd(events).encode()) == 2
    assert ag.run_command_steps(_nd(events).encode(), truncated=True) is None  # a cut stream may hide a step
    assert ag.run_command_steps(b"\xff") is None
    assert ag.run_command_steps(_nd(events).encode() + b"\xff\n") is None


# ---- runtime: the fake agy replays a sandboxed stream; the conversation database is synthetic


def _events(response: str = "the answer", *, command: str = "rg --files .") -> list[dict]:
    def step(index, step_type, state="DONE", **extra):
        return {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": index, "state": state,
                                                        "step_type": step_type, **extra}}
    tool = {"tool_name": "run_command", "tool_info": {"name": "run_command", "parameters": {"CommandLine": command}}}
    return [{"event": "init", "conversation_id": CID, "init": {"permission_mode": "request-review"}},
            step(0, "user_input"), step(1, "agent_response"), step(2, "tool", "ACTIVE", **tool), step(2, "tool", **tool),
            step(3, "agent_response"),
            {"event": "result", "result": {"conversation_id": CID, "status": "SUCCESS", "response": response,
                                           "usage": {"input_tokens": 3, "output_tokens": 1}}}]


def _runtime(kit, tmp_path, monkeypatch, *, options=ag_bypass.SANDBOX_OPTIONS, version=VERSION,
             command: str = "rg --files .") -> tuple[list[str], Path]:
    home = tmp_path / "home"
    monkeypatch.setattr(ag_bypass, "conversations_dir", lambda home_=None: home / "conversations")
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda kind, workspace: frozenset(options))
    monkeypatch.setenv("FAKE_VERSION", version)
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, _nd(_events(command=command)), True)
    return argv, home


def _home_db(home: Path, rows) -> None:
    _db(home, rows)  # `conversations_dir` is patched to home / "conversations"


def _ask(argv: list[str], capsys, *extra: str) -> tuple[int, dict]:
    code = main([*argv, "--json", *extra])
    return code, json.loads(capsys.readouterr().out)


def _launch_argv(kit) -> list[str]:
    return [json.loads(line)["argv"] for line in kit.launch_log.read_text(encoding="utf-8").splitlines()][-1]


@READ_ONLY_HOST
def test_read_only_sandboxed_bypass_withholds_the_reply(kit, tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    command = "rg -n run_command peerhub"
    argv, home = _runtime(kit, tmp_path, monkeypatch, command=command)
    _home_db(home, _bypass_rows(command))
    code, result = _ask(argv, capsys)
    assert "--sandbox" in _launch_argv(kit)
    assert (code, result["status"], result["response"], result["reply_complete"]) == (1, "ag_sandbox_bypass", None, False)
    assert result["ag_sandbox_bypass"] == [command]
    assert result["ag_bypass_check"]["bypassed"] == [{"command": command, "step_status": 3}]
    assert result["error"]["code"] == "ag_sandbox_bypass" and command in result["error"]["message"]
    assert result["guidance"]["code"] == "ag_sandbox_bypass"
    code, replay = _ask(argv, capsys, "--request-id", result["request_id"])
    assert (code, replay["status"], replay["response"], replay["ag_sandbox_bypass"]) == (1, "ag_sandbox_bypass", None,
                                                                                       [command])
    assert main([*argv, "--receipt-only", "--request-id", result["request_id"]]) == 1
    row = json.loads(capsys.readouterr().out)["rows"][0]
    assert (row["ag_sandbox_bypass"], row["ag_bypass_check"], row["inspect"]) == ([command], "verified", True)


def test_read_only_bypass_beside_a_delegation_still_withholds_the_reply(kit, tmp_path, monkeypatch, capsys):
    """#1199 review S4: the check is unverified (a subagent's record is not read), but the parent's own recorded
    bypass still reaches the result and withholds the read-only reply."""
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    argv, home = _runtime(kit, tmp_path, monkeypatch)
    _home_db(home, [*_bypass_rows(), (4, 132, 3, _metadata(_delegation()))])
    code, result = _ask(argv, capsys)
    assert (code, result["status"], result["response"]) == (1, "ag_sandbox_bypass", None)
    assert result["ag_sandbox_bypass"] == ["rg --files ."]
    assert result["ag_bypass_check"]["status"] == "unverified"
    assert result["ag_bypass_check"]["reason"] == f"subagent conversation not read (agy {VERSION})"


def test_writable_sandboxed_bypass_keeps_the_reply_with_evidence(kit, tmp_path, monkeypatch, capsys):
    argv, home = _runtime(kit, tmp_path, monkeypatch)
    _home_db(home, _bypass_rows())
    code, result = _ask(argv, capsys, "--writable")
    assert (code, result["status"], result["response"]) == (0, "delivered", "the answer")
    assert result["ag_sandbox_bypass"] == ["rg --files ."]
    assert result["ag_bypass_check"]["status"] == "verified"
    assert main([*argv, "--writable", "--stream", "summary"]) == 0  # a fresh conversation, not a resume
    assert 'ag_sandbox_bypass="rg --files ." ag_bypass_check=verified' in capsys.readouterr().out
    assert main([*argv, "--writable", "--stream", "verbose", "--verbose"]) == 0
    assert "ag sandbox bypass: rg --files ." in capsys.readouterr().err.splitlines()


@pytest.mark.parametrize("version", ["1.5.33", VERSION])
def test_unverified_check_leaves_the_ask_ok_and_visible(kit, tmp_path, monkeypatch, capsys, version):
    argv, home = _runtime(kit, tmp_path, monkeypatch, version=version)
    if version == VERSION:  # the right version, but the stream's run_command is missing from the record
        _home_db(home, [(0, 14, 3, USER_INPUT)])
    code, result = _ask(argv, capsys, "--writable")
    assert (code, result["status"], result["response"]) == (0, "delivered", "the answer")
    assert result["ag_bypass_check"]["status"] == "unverified" and "ag_sandbox_bypass" not in result
    assert main([*argv, "--writable", "--stream", "summary"]) == 0
    assert " ag_bypass_check=unverified " in capsys.readouterr().out
    assert main([*argv, "--writable", "--stream", "verbose", "--verbose"]) == 0
    assert any(line.startswith("ag bypass check: unverified (") for line in capsys.readouterr().err.splitlines())


def test_unverified_read_only_check_never_withholds():
    terminal = {"response": "ok", "ag_bypass_check": {"status": "unverified", "reason": "x", "agy_version": None}}
    from peerhub.extensions.ask import _check_read_only_terminal
    checked = _check_read_only_terminal(terminal, {"status": "observed", "count": 0, "partial": False})
    assert checked["response"] == "ok" and "error" not in checked


def test_read_only_withholding_precedence():
    """workspace_changed > ag_sandbox_bypass > workspace_check_unavailable when all three apply."""
    from peerhub.extensions.ask import _check_read_only_terminal

    bypass = {"status": "verified", "agy_version": VERSION, "run_commands": 1,
              "bypassed": [{"command": "rg --files .", "step_status": 3}]}

    def code(workspace):
        terminal = {"response": "ok", "ag_bypass_check": bypass, "ag_sandbox_bypass": ["rg --files ."]}
        checked = _check_read_only_terminal(terminal, workspace)
        assert checked["response"] is None and checked["reply_complete"] is False
        return checked["error"]["code"]

    changed = {"status": "unavailable", "count": 1, "partial": True, "files": [{"path": "a.txt"}]}
    assert code(changed) == "workspace_changed"  # changed, bypassed and only partly observed: the change wins
    assert code({"status": "unavailable", "reason": "not a git repo"}) == "ag_sandbox_bypass"
    assert code({"status": "observed", "count": 0, "partial": False}) == "ag_sandbox_bypass"
    plain = _check_read_only_terminal({"response": "ok"}, {"status": "unavailable", "reason": "not a git repo"})
    assert plain["error"]["code"] == "workspace_check_unavailable"


def test_without_sandbox_option_no_check_runs(kit, tmp_path, monkeypatch, capsys):
    argv, home = _runtime(kit, tmp_path, monkeypatch, options=frozenset())
    _home_db(home, _bypass_rows())
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: pytest.fail("checked without --sandbox"))
    code, result = _ask(argv, capsys, "--writable")
    assert "--sandbox" not in _launch_argv(kit)
    assert (code, result["status"]) == (0, "delivered")
    assert "ag_bypass_check" not in result and "ag_sandbox_bypass" not in result


def test_runtime_evidence_redacts_and_bounds_commands_and_never_raises(monkeypatch):
    secret = "secret-value-1234567890"
    truncated = cli_runtime._ag_bypass_evidence(b"", CID, VERSION, frozenset(), Sanitizer(), truncated=True)
    assert truncated == {"ag_bypass_check": {"status": "unverified", "reason": f"stream unreadable (agy {VERSION})",
                                             "agy_version": VERSION}}
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: {
        "status": "verified", "agy_version": VERSION, "run_commands": 1,
        "bypassed": [{"command": f"rg {secret} " + "x" * 300 + "\n.", "step_status": 3}]})
    evidence = cli_runtime._ag_bypass_evidence(b"", CID, VERSION, frozenset(), Sanitizer([secret]))
    (command,) = evidence["ag_sandbox_bypass"]
    assert command.startswith("rg [REDACTED] ") and command.endswith("...[truncated]") and len(command) == 200
    assert evidence["ag_bypass_check"]["bypassed"] == [{"command": command, "step_status": 3}]
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: 1 / 0)
    assert cli_runtime._ag_bypass_evidence(b"", CID, VERSION, frozenset(), Sanitizer()) == {
        "ag_bypass_check": {"status": "unverified", "reason": f"check failed (agy {VERSION})", "agy_version": VERSION}}


def test_concurrent_writer_does_not_block_the_check(tmp_path):
    """agy may still hold its database open; a short read either succeeds or reports unverified, never hangs."""
    path = _db(tmp_path, _bypass_rows())
    done = threading.Event()
    results = []

    def run():
        results.append(_check(tmp_path))
        done.set()

    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        threading.Thread(target=run, daemon=True).start()
        assert done.wait(10)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert results[0]["status"] == "verified"
