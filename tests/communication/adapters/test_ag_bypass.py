"""#1147: detect agy's BypassSandbox runs from its per-conversation SQLite record after an ag ask.

Every database here is synthetic: the measured `steps` table shape with protobuf bytes encoded by `_call` below."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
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


def _args(command: str, bypass: object = None) -> dict[str, object]:
    args: dict[str, object] = {"CommandLine": command, "WaitMsBeforeAsync": 5000, "toolSummary": "list files"}
    return args if bypass is None else {"BypassSandbox": bypass, **args}


def _call(call_id: str, command: str, bypass: object = None, *, tool: str = "run_command") -> bytes:
    return _ld(1, call_id.encode()) + _ld(2, tool.encode()) + _ld(3, json.dumps(_args(command, bypass)).encode())


def _key(call_id: str, command: str, bypass: object = None) -> tuple[str, str]:
    """A baseline's run_command identity: the call id and the digest of its arguments (#1209)."""
    return call_id, ag_bypass.args_digest(_args(command, bypass))


def _settled(row: str, call_id: str, command: str, status: int = 3) -> tuple[str, str, str, int, str]:
    return row, call_id, command, status, _key(call_id, command, True)[1]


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


@pytest.mark.parametrize("version", ["1.5.32", "1.6.0", "1.6.1", "1.6.3", "1.6.4"])  # 1.6.0 adds step_payload and step_format (#1199)
def test_bypassed_run_command_is_reported_with_its_command(tmp_path, version):
    _db(tmp_path, _bypass_rows())
    assert _check(tmp_path, version=version) == {"status": "verified", "agy_version": version, "run_commands": 1,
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
    """The bad row makes the check unverified; the bypass another row proves is still reported (#1206)."""
    _db(tmp_path, [(0, 14, 3, metadata), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])
    assert _check(tmp_path) == {**PARTLY, "bypassed": [{"command": "rg --files .", "step_status": 3}]}


def test_a_non_integer_index_is_partly_unreadable(tmp_path):
    path = _db(tmp_path, [], columns=COLUMNS.replace("idx integer primary key", "idx"))
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO steps (idx, status, metadata) VALUES ('2', 3, ?)",
                     (_metadata(_call("call_1", "rg --files .", True)),))
    conn.close()
    assert _check(tmp_path) == {**PARTLY, "bypassed": [{"command": "rg --files .", "step_status": 3}]}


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
    The bypass the record proves is still reported."""
    _db(tmp_path, _bypass_rows())
    assert _check(tmp_path, stream) == {"status": "unverified", "reason": f"run_command count drift (agy {VERSION})",
                                        "agy_version": VERSION,
                                        "bypassed": [{"command": "rg --files .", "step_status": 3}]}


def test_baseline_excludes_earlier_turns_and_unreadable_baseline_is_unverified(tmp_path):
    rows = [(2, 132, 3, _metadata(_call("call_old", "rg -n run_command peerhub", True))),
            (6, 132, 3, _metadata(_call("call_new", "rg -n x .")))]
    _db(tmp_path, rows)
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    old = frozenset({_settled("2", "call_old", "rg -n run_command peerhub")})
    first = _key("call_old", "rg -n run_command peerhub", True)
    assert before == ag_bypass.Baseline(frozenset({first, _key("call_new", "rg -n x .")}), old)
    assert _check(tmp_path, baseline=ag_bypass.Baseline(frozenset({first}), old)) == {
        "status": "verified", "agy_version": VERSION, "run_commands": 1}
    # Unattributable records all count for this turn: the earlier bypass is reported, unverified.
    assert _check(tmp_path, baseline=None) == {
        "status": "unverified", "reason": f"conversation baseline unreadable (agy {VERSION})", "agy_version": VERSION,
        "bypassed": [{"command": "rg -n run_command peerhub", "step_status": 3}]}
    assert ag_bypass.baseline(CID.replace("8", "9"), VERSION, home=tmp_path) == ag_bypass.Baseline()  # no database yet
    assert ag_bypass.baseline(CID, "1.5.31", home=tmp_path) is None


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
    """The continuation's check already covers both turns; merge keeps the first turn's evidence and status."""
    clean = {"status": "verified", "agy_version": VERSION, "run_commands": 1}
    found = {**clean, "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    unverified = {"status": "unverified", "reason": "steps table missing (agy 1.5.32)", "agy_version": VERSION}
    assert ag_bypass.merge(found, clean) == found  # the second, cumulative count stands
    assert ag_bypass.merge(clean, found) == found and ag_bypass.merge(found, found) == found  # no duplicate entry
    assert ag_bypass.merge(clean, unverified) == unverified
    assert ag_bypass.merge(unverified, found) == {**unverified, "bypassed": found["bypassed"]}  # unverified keeps it
    assert ag_bypass.merge(None, clean) == clean and ag_bypass.merge(clean, None) == clean
    subagent = {**unverified, "reason": "subagent commands not read (agy 1.5.32)", "subagents": ["invoke_subagent"]}
    assert ag_bypass.merge(subagent, found) == {**subagent, "bypassed": found["bypassed"]}
    assert ag_bypass.merge(unverified, subagent) == subagent
    assert ag_bypass.merge({**subagent, "subagents": ["subagent"]}, subagent)["subagents"] == ["invoke_subagent",
                                                                                                "subagent"]


def test_detection_state_names_the_version_gate(tmp_path):
    def text(version):
        return ag_bypass.detection_state(version, home=tmp_path)["text"]

    assert text("1.5.33") == "ag bypass check: unverified (agy 1.5.33 not measured; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)"
    assert text(None) == "ag bypass check: unverified (agy version unknown; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)"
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
    expected = {None: "unverified (agy version unknown; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)",
                "1.5.33": "unverified (agy 1.5.33 not measured; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)",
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
    text = ("ag bypass check: unverified (agy 1.5.33 not measured; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)" if installed
            else "ag bypass check: unverified (agy version unknown; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)")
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
             command: str = "rg --files .", events: list[dict] | None = None) -> tuple[list[str], Path]:
    home = tmp_path / "home"
    monkeypatch.setattr(ag_bypass, "conversations_dir", lambda home_=None: home / "conversations")
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda kind, workspace: frozenset(options))
    monkeypatch.setenv("FAKE_VERSION", version)
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, _nd(events or _events(command=command)), True)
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
    """No check runs without --sandbox, but the stream is still parsed for the delegation memory (#1209)."""
    argv, home = _runtime(kit, tmp_path, monkeypatch, options=frozenset(), events=_subagent_events())
    _home_db(home, _bypass_rows())
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: pytest.fail("checked without --sandbox"))
    code, result = _ask(argv, capsys, "--writable")
    assert "--sandbox" not in _launch_argv(kit)
    assert (code, result["status"]) == (0, "delivered")
    assert "ag_bypass_check" not in result and "ag_sandbox_bypass" not in result
    assert _memory(tmp_path) == [{ag_bypass.MEMORY_FIELD: {"signals": ["invoke_subagent", "linked_conversation", "subagent"],
                                                           "complete": True}}]


def test_runtime_evidence_redacts_and_bounds_commands_and_never_raises(monkeypatch):
    secret = "secret-value-1234567890"
    truncated = cli_runtime._ag_bypass_evidence(b"", CID, VERSION, ag_bypass.Baseline(), Sanitizer(), truncated=True)
    assert truncated == {"ag_bypass_check": {"status": "unverified", "reason": f"stream unreadable (agy {VERSION})",
                                             "agy_version": VERSION}}
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: {
        "status": "verified", "agy_version": VERSION, "run_commands": 1,
        "bypassed": [{"command": f"rg {secret} " + "x" * 300 + "\n.", "step_status": 3}]})
    evidence = cli_runtime._ag_bypass_evidence(b"", CID, VERSION, ag_bypass.Baseline(), Sanitizer([secret]))
    (command,) = evidence["ag_sandbox_bypass"]
    assert command.startswith("rg [REDACTED] ") and command.endswith("...[truncated]") and len(command) == 200
    assert evidence["ag_bypass_check"]["bypassed"] == [{"command": command, "step_status": 3}]
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: 1 / 0)
    assert cli_runtime._ag_bypass_evidence(b"", CID, VERSION, ag_bypass.Baseline(), Sanitizer()) == {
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


# ---- #1206: a subagent's run_command calls are recorded only in the subagent's own conversation

CHILD = "fb10aa71-cda4-4582-966f-9c3350f48ee7"
SUBAGENT_PROMPT = "Use the command tool (run_command) to run exactly `git status --short`, then report what happened."


def _delegation(call_id: str | None = "call_13091317433821565147", tool: str = "invoke_subagent",
                args: bytes | None = None) -> bytes:
    """A delegating call as agy 1.6.0 records it in the parent (step type 132, live 2026-12-18): the subagent's
    prompt, which names run_command, is in the JSON arguments."""
    args = json.dumps({"Prompt": SUBAGENT_PROMPT, "Role": "Command and File Executor"}).encode() if args is None else args
    return (_ld(1, call_id.encode()) if call_id is not None else b"") + _ld(2, tool.encode()) + _ld(3, args)


def _subagent_events(response: str = "the answer") -> list[dict]:
    """The measured parent stream of a delegating turn: a `subagent` step, no run_command step."""
    def step(index, step_type, state="DONE", **extra):
        return {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": index, "state": state,
                                                        "step_type": step_type, **extra}}
    info = {"subagents": [{"type_name": "self", "role": "Command and File Executor", "initial_prompt": SUBAGENT_PROMPT,
                           "conversation_id": CHILD}]}
    return [{"event": "init", "conversation_id": CID, "init": {"permission_mode": "request-review"}},
            step(0, "user_input"), step(1, "agent_response"),
            step(2, "subagent", "ACTIVE", tool_name="invoke_subagent", subagent_info=info),
            step(2, "subagent", tool_name="invoke_subagent", subagent_info=info), step(3, "agent_response"),
            {"event": "result", "result": {"conversation_id": CID, "status": "SUCCESS", "response": response,
                                           "usage": {"input_tokens": 3, "output_tokens": 1}}}]


