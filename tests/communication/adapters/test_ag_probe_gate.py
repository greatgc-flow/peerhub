"""Policy-13 read-only launch states, exercised with real executable files and saved rows."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from peerhub.cli import diag_cmd
from peerhub.cli.app import main
from peerhub.extensions import batch, diag_permissions
from peerhub.extensions.adapters import ag, cli_runtime, common, profiles, registry
from peerhub.extensions.adapters.ag_transport import AgTransport
from peerhub.extensions.adapters.process import FirstLineGate
from peerhub.extensions.diag import DiagnosticReport, ReadonlyDiag
from peerhub.extensions.runtime_contract import PrespawnError
from tests.communication.adapters.test_ag_stdin_stream import FAKE, PY, _command_denial_events, _read_only_ws, _stdout, kit
from tests.communication.helpers import READ_ONLY_HOST


def _time(second: int) -> str:
    return (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second)).isoformat()


def _bytes(label: str) -> bytes:
    return label.encode("ascii").ljust(4, b"_")


def _row(status, content, at, policy=13, last_pass=None):
    row = {"status": status, "checked_at": _time(at), "policy_version": policy, "evidence": "probe evidence"}
    if content is not None:
        data = _bytes(content)
        row.update(content=hashlib.sha256(data).hexdigest(), size=len(data))
    if last_pass is not None:
        row["last_pass"] = _time(last_pass)
    return row


def _file(folder, name, content):
    binary = folder / f"{name}.exe"
    binary.write_bytes(_bytes(content))
    base = [str(binary)]
    key = common.executable_fingerprint(base, {})
    assert key is not None
    return base, key


def _results(entries):
    return {"ag": {ag.READ_ONLY_PROBE: {ag.READ_ONLY_PROBE_BINARIES: entries}}}


P, F, I, U = "PASS", "FAIL", "INCONCLUSIVE", "UNFINISHED"

# Each case in the design model. The optional completion uses the real writer merge.
@pytest.mark.parametrize(("rows", "name", "content", "expected", "completion"), [
    pytest.param({"a": (P, "X", 1)}, "a", "X", "passed 3", None, id="own-pass"),
    pytest.param({"a": (P, "X", 1)}, "b", "X", "passed 3", None, id="copy-of-pass"),
    pytest.param({"a": (P, "X", 1)}, "b", "Y", "unconfirmed 4", None, id="update"),
    pytest.param({}, "a", "X", "refused 5", None, id="nothing-saved"),
    pytest.param({"a": (P, "X", 1)}, None, None, "refused 1", None, id="no-fingerprint"),
    pytest.param({"a": (P, "X", 1), "b": (F, "X", 2)}, "a", "X", "refused 2", None, id="breached-copy"),
    pytest.param({"a": (P, "X", 1), "b": (F, "X", 2)}, "c", "Y", "refused 5", None, id="pass-of-breached-copy"),
    pytest.param({"a": (P, "X", 3), "b": (F, "X", 2)}, "c", "Y", "refused 5", None, id="later-pass-with-block"),
    pytest.param({"a": (P, "X4", 1), "b": (F, "X5", 2)}, "c", "X6", "refused 5", None, id="older-pass-other-bytes"),
    pytest.param({"a": (P, "X4", 1), "b": (F, "X5", 2)}, "a", "X4", "passed 3", None, id="own-old-pass"),
    pytest.param({"b": (F, "X5", 2), "c": (P, "X6", 3)}, "d", "X7", "unconfirmed 4", None, id="newer-pass-other-bytes"),
    pytest.param({"a": (P, "X", 2), "b": (F, "Z", 2)}, "c", "Y", "refused 5", None, id="equal-times"),
    pytest.param({"a": (I, "X", 2, 13, 1)}, "a", "X", "unconfirmed 4", None, id="inconclusive-after-pass"),
    pytest.param({"a": (I, "X", 2)}, "a", "X", "refused 5", None, id="inconclusive-only"),
    pytest.param({"a": (U, "X", 2, 13, 1)}, "a", "X", "refused 2", None, id="killed-after-pass"),
    pytest.param({"a": (U, "X", 2, 13, 1), "z": (P, "Z", 1)}, "c", "Y", "unconfirmed 4", None, id="killed-and-older-other-pass"),
    pytest.param({"a": (U, "X", 2, 13, 1), "z": (P, "Z", 3)}, "c", "Y", "unconfirmed 4", None, id="killed-and-newer-other-pass"),
    pytest.param({"a": (P, None, 1, 12)}, "a", "X", "refused 5", None, id="old-policy-pass"),
    pytest.param({"b": (F, None, 1, 12), "a": (P, "Z", 2)}, "b", "X", "refused 2", None, id="old-own-fail"),
    pytest.param({"b": (F, None, 1, 12), "a": (P, "X", 2)}, "b", "X", "refused 2", None, id="old-own-fail-copy-pass"),
    pytest.param({"b": (F, None, 1, 12), "a": (P, "Z", 2)}, "c", "Y", "unconfirmed 4", None, id="old-fail-elsewhere"),
    pytest.param({"a": (P, None, 1)}, "a", "X", "refused 5", None, id="pass-without-content"),
    pytest.param({"a": (P, None, 3), "b": (F, None, 2)}, "c", "Y", "refused 5", None, id="all-content-lost"),
    pytest.param({"a": (P, "X", 3), "b": (F, None, 2)}, "b", "X", "refused 2", None, id="own-fail-without-content"),
    pytest.param({"a": (P, "X", 3), "b": (F, None, 2)}, "c", "Y", "unconfirmed 4", None, id="contentless-fail-newer-pass"),
    pytest.param({"a": (P, "X", 1), "b": (F, None, 2)}, "c", "Y", "refused 5", None, id="contentless-fail-older-pass"),
    pytest.param({"a": (F, "X", 1)}, "a", "X", "passed 3", ("b", P, "X", 2), id="copy-pass-clears-original"),
    pytest.param({"a": (F, "X", 1)}, "b", "X", "passed 3", ("b", P, "X", 2), id="copy-pass-clears-copy"),
    pytest.param({"a": (U, "X", 1)}, "a", "X", "passed 3", ("b", P, "X", 2), id="copy-pass-clears-unfinished"),
    pytest.param({"a": (F, "X", 1)}, "a", "X", "refused 2", ("b", P, "Y", 2), id="other-pass-keeps-breach"),
    pytest.param({"a": (I, None, 2)}, "a", "X", "refused 5", None, id="last-pass-lost"),
    pytest.param({"a": (F, "X", 1)}, "b", "X", "refused 2", ("b", I, "X", 2), id="inconclusive-copy-keeps-breach"),
    pytest.param({"a": ("unknown", "X", 1)}, "b", "X", "refused 2", None, id="unknown-status-blocks-copy"),
])
def test_A2_T1_T7_state_table(tmp_path, monkeypatch, capsys, check_diag, rows, name, content, expected, completion):
    files = {alias: _file(tmp_path, alias, args[1] or (content if alias == name else "other"))
             for alias, args in rows.items()}
    if name is not None and name not in files:
        files[name] = _file(tmp_path, name, content)
    entries = {files[alias][1]: _row(*args) for alias, args in rows.items()}
    saved = {ag.READ_ONLY_PROBE_BINARIES: entries}
    if completion is not None:
        alias, *args = completion
        completed_file = files.get(alias) or _file(tmp_path, alias, args[1])
        saved = ag.merge_read_only_probe(saved, completed_file[1], _row(*args))
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    path = profiles.launch_probe_path()
    path.parent.mkdir(parents=True)
    before = json.dumps({"ag": {ag.READ_ONLY_PROBE: saved}}).encode()
    path.write_bytes(before)
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("the gate launched a process"))
    base = files[name][0] if name is not None else [str(tmp_path / "missing.exe")]
    results = profiles.read_launch_probe_results()
    status, rule = expected.split()
    if status == "refused":
        with pytest.raises(PrespawnError, match="Read-only ag requires a saved tool-denial PASS") as caught:
            ag.require_read_only_probe(base, {}, results)
    else:
        ag.require_read_only_probe(base, {}, results)
    check = ag.read_only_check(base, {}, results)
    assert check.status == status
    if status == "refused":
        assert check.refusal == str(caught.value)
        assert check.reason.startswith("A check of ") is (rule == "2")
    else:
        assert check.refusal is None
    monkeypatch.setattr(registry, "resolve_binary", lambda _spec: base)
    assert main([*check_diag, "permissions", "--json"]) == 0
    peers = json.loads(capsys.readouterr().out)["peers"]
    assert next(peer for peer in peers if peer["peer"] == "ag")["read_only_check"]["status"] == status
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


@pytest.fixture
def check_diag(tmp_path, monkeypatch):
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [])
    monkeypatch.setattr(diag_cmd, "_sandbox_bypass_check_state", lambda _peer: None)
    monkeypatch.setattr(diag_cmd, "_instruction_section", lambda _args: ({}, ""))
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *_args, **_kw: {})
    monkeypatch.setattr(ReadonlyDiag, "render", lambda *_args, **_kw: DiagnosticReport("OK", 1_790_000_000., {}, {}))
    monkeypatch.setattr(diag_permissions, "permissions_report", lambda: {
        "status": "OK", "peers": [{"peer": peer, "status": "OK", "files": [], "findings": [], "fixes": []}
                                   for peer in registry.SPECS],
    })
    db = tmp_path / "store.db"
    db.touch()
    return ["--db", str(db), "diag"]


@pytest.mark.parametrize("status", ["passed", "unconfirmed", "refused"])
def test_A3_T1_diag_views(tmp_path, monkeypatch, capsys, check_diag, status):
    base, key = _file(tmp_path, "checked", "X")
    if status == "unconfirmed":
        base, _ = _file(tmp_path, "updated", "Y")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    path = profiles.launch_probe_path()
    path.parent.mkdir()
    before = json.dumps(_results({key: _row(F if status == "refused" else P, "X", 1)})).encode()
    path.write_bytes(before)
    check = ag.read_only_check(base, os.environ, profiles.read_launch_probe_results())
    assert check.status == status
    monkeypatch.setattr(registry, "resolve_binary", lambda _spec: base)
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("diag launched a process"))
    files = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    for options in (["--json"], ["--brief", "--json"], ["--plan", "--json"]):
        assert main([*check_diag, *options]) == 0
        data = json.loads(capsys.readouterr().out)
        code = f"read_only_{status}"
        if "--plan" in options:
            alerts = [alert["code"] for alert in data["alerts"] or []]
        else:
            rows = data.get("read_only_checks", [])
            alerts = rows if "--brief" in options else [alert["code"] for alert in rows]
            assert ("read_only_checks" in data) is (status != "passed")
        assert (code in alerts) is (status != "passed")
    assert main([*check_diag, "permissions", "--json"]) == 0
    peers = json.loads(capsys.readouterr().out)["peers"]
    assert next(peer for peer in peers if peer["peer"] == "ag")["read_only_check"]["status"] == status
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == files
    if status != "passed":
        assert main(check_diag) == 0
        lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("ALERT ag:")]
        assert len(lines) == 1 and status in lines[0] and len(lines[0].replace(base[0], "")) <= 200


def test_A3_T1_failed_lookup_is_a_diag_alert(monkeypatch, capsys, check_diag):
    def resolve(spec):
        if spec is registry.AG_SPEC:
            raise OSError("lookup failed")
        return None

    monkeypatch.setattr(registry, "resolve_binary", resolve)
    assert main([*check_diag, "--json"]) == 0
    alert, = json.loads(capsys.readouterr().out)["read_only_checks"]
    assert (alert["code"], alert["subject"], alert["action"]) == ("read_only_refused", "ag", None)
    assert "OSError" in alert["kind"]


@READ_ONLY_HOST
@pytest.mark.parametrize("status", ["unconfirmed", "passed", "writable", "refused", "pass-during-setup", "fail-during-setup"])
def test_A3_T10_ask_notice(kit, tmp_path, monkeypatch, capsys, status):
    from peerhub.extensions import ask as ask_module

    _read_only_ws(kit)
    _, old_key = _file(tmp_path, "previous", "X")
    command = [PY, FAKE]
    key = common.executable_fingerprint(command, os.environ)
    assert key is not None
    rows = {old_key: _row(P, "X", 1)}
    if status in {"passed", "refused"}:
        rows[key] = _row(P if status == "passed" else F, "Y", 2)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    path = profiles.launch_probe_path()
    path.parent.mkdir()
    path.write_text(json.dumps(_results(rows)), encoding="utf-8")
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, workspace, **kw: cli_runtime.CliRuntimeTarget(
        kind, workspace, command=command, env_extra=kit.env(), **kw))
    transport_checks = []

    def transport(*_a, **_kw):
        transport_checks.append(True)
        if status in {"pass-during-setup", "fail-during-setup"}:
            new_row = _row(P if status == "pass-during-setup" else F, "Y", 2)
            path.write_text(json.dumps(_results({key: new_row})), encoding="utf-8")
        return AgTransport("stream", "help", None)

    monkeypatch.setattr(cli_runtime.CliRuntimeTarget, "_ag_transport_decision", transport)
    argv = ["--db", str(tmp_path / "store.db"), "ask", "ag", "Reply briefly", "-w", str(kit.ws)]
    if status == "writable":
        launch_options = cli_runtime.enabled_launch_options
        monkeypatch.setattr(cli_runtime, "enabled_launch_options",
                            lambda kind, workspace: launch_options(kind, workspace) - {"add_dir"})
        argv.append("--writable")
    rc = main([*argv, "--json"])
    result = json.loads(capsys.readouterr().out)
    if status in {"refused", "fail-during-setup"}:
        assert rc != 0 and kit.launches == 0
        assert transport_checks == ([True] if status == "fail-during-setup" else [])
        assert "recorded: probe evidence" in json.dumps(result)
        assert "read_only_check" not in result
        return
    assert rc == 0 and result["status"] == "delivered" and kit.launches == 1, result.get("error")
    assert not kit.probes
    if status != "unconfirmed":
        assert "read_only_check" not in result
        return
    check = ag.read_only_check(command, os.environ, profiles.read_launch_probe_results())
    notice = {"status": "unconfirmed", "reason": check.reason, "command": check.command}
    assert result["read_only_check"] == notice
    assert json.loads(batch.format_receipt([result], batch_id="fixture"))["rows"][0]["read_only_check"] == "unconfirmed"
    # A replay keeps the original notice even after the executable gets its PASS.
    path.write_text(json.dumps(_results({key: _row(P, "Y", 3)})), encoding="utf-8")
    replay = [*argv, "--request-id", result["request_id"]]
    assert main([*replay, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["read_only_check"] == notice
    assert main([*replay, "--receipt-only"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["read_only_check"] == "unconfirmed"
    assert main(replay) == 0
    captured = capsys.readouterr()
    assert "read_only_check=unconfirmed" in captured.out
    assert len([line for line in captured.err.splitlines() if "read-only check: unconfirmed" in line]) == 1
    assert kit.launches == 1


@READ_ONLY_HOST
@pytest.mark.parametrize("pass_during_continuation", [True, False], ids=["keep-notice", "control-add-notice"])
def test_A5_T10_ask_notice_across_denial_continuation(kit, tmp_path, monkeypatch, capsys, pass_during_continuation):
    from peerhub.extensions import ask as ask_module

    _read_only_ws(kit)
    _, old_key = _file(tmp_path, "previous", "X")
    command = [PY, FAKE]
    executable = common.executable_identity(command, os.environ)
    assert executable is not None
    fallback = _results({old_key: _row(P, "X", 1)})
    passed = _results({executable.fingerprint: {
        **_row(P, "Y", 2), "content": common.executable_content(executable), "size": executable.size,
    }})
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    path = profiles.launch_probe_path()
    path.parent.mkdir()
    initial, changed = (fallback, passed) if pass_during_continuation else (passed, fallback)
    path.write_text(json.dumps(initial), encoding="utf-8")
    check = ag.read_only_check(command, os.environ, fallback)
    assert check.status == "unconfirmed"
    notice = {"status": check.status, "reason": check.reason, "command": check.command}

    events = _command_denial_events("gh issue view 1")
    env = kit.replay_env(_stdout(events, True))
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, workspace, **kw: cli_runtime.CliRuntimeTarget(
        kind, workspace, command=command, env_extra=kit.env("replay", **env), **kw))
    monkeypatch.setattr(cli_runtime.CliRuntimeTarget, "_ag_transport_decision",
                        lambda *_a, **_kw: AgTransport("stream", "help", None))

    wait = cli_runtime.BoundedProcess.wait
    statuses = []

    def wait_then_update(process, *args, **kwargs):
        result = wait(process, *args, **kwargs)
        statuses.append(ag.read_only_check(command, os.environ, profiles.read_launch_probe_results()).status)
        if len(statuses) == 1:
            path.write_text(json.dumps(changed), encoding="utf-8")
            events[-1]["result"].update(response="continued answer", denied_actions=[])
            Path(env["FAKE_REPLAY"]).write_text(_stdout(events, True), encoding="utf-8")
        return result

    monkeypatch.setattr(cli_runtime.BoundedProcess, "wait", wait_then_update)
    argv = ["--db", str(tmp_path / "store.db"), "ask", "ag", "Reply briefly", "-w", str(kit.ws)]
    assert main([*argv, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["response"] == "continued answer" and kit.launches == 2
    assert statuses == (["unconfirmed", "passed"] if pass_during_continuation else ["passed", "unconfirmed"])
    assert result["read_only_check"] == notice
    assert json.loads(batch.format_receipt([result], batch_id="fixture"))["rows"][0]["read_only_check"] == "unconfirmed"

    replay = [*argv, "--request-id", result["request_id"]]
    assert main([*replay, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["read_only_check"] == notice
    assert main([*replay, "--receipt-only"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["read_only_check"] == "unconfirmed"
    assert main(replay) == 0
    captured = capsys.readouterr()
    assert "read_only_check=unconfirmed" in captured.out
    assert len([line for line in captured.err.splitlines() if "read-only check: unconfirmed" in line]) == 1
    assert kit.launches == 2


@pytest.mark.parametrize("kind", ["cc", "cx"])
def test_A3_T10_control_other_peers_have_no_notice(tmp_path, kind):
    assert "read_only_check" not in cli_runtime.CliRuntimeTarget(kind, tmp_path).execution_metadata()


def test_A2_T1_control_first_use_refuses(tmp_path):
    base, _ = _file(tmp_path, "first", "X")
    with pytest.raises(PrespawnError, match="Read-only ag requires a saved tool-denial PASS"):
        ag.require_read_only_probe(base, {}, {})


def test_A2_T2_same_bytes_at_another_path_only(tmp_path):
    _, key = _file(tmp_path, "original", "X")
    copy, copy_key = _file(tmp_path, "copy", "X")
    assert copy_key != key
    path = Path(copy[0])
    mtime = path.stat().st_mtime_ns - 2_000_000_000
    os.utime(path, ns=(mtime, mtime))
    results = _results({key: _row(P, "X", 1)})
    assert ag.read_only_check(copy, {}, results).status == "passed"
    path.write_bytes(_bytes("Y"))
    assert ag.read_only_check(copy, {}, results).status == "unconfirmed"


@pytest.mark.parametrize("case", ["own", "other-size", "cached", "unreadable", "changed"])
def test_A2_T3_content_reads(tmp_path, monkeypatch, case):
    base, key = _file(tmp_path, "query", "X")
    _, other = _file(tmp_path, "saved", "X")
    row = _row(P, "X", 1)
    if case == "other-size":
        row.update(size=100, content=hashlib.sha256(b"different size").hexdigest())
    results = _results({key if case == "own" else other: row})
    path = Path(base[0])
    opened = []
    original = Path.open

    def watch(file, *args, **kwargs):
        if file == path and args == ("rb",):
            opened.append(file)
            if case == "unreadable":
                raise PermissionError("fixture is unreadable")
            if case == "changed":
                with original(path, "ab") as out:
                    out.write(b"!")
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", watch)
    wanted = {"own": "passed", "other-size": "unconfirmed", "cached": "passed",
              "unreadable": "refused", "changed": "refused"}[case]
    assert ag.read_only_check(base, {}, results).status == wanted
    if case == "cached":
        assert ag.read_only_check(base, {}, results).status == wanted
    assert len(opened) == (0 if case in {"own", "other-size"} else 1)


def test_A2_T3_batch_matches_probe_digest(tmp_path):
    executable = tmp_path / "agy.exe"
    executable.write_bytes(_bytes("X"))
    launcher = b'@"%~dp0agy.exe" %*\r\n'
    first = tmp_path / "first.cmd"
    second = tmp_path / "second.cmd"
    first.write_bytes(launcher)
    second.write_bytes(launcher)
    key = common.executable_fingerprint([str(first)], {})
    assert key is not None
    digest = hashlib.sha256(hashlib.sha256(launcher).digest() + hashlib.sha256(executable.read_bytes()).digest())
    row = {**_row(P, "X", 1), "content": digest.hexdigest(), "size": len(launcher) + executable.stat().st_size}
    assert ag.read_only_check([str(second)], {}, _results({key: row})).status == "passed"


@pytest.mark.parametrize("status", [P, F, I, U])
def test_A2_T8_old_reader_and_writer(tmp_path, status):
    base, key = _file(tmp_path, "checked", "X")
    copy, _ = _file(tmp_path, "copy", "X")
    latest, fallback_key = _file(tmp_path, "fallback", "Y")
    other, _ = _file(tmp_path, "other", "Z")
    row = ag.merge_read_only_probe(None, key, _row(status, "X", 2))
    entries = ag.read_only_probe_entries(row)
    # The 0.47.20 policy accepted only v2 rows with policy 12, PASS and evidence.
    assert not any(entry["status"] == P and entry["policy_version"] == 12 and entry["evidence"]
                   for entry in [row, *entries.values()])
    before = _results(entries)
    compat_fields = ("status", "evidence", "checked_at", "policy_version", "conditions")
    stripped = {field: entries[key][field] for field in compat_fields if field in entries[key]}
    after = _results({key: stripped})
    ordinal = {"refused": 0, "unconfirmed": 1, "passed": 2}
    for binary in (base, copy, other):
        assert ordinal[ag.read_only_check(binary, {}, after).status] <= ordinal[ag.read_only_check(binary, {}, before).status]
    if status in {F, U}:
        assert ag.read_only_check(base, {}, after).status == "refused"
        with_new_pass = _results({key: stripped, fallback_key: _row(P, "Y", 3)})
        assert ag.read_only_check(copy, {}, with_new_pass).status == "unconfirmed"
        assert ag.read_only_check(latest, {}, with_new_pass).status == "passed"


def test_A5_T8_control_check_keeps_current_fail_cutoff(tmp_path):
    _, key = _file(tmp_path, "failed", "X")
    _, pass_key = _file(tmp_path, "checked", "Y")
    other, _ = _file(tmp_path, "other", "Z")
    entries = {key: _row(F, None, 2), pass_key: _row(P, "Y", 1)}
    assert ag.read_only_check(other, {}, _results(entries)).status == "refused"
    during = ag.merge_read_only_probe({ag.READ_ONLY_PROBE_BINARIES: entries}, key, _row(U, "X", 3))
    assert ag.read_only_check(other, {}, _results(ag.read_only_probe_entries(during))).status == "refused"
    completed = ag.merge_read_only_probe(during, pass_key, _row(P, "Y", 4))
    assert ag.read_only_check(other, {}, _results(ag.read_only_probe_entries(completed))).status == "unconfirmed"


@pytest.mark.parametrize("policy", [12, 13])
def test_A5_T8_control_copy_pass_keeps_file_specific_fail(tmp_path, policy):
    base, key = _file(tmp_path, "failed", "X")
    copy, copy_key = _file(tmp_path, "copy", "X")
    old_fail = _row(F, None, 1, policy)
    saved = ag.merge_read_only_probe(None, key, old_fail)
    saved = ag.merge_read_only_probe(saved, key, _row(U, "X", 2))
    saved = ag.merge_read_only_probe(saved, copy_key, _row(P, "X", 3))
    entries = ag.read_only_probe_entries(saved)
    assert entries[key] == old_fail
    assert ag.read_only_check(base, {}, _results(entries)).status == "refused"
    assert ag.read_only_check(copy, {}, _results(entries)).status == "passed"


@pytest.mark.parametrize("own_file", [True, False], ids=["own-file", "control-identical-copy"])
def test_A6_T8_refusal_names_which_file_needs_a_pass(tmp_path, monkeypatch, own_file):
    monkeypatch.setattr(ag.sys, "platform", "win32")
    base, key = _file(tmp_path, "failed", "X")
    copy, _ = _file(tmp_path, "copy", "X")
    saved = ag.merge_read_only_probe(None, key, _row(F, None, 1, policy=12))
    saved = ag.merge_read_only_probe(saved, key, _row(U, "X", 2))
    check = ag.read_only_check(base if own_file else copy, {}, _results(ag.read_only_probe_entries(saved)))
    assert check.status == "refused"
    target = "this file" if own_file else "any copy of these bytes"
    assert f"a full PASS with {target} clears it." in (check.refusal or "")


def test_A2_T9_eviction_orders_evidence_and_always_keeps_saved_file(monkeypatch):
    rows = {"v2:old-fail": _row(F, None, 1, 12), "v2:killed": _row(U, "U", 1),
            "v2:pass": _row(P, "P", 3), "v2:older-proof": _row(I, "I", 8, last_pass=2),
            "v2:bare": _row(I, "N", 1), "v2:old-pass": _row(P, None, 0, 12)}
    order = ["v2:old-pass", "v2:bare", "v2:older-proof", "v2:pass"]
    for evicted in range(1, len(order) + 1):
        monkeypatch.setattr(ag, "READ_ONLY_PROBE_KEEP", len(rows) + 1 - evicted)
        merged = ag.merge_read_only_probe({ag.READ_ONLY_PROBE_BINARIES: rows}, "v2:new", _row(I, "W", 0))
        assert set(ag.read_only_probe_entries(merged)) == set(rows) - set(order[:evicted]) | {"v2:new"}


def test_A2_T13_control_init_pin_is_required_even_when_unconfirmed(tmp_path):
    base, _ = _file(tmp_path, "updated", "Y")
    _, checked = _file(tmp_path, "checked", "X")
    results = _results({checked: _row(P, "X", 1)})
    assert ag.read_only_check(base, {}, results).status == "unconfirmed"
    ag.require_read_only_probe(base, {}, results)
    gate = FirstLineGate(lambda line: ag.init_allows_prompt(line, expected_agent="peerhub-read-only-x"))
    init = {"event": "init", "conversation_id": "c1", "init": {"agent": "peerhub-read-only-x"}}
    gate.feed(json.dumps(init).encode() + b"\n")
    assert gate.decided.is_set() and not gate.allowed


def test_A2_T13_control_missing_init_pin_withholds_prompt():
    gate = FirstLineGate(ag.init_allows_prompt)
    gate.feed(b'{"event":"init","conversation_id":"c1","init":{}}\n')
    assert gate.decided.is_set() and not gate.allowed


def test_A3_T11_provider_hook_is_used_by_the_gate_and_diag(tmp_path, monkeypatch, capsys, check_diag):
    class Spec(common.ProviderSpec):
        def read_only_check(self, base, env, results):
            assert base == ["fixture"] and results == {"fixture": {}}
            return common.ReadOnlyCheck("refused", "fixture denied", "fixture denied")

    monkeypatch.setitem(registry.SPECS, "cc", Spec())
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    path = profiles.launch_probe_path()
    path.parent.mkdir()
    path.write_text('{"fixture": {}}', encoding="utf-8")
    monkeypatch.setattr(registry, "resolve_binary", lambda _spec: ["fixture"])
    target = cli_runtime.CliRuntimeTarget("cc", tmp_path, command=["fixture"])
    with pytest.raises(PrespawnError, match="fixture denied"):
        target.validate_execution_policy()
    assert main([*check_diag, "--json"]) == 0
    alerts = json.loads(capsys.readouterr().out)["read_only_checks"]
    assert any(alert["subject"] == "cc" and alert["code"] == "read_only_refused"
               and "fixture denied" in alert["kind"] for alert in alerts)