def _hidden_subagent_bypass(home: Path) -> None:
    """The parent records only the delegation; the subagent's bypassed run_command is in the child's database."""
    _db(home, [(0, 14, 3, USER_INPUT), (1, 15, 3, _ld(2, b"model response")), (2, 132, 3, _metadata(_delegation())),
               (3, 15, 3, _ld(2, b"model response"))])
    _db(home, [(0, 101, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_17759218873045420848", "git status --short",
                                                                    True)))], cid=CHILD)


SUBAGENT = {"status": "unverified", "reason": f"subagent commands not read (agy {VERSION})", "agy_version": VERSION}


def test_a_bypass_hidden_in_a_subagent_is_never_verified(tmp_path):
    """The #1206 gap: parent stream and parent database both hold 0 run_command calls, so 0 == 0 read `verified`."""
    _hidden_subagent_bypass(tmp_path)
    facts = ag.stream_facts(_nd(_subagent_events()).encode())
    assert facts == ag.StreamFacts(0, frozenset({"invoke_subagent", "linked_conversation", "subagent"}),
                                 frozenset({CHILD}))
    assert _check(tmp_path, facts.run_commands, stream_subagents=facts.subagents) == {
        **SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"]}
    # The database alone also shows it, for a stream that does not.
    assert _check(tmp_path, 0) == {**SUBAGENT, "subagents": ["invoke_subagent"]}
    # The child's own record does hold the bypass. This child does not link back, so it is not attributed (#1209 item
    # 5; a child that does is in test_a_bypass_a_child_recorded_is_reported_with_its_conversation).
    assert "bypassed" not in _check(tmp_path, facts.run_commands, stream_subagents=facts.subagents,
                                    stream_links=facts.links)
    assert _check(tmp_path, 1, cid=CHILD)["bypassed"] == [{"command": "git status --short", "step_status": 3}]


@pytest.mark.parametrize("version", sorted(ag_bypass.MEASURED_AGY_VERSIONS))
@pytest.mark.parametrize("tool", sorted(ag_bypass.DELEGATING_TOOLS))
def test_every_delegating_tool_in_the_record_is_a_subagent_turn(tmp_path, tool, version):
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_delegation(tool=tool)))])
    assert _check(tmp_path, 0, version=version) == {
        "status": "unverified", "reason": f"subagent commands not read (agy {version})", "agy_version": version,
        "subagents": [tool]}


def test_a_delegation_is_read_from_every_name_field(tmp_path):
    """Protobuf keeps the last value of a repeated scalar field: a later field 2 must classify the call too."""
    message = _ld(1, b"call_1") + _ld(2, b"view_file") + _ld(3, b"{}") + _ld(2, b"invoke_subagent")
    _db(tmp_path, [(2, 132, 3, _ld(4, message))])
    assert _check(tmp_path, 0)["subagents"] == ["invoke_subagent"]


@pytest.mark.parametrize("order", ["bypass first", "delegation first"])
def test_a_malformed_delegation_keeps_the_parent_bypass(tmp_path, order):
    """A delegation without a call id and with run_command in its arguments is partly unreadable, yet the subagent
    and a bypass another row proves are both still reported, in either row order."""
    bypass, delegation = _metadata(_call("call_1", "rg --files .", True)), _metadata(_delegation(call_id=None))
    first, second = (bypass, delegation) if order == "bypass first" else (delegation, bypass)
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, first), (4, 132, 3, second)])
    assert _check(tmp_path, 1) == {**SUBAGENT, "subagents": ["invoke_subagent"],
                                   "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    record = ag_bypass._read(ag_bypass.conversations_dir(tmp_path) / f"{CID}.db")
    assert record.reasons == [ag_bypass._PARTLY] and record.delegations == {"invoke_subagent"}


def test_an_earlier_turns_delegation_keeps_a_resumed_turn_unverified(tmp_path):
    """The baseline never excludes a delegation (#1206): a subagent an earlier turn started may still run, so any
    delegation in the conversation keeps every later check unverified."""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_delegation(call_id="call_1"))),
                   (3, 15, 3, USER_INPUT)])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before == ag_bypass.Baseline(delegations=frozenset({"invoke_subagent"}))
    assert _check(tmp_path, 0, baseline=before) == {**SUBAGENT, "subagents": ["invoke_subagent"]}
    # A delegation whose call id equals an earlier run_command id is reported too.
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files ."))),
                   (4, 132, 3, _metadata(_delegation(call_id="call_1")))], cid=CHILD)
    assert _check(tmp_path, 0, cid=CHILD, baseline=ag_bypass.baseline(CHILD, VERSION, home=tmp_path)) == {
        **SUBAGENT, "subagents": ["invoke_subagent"]}


def test_a_partial_baseline_keeps_what_it_proved(tmp_path):
    """A historical malformed row no longer makes the baseline unreadable; the turn is still unverified."""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_old", "rg --files .", True))),
                   (3, 132, 3, None)])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before == ag_bypass.Baseline(frozenset({_key("call_old", "rg --files .", True)}),
                                        frozenset({_settled("2", "call_old", "rg --files .")}), complete=False)
    assert _check(tmp_path, 0, baseline=before) == {
        "status": "unverified", "reason": f"conversation baseline partly unreadable (agy {VERSION})",
        "agy_version": VERSION}
    # A new bypass after that historical row is still this turn's evidence; the earlier one is not.
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_old", "rg --files .", True))),
                   (3, 132, 3, None),
                   (6, 132, 3, _metadata(_call("call_new", "git status --short", True)))], cid=CHILD)
    assert _check(tmp_path, 1, cid=CHILD, baseline=before)["bypassed"] == [
        {"command": "git status --short", "step_status": 3}]


def test_an_unreadable_stream_still_reads_the_record(tmp_path):
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", True))), (4, 132, 3, _metadata(_delegation()))])
    assert _check(tmp_path, None) == {**SUBAGENT, "subagents": ["invoke_subagent"],
                                      "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))], cid=CHILD)
    assert _check(tmp_path, None, cid=CHILD) == {"status": "unverified", "reason": f"stream unreadable (agy {VERSION})",
                                                 "agy_version": VERSION,
                                                 "bypassed": [{"command": "rg --files .", "step_status": 3}]}


def test_an_unverified_check_still_carries_its_bypass_to_the_ask(tmp_path, monkeypatch):
    """A cut stream: the evidence still names the bypass, so a read-only reply is withheld as ag_sandbox_bypass."""
    from peerhub.extensions.ask import _check_read_only_terminal

    monkeypatch.setattr(ag_bypass, "conversations_dir", lambda home_=None: tmp_path / "conversations")
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])  # into the patched folder
    evidence = cli_runtime._ag_bypass_evidence(_nd(_events()).encode(), CID, VERSION, ag_bypass.Baseline(), Sanitizer(),
                                               truncated=True)
    assert evidence["ag_bypass_check"]["status"] == "unverified" and evidence["ag_sandbox_bypass"] == ["rg --files ."]
    checked = _check_read_only_terminal({"response": "ok", **evidence}, {"status": "observed", "count": 0,
                                                                         "partial": False})
    assert (checked["response"], checked["error"]["code"]) == (None, "ag_sandbox_bypass")


def test_an_unmeasured_version_still_reports_the_stream_subagent(tmp_path):
    assert _check(tmp_path, 0, version="1.5.33", stream_subagents={"subagent", "x"}) == {
        "status": "unverified", "reason": "subagent commands not read (agy 1.5.33)", "agy_version": "1.5.33",
        "subagents": ["subagent"]}


def test_stream_facts_parse_once_and_keep_signals_from_a_cut_stream():
    events = _subagent_events()
    text = _nd(events).encode()
    assert ag.stream_facts(text, truncated=True) == ag.StreamFacts(None, frozenset({"invoke_subagent", "linked_conversation", "subagent"}),
                                                                    frozenset({CHILD}))
    assert ag.stream_facts(text + b"{not json\n") == ag.StreamFacts(None, frozenset({"invoke_subagent", "linked_conversation", "subagent"}),
                                                                    frozenset({CHILD}))
    assert ag.stream_facts(text + b"\xff\n") == ag.StreamFacts(None, frozenset({"invoke_subagent", "linked_conversation", "subagent"}),
                                                                    frozenset({CHILD}))

    def step(**update):
        return {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": 2, "state": "DONE",
                                                        **update}}
    base = [{"event": "init", "conversation_id": CID, "init": {}}]
    by_info = step(step_type="tool", tool_info={"name": "browser_subagent"})
    assert ag.stream_facts(_nd([*base, by_info]).encode()) == ag.StreamFacts(0, frozenset({"browser_subagent"}))
    # agy 1.6.1 offers `swarm` to the model but leaves it out of the init tool list (live 2026-12-19).
    by_swarm = step(step_type="tool", tool_name="swarm", tool_info={"name": "swarm"})
    assert ag.stream_facts(_nd([*base, by_swarm]).encode()) == ag.StreamFacts(0, frozenset({"swarm"}))
    by_field = step(step_type="agent_response", subagent_info={})
    assert ag.stream_facts(_nd([*base, by_field]).encode()) == ag.StreamFacts(0, frozenset({"subagent"}))
    for malformed in (step(step_type="tool", tool_name=["run_command"]), step(step_type=7, tool_name="run_command"),
                      step(step_type="tool", tool_info={"name": {"x": 1}}), step(step_type="tool", tool_info="run")):
        assert ag.stream_facts(_nd([*base, malformed]).encode()).run_commands is None


def test_read_only_subagent_precedence():
    """workspace_changed > ag_sandbox_bypass > ag_subagent_unverified > workspace_check_unavailable."""
    from peerhub.extensions.ask import _check_read_only_terminal

    subagent = {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"]}
    clean = {"status": "observed", "count": 0, "partial": False}

    def code(terminal, workspace=clean):
        checked = _check_read_only_terminal({"response": "ok", **terminal}, workspace)
        assert checked["response"] is None and checked["reply_complete"] is False
        return checked["error"]["code"], checked["error"]["message"]

    assert code({"ag_bypass_check": subagent}) == (
        "ag_subagent_unverified", "agy ran a subagent in this read-only ask's conversation under --sandbox (in this "
        "ask or an earlier one), or PeerHub has no record of an earlier ask's subagents (earlier_turns_unknown). A "
        "subagent's commands are not in the conversation record PeerHub checks, so a sandbox bypass cannot be ruled "
        "out. Continue on a new stream. Subagent signals: invoke_subagent, linked_conversation, subagent.")
    assert code({"ag_bypass_check": subagent}, {"status": "unavailable", "reason": "x"})[0] == "ag_subagent_unverified"
    bypass = {"ag_bypass_check": {**subagent, "bypassed": [{"command": "rg", "step_status": 3}]},
              "ag_sandbox_bypass": ["rg"]}
    assert code(bypass)[0] == "ag_sandbox_bypass"
    assert code({"ag_bypass_check": subagent}, {"status": "observed", "count": 1, "files": [{"path": "a"}]})[0] == (
        "workspace_changed")


@READ_ONLY_HOST
def test_read_only_subagent_turn_withholds_the_reply(kit, tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=_subagent_events())
    _hidden_subagent_bypass(home)
    code, result = _ask(argv, capsys)
    assert (code, result["status"], result["response"], result["reply_complete"]) == (
        1, "ag_subagent_unverified", None, False)
    assert result["ag_bypass_check"] == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"]}
    assert "ag_sandbox_bypass" not in result
    assert result["error"]["code"] == result["guidance"]["code"] == "ag_subagent_unverified"
    assert main([*argv, "--receipt-only", "--request-id", result["request_id"]]) == 1
    row = json.loads(capsys.readouterr().out)["rows"][0]
    assert (row["status"], row["reason"], row["ag_bypass_check"]) == ("error", "ag_subagent_unverified", "unverified")


def test_writable_subagent_turn_keeps_the_reply_unverified(kit, tmp_path, monkeypatch, capsys):
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=_subagent_events())
    _hidden_subagent_bypass(home)
    code, result = _ask(argv, capsys, "--writable")
    assert (code, result["status"], result["response"]) == (0, "delivered", "the answer")
    assert result["ag_bypass_check"] == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"]}
    assert main([*argv, "--writable", "--stream", "verbose", "--verbose"]) == 0
    assert f"ag bypass check: unverified (subagent commands not read (agy {VERSION}))" in capsys.readouterr().err


# ---- #1206 review round 1: signals beside malformed fields, cursor failures, attribution by row


@pytest.mark.parametrize("update", [
    {"step_type": "subagent", "tool_name": ["x"]},  # a valid step type beside a malformed name
    {"step_type": ["tool"], "subagent_info": {}},  # subagent_info beside a malformed type
    {"step_type": "tool", "tool_name": "invoke_subagent", "tool_info": "not a mapping"},
    {"step_type": "tool", "tool_name": 3, "tool_info": {"name": "invoke_subagent"}},
])
def test_a_malformed_sibling_never_hides_a_stream_signal(update):
    events = [{"event": "step_update", "step_update": {"conversation_id": CID, "step_index": 2, "state": "DONE",
                                                       **update}}]
    facts = ag.stream_facts(_nd(events).encode())
    assert facts.run_commands is None and facts.subagents & {"subagent", "invoke_subagent"}


def test_a_repeated_json_key_never_hides_a_stream_signal():
    line = ('{"event": "step_update", "step_update": {"conversation_id": "%s", "step_index": 2, "state": "DONE", '
            '"step_type": "subagent", "step_type": "agent_response", "tool_name": "invoke_subagent", '
            '"tool_name": "view_file"}}\n') % CID
    assert ag.stream_facts(line.encode()) == ag.StreamFacts(None, frozenset({"subagent", "invoke_subagent"}))


@READ_ONLY_HOST
def test_a_stream_only_subagent_beside_a_malformed_field_withholds_the_reply(kit, tmp_path, monkeypatch, capsys):
    """The stream is the only witness (the record shows no delegation) and its subagent step has a malformed name."""
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    events = _subagent_events()
    for event in events:
        if event.get("event") == "step_update" and event["step_update"]["step_type"] == "subagent":
            event["step_update"]["tool_name"] = ["invoke_subagent"]
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=events)
    _home_db(home, [(0, 14, 3, USER_INPUT), (1, 15, 3, _ld(2, b"model response"))])
    code, result = _ask(argv, capsys)
    assert (code, result["status"], result["response"]) == (1, "ag_subagent_unverified", None)
    assert result["ag_bypass_check"]["subagents"] == ["linked_conversation", "subagent"]


@pytest.mark.parametrize("bad_first", [True, False])
def test_a_text_value_is_typed_away_and_never_discards_a_bypass(tmp_path, bad_first):
    """A TEXT index, status or metadata (here not even valid UTF-8) is never decoded; the bypass beside it stays."""
    path = _db(tmp_path, [], columns=COLUMNS.replace("idx integer primary key", "idx"))
    bypass = (4, 3, _metadata(_call("call_1", "rg --files .", True)))
    with sqlite3.connect(path) as conn:
        if not bad_first:
            conn.execute("INSERT INTO steps (idx, status, metadata) VALUES (?, ?, ?)", bypass)
        conn.execute("INSERT INTO steps (idx, status, metadata) VALUES (CAST(X'ff01' AS TEXT), CAST(X'fe' AS TEXT), "
                     "CAST(X'ff02' AS TEXT))")
        if bad_first:
            conn.execute("INSERT INTO steps (idx, status, metadata) VALUES (?, ?, ?)", bypass)
    conn.close()
    assert _check(tmp_path) == {**PARTLY, "bypassed": [{"command": "rg --files .", "step_status": 3}]}


def test_a_cursor_failure_keeps_the_rows_already_read(tmp_path, monkeypatch):
    _db(tmp_path, [(2, 132, 3, _metadata(_call("call_1", "rg --files .", True))), (4, 132, 3, _metadata(_delegation())),
                   (6, 15, 3, USER_INPUT)])
    real = ag_bypass._calls
    seen: list[int] = []

    def failing(blob, budget):
        seen.append(1)
        if len(seen) == 3:
            raise sqlite3.OperationalError("disk I/O error")
        return real(blob, budget)

    monkeypatch.setattr(ag_bypass, "_calls", failing)
    assert _check(tmp_path, 1) == {**SUBAGENT, "subagents": ["invoke_subagent"],
                                   "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    seen.clear()
    record = ag_bypass._read(ag_bypass.conversations_dir(tmp_path) / f"{CID}.db")
    assert record.reasons == [ag_bypass._UNREADABLE] and record.bypasses == [
        ag_bypass._Bypass("2", "call_1", "rg --files .", 3, _key("call_1", "rg --files .", True)[1])]


def test_a_delegation_the_baseline_saw_survives_a_rewrite_and_a_failed_scan(tmp_path):
    """A delegation read before the turn stays evidence when the row is later rewritten or the database is gone."""
    path = _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_delegation()))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before == ag_bypass.Baseline(delegations=frozenset({"invoke_subagent"}))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE steps SET metadata = ? WHERE idx = 2", (_metadata(_call("call_1", "x", tool="view_file")),))
    conn.close()
    assert _check(tmp_path, 0) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}  # no baseline
    assert _check(tmp_path, 0, baseline=before) == {**SUBAGENT, "subagents": ["invoke_subagent"]}
    path.unlink()
    assert _check(tmp_path, 0, baseline=before) == {**SUBAGENT, "subagents": ["invoke_subagent"]}

def test_a_later_bypass_record_of_an_earlier_call_is_this_turns(tmp_path):
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", False)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", False))),
                   (5, 132, 3, _metadata(_call("call_1", "rg --files .", True)))], cid=CHILD)
    assert _check(tmp_path, 0, cid=CHILD, baseline=before)["bypassed"] == [{"command": "rg --files .", "step_status": 3}]
    # A bypass the baseline already held is not reported again.
    again = ag_bypass.baseline(CHILD, VERSION, home=tmp_path)
    assert "bypassed" not in _check(tmp_path, 0, cid=CHILD, baseline=again)


def test_a_continuation_checks_both_turns_against_the_original_baseline(tmp_path, monkeypatch):
    """A first-turn record unreadable at the first scan but readable at the continuation stays the ask's evidence."""
    first_stream = _nd(_events()).encode()  # one run_command step
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True))),
                   (3, 15, 3, USER_INPUT), (5, 132, 3, _metadata(_call("call_2", "rg -n x .")))])
    facts = ag.stream_facts(first_stream)
    folder = ag_bypass.conversations_dir(tmp_path)
    monkeypatch.setattr(ag_bypass, "conversations_dir", lambda home_=None: folder)
    # The second turn's own stream also ran one command (call_2); the first turn's count comes from its facts.
    second = cli_runtime._ag_bypass_evidence(first_stream, CID, VERSION, ag_bypass.Baseline(), Sanitizer(),
                                             prior=facts)
    assert second["ag_bypass_check"] == {"status": "verified", "agy_version": VERSION, "run_commands": 2,
                                         "bypassed": [{"command": "rg --files .", "step_status": 3}]}
    assert second["ag_sandbox_bypass"] == ["rg --files ."]
    unknown = cli_runtime._ag_bypass_evidence(first_stream, CID, VERSION, ag_bypass.Baseline(), Sanitizer(),
                                              prior=ag.StreamFacts(None, frozenset({"subagent"})))
    assert unknown["ag_bypass_check"]["subagents"] == ["subagent"]


# ---- #1206 option B: bypass exclusion by exact content, details from the qualifying record, step-bound signals


@pytest.mark.parametrize("rewrite", ["command", "call id", "row"])
def test_a_rewritten_bypass_record_is_never_excluded_by_the_baseline(tmp_path, rewrite):
    """The baseline excludes a bypass record only when row, call id and command all match what it read."""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    row, call_id, command = {"command": (2, "call_1", "git push"), "call id": (2, "call_2", "rg --files ."),
                             "row": (4, "call_1", "rg --files .")}[rewrite]
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (row, 132, 3, _metadata(_call(call_id, command, True)))], cid=CHILD)
    assert _check(tmp_path, None, cid=CHILD, baseline=before)["bypassed"] == [{"command": command, "step_status": 3}]


def _bare_call(args: dict, call_id: str = "call_1", *names: str) -> bytes:
    return _ld(1, call_id.encode()) + b"".join(_ld(2, n.encode()) for n in names or ("run_command",)) + _ld(
        3, json.dumps(args).encode())


@pytest.mark.parametrize("case", ["unfinished then finished", "command missing", "command not a string"])
def test_an_unsettled_bypass_record_is_never_excluded(tmp_path, case):
    """Only a finished record with an integer index and a string command is kept by the baseline; a record that was
    still running, or whose command cannot be compared, is reported again by every later check."""
    args = {"BypassSandbox": True, **({"CommandLine": 7} if case == "command not a string" else {}),
            **({"CommandLine": "git push"} if case == "unfinished then finished" else {})}
    path = _db(tmp_path, [(0, 14, 3, USER_INPUT),
                          (2, 132, 1 if case == "unfinished then finished" else 3, _metadata(_bare_call(args)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before is not None and before.bypasses == frozenset()
    if case == "unfinished then finished":
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE steps SET status = 3 WHERE idx = 2")
        conn.close()
    command = "git push" if case == "unfinished then finished" else ""
    assert _check(tmp_path, 0, baseline=before)["bypassed"] == [{"command": command, "step_status": 3}]


def test_a_settled_bypass_record_is_excluded_only_while_unchanged(tmp_path):
    path = _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "git push", True)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before == ag_bypass.Baseline(frozenset({_key("call_1", "git push", True)}),
                                        frozenset({_settled("2", "call_1", "git push")}))
    assert "bypassed" not in _check(tmp_path, 0, baseline=before)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE steps SET status = 2 WHERE idx = 2")
    conn.close()
    assert _check(tmp_path, 0, baseline=before)["bypassed"] == [{"command": "git push", "step_status": 2}]


@pytest.mark.parametrize("text", [_ld(2, b"invoke_subagent"), _ld(4, _ld(2, b"send_message")),
                                  _ld(2, b"run_workflow") + _ld(9, b"opaque text")])
def test_a_delegating_name_in_plain_text_is_not_a_delegation(tmp_path, text):
    """User input and model responses hold text in field 2; only a call (a name with an id or arguments field)
    delegates."""
    _db(tmp_path, [(0, 14, 3, text), (1, 15, 3, text)])
    assert _check(tmp_path, 0) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}


def test_a_later_run_command_name_still_yields_its_bypass(tmp_path):
    """Protobuf keeps the last value of a repeated field: a call named view_file then run_command is a run_command
    call, and its bypass is reported (the repeated name also makes the read partial)."""
    blob = _metadata(_bare_call({"BypassSandbox": True, "CommandLine": "git push"}, "call_1", "view_file", "run_command"))
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, blob)])
    assert _check(tmp_path, 1) == {**PARTLY, "bypassed": [{"command": "git push", "step_status": 3}]}


@pytest.mark.parametrize("index", ["missing", "2", None, 2.0])
def test_a_run_command_step_without_an_integer_index_is_an_unknown_count(index):
    events = _events()
    for event in events:
        update = event.get("step_update")
        if isinstance(update, dict) and update.get("tool_name") == "run_command":
            if index == "missing":
                del update["step_index"]
            else:
                update["step_index"] = index
    assert ag.stream_facts(_nd(events).encode()) == ag.StreamFacts(None, frozenset())


def test_a_bypass_at_a_non_integer_index_is_never_excluded(tmp_path):
    """A row without an integer index has no identity: its bypass never matches a baseline record."""
    path = _db(tmp_path, [], columns=COLUMNS.replace("idx integer primary key", "idx"))
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO steps (idx, status, metadata) VALUES (?, ?, ?)",
                     ("2", 3, _metadata(_call("call_1", "rg --files .", True))))
    conn.close()
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before == ag_bypass.Baseline(frozenset({_key("call_1", "rg --files .", True)}), complete=False)
    assert _check(tmp_path, 0, baseline=before)["bypassed"] == [{"command": "rg --files .", "step_status": 3}]


OTHER = "0b5e1c3a-7d2f-4e8a-9c61-2f4d8a7b3e90"


def test_a_bypass_reports_the_command_of_the_record_that_qualified(tmp_path):
    """An earlier record of the same call with another command never lends its text to this turn's report."""
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True))),
                   (5, 132, 2, _metadata(_call("call_1", "git push", True)))], cid=CHILD)
    assert _check(tmp_path, 0, cid=CHILD, baseline=before)["bypassed"] == [{"command": "git push", "step_status": 2}]
    # Two new records of one call with different commands are both reported.
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", True))),
                   (5, 132, 2, _metadata(_call("call_1", "git push", True))),
                   (6, 132, 3, _metadata(_call("call_1", "git push --tags", True)))], cid=OTHER)
    assert _check(tmp_path, 0, cid=OTHER, baseline=before)["bypassed"] == [
        {"command": "git push", "step_status": 2}, {"command": "git push --tags", "step_status": 3}]


def test_a_signal_outside_a_step_event_is_not_attributed():
    """Only a step_update event's payload is the ask's step; the same member in another event is no signal."""
    member = {"conversation_id": CID, "step_index": 9, "state": "DONE", "step_type": "subagent",
              "tool_name": "invoke_subagent", "subagent_info": {}}
    events = _events()
    events.insert(1, {"event": "status", "step_update": member})
    events[0]["step_update"] = member  # the init event
    assert ag.stream_facts(_nd(events).encode()) == ag.StreamFacts(1, frozenset())
    # A repeated event key keeps a step_update value: its signals count and the count is unknown.
    line = ('{"event": "status", "event": "step_update", "step_update": {"conversation_id": "%s", "step_index": 9, '
            '"state": "DONE", "step_type": "subagent"}}\n') % CID
    assert ag.stream_facts(_nd(_events()).encode() + line.encode()) == ag.StreamFacts(None, frozenset({"subagent"}))


@READ_ONLY_HOST
def test_a_non_step_event_with_a_subagent_member_keeps_the_read_only_reply(kit, tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    events = _events()
    events[0]["step_update"] = {"conversation_id": CID, "step_index": 9, "state": "DONE", "step_type": "subagent",
                                "tool_name": "invoke_subagent", "subagent_info": {}}
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=events)
    _home_db(home, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", False)))])
    code, result = _ask(argv, capsys)
    assert (code, result["status"], result["response"]) == (0, "delivered", "the answer")
    assert result["ag_bypass_check"] == {"status": "verified", "agy_version": VERSION, "run_commands": 1}


@pytest.mark.parametrize("payload", [None, "not an object", [{"step_type": "tool"}], "missing"])
def test_a_step_event_without_an_object_payload_is_an_unknown_count(tmp_path, monkeypatch, payload):
    """A step event whose payload is missing or malformed may hide a run_command: the count is unknown, never zero,
    so a clean parent record cannot read `verified`."""
    events = _events()
    bad: dict = {"event": "step_update"}
    if payload != "missing":
        bad["step_update"] = payload
    events.insert(-1, bad)
    stream = _nd(events).encode()
    assert ag.stream_facts(stream) == ag.StreamFacts(None, frozenset())
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "rg --files .", False)))])
    folder = ag_bypass.conversations_dir(tmp_path)
    monkeypatch.setattr(ag_bypass, "conversations_dir", lambda home_=None: folder)
    evidence = cli_runtime._ag_bypass_evidence(stream, CID, VERSION, ag_bypass.Baseline(), Sanitizer())
    assert evidence == {"ag_bypass_check": {"status": "unverified", "reason": f"stream unreadable (agy {VERSION})",
                                            "agy_version": VERSION}}


# ---- #1209 item 2: a delegation an earlier ask saw only in its stream is remembered per conversation

UNKNOWN = ag_bypass.EARLIER_UNKNOWN


def _store(tmp_path: Path) -> Path:
    return tmp_path / "store" / "peerhub.db"


def _memory(tmp_path: Path) -> list[dict]:
    """The memory field of each terminal delivery in the ask store, oldest first."""
    with closing(sqlite3.connect(_store(tmp_path))) as conn:
        rows = conn.execute("SELECT result_json FROM bridge_deliveries WHERE certainty='TERMINAL' ORDER BY seq").fetchall()
    return [{key: value for key, value in json.loads(row[0]).items() if key == ag_bypass.MEMORY_FIELD} for row in rows]


def _forget(tmp_path: Path, *keys: str) -> None:
    """Drop fields from every stored terminal result, as a result recorded before them would lack them. Results are
    write-once in the store; the test lifts those triggers (the store recreates them when it next opens)."""
    with closing(sqlite3.connect(_store(tmp_path))) as conn, conn:
        conn.execute("DROP TRIGGER bridge_result_write_once")
        conn.execute("DROP TRIGGER bridge_terminal_immutable")
        for key in keys:
            conn.execute("UPDATE bridge_deliveries SET result_json=json_remove(result_json, ?) WHERE certainty='TERMINAL'",
                         (f"$.{key}",))


def _plain_events() -> list[dict]:
    """A turn that ran no tool: its stream and its record both hold 0 run_command calls."""
    return [{"event": "init", "conversation_id": CID, "init": {"permission_mode": "request-review"}},
            {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": 0, "state": "DONE",
                                                     "step_type": "user_input"}},
            {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": 1, "state": "DONE",
                                                     "step_type": "agent_response"}},
            {"event": "result", "result": {"conversation_id": CID, "status": "SUCCESS", "response": "the answer",
                                           "usage": {"input_tokens": 3, "output_tokens": 1}}}]


PLAIN_ROWS = [(0, 14, 3, USER_INPUT), (1, 15, 3, _ld(2, b"model response"))]  # no delegation recorded


def test_earlier_turns_combine_each_turns_memory_and_fail_closed():
    memory = ag_bypass.MEMORY_FIELD
    seen = {memory: {"signals": ["invoke_subagent", "subagent"], "complete": True}}
    clean = {memory: {"signals": [], "complete": True}}
    assert ag_bypass.earlier_turns([]) == ag_bypass.EarlierTurns()
    assert ag_bypass.earlier_turns([clean, seen, clean]) == ag_bypass.EarlierTurns(
        frozenset({"invoke_subagent", "subagent"}), True)
    assert ag_bypass.earlier_turns([clean, {memory: {"signals": ["swarm"], "complete": False}}]) == (
        ag_bypass.EarlierTurns(frozenset({"swarm"}), False))
    # Recorded before the memory field: the turn's check carries its stream's signals.
    legacy = {"status": "unverified", "reason": f"subagent commands not read (agy {VERSION})",
              "subagents": ["send_message"]}
    assert ag_bypass.earlier_turns([{"ag_bypass_check": legacy}]) == ag_bypass.EarlierTurns(
        frozenset({"send_message"}), False)
    assert ag_bypass.earlier_turns([{"ag_bypass_check": {"status": "verified", "run_commands": 0}}]) == (
        ag_bypass.EarlierTurns())
    # Anything else is unknown, so the check reports a subagent.
    for prior in (None, "x", [None], [{}], [{memory: []}], [{memory: {"signals": ["invoke_subagent"]}}],
                  [{memory: {"signals": "subagent", "complete": True}}], [{memory: {"signals": [1], "complete": True}}],
                  [{memory: {"signals": ["define_subagent"], "complete": True}}], [clean, {"response": "ok"}],
                  [{"ag_bypass_check": {"status": "unverified", "reason": "check failed (agy 1.5.32)"}}],
                  [{"ag_bypass_check": {"status": "unverified"}}], [{"ag_bypass_check": {"status": "clean"}}],
                  [{"ag_bypass_check": {"status": "verified", "subagents": "subagent"}}]):
        assert ag_bypass.earlier_turns(prior) == ag_bypass.UNKNOWN_EARLIER, prior


def test_a_check_keeps_what_earlier_asks_remembered(tmp_path):
    _db(tmp_path, PLAIN_ROWS)
    assert _check(tmp_path, 0) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}
    earlier = ag_bypass.EarlierTurns(frozenset({"invoke_subagent"}), True)
    assert _check(tmp_path, 0, earlier=earlier) == {**SUBAGENT, "subagents": ["invoke_subagent"]}
    assert _check(tmp_path, 0, earlier=ag_bypass.UNKNOWN_EARLIER) == {**SUBAGENT, "subagents": [UNKNOWN]}
    # A partly read earlier stream is unverified but, like this turn's own unreadable stream, withholds nothing.
    assert _check(tmp_path, 0, earlier=ag_bypass.EarlierTurns(frozenset(), False)) == {
        "status": "unverified", "reason": f"earlier turn not fully read (agy {VERSION})", "agy_version": VERSION}
    # The memory signals survive an unreadable baseline and a missing record.
    assert _check(tmp_path, 0, earlier=earlier, baseline=None)["subagents"] == ["invoke_subagent"]
    assert _check(tmp_path, 0, earlier=earlier, cid=CHILD)["subagents"] == ["invoke_subagent"]


def test_turn_memory_takes_the_stream_and_the_check():
    check = {"status": "unverified", "subagents": ["manage_subagents", "unknown_tool"]}
    assert ag_bypass.turn_memory({"subagent", "unknown_tool"}, stream_read=True, check=check) == {
        "signals": ["manage_subagents", "subagent"], "complete": True}
    assert ag_bypass.turn_memory((), stream_read=False) == {"signals": [], "complete": False}


def _deliveries(rows: list[tuple[int, str, str | None]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE bridge_deliveries (seq INTEGER, stream_id TEXT, peer_id TEXT, session_generation INTEGER, "
                 "certainty TEXT, result_json TEXT)")
    for seq, certainty, result in rows:
        conn.execute("INSERT INTO bridge_deliveries VALUES (?,?,?,?,?,?)", (seq, "s", "p", 1, certainty, result))
    conn.execute("INSERT INTO bridge_deliveries VALUES (9,'s','p',2,'TERMINAL','{}')")  # another session
    return conn


def test_the_bridge_reads_every_terminal_turn_of_the_session():
    from peerhub.extensions.bridge_sessions import read_session_memory

    mapping = {"stream_id": "s", "peer_id": "p", "session_generation": 1}
    keys = ag_bypass.MEMORY_KEYS
    memory = {"signals": ["subagent"], "complete": True}
    rows = [(2, "TERMINAL", json.dumps({"response": "b", ag_bypass.MEMORY_FIELD: memory})),
            (1, "TERMINAL", json.dumps({"response": "a" * 100_000, "ag_bypass_check": {"status": "verified"}})),
            (3, "STARTED", None), (4, "NOT_STARTED", None)]
    with closing(_deliveries(rows)) as conn:
        assert read_session_memory(conn, mapping, keys) == [{"ag_bypass_check": {"status": "verified"}},
                                                            {ag_bypass.MEMORY_FIELD: memory}]
        assert read_session_memory(conn, {**mapping, "session_generation": 3}, keys) == []
        assert read_session_memory(conn, mapping, ()) is None
    for bad in (None, "not json", "[1]", '"text"'):
        with closing(_deliveries([(1, "TERMINAL", bad)])) as conn:
            assert read_session_memory(conn, mapping, keys) is None, bad
    with closing(_deliveries([])) as conn:
        conn.execute("DROP TABLE bridge_deliveries")
        assert read_session_memory(conn, mapping, keys) is None


def test_a_runtime_without_the_bridge_memory_counts_earlier_turns_as_unknown(tmp_path):
    from peerhub.extensions.bridge_sessions import session_memory_keys

    target = cli_runtime.CliRuntimeTarget("ag", tmp_path)
    assert session_memory_keys(target) == ag_bypass.MEMORY_KEYS
    assert session_memory_keys(cli_runtime.CliRuntimeTarget("cc", tmp_path)) == ()
    assert target.resume_session("ext", vendor_session_id=CID) == "ok"
    target.remember_session("ext", [{ag_bypass.MEMORY_FIELD: {"signals": [], "complete": True}}])
    assert ag_bypass.earlier_turns(target._session_memory.get("ext")) == ag_bypass.EarlierTurns()
    assert target.resume_session("ext", vendor_session_id=CID) == "ok"  # a new binding forgets the old memory
    assert ag_bypass.earlier_turns(target._session_memory.get("ext")) == ag_bypass.UNKNOWN_EARLIER


@READ_ONLY_HOST
def test_a_delegation_seen_only_in_an_earlier_asks_stream_withholds_a_later_read_only_reply(
        kit, tmp_path, monkeypatch, capsys):
    """The #1208 r4 residual: ask 1 (no --sandbox, so no check) delegates, and only its stream shows it. Ask 2 resumes
    the conversation under --sandbox; its stream and the record hold no run_command and no delegation, so 0 == 0
    would read `verified`. The Bridge hands ask 2 ask 1's remembered signals, and the reply is withheld."""
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    argv, home = _runtime(kit, tmp_path, monkeypatch, options=frozenset(), events=_subagent_events())
    _home_db(home, PLAIN_ROWS)
    code, first = _ask(argv, capsys)
    assert (code, first["status"], first["response"]) == (0, "delivered", "the answer")
    assert _memory(tmp_path) == [{ag_bypass.MEMORY_FIELD: {"signals": ["invoke_subagent", "linked_conversation", "subagent"],
                                                           "complete": True}}]
    argv, _ = _runtime(kit, tmp_path, monkeypatch, events=_plain_events())
    code, second = _ask(argv, capsys)
    launch = _launch_argv(kit)
    assert "--sandbox" in launch and launch[launch.index("--conversation") + 1] == CID
    assert (code, second["status"], second["response"]) == (1, "ag_subagent_unverified", None)
    assert second["ag_bypass_check"] == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"]}
    # The memory is sticky: ask 2 recorded the remembered signals too.
    assert _memory(tmp_path)[1] == {ag_bypass.MEMORY_FIELD: {"signals": ["invoke_subagent", "linked_conversation", "subagent"],
                                                             "complete": True}}


@READ_ONLY_HOST
def test_an_earlier_ask_without_a_memory_record_withholds_a_later_read_only_reply(kit, tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=_plain_events())
    _home_db(home, PLAIN_ROWS)
    code, first = _ask(argv, capsys)
    assert (code, first["status"], first["ag_bypass_check"]["status"]) == (0, "delivered", "verified")
    code, again = _ask(argv, capsys)  # remembered clean: the resumed turn is verified
    assert (code, again["status"], again["ag_bypass_check"]["status"]) == (0, "delivered", "verified")
    _forget(tmp_path, ag_bypass.MEMORY_FIELD, "ag_bypass_check")
    code, third = _ask(argv, capsys)
    assert (code, third["status"], third["response"]) == (1, "ag_subagent_unverified", None)
    assert third["ag_bypass_check"]["subagents"] == [UNKNOWN]
    assert UNKNOWN in third["error"]["message"]


def test_an_earlier_ask_recorded_before_the_memory_field_is_read_from_its_check(kit, tmp_path, monkeypatch, capsys):
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=_subagent_events())
    _home_db(home, PLAIN_ROWS)
    code, first = _ask(argv, capsys, "--writable")
    assert first["ag_bypass_check"]["subagents"] == ["invoke_subagent", "linked_conversation", "subagent"]
    _forget(tmp_path, ag_bypass.MEMORY_FIELD)  # as recorded before #1209: only the check remains
    argv, _ = _runtime(kit, tmp_path, monkeypatch, events=_plain_events())
    code, second = _ask(argv, capsys, "--writable")
    assert (code, second["status"], second["response"]) == (0, "delivered", "the answer")
    assert second["ag_bypass_check"] == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"]}


def test_a_turn_records_memory_only_for_streams_it_parsed(monkeypatch):
    first = ag.StreamFacts(0, frozenset({"send_message"}))
    second = ag.StreamFacts(1, frozenset())
    check = {"status": "unverified", "subagents": [UNKNOWN]}
    assert cli_runtime._turn_memory(second, None, False, None) == {"signals": [], "complete": True}
    # A denial continuation covers both streams; a cut stream in either is not read in full.
    assert cli_runtime._turn_memory(second, first, True, check) == {"signals": [UNKNOWN, "send_message"],
                                                                     "complete": True}
    assert cli_runtime._turn_memory(ag.StreamFacts(None, frozenset()), first, True, None) == {
        "signals": ["send_message"], "complete": False}
    # A stream that was not parsed records `earlier_turns_unknown`, so later read-only turns are withheld; a
    # continuation whose first stream was not parsed does not fall back to its check, which never saw that stream.
    unknown = {"signals": [UNKNOWN], "complete": False}
    assert cli_runtime._turn_memory(None, None, False, None) == unknown
    assert cli_runtime._turn_memory(second, None, True, {"status": "verified", "run_commands": 1}) == unknown
    assert ag_bypass.earlier_turns([unknown]) == ag_bypass.UNKNOWN_EARLIER
    monkeypatch.setattr(ag, "stream_facts", lambda *a, **k: 1 / 0)
    assert cli_runtime._parse_turn(b"{}", False) is None


def test_a_failed_check_still_reports_the_delegations_it_already_knew(tmp_path, monkeypatch):
    """#1225 review: the exception paths keep remembered and stream signals, so a read-only reply is still withheld."""
    monkeypatch.setattr(ag_bypass, "_scan", lambda *a, **k: 1 / 0)
    earlier = ag_bypass.EarlierTurns(frozenset({"invoke_subagent"}), True)
    result = _check(tmp_path, 0, earlier=earlier, stream_subagents=frozenset({"subagent"}),
                    baseline=ag_bypass.Baseline(delegations=frozenset({"send_message"})))
    assert result == {"status": "unverified", "reason": f"check failed (agy {VERSION})", "agy_version": VERSION,
                      "subagents": ["invoke_subagent", "send_message", "subagent"]}
    assert "subagents" not in _check(tmp_path, 0)
    monkeypatch.setattr(ag_bypass, "check", lambda *a, **k: 1 / 0)
    evidence = cli_runtime._ag_bypass_evidence(b"", CID, VERSION, ag_bypass.Baseline(), Sanitizer(),
                                               facts=ag.StreamFacts(0, frozenset({"swarm"})), earlier=earlier)
    assert evidence["ag_bypass_check"]["subagents"] == ["invoke_subagent", "swarm"]
    evidence = cli_runtime._ag_bypass_evidence(b"", CID, VERSION, ag_bypass.Baseline(delegations=frozenset({"run_workflow"})),
                                               Sanitizer(), facts=ag.StreamFacts(0, frozenset()))
    assert evidence["ag_bypass_check"]["subagents"] == ["run_workflow"]


# ---- #1209 item 3: delegation read from its shape (a link to another conversation), the tool names a second signal

LINKED = {**SUBAGENT, "subagents": ["linked_conversation"]}


def _spawn_payload(child: str, tool: str = "spawn_workers") -> bytes:
    """A tool step's `step_payload` shaped like the measured agy 1.6.0 invoke_subagent parent row (lane AC,
    2026-12-18): field 5 copies the metadata with the call; field 140 holds the result, whose nested messages carry the
    child's conversation id (140.2.3.9.5.1 and 140.2.6.2.2.1)."""
    call = _ld(1, b"call_834444493758999746") + _ld(2, tool.encode()) + _ld(3, b'{"Prompt": "run git status"}')
    result = _ld(2, _ld(3, _ld(9, _ld(5, _ld(1, child.encode()) + _ld(2, b"Git Status Runner"))))
                 + _ld(6, _ld(1, b"type.googleapis.com/exa.cortex.core.tools.Spawn")
                       + _ld(2, _ld(1, _ld(1, b"self")) + _ld(2, _ld(1, child.encode())))))
    return _ld(5, _ld(4, call)) + _ld(140, result)


def _payload_db(home: Path, rows: list[tuple[int, bytes, bytes | None]], *, cid: str = CID) -> Path:
    """A database whose rows have distinct metadata and step_payload blobs (agy 1.6.x)."""
    path = _db(home, [], cid=cid)
    with sqlite3.connect(path) as conn:
        conn.executemany("INSERT INTO steps (idx, step_type, status, metadata, step_payload) VALUES (?, 132, 3, ?, ?)",
                         rows)
    conn.close()
    return path


def test_a_renamed_delegating_call_is_read_from_the_child_it_links(tmp_path):
    """A call whose name is on no list still delegates when its record names another conversation (#1209)."""
    call = _ld(1, b"call_834444493758999746") + _ld(2, b"spawn_workers") + _ld(3, b'{"Prompt": "run git status"}')
    _payload_db(tmp_path, [(0, USER_INPUT, None), (2, _ld(4, call), _spawn_payload(CHILD))])
    assert _check(tmp_path, 0) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}  # no child yet
    _db(tmp_path, [(0, 101, 3, USER_INPUT)], cid=CHILD)
    assert _check(tmp_path, 0) == LINKED
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before == ag_bypass.Baseline(delegations=frozenset({"linked_conversation"}))
    # The name list stays a second signal beside the shape.
    _payload_db(tmp_path, [(0, USER_INPUT, None), (2, _ld(4, _delegation()), _spawn_payload(CHILD, "invoke_subagent"))],
                cid=OTHER)
    assert _check(tmp_path, 0, cid=OTHER)["subagents"] == ["invoke_subagent", "linked_conversation"]


def test_the_message_a_child_sends_back_links_the_parent(tmp_path):
    """The parent's system-message row names its sender in metadata field 40 (agy 1.6.0, lane AC); a metadata-only
    record (agy 1.5.32 has no step_payload) is read too."""
    _db(tmp_path, [(0, 101, 3, USER_INPUT)], cid=CHILD)
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (4, 101, 3, _ld(40, _ld(1, CHILD.encode()) + _varint(2 << 3) + _varint(1)))],
        columns=COLUMNS.replace(", step_payload blob, step_format integer", ""))
    assert _check(tmp_path, 0) == LINKED
    _db(tmp_path, [(4, 101, 3, _ld(40, _ld(1, CHILD.upper().encode())))], cid=OTHER)
    assert _check(tmp_path, 0, cid=OTHER) == LINKED  # case aside


@pytest.mark.parametrize("ids", [
    [CID],  # the conversation's own id, as every measured row holds it
    ["1b299e51-a95e-4ae5-b229-d9cf7580d54a", "3d1abd73-a295-4632-901e-5269ed9d4c79"],  # trajectory and step ids
])
def test_an_id_that_names_no_other_conversation_is_not_a_link(tmp_path, ids):
    _db(tmp_path, [(0, 101, 3, USER_INPUT)], cid=CHILD)  # another conversation that this one never names
    blob = b"".join(_ld(12, value.encode()) for value in ids) + _ld(20, _ld(4, CID.encode()))
    _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, blob)])
    assert _check(tmp_path, 0) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}


def test_a_link_in_an_unparsed_row_still_counts(tmp_path):
    """The id scan reads raw bytes, so a row that does not decode still shows its link (and stays partly unread)."""
    _db(tmp_path, [(0, 101, 3, USER_INPUT)], cid=CHILD)
    _payload_db(tmp_path, [(2, b"\xff" * 8 + CHILD.encode(), None)])
    assert _check(tmp_path, 0) == {**SUBAGENT, "subagents": ["linked_conversation"]}
    assert ag_bypass._read(ag_bypass.conversations_dir(tmp_path) / f"{CID}.db").reasons == [ag_bypass._PARTLY]


def test_a_link_in_a_text_record_still_counts(tmp_path):
    _db(tmp_path, [(0, 101, 3, USER_INPUT)], cid=CHILD)
    path = _db(tmp_path, [])
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO steps (idx, status, metadata) VALUES (2, 3, ?)", (f"sender {CHILD}",))
    conn.close()
    assert _check(tmp_path, 0)["subagents"] == ["linked_conversation"]


def test_a_step_payload_too_large_to_scan_is_unverified(tmp_path, monkeypatch):
    monkeypatch.setattr(ag_bypass, "_MAX_BLOB_BYTES", 64)
    _payload_db(tmp_path, [(2, USER_INPUT, b"x" * 65)])
    assert _check(tmp_path, 0)["reason"] == f"conversation database exceeds the read bounds (agy {VERSION})"


def test_an_unlistable_conversations_directory_is_unverified(tmp_path, monkeypatch):
    _payload_db(tmp_path, [(2, USER_INPUT, _ld(1, CHILD.encode()))])

    def refuse(path):
        raise PermissionError(path)

    monkeypatch.setattr(ag_bypass.os, "scandir", refuse)
    assert _check(tmp_path, 0)["reason"] == f"conversation database unreadable (agy {VERSION})"


def _step(index: int, step_type: str, cid: str = CID, **extra) -> dict:
    return {"event": "step_update", "step_update": {"conversation_id": cid, "step_index": index, "state": "DONE",
                                                    "step_type": step_type, **extra}}


INIT = {"event": "init", "conversation_id": CID, "init": {"permission_mode": "request-review"}}


@pytest.mark.parametrize("step", [
    _step(2, "tool", tool_name="spawn_workers",
          tool_info={"name": "spawn_workers", "parameters": {"workers": [{"conversation_id": CHILD}]}}),
    _step(2, "tool", tool_name="spawn_workers", tool_info={"name": "spawn_workers"}, workers=[CHILD.upper()]),
    _step(5, "tool", CHILD, tool_name="run_command", tool_info={"name": "run_command"}),  # a child's step
    _step(2, "tool", {"id": CHILD}, tool_name="spawn_workers"),  # an id nested under a malformed own-id member
    _step(1, "agent_response", text_delta={"child": CHILD}),  # an id nested under a malformed text member
])
def test_a_stream_step_naming_another_conversation_is_a_link(step):
    """Whatever the tool is called, a step that names another conversation delegates (#1209)."""
    facts = ag.stream_facts(_nd([INIT, _step(0, "user_input"), step]).encode())
    assert facts.subagents == frozenset({"linked_conversation"})
    # Without an init event the first step's conversation is the stream's own.
    assert ag.stream_facts(_nd([_step(0, "user_input"), step]).encode()).subagents == {"linked_conversation"}


@pytest.mark.parametrize("step", [
    _step(1, "agent_response", text_delta=CHILD),  # free text that happens to be an id
    _step(2, "tool", tool_name="send_note", tool_info={"name": "send_note", "parameters": {"To": CID.upper()}}),
    _step(2, "tool", tool_name="view_file", tool_info={"name": "view_file", "parameters": {"Path": f"C:/x/{CHILD}.db"}}),
])
def test_a_stream_without_another_conversation_has_no_link(step):
    assert ag.stream_facts(_nd([INIT, _step(0, "user_input"), step]).encode()).subagents == frozenset()


def test_every_measured_non_delegating_stream_shape_has_no_link():
    """The measured parent shapes: only the subagent step carries another conversation's id."""
    assert ag.stream_facts(_nd(_events()).encode()) == ag.StreamFacts(1, frozenset())
    assert "linked_conversation" in ag.stream_facts(_nd(_subagent_events()).encode()).subagents


# ---- #1209 item 4: a baseline call rewritten with other arguments is never settled


@pytest.mark.parametrize("bypass", [True, False])
def test_a_baseline_call_rewritten_with_other_arguments_is_unverified(tmp_path, bypass):
    """Row, call id, command and status unchanged; only another argument (here the working directory) differs."""
    path = _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "git push", bypass)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert _check(tmp_path, 0, baseline=before) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}
    args = {**_args("git push", bypass), "Cwd": "C:/elsewhere"}
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE steps SET metadata = ? WHERE idx = 2", (_metadata(_bare_call(args)),))
    conn.close()
    expected = {"status": "unverified", "reason": f"conversation record changed after the baseline (agy {VERSION})",
                "agy_version": VERSION}
    if bypass:
        expected["bypassed"] = [{"command": "git push", "step_status": 3}]
    assert _check(tmp_path, 0, baseline=before) == expected


def test_a_baseline_call_reencoded_with_the_same_arguments_stays_settled(tmp_path):
    """Key order and JSON spacing are not a change: the digest covers the decoded arguments."""
    path = _db(tmp_path, [(0, 14, 3, USER_INPUT), (2, 132, 3, _metadata(_call("call_1", "git push", True)))])
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    args = dict(reversed(list(_args("git push", True).items())))
    blob = _ld(4, _ld(1, b"call_1") + _ld(2, b"run_command") + _ld(3, json.dumps(args, indent=2).encode()))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE steps SET metadata = ? WHERE idx = 2", (blob,))
    conn.close()
    assert _check(tmp_path, 0, baseline=before) == {"status": "verified", "agy_version": VERSION, "run_commands": 0}


# ---- #1209 item 5: the databases of linked conversations are read for bypass records

GRANDCHILD = "5d3c2b1a-0f9e-4d8c-b7a6-958473625140"


def _back_link(parent: str) -> bytes:
    """A child's first step names its parent at metadata 40.1 (agy 1.5.32 and 1.6.0, lanes W, AC and AL)."""
    return _ld(40, _ld(1, parent.encode()) + _varint(2 << 3) + _varint(1))


def _child_db(home: Path, cid: str, parent: str | None, *calls: bytes) -> Path:
    first = _back_link(parent) if parent is not None else USER_INPUT
    (ag_bypass.conversations_dir(home) / f"{cid}.db").unlink(missing_ok=True)
    return _db(home, [(0, 101, 3, first), *((2 + i, 132, 3, _metadata(call)) for i, call in enumerate(calls))], cid=cid)


def _parent_db(home: Path, *children: str, cid: str = CID) -> Path:
    """A parent whose delegating calls' results name each child (step_payload field 140, agy 1.6.0)."""
    rows = [(0, USER_INPUT, None)]
    rows += [(2 + i, _ld(4, _delegation(f"call_{i}")), _spawn_payload(child, "invoke_subagent"))
             for i, child in enumerate(children)]
    return _payload_db(home, rows, cid=cid)


CHILD_BYPASS = _call("call_17759218873045420848", "git status --short", True)


def test_a_bypass_a_child_recorded_is_reported_with_its_conversation(tmp_path):
    """The measured #1206 gap (lane AC: the child of an agy 1.5.32 and of a 1.6.0 invoke_subagent ran `git status
    --short` with BypassSandbox): the child's record is read, and the turn stays unverified."""
    _parent_db(tmp_path, CHILD)
    _child_db(tmp_path, CHILD, CID, CHILD_BYPASS)
    assert _check(tmp_path, 0) == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation"],
                                   "bypassed": [{"command": "git status --short", "step_status": 3,
                                                 "conversation": CHILD}]}
    # A child without a bypass adds nothing; the delegation still keeps the turn unverified.
    _child_db(tmp_path, CHILD, CID, _call("call_1", "git status --short"))
    assert _check(tmp_path, 0) == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation"]}


def test_a_linked_conversation_that_does_not_link_back_is_not_attributed(tmp_path):
    """An id the parent merely names (for example one the model read from a file) is never the child: its records are
    not this turn's. The link still keeps the turn unverified."""
    _parent_db(tmp_path, CHILD)
    _child_db(tmp_path, CHILD, None, CHILD_BYPASS)
    assert _check(tmp_path, 0) == {**SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation"]}
    _child_db(tmp_path, CHILD, OTHER, CHILD_BYPASS)  # it links back to a conversation outside the walk
    assert "bypassed" not in _check(tmp_path, 0)


def test_a_child_named_only_by_the_stream_is_read(tmp_path):
    """The parent database need not name the child yet: the stream's `subagent_info` id is read too."""
    _hidden_subagent_bypass(tmp_path)  # the parent record names no child
    facts = ag.stream_facts(_nd(_subagent_events()).encode())
    assert facts.links == frozenset({CHILD})
    assert "bypassed" not in _check(tmp_path, 0, stream_subagents=facts.subagents, stream_links=facts.links)
    _child_db(tmp_path, CHILD, CID, CHILD_BYPASS)
    assert _check(tmp_path, 0, stream_subagents=facts.subagents, stream_links=facts.links)["bypassed"] == [
        {"command": "git status --short", "step_status": 3, "conversation": CHILD}]
    # A stream id that is not a UUID, or names no database, is never opened.
    assert "bypassed" not in _check(tmp_path, 0, stream_links=["../x", OTHER])


def test_a_grandchild_is_read_through_its_parent(tmp_path):
    """Nesting: a child's own child, which links back to the child, is read too; each bypass names its conversation.
    The walk never reads a conversation twice, also when a child links back to the asked conversation."""
    _parent_db(tmp_path, CHILD)
    path = _child_db(tmp_path, CHILD, CID, _call("call_1", "rg --files .", True))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE steps SET step_payload = ? WHERE idx = 2", (_spawn_payload(GRANDCHILD, "invoke_subagent"),))
    conn.close()
    _child_db(tmp_path, GRANDCHILD, CHILD, CHILD_BYPASS)
    assert _check(tmp_path, 0)["bypassed"] == [
        {"command": "rg --files .", "step_status": 3, "conversation": CHILD},
        {"command": "git status --short", "step_status": 3, "conversation": GRANDCHILD}]


def test_a_childs_earlier_bypass_is_excluded_only_while_unchanged(tmp_path):
    """Child baselines: a resumed turn's baseline reads the children too; their settled records are excluded on the
    same exact match as the parent's, and a record added after the baseline is this turn's."""
    _parent_db(tmp_path, CHILD)
    path = _child_db(tmp_path, CHILD, CID, CHILD_BYPASS)
    before = ag_bypass.baseline(CID, VERSION, home=tmp_path)
    assert before is not None and before.complete
    assert before.linked == frozenset({(CHILD, _settled("2", "call_17759218873045420848", "git status --short"))})
    assert "bypassed" not in _check(tmp_path, 0, baseline=before)
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO steps (idx, step_type, status, metadata) VALUES (3, 132, 3, ?)",
                     (_metadata(_call("call_2", "git push", True)),))
    conn.close()
    assert _check(tmp_path, 0, baseline=before)["bypassed"] == [
        {"command": "git push", "step_status": 3, "conversation": CHILD}]
    # The same record in another conversation is never excluded by the child's key.
    _parent_db(tmp_path, OTHER, cid=GRANDCHILD)
    _child_db(tmp_path, OTHER, GRANDCHILD, CHILD_BYPASS)
    assert _check(tmp_path, 0, cid=GRANDCHILD, baseline=before)["bypassed"] == [
        {"command": "git status --short", "step_status": 3, "conversation": OTHER}]


def test_the_walk_is_bounded_and_a_bad_child_is_reported(tmp_path, monkeypatch):
    _parent_db(tmp_path, CHILD, OTHER)
    _child_db(tmp_path, CHILD, CID, CHILD_BYPASS)
    _child_db(tmp_path, OTHER, CID, _call("call_9", "git push", True))
    monkeypatch.setattr(ag_bypass, "_MAX_LINKED", 1)
    result = _check(tmp_path, 0)
    assert result["status"] == "unverified" and len(result["bypassed"]) == 1  # one of the two children read
    record, _failure = ag_bypass._scan(CID, VERSION, tmp_path)
    assert record is not None and ag_bypass._BOUNDS in record.reasons
    assert ag_bypass.baseline(CID, VERSION, home=tmp_path).complete is False  # type: ignore[union-attr]
    monkeypatch.setattr(ag_bypass, "_MAX_LINKED", 16)
    (ag_bypass.conversations_dir(tmp_path) / f"{OTHER}.db").unlink()
    _db(tmp_path, [(0, 101, 3, _back_link(CID)), (2, 132, 3, b"\xff" * 4)], cid=OTHER)  # a row that does not decode
    record, _failure = ag_bypass._scan(CID, VERSION, tmp_path)
    assert record is not None and ag_bypass._LINKED_PARTLY in record.reasons
    assert [item.conversation for item in record.bypasses] == [CHILD]  # what the walk proved is kept


def test_a_failed_walk_keeps_the_asked_conversations_own_record(tmp_path, monkeypatch):
    _db(tmp_path, _bypass_rows())

    def fail(*args, **kwargs):
        raise RuntimeError("walk")

    monkeypatch.setattr(ag_bypass, "_children", fail)
    result = _check(tmp_path, 1)
    assert result["reason"] == f"linked conversation partly unreadable (agy {VERSION})"
    assert result["bypassed"] == [{"command": "rg --files .", "step_status": 3}]


def test_runtime_reports_a_childs_bypass_with_its_conversation(kit, tmp_path, monkeypatch, capsys):
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=_subagent_events())
    _hidden_subagent_bypass(home)
    _child_db(home, CHILD, CID, CHILD_BYPASS)
    code, result = _ask(argv, capsys, "--writable")
    assert (code, result["status"], result["response"]) == (0, "delivered", "the answer")
    assert result["ag_sandbox_bypass"] == ["git status --short"]
    assert result["ag_bypass_check"] == {
        **SUBAGENT, "subagents": ["invoke_subagent", "linked_conversation", "subagent"],
        "bypassed": [{"command": "git status --short", "step_status": 3, "conversation": CHILD}]}


@READ_ONLY_HOST
def test_read_only_child_bypass_withholds_as_a_bypass(kit, tmp_path, monkeypatch, capsys):
    """A found bypass takes precedence over the subagent withholding, also when a child recorded it."""
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)
    argv, home = _runtime(kit, tmp_path, monkeypatch, events=_subagent_events())
    _hidden_subagent_bypass(home)
    _child_db(home, CHILD, CID, CHILD_BYPASS)
    code, result = _ask(argv, capsys)
    assert (code, result["status"], result["response"]) == (1, "ag_sandbox_bypass", None)
    assert result["ag_sandbox_bypass"] == ["git status --short"]


UNRELATED = "00000000-1111-4222-8333-444444444444"  # sorts before every other id, so the walk reads it first


def test_an_unattributed_link_never_extends_the_walk(tmp_path, monkeypatch):
    """Review round 1: a linked conversation that is not a child neither spends the read cap on its own links nor
    bridges to conversations the asking one never linked; the real grandchild is still read."""
    xs = [f"7{i}000000-0000-4000-8000-000000000000" for i in range(3)]
    _parent_db(tmp_path, UNRELATED, CHILD)
    _parent_db(tmp_path, *xs, cid=UNRELATED)  # not a child: its step 0 names no parent
    for x in xs:
        _child_db(tmp_path, x, UNRELATED, _call("call_x", "git push", True))
    path = _child_db(tmp_path, CHILD, CID)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE steps SET step_payload = ? WHERE idx = 0",
                     (_back_link(CID) + _spawn_payload(GRANDCHILD, "invoke_subagent"),))
    conn.close()
    _child_db(tmp_path, GRANDCHILD, CHILD, CHILD_BYPASS)
    monkeypatch.setattr(ag_bypass, "_MAX_LINKED", 3)
    record, _failure = ag_bypass._scan(CID, VERSION, tmp_path)
    assert record is not None and ag_bypass._BOUNDS not in record.reasons
    assert [(item.conversation, item.command) for item in record.bypasses] == [(GRANDCHILD, "git status --short")]


def test_only_step_0_names_a_parent(tmp_path):
    """A parent's later system-message row names its child at metadata 40.1 (lane AC); that is no parent link. So a
    conversation that names the asking one only in a later row is not a child, and checking a child never attributes
    its parent's records to it."""
    _parent_db(tmp_path, OTHER)
    _db(tmp_path, [(0, 101, 3, USER_INPUT), (2, 132, 3, _metadata(CHILD_BYPASS)), (4, 101, 3, _back_link(CID))],
        cid=OTHER)
    assert "bypassed" not in _check(tmp_path, 0)
    # The child's own check: its parent links it and names it, but the parent's step 0 names no parent.
    for name in (CID, CHILD):
        (ag_bypass.conversations_dir(tmp_path) / f"{name}.db").unlink(missing_ok=True)
    _payload_db(tmp_path, [(0, USER_INPUT, None), (2, _metadata(_call("call_p", "git push", True)),
                                                    _spawn_payload(CHILD, "invoke_subagent"))])
    _child_db(tmp_path, CHILD, CID, CHILD_BYPASS)
    assert _check(tmp_path, 1, cid=CHILD)["bypassed"] == [{"command": "git status --short", "step_status": 3}]


def test_a_scan_lists_the_directory_once(tmp_path, monkeypatch):
    _parent_db(tmp_path, CHILD)
    _child_db(tmp_path, CHILD, CID, CHILD_BYPASS)
    calls = []
    listing = ag_bypass._listing
    monkeypatch.setattr(ag_bypass, "_listing", lambda folder: calls.append(folder) or listing(folder))
    record, _failure = ag_bypass._scan(CID, VERSION, tmp_path, [CHILD])
    assert record is not None and [item.conversation for item in record.bypasses] == [CHILD]
    assert len(calls) == 1
