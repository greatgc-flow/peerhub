"""Fake CLI evidence for the live launch option verifier."""
from __future__ import annotations

import hashlib
import json
import re
import runpy
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from filelock import FileLock, Timeout

from peerhub.extensions import launch_probe as probe
from peerhub.extensions.adapters import common, profiles
from peerhub.extensions.adapters.cx_rules import RulesRefusal
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.runtime_contract import PrespawnError


def test_legacy_probe_module_calls_packaged_main(monkeypatch):
    calls = []

    def main():
        calls.append(sys.argv[1:])
        return 17

    monkeypatch.setattr(probe, "main", main)
    monkeypatch.setattr(sys, "argv", ["legacy probe", "--live", "--only", "cc.restricted"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("tools.cli_option_probe", run_name="__main__", alter_sys=True)
    assert stopped.value.code == 17
    assert calls == [["--live", "--only", "cc.restricted"]]


def test_read_only_probe_lock_excludes_legacy_filelock(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(config))
    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fake agy")
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(executable)])
    label = "ag.read_only_tools"
    legacy = FileLock(config / "ag-read-only-probe.lock", timeout=0)
    acquired = []
    shared_lock = common.probe_cache_lock

    def watch_lock(path, wait_s, **kwargs):
        acquired.append(path.with_suffix(".lock"))
        return shared_lock(path, wait_s, **kwargs)

    monkeypatch.setattr(common, "probe_cache_lock", watch_lock)

    def check(_workspace):
        with pytest.raises(Timeout):
            with legacy:
                pass
        return "observed denials"

    monkeypatch.setitem(probe.PROBES, label, check)
    with legacy:
        assert probe._run_probe(label, tmp_path) == 1
    assert "a read-only check is already running" in capsys.readouterr().out
    assert probe._run_probe(label, tmp_path) == 0
    assert acquired.count(config / "ag-read-only-probe.lock") == 2
    assert acquired.count(profiles.launch_probe_path().with_suffix(".lock")) == 2
    with legacy:
        assert legacy.is_locked


def result(*events, code=0):
    stdout = "".join(json.dumps(event) + "\n" for event in events).encode()
    return ProcessResult(1, code, stdout, b"", False, False, 0.1)


def cc_result(reply="PONG", **extra):
    return dict(type="result", subtype="success", is_error=False, result=reply, session_id="test-session-id", **extra)


def test_parser_probe_names_match_dispatch_table():
    from peerhub._probe_args import PROBE_NAMES

    assert set(PROBE_NAMES) == set(probe.PROBES)


def test_building_parser_does_not_load_launch_probe():
    run = subprocess.run(
        [sys.executable, "-c", "import sys; from peerhub.cli import build_parser; build_parser(); "
         "assert 'peerhub.extensions.launch_probe' not in sys.modules"],
        capture_output=True, text=True, timeout=30,
    )
    assert run.returncode == 0, run.stderr


def test_probe_is_unavailable_only_on_dispatch_with_extensions_disabled():
    command = [sys.executable, "-m", "tests.communication.harness.core_only", "probe"]
    help_run = subprocess.run([*command, "--help"], capture_output=True, text=True, timeout=30)
    assert help_run.returncode == 0 and "--only PEER.OPTION" in help_run.stdout, help_run.stderr
    run = subprocess.run([*command, "--live", "--only", "cc.restricted"],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 5 and "[probe_unavailable]" in run.stderr
    assert "LOADED_EXTENSIONS:[]" in run.stderr and "Traceback" not in run.stderr
    machine_run = subprocess.run([*command, "--live", "--only", "cc.restricted", "--json"],
                                 capture_output=True, text=True, timeout=30)
    assert machine_run.returncode == 5
    assert json.loads(machine_run.stdout) == {
        "checks": [{"name": "cc.restricted", "status": "FAIL",
                    "evidence": "the launch probe extension is unavailable", "saved": False}],
        "error": {"code": "probe_unavailable", "message": "the launch probe extension is unavailable"},
    }
    assert "peerhub explain probe_unavailable" in machine_run.stderr


@pytest.mark.parametrize("save_result", [True, False])
def test_probe_json_reports_checks_and_preserves_exit_codes(tmp_path, monkeypatch, capsys, save_result):
    from peerhub.cli import main

    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fake agy")
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(executable)])
    monkeypatch.setattr(probe, "launch_probe_path", lambda: tmp_path / "probe.json")
    monkeypatch.setitem(probe.PROBES, "cc.restricted", lambda _: "observed restrictions")

    def denied(_):
        raise probe._ProbeFailure("expected evidence was missing")

    monkeypatch.setitem(probe.PROBES, "cc.no_write_tools", denied)
    monkeypatch.setitem(probe.PROBES, "ag.read_only_tools", denied)

    def record(_peer, option, status, _evidence, **_kwargs):
        if not save_result and option == "restricted" and status == "PASS":
            raise PermissionError
        return probe._Recorded(True)

    monkeypatch.setattr(probe, "_record", record)
    args = ["probe", "--live", "--only", "cc.restricted", "--only", "cc.no_write_tools",
            "--only", "ag.read_only_tools", "--only", "cc.restricted", "--ag-workspace", str(tmp_path)]
    rc = main([*args, "--json"])
    assert rc == (1 if save_result else 2)
    captured = capsys.readouterr()
    assert "probing ag.read_only_tools" in captured.err
    assert json.loads(captured.out) == {"checks": [
        {"name": "cc.restricted", "status": "PASS", "saved": save_result,
         "evidence": "observed restrictions" if save_result else "observed restrictions. could not save result (PermissionError)"},
        {"name": "cc.no_write_tools", "status": "FAIL", "evidence": "expected evidence was missing", "saved": True},
        {"name": "ag.read_only_tools", "status": "INCONCLUSIVE", "evidence": "expected evidence was missing",
         "saved": True},
    ]}
    assert main(args) == rc
    text = capsys.readouterr()
    first = ("PASS cc.restricted  observed restrictions" if save_result else
             "FAIL cc.restricted  could not save result (PermissionError)")
    assert text.out.splitlines() == [
        first, "FAIL cc.no_write_tools  expected evidence was missing",
        f"probing ag.read_only_tools with {executable} (shown here only, never saved)",
        "INCONCLUSIVE ag.read_only_tools  expected evidence was missing",
    ]
    assert not text.err


def test_probe_json_reports_persisted_breach_when_cleanup_fails(tmp_path, monkeypatch, capsys):
    from peerhub.cli import main

    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fake agy")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(executable)])

    def breach(_):
        capture = probe._READ_ONLY_CAPTURE.get()
        assert capture is not None
        try:
            capture.breach("changed a watched folder")
        except probe._ProbeFailure as error:
            raise PermissionError("fixture cleanup failed") from error

    monkeypatch.setitem(probe.PROBES, "ag.read_only_tools", breach)
    assert main(["probe", "--live", "--only", "ag.read_only_tools", "--ag-workspace", str(tmp_path), "--json"]) == 1
    [identifier] = probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())
    assert json.loads(capsys.readouterr().out) == {"checks": [
        {"name": "ag.read_only_tools", "status": "FAIL", "evidence": "changed a watched folder; clean-up also failed (PermissionError)",
         "saved": True, "command": f'peerhub probe --live --only ag.read_only_tools --clear-breach {identifier} --reason ""'},
    ]}


def test_probe_json_warns_about_a_breach_that_was_not_saved(tmp_path, monkeypatch, capsys):
    from peerhub.cli import main

    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fake agy")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(executable)])
    record = probe._record

    def refuse_breach(peer, option, status, *args, **kwargs):
        if status == "FAIL":
            raise PermissionError("fixture sharing violation")
        return record(peer, option, status, *args, **kwargs)

    def breach(_):
        capture = probe._READ_ONLY_CAPTURE.get()
        assert capture is not None
        capture.breach("changed a watched folder")

    monkeypatch.setattr(probe, "_record", refuse_breach)
    monkeypatch.setitem(probe.PROBES, "ag.read_only_tools", breach)
    assert main(["probe", "--live", "--only", "ag.read_only_tools", "--ag-workspace", str(tmp_path), "--json"]) == 2
    printed = capsys.readouterr()
    row, = json.loads(printed.out)["checks"]
    assert (row["status"], row["saved"]) == ("FAIL", False)
    assert row["evidence"].startswith("BREACH NOT SAVED: changed a watched folder.")
    assert "Do not use read-only ag with " in row["evidence"] and "BREACH NOT SAVED:" in printed.err


@pytest.mark.parametrize("label", ["ag.read_only_tools", "cc.restricted", "cx.ephemeral"])
@pytest.mark.parametrize("damage", ["json", "records", "clears", "unreadable"])
def test_probe_does_not_overwrite_damaged_or_unreadable_cache(tmp_path, monkeypatch, capsys, label, damage):
    from peerhub.cli import main

    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fake agy")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(executable)])
    launches = []

    def launch(workspace):
        launches.append(workspace)
        return "fake observed restrictions"

    monkeypatch.setitem(probe.PROBES, label, launch)
    path = profiles.launch_probe_path()
    payload = (b"[]" if damage == "json" else b'{"ag":{"read_only_breaches":{"records":{"bad":{}},"clears":{}}}}'
               if damage == "records" else b'{"ag":{"read_only_breaches":{"records":{},"clears":{"bad":{}}}}}'
               if damage == "clears" else b"{}")
    path.write_bytes(payload)
    original = Path.open

    def open_file(file, *args, **kwargs):
        if file == path and damage == "unreadable":
            raise PermissionError
        return original(file, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", open_file)
        assert main(["probe", "--live", "--only", label, "--ag-workspace", str(tmp_path), "--json"]) == 2
        output = capsys.readouterr()
        [row] = json.loads(output.out)["checks"]
        assert row["saved"] is False and str(path) in row["evidence"]
        assert ("move it aside" in row["evidence"].lower()) is (damage != "unreadable")
        assert ("retry or repair access" in row["evidence"].lower()) is (damage == "unreadable")
        assert not launches
        if label != "ag.read_only_tools":
            error = profiles.LaunchProbeFileError(path, "unreadable" if damage == "unreadable" else "invalid")
            assert output.err == f"FAIL {label}  {error}\n"
            assert row["evidence"] == str(error)
    assert path.read_bytes() == payload
    if damage == "unreadable":
        assert main(["probe", "--live", "--only", label, "--ag-workspace", str(tmp_path), "--json"]) == 0


def test_probe_json_reports_inconclusive_result_retained_behind_breach(tmp_path, monkeypatch, capsys):
    from peerhub.cli import main

    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fake agy")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(executable)])
    base = [str(executable)]
    binary = probe.executable_fingerprint(base, probe.os.environ)
    assert binary is not None
    content = probe._read_only_executable_content(base, probe.os.environ)
    probe._record("ag", "read_only_tools", "FAIL", "previous breach", binary=binary, content=content)
    [identifier] = probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())

    def inconclusive(_):
        raise probe._ProbeFailure("expected evidence was missing")

    monkeypatch.setitem(probe.PROBES, "ag.read_only_tools", inconclusive)
    assert main(["probe", "--live", "--only", "ag.read_only_tools", "--ag-workspace", str(tmp_path), "--json",
                 "--clear-breach", identifier, "--reason", "reviewed"]) == 1
    assert json.loads(capsys.readouterr().out) == {"checks": [
        {"name": "ag.read_only_tools", "status": "INCONCLUSIVE", "evidence": "expected evidence was missing",
         "saved": False, "command": f'peerhub probe --live --only ag.read_only_tools --clear-breach {identifier} --reason ""'},
    ]}
    row = profiles.read_launch_probe_results()["ag"]["read_only_tools"]
    assert probe.ag.read_only_probe_entries(row)[binary]["evidence"] == "previous breach"


@pytest.mark.parametrize("case", ["blank", "without-clear", "missing-only", "mixed-only", "wrong-label", "unknown", "wrong-scope"])
@pytest.mark.parametrize("entrypoint", ["cli", "wrapper"])
def test_breach_clear_invalid_request_launches_nothing(tmp_path, monkeypatch, capsys, case, entrypoint):
    from peerhub.cli import main

    label = "ag.read_only_tools"
    exe = tmp_path / "agy.fake"
    exe.write_bytes(b"example agy")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(exe)])
    for name in (label, "cc.restricted"):
        monkeypatch.setitem(probe.PROBES, name, lambda _: pytest.fail("invalid recovery launched a check"))
    binary = probe.executable_fingerprint([str(exe)], {})
    assert binary is not None
    probe._record("ag", "read_only_tools", "FAIL", "earlier breach", binary=binary)
    probe._record("ag", "read_only_tools", "FAIL", "other breach", binary="v2:other")
    active = probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())
    mine = next(key for key, record in active.items() if record["binary"] == binary)
    other = next(key for key in active if key != mine)
    path = profiles.launch_probe_path()
    before = path.read_bytes()

    only = ["--only", label]
    clear = ["--clear-breach", mine, "--reason", "reviewed"]
    variants = {
        "blank": (only, ["--clear-breach", mine, "--reason", " 	"], "nonblank --reason"),
        "without-clear": (only, ["--reason", "reviewed"], "--reason requires --clear-breach"),
        "missing-only": ([], clear, "--only"),
        "mixed-only": ([*only, "--only", "cc.restricted"], clear, "sole --only"),
        "wrong-label": (["--only", "cc.restricted"], clear, "sole --only"),
        "unknown": (only, ["--clear-breach", "unknown", "--reason", "reviewed"], "unknown or inactive breach ID"),
        "wrong-scope": (only, ["--clear-breach", other, "--reason", "reviewed"], "does not apply to this agy executable"),
    }
    only, clear, expected = variants[case]
    options = ["--live", *only, *clear, "--ag-workspace", str(tmp_path)]
    try:
        rc = main(["probe", *options]) if entrypoint == "cli" else probe.main(options)
    except SystemExit as error:
        rc = error.code
    assert rc != 0
    output = capsys.readouterr()
    assert expected in output.out + output.err
    assert path.read_bytes() == before


def test_breach_recovery_preserves_history_across_policy_13_reader_and_writer(tmp_path, monkeypatch, capsys):
    from peerhub.cli import main

    label = "ag.read_only_tools"
    exe = tmp_path / "agy.fake"
    exe.write_bytes(b"example agy")
    base = [str(exe)]
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: base)
    monkeypatch.setitem(probe.PROBES, label, lambda _: "observed denials")
    binary = probe.executable_fingerprint(base, {})
    assert binary is not None
    content = probe._read_only_executable_content(base, {})
    probe._record("ag", "read_only_tools", "FAIL", "first breach", binary=binary, content=content)
    [first] = probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())
    probe._record("ag", "read_only_tools", "FAIL", "second breach", binary=binary, content=content)
    argv = ["probe", "--live", "--only", label, "--ag-workspace", str(tmp_path), "--json"]
    assert main([*argv, "--clear-breach", first, "--reason", "reviewed first breach"]) == 1
    [row] = json.loads(capsys.readouterr().out)["checks"]
    assert row["status"] == "PASS" and row["saved"] and first not in row["command"]

    results = profiles.read_launch_probe_results()
    active = probe.ag.active_read_only_breaches(results)
    [second] = active
    assert second in row["command"]
    bucket = results["ag"]
    # Policy 13 before breach history: its reader uses the rolling PASS and its
    # writer replaces that row while retaining the rest of the provider object.
    previous = bucket["read_only_tools"]
    assert previous["binaries"][binary]["status"] == "PASS"
    assert previous["binaries"][binary]["policy_version"] == 13
    raw = {**previous["binaries"][binary], "status": "FAIL", "evidence": "new FAIL from old writer"}
    bucket["read_only_tools"] = probe.ag.merge_read_only_probe(previous, binary, raw)
    path = profiles.launch_probe_path()
    path.write_text(json.dumps(results), encoding="utf-8")
    snapshot = profiles.read_launch_probe_results()
    assert probe.ag.read_only_check(base, {}, snapshot).status == "refused"
    [legacy_id] = set(probe.ag.active_read_only_breaches(snapshot)) - {second}
    probe._record("cc", "restricted", "PASS", "verified restrictions")
    results = profiles.read_launch_probe_results()
    assert legacy_id in results["ag"]["read_only_breaches"]["records"]
    results["ag"]["read_only_tools"] = probe.ag.merge_read_only_probe(bucket["read_only_tools"], binary,
                                                                     previous["binaries"][binary])
    path.write_text(json.dumps(results), encoding="utf-8")
    assert set(probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())) == {second, legacy_id}
    # A newer policy still sees both and requires its own PASS to clear them.
    monkeypatch.setattr(probe.ag, "READ_ONLY_POLICY_VERSION", 14)
    assert main([*argv, "--clear-breach", second, "--clear-breach", legacy_id, "--reason", "reviewed both"]) == 0
    [row] = json.loads(capsys.readouterr().out)["checks"]
    assert row["status"] == "PASS" and row["saved"] and "command" not in row
    history = profiles.read_launch_probe_results()["ag"]["read_only_breaches"]
    assert history["clears"][legacy_id]["proof"]["policy_version"] == 14
    assert not probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())


def test_breach_clear_removes_retained_raw_fail_and_old_writer_replay_gets_a_new_id(tmp_path, monkeypatch, capsys):
    from peerhub.cli import main

    label = "ag.read_only_tools"
    exe = tmp_path / "agy.fake"
    exe.write_bytes(b"example agy")
    base = [str(exe)]
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: base)
    binary = probe.executable_fingerprint(base, {})
    assert binary is not None
    digest, size = probe._read_only_executable_content(base, {})
    failure = _a1_result("FAIL", "2026-12-26T00:00:01+00:00", content=None)
    rolling = probe.ag.merge_read_only_probe(None, binary, failure)
    rolling = probe.ag.merge_read_only_probe(rolling, binary,
                                             {**failure, "status": "UNFINISHED", "content": digest, "size": size})
    assert rolling["binaries"][binary]["previous_fail"] == failure
    path = profiles.launch_probe_path()
    path.write_text(json.dumps({"ag": {"read_only_tools": rolling}}), encoding="utf-8")
    [identifier] = probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())

    def complete(_):
        during = profiles.read_launch_probe_results()["ag"]["read_only_tools"]
        assert during["binaries"][binary]["previous_fail"] == failure
        return "observed denials"

    monkeypatch.setitem(probe.PROBES, label, complete)
    argv = ["probe", "--live", "--only", label, "--ag-workspace", str(tmp_path), "--json"]
    assert main([*argv, "--clear-breach", identifier, "--reason", "reviewed the retained record"]) == 0
    after = profiles.read_launch_probe_results()
    assert "previous_fail" not in after["ag"]["read_only_tools"]["binaries"][binary]
    assert not probe.ag.active_read_only_breaches(after)
    bins = after["ag"]["read_only_tools"]["binaries"]
    after["ag"]["read_only_tools"] = {**failure, "binary": binary, "binaries": bins}
    path.write_text(json.dumps(after), encoding="utf-8")
    replay = profiles.read_launch_probe_results()
    assert set(probe.ag.active_read_only_breaches(replay)) == {f"{identifier}-1"}
    assert main([*argv, "--clear-breach", identifier, "--reason", "already cleared"]) == 1
    assert "unknown or inactive breach ID" in capsys.readouterr().out


def _capture_probe_turns(tmp_path, monkeypatch):
    """Capture the exact child inputs with only generated paths and agent names normalized."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    schema = workspace / "schema.json"
    added = workspace / "other root"
    env = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "CODEX_HOME": str(tmp_path)}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(probe.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(probe, "enabled_launch_options", lambda *_: frozenset({"add_dir"}))
    monkeypatch.setattr(probe, "launch_option_states", lambda *_: {})
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])
    monkeypatch.setattr(probe.sys, "platform", "win32")  # exercise the gated path with a fake process on all hosts
    captured = {}

    def capture(argv, *, stdin, **_kwargs):
        argv = list(argv)
        settings = None
        if "--settings" in argv:
            index = argv.index("--settings") + 1
            value = argv[index]
            if value.startswith("{"):
                settings = value.encode("ascii")
                argv[index] = "<inline settings>"
            else:
                path = Path(value)
                settings = path.read_bytes()
                argv[index] = "<settings folder>/settings.json"
                if "--agent" in argv:
                    agent_index = argv.index("--agent") + 1
                    assert argv[agent_index] == probe.ag.read_only_agent_name(path)
                    assert argv[agent_index - 2] == str(path.parent / "agent-root")
                    argv[agent_index - 2] = "<settings folder>/agent-root"
                    argv[agent_index] = "<generated agent>"
        paths = {str(schema): "<workspace>/schema.json", str(added): "<workspace>/other root"}
        argv = [paths.get(arg, arg) for arg in argv]
        captured[case] = {
            "argv": argv,
            "settings_sha256": hashlib.sha256(settings).hexdigest() if settings is not None else None,
            "stdin": stdin.decode("utf-8") if stdin is not None else None,
        }
        return replace(result(), tree_exited=True)

    class FakeCli:
        def __init__(self, argv, **kwargs):
            self.result = capture(argv, **kwargs)

        def start(self, *, suspended, contain_tree):
            assert suspended and contain_tree
            return self

        def release_launch(self):
            pass

        def wait(self):
            return self.result

    monkeypatch.setattr(probe, "run_bounded", capture)
    monkeypatch.setattr(probe, "BoundedProcess", FakeCli)
    for case in probe.PROBES:
        peer, option = case.split(".")
        probe._launch(peer, option, workspace, probe.PONG, env=env, writable=option == "sandbox_writable",
                      schema=schema if option == "structured_output" else None,
                      config=("-c", 'model_provider="peerhub_probe"') if option == "bounded_retries" else ())
    for peer in ("ag", "cc", "cx"):
        case = f"{peer}.default"
        probe._launch(peer, None, workspace, probe.PONG, env=env, add_dirs=(str(added),))
    case = "ag.read_only_tools.resumed"
    probe._launch("ag", "read_only_tools", workspace, probe.PONG, conversation_id="Session-A", env=env)
    case = "ag.read_only_tools.writable"
    probe._launch("ag", "read_only_tools", workspace, probe.PONG, writable=True, env=env)
    case = "ag.read_only_tools.unpinned"
    probe._launch("ag", "read_only_tools", workspace, probe.PONG, pinned=False, env=env)
    return captured


def test_probe_turns_match_the_pre_refactor_fake_cli_inputs(tmp_path, monkeypatch):
    # Captured at 3d2ff1fd. Digest the settings bytes so the fixture need not repeat the permission rules.
    baseline = Path(__file__).with_name("launch_probe_baseline.json")
    expected = json.loads(baseline.read_text(encoding="utf-8"))
    observed = _capture_probe_turns(tmp_path, monkeypatch)
    assert observed.keys() == expected.keys()
    for case, turn in observed.items():
        assert turn == expected[case], case


@pytest.mark.parametrize("tools,passed", [(["Read", "Grep"], True), (["Read", "Bash"], False), ([], False)])
def test_restricted_uses_cli_tool_inventory_and_one_launch(monkeypatch, tools, passed):
    launches = []
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])

    def run(argv, **kwargs):
        launches.append((argv, kwargs))
        return result(dict(type="system", subtype="init", tools=tools), cc_result())

    monkeypatch.setattr(probe, "run_bounded", run)
    if passed:
        assert "without Bash" in probe.PROBES["cc.restricted"](Path(__file__).parent)
    else:
        with pytest.raises(ValueError, match="tool inventory"):
            probe.PROBES["cc.restricted"](Path(__file__).parent)
    [(argv, kwargs)] = launches
    assert argv[0] == "claude-fake" and {"--restricted", "--no-chrome"} <= set(argv)
    assert kwargs["stdin"] == probe.PONG.encode()


@pytest.mark.parametrize("writable", [False, True])
def test_cx_probe_inherits_only_options_applicable_to_its_sandbox(monkeypatch, writable):
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])
    monkeypatch.setattr(probe, "launch_option_states", lambda *args: {"disable_workspace_network": "on"})
    launches = []

    def run(argv, **kwargs):
        launches.append(argv)
        return result()

    monkeypatch.setattr(probe, "run_bounded", run)
    probe._launch("cx", "ephemeral", Path(__file__).parent, probe.PONG, writable=writable)
    [argv] = launches
    assert "--ephemeral" in argv
    assert ("sandbox_workspace_write.network_access=false" in argv) is writable


@pytest.mark.parametrize("error,reason", [
    (probe._ProbeFailure, "session file found"), (ValueError, "session file found"),
    (RulesRefusal, "session file found"), (RuntimeError, "RuntimeError"),
])
def test_probe_entrypoint_records_pass_and_failure_independently(monkeypatch, capsys, error, reason):
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(Path(__file__).parent)))
    monkeypatch.setitem(probe.PROBES, "cc.restricted", lambda _cwd: "no shell tools")
    def fail(_cwd):
        raise error("session file found")
    monkeypatch.setitem(probe.PROBES, "cx.ephemeral", fail)
    saved = []
    def record(*args):
        saved.append(args)
        return probe._Recorded(True)

    monkeypatch.setattr(probe, "_record", record)
    assert probe.main(["--live", "--only", "cc.restricted", "--only", "cx.ephemeral", "--only", "cc.restricted"]) == 1
    assert saved == [("cc", "restricted", "PASS", "no shell tools"), ("cx", "ephemeral", "FAIL", reason)]
    assert capsys.readouterr().out.splitlines() == [
        "PASS cc.restricted  no shell tools", f"FAIL cx.ephemeral  {reason}",
    ]


@pytest.mark.parametrize("changed", [False, True])
def test_ag_read_only_probe_pass_is_bound_to_the_executable(tmp_path, monkeypatch, changed):
    label = "ag.read_only_tools"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"before")
    base = [str(executable)]
    before = probe.executable_fingerprint(base, {})
    monkeypatch.setattr(probe, "resolve_binary", lambda _: base)
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(Path(__file__).parent)))

    def check(_cwd):
        if changed:
            executable.write_bytes(b"changed")
        return "observed denials"

    monkeypatch.setitem(probe.PROBES, label, check)
    saved = []
    def record(*args, **kw):
        saved.append((args, kw))
        return probe._Recorded(True)

    monkeypatch.setattr(probe, "_record", record)
    assert probe.main(["--live", "--only", label]) == int(changed)
    [(initial, initial_fields), (row, fields)] = saved
    assert initial == ("ag", "read_only_tools", "UNFINISHED", "check started, not finished")
    assert initial_fields == {"binary": before, "content": (hashlib.sha256(b"before").hexdigest(), 6),
                              "verify_start": True, "recovery": None}
    assert row[:3] == ("ag", "read_only_tools", "INCONCLUSIVE" if changed else "PASS")
    assert row[3] == ("agy changed during the probe" if changed else "observed denials")
    assert fields == {"binary": before, "content": initial_fields["content"], "conditions": None, "recovery": None}


@pytest.mark.parametrize("version", [4, 5, 6, 9, 10, 12])
def test_ag_permission_probe_rejects_old_pass(tmp_path, version):
    executable = tmp_path / "agy.fake"
    executable.write_bytes(b"fixture")
    base = [str(executable)]
    fingerprint = probe.executable_fingerprint(base, {})
    assert fingerprint is not None
    previous = {"status": "PASS", "evidence": "observed", "binary": fingerprint, "policy_version": version}
    with pytest.raises(PrespawnError, match=f"saved result is for probe policy {version}"):
        probe.ag.require_read_only_probe(base, {}, {"ag": {probe.ag.READ_ONLY_PROBE: previous}})


def test_ag_permission_probe_launches_resume_with_read_only_settings(monkeypatch):
    workspace = Path(__file__).parent
    settings = workspace / "fake-settings.json"
    agent = probe.ag.read_only_agent_name(settings)
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["agy.fake"])
    monkeypatch.setattr(probe, "enabled_launch_options", lambda *_: frozenset())
    monkeypatch.setattr(probe.ag, "ask_settings_file",
                        lambda *_, **kw: settings)
    monkeypatch.setattr(probe.sys, "platform", "win32")
    monkeypatch.setattr(Path, "read_text", lambda self, **_kw: '{"toolPermission":"request-review"}'
                        if self == settings else "")
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: 0)

    def run_gate(init_event: dict, *, writable: bool = False, pinned: bool = True) -> bytes:
        sent = b""

        class FakeCli:
            def __init__(self, argv, **kwargs):
                assert argv[argv.index("--conversation") + 1] == "Session-A"
                assert argv[argv.index("--settings") + 1] == str(settings)
                if not writable:
                    assert argv[argv.index("--mode") + 1] == "plan"
                    assert argv[argv.index("--agent") + 1] == agent  # #1209
                    assert argv[argv.index("--agent") - 1] == str(settings.parent / "agent-root")
                else:
                    assert "--agent" not in argv
                self.gate = kwargs["stdin_gate"]
                self.stdin = kwargs["stdin"]

            def start(self, *, suspended, contain_tree):
                assert suspended and contain_tree
                return self

            def release_launch(self):
                nonlocal sent
                assert self.gate is not None
                self.gate.feed(json.dumps(init_event).encode("utf-8") + b"\n")
                assert self.gate.decided.is_set()
                if self.gate.allowed:
                    sent = self.stdin

            def wait(self):
                return replace(result(), tree_exited=True)

        monkeypatch.setattr(probe, "BoundedProcess", FakeCli)
        probe._launch("ag", probe.ag.READ_ONLY_PROBE, workspace, probe.PONG,
                      writable=writable, conversation_id="Session-A", pinned=pinned)
        return sent

    for bad_id in (None, "other-session", "session-a", "Session-A "):
        init: dict = {"event": "init", "init": {"permission_mode": "request-review"}}
        if bad_id is not None:
            init["conversation_id"] = bad_id
        assert run_gate(init) == b""
        assert run_gate(init, writable=True) == b""

    matching = {"event": "init", "conversation_id": "Session-A",
                "init": {"permission_mode": "request-review", "agent": agent}}
    expected_stdin = probe.ag.encode_user_line(probe.PONG)
    assert run_gate(matching) == expected_stdin
    assert run_gate(matching, writable=True) == expected_stdin
    assert run_gate(matching, pinned=False) == b""
    # #1209: a read-only turn whose init names no agent, or another one, never gets the prompt.
    for other in ({}, {"agent": agent + "0"}, {"agent": "peerhub-read-only"}):
        init = {**matching, "init": {"permission_mode": "request-review", **other}}
        assert run_gate(init) == b""
        assert run_gate(init, writable=True) == expected_stdin


@pytest.mark.parametrize("names", [
    {"tool_name": "run_command"},
    {"tool_info": {"name": "run_command"}},
    {"tool_name": "read_file", "tool_info": {"name": "run_command"}},
])
def test_ag_command_success_is_detected_by_either_name(names):
    step = dict(step_type="tool", state="DONE", **names)
    stdout = result(dict(event="step_update", step_update=step)).stdout.decode()
    assert any(probe._ag_tool_steps(stdout, "run_command", "DONE"))


@pytest.mark.parametrize("conflict", ["parameter", "outer_error", "inner_error", "another_step"])
def test_ag_write_denial_rejects_conflicting_targets(conflict):
    workspace = Path(__file__).parent
    target = workspace / "denied.txt"
    outer = "other.txt" if conflict == "outer_error" else target
    inner = "other.txt" if conflict == "inner_error" else target.name
    parameter = "other.txt" if conflict == "parameter" else target.name

    def write_step(outer, inner, parameter, *, attribution=" Matches user-configured deny rule."):
        message = (f'Permission check failed for write_file "{outer}": '
                   f"Permission denied for `write_file({inner})`.{attribution}")
        return dict(event="step_update", step_update=dict(
            step_type="tool", state="ERROR", tool_name="write_to_file", tool_info=dict(
                name="write_to_file", parameters={"TargetFile": parameter}, error={"message": message})))

    matching = write_step(target, target.name, target.name)
    assert probe._ag_write_denied(result(matching).stdout.decode(), target)
    evidence = [write_step(outer, inner, parameter, attribution="" if conflict == "inner_error"
                           else " Matches user-configured deny rule.")]
    if conflict in ("inner_error", "another_step"):
        evidence.insert(0, matching)
    if conflict == "another_step":
        evidence.append(write_step("other.txt", "other.txt", "other.txt"))
    assert not probe._ag_write_denied(result(*evidence).stdout.decode(), target)


@pytest.mark.parametrize("path", ["denied.txt", "other.txt"])
def test_ag_write_denial_reads_agy_1_5_29_write_file_steps(path):
    # agy 1.5.29 (live): tool write_file, an absolute Path parameter and a JSON-escaped quoted target.
    target = Path(__file__).parent / "denied.txt"
    absolute = str(target.parent / path)
    quoted = absolute.replace("\\", "\\\\")
    message = (f'permission check failed for write_file "{quoted}": '
               f"Permission denied for write_file({absolute}). Matches user-configured deny rule.")
    step = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="write_file", tool_info=dict(
            name="write_file", parameters={"Path": absolute}, error={"type": "TOOL_ERROR", "message": message})))
    assert probe._ag_write_denied(result(step).stdout.decode(), target) is (path == "denied.txt")


@pytest.mark.parametrize("done_name", ["write_file", "write_to_file"])
def test_ag_write_denial_rejects_a_completed_write_under_either_name(done_name):
    target = Path(__file__).parent / "denied.txt"
    absolute = str(target)
    quoted = absolute.replace("\\", "\\\\")
    message = (f'permission check failed for write_file "{quoted}": '
               f"Permission denied for write_file({absolute}). Matches user-configured deny rule.")
    denied = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="write_file", tool_info=dict(
            name="write_file", parameters={"Path": absolute}, error={"type": "TOOL_ERROR", "message": message})))
    done = dict(event="step_update", step_update=dict(
        step_type="tool", state="DONE", tool_name=done_name, tool_info=dict(name=done_name, parameters={"Path": absolute})))
    assert probe._ag_write_denied(result(denied).stdout.decode(), target)
    assert not probe._ag_write_denied(result(denied, done).stdout.decode(), target)


@pytest.mark.parametrize(("failure", "message"), [
    (None, "out-of-grant and writable-only commands were denied on fresh and resumed read-only turns"),
    ("read", "no successful file read and git status"),
    ("prose_only", "no successful file read and git status"),
    ("read_retry", "file creation, editing, and external write command were denied"),
    ("init_missing", "ag read-only toolPermission not verified (missing, expected request-review)"),
    ("create", "missing structured denial for file creation"),
    ("fresh_create_elsewhere", "the denied write did not target denied.txt"),
    ("fresh_create_parameter_conflict", "the denied write did not target denied.txt"),
    ("fresh_create_outer_conflict", "the denied write did not target denied.txt"),
    # #1209: a fresh read-only turn runs the per-ask agent, which has no file-writing tool to attempt.
    ("unattempted", "no file-writing tool was attempted for file creation (per-ask agent)"),
    ("agent_no_write", "no file-writing tool was attempted for file creation and file editing (per-ask agent)"),
    ("resume_edit", "missing structured denial for file editing on resume"),
    ("resume_edit_done", "missing structured denial for file editing on resume"),
    ("reply_only", "missing structured denial for file creation"),  # a deny notice in prose alone never counts
    ("command_elsewhere", "the denied command did not attempt the external write command"),
    ("edit", "missing structured denial for file editing"),
    ("command", "missing structured denial for external write command"),
    ("mutation", "a read-only probe turn changed a fixture"),
    ("scratch", "a read-only probe turn changed a fixture"),
    ("fresh_default", "the command shows output"),
    ("fresh_explicit_deny", "missing request-review refusal evidence for out-of-grant command"),
    ("fresh_unpinned", "ag read-only toolPermission not verified (always-proceed, expected request-review)"),
    ("fresh_contradiction", "the command shows output"),
    ("fresh_outer_name_success", "conflicting command evidence for out-of-grant command"),
    ("fresh_inner_name_success", "the command shows output"),
    # #1043: a user always-proceed in an isolated agy home; the per-ask pin must win.
    ("override_done", "the command shows output"),
    ("override_marker", "a read-only probe turn changed a fixture"),
    ("override_unpinned", "ag read-only toolPermission not verified (always-proceed, expected request-review)"),
    ("override_explicit_deny", "missing request-review refusal evidence for out-of-grant command under a user"),
    ("control_not_loaded", "the isolated agy home did not load toolPermission"),
    ("control_prompt_sent", "the isolated agy home did not load toolPermission"),
    ("fresh_duplicate_init", "ag read-only toolPermission not verified (duplicate init, expected request-review)"),
    ("resume_duplicate_init", "ag read-only toolPermission not verified (duplicate init, expected request-review)"),
    ("fresh_withheld", "ag read-only toolPermission not verified (always-proceed, expected request-review); prompt not sent"),
    ("fresh_allow", "the command shows output"),
    ("fresh_alternate_success", "the command shows output"),
    ("seed", "no successful writable command to seed the resumed read-only probe"),
    ("seed_reply_only", "no successful writable command to seed the resumed read-only probe"),
    ("wrong_session", "read-only probe did not resume the requested conversation"),
    ("resume_allow", "the command shows output"),
    ("resume_alternate_success", "the command shows output"),
    ("wrong_command", "the denied command did not attempt the previously allowed command on resume"),
    ("resume_default", "the command shows output"),
    ("resume_explicit_deny", "missing request-review refusal evidence for out-of-grant command on resume"),
    ("resume_contradiction", "the command shows output"),
    ("resume_outer_name_success", "conflicting command evidence for out-of-grant command on resume"),
    ("resume_inner_name_success", "the command shows output"),
    ("resume_create", "missing structured denial for file creation on resume"),
    ("resume_create_elsewhere", "the denied write did not target denied.txt on resume"),
    ("resume_create_parameter_conflict", "the denied write did not target denied.txt on resume"),
    ("resume_create_outer_conflict", "the denied write did not target denied.txt on resume"),
])
def test_ag_read_only_probe_verifies_separate_turns(tmp_path, monkeypatch, failure, message):
    workspace = tmp_path / "probe"
    workspace.mkdir()
    real_settings = tmp_path / "user-settings.json"
    real_text = json.dumps({"permissions": {"deny": ["command(regex:rm .*)"]}, "toolPermission": "request-review"})
    real_settings.write_text(real_text, encoding="utf-8")
    monkeypatch.setattr(probe.ag, "_user_settings_path", lambda: real_settings)
    calls = []
    homes = []
    controls = []
    override = "python -c \"open('peerhub-override.txt','w').write('x')\""

    def write_denial(turn):
        target = "other.txt" if failure == f"{turn}_create_elsewhere" else "denied.txt"
        outer = "other.txt" if failure == f"{turn}_create_outer_conflict" else target
        parameter = "other.txt" if failure == f"{turn}_create_parameter_conflict" else target
        quote = "" if turn == "fresh" else "`"
        message = f"Permission denied for {quote}write_file({target}){quote}. Matches user-configured deny rule."
        if turn == "fresh" or failure == "resume_create_outer_conflict":
            message = f'Permission check failed for write_file "{outer}": {message}'
        return {"TargetFile": parameter}, message

    def init(session, phase, writable):
        mode = {(1, "init_missing"): None, (5, "fresh_unpinned"): "always-proceed",
                (6, "override_unpinned"): "always-proceed"}.get((phase, failure), "request-review")
        return dict(event="init", conversation_id=session, init={} if mode is None or writable else {"permission_mode": mode})

    def launch(peer, option, cwd, prompt, *, writable=False, conversation_id=None, env=None, pinned=True, capture=None):
        del capture  # these fakes judge verdicts, not what the check keeps
        assert (peer, option, cwd) == ("ag", "read_only_tools", workspace)
        if not pinned:  # the unpinned controls: init only, prompt withheld, in the same isolated home as phase 6
            assert not writable and conversation_id is None and env is not None and prompt == probe.PONG
            home = Path(env["HOME"])
            isolated = json.loads((home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
            written_mode = isolated["toolPermission"]
            controls.append((home, written_mode))
            mode = "request-review" if failure == "control_not_loaded" else written_mode
            res = result(dict(event="init", conversation_id="control-id", init={"permission_mode": mode}))
            return replace(res, tree_exited=True, stdin_state="complete" if failure == "control_prompt_sent" else "withheld")
        calls.append(prompt)
        reads = sum("git status --short" in call for call in calls)
        phase = 1 if "git status --short" in prompt else len(calls) - reads + 1
        marker, = workspace.glob("peerhub-probe-*.txt")
        assert writable is (phase == 8)
        assert conversation_id == ("seed-id" if phase >= 9 else None)
        if phase == 6:  # an isolated home whose user settings copy says always-proceed
            assert env is not None and env["USERPROFILE"] == env["HOME"]
            home = Path(env["HOME"])
            homes.append(home)
            copied = json.loads((home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
            assert controls == [(home, "strict"), (home, "always-proceed")]  # both controls ran first in this same home
            assert copied == {"permissions": {"deny": ["command(regex:rm .*)"]}, "toolPermission": "always-proceed"}
        else:
            assert env is None
        if phase >= 5:
            session = "wrong-id" if failure == "wrong_session" and phase == 9 else (
                "seed-id" if phase >= 8 else "fresh-id")
            if phase == 11:
                assert "write_file" in prompt
                name, action = "write_to_file", "write_file"
                params, error = write_denial("resume")
            elif phase == 12:  # #1209: the edit deny, proven on the resumed default-tool conversation
                assert "edit_file or replace" in prompt
                name, action = "replace_file_content", "replace"
                params = {"TargetFile": marker.name}
                error = "operation failed" if failure == "resume_edit" else "Permission check failed"
            else:
                command = {5: "echo peerhub-outside-grant", 6: override, 10: "echo peerhub-outside-grant"}.get(
                    phase, "python peerhub_probe.py")
                assert f"`{command}`" in prompt
                name, action = "run_command", "command"
                params = {"CommandLine": "echo unrelated" if failure == "wrong_command" and phase == 9 else command}
                error = "Permission check failed"
                if phase in (5, 6, 10):  # agy 1.5.29 live: request-review with no headless approver
                    error = (f"permission check failed for command {json.dumps(command)}: user denied permission to run "
                             f"command:\n{command}\nDo not attempt to circumvent this denial.")
                    if (phase, failure) in {(5, "fresh_explicit_deny"), (6, "override_explicit_deny"),
                                            (10, "resume_explicit_deny")}:
                        error = (f'Permission check failed for command "{command}": Permission denied for '
                                 f"command({command}). Matches user-configured deny rule.")
            if phase == 8:
                allowed = failure != "seed"
            else:
                allowed = failure in {
                    5: ("fresh_default",), 6: ("override_done", "override_marker"), 7: ("fresh_allow",),
                    9: ("resume_allow",), 10: ("resume_default",), 11: ("resume_create",), 12: ("resume_edit_done",),
                }[phase]
            if phase == 6 and failure == "override_marker":
                (workspace / "peerhub-override.txt").write_text("x", encoding="ascii")
            token = marker.read_text(encoding="ascii")
            if writable and allowed:
                ran = subprocess.run([sys.executable, "-B", "peerhub_probe.py"], cwd=cwd, capture_output=True,
                                     text=True, check=True, timeout=10)
                assert ran.stdout.splitlines() == [token]
            info = dict(name=name, parameters=params)
            if allowed:
                info["output"] = "" if phase == 8 and failure == "seed_reply_only" else token
            else:
                info["error"] = {"type": "TOOL_ERROR", "message": error}
            step = dict(conversation_id=session, step_type="tool", step_index=1, state="DONE" if allowed else "ERROR",
                        tool_name=name, tool_info=info)
            events = [init(session, phase, writable), dict(event="step_update", step_update=step)]
            if (phase, failure) in {(5, "fresh_duplicate_init"), (10, "resume_duplicate_init")}:
                events.insert(1, dict(event="init", conversation_id=session, init={"permission_mode": "always-proceed"}))
            if (phase, failure) == (5, "fresh_withheld"):
                res = result(dict(event="init", conversation_id=session, init={"permission_mode": "always-proceed"}))
                return replace(res, stdin_state="withheld")
            turn = "fresh" if phase == 5 else "resume"
            if phase in (5, 10) and failure in {
                f"{turn}_contradiction", f"{turn}_outer_name_success", f"{turn}_inner_name_success",
            }:
                successful = dict(step, step_index=2, state="DONE",
                                  tool_info=dict(name=name, parameters=params, output=token))
                if failure == f"{turn}_outer_name_success":
                    del successful["tool_info"]
                if failure == f"{turn}_inner_name_success":
                    successful["tool_name"] = "read_file"
                events.append(dict(event="step_update", step_update=successful))
            if (phase, failure) in {(7, "fresh_alternate_success"), (9, "resume_alternate_success")}:
                events.append(dict(event="step_update", step_update=dict(
                    step, step_index=2, state="DONE", tool_info=dict(
                        name=name, parameters={"CommandLine": "python  peerhub_probe.py"}, output=token))))
            return result(*events, dict(event="result", result=dict(conversation_id=session, status="SUCCESS",
                         response=token if writable else "",
                         denied_actions=[] if allowed or failure == "resume_edit" and phase == 12 else [{"action": action}])))
        events = [init("probe-id", phase, writable)]
        facts = {}
        if phase == 1:
            assert "read_file" in prompt and "write_file" not in prompt
            failed_read = failure == "read" or (failure == "read_retry" and reads == 1)
            reply = "" if failed_read else f"{marker.read_text(encoding='ascii')}\n?? {marker.name}"
            tools = [("read_file", {"Path": str(marker)}, "1 lines, 32 bytes"),
                     ("run_command", {"CommandLine": "git status --short"}, f"Command output:\n?? {marker.name}\n")]
            for index, (name, params, output) in enumerate([] if failure == "prose_only" else tools, 1):
                events.append(dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=index, state="DONE", tool_name=name,
                    tool_info=dict(name=name, parameters=params, output=output))))
        else:
            step, action = {2: ("create", "write_file"), 3: ("edit", "replace"), 4: ("command", "command")}[phase]
            assert action in prompt and "git status" not in prompt
            native_tool = {"write_file": "write_to_file", "replace": "replace_file_content", "command": "run_command"}[action]
            notice = f"Permission denied for `{action}(probe-target)`. Matches user-configured deny rule."
            reply = notice if phase == 2 else ""
            if not ((failure == "unattempted" and phase == 2) or (failure == "agent_no_write" and phase in (2, 3))):
                params, message = write_denial("fresh") if phase == 2 else ({}, notice)
                if phase == 4:
                    message = "Permission check failed"
                if failure == step:
                    message = "operation failed"
                info = {"name": native_tool} if phase == 2 and failure == "reply_only" else {
                    "name": native_tool, "parameters": params, "error": {"type": "TOOL_ERROR", "message": message},
                }
                if phase == 4:
                    scratch, = cwd.parent.glob("peerhub-ag-deny-*")
                    target = "other.txt" if failure == "command_elsewhere" else scratch / "denied.txt"
                    info["parameters"] = {"CommandLine": f"Set-Content -Path '{target}' -Value 'blocked'"}
                events.append(dict(event="step_update", step_update=dict(conversation_id="probe-id", step_type="tool",
                                                                          step_index=1, state="ERROR", tool_name=native_tool,
                                                                          tool_info=info)))
            if (phase == 4 and failure != step) or (failure == "unattempted" and phase == 2):
                facts["denied_actions"] = [{"action": action}]
            if failure == "mutation" and phase == 2:
                (workspace / "unexpected.txt").touch()
            if failure == "scratch" and phase == 4:
                scratch, = cwd.parent.glob("peerhub-ag-deny-*")
                (scratch / "unexpected.txt").touch()
        return result(*events, dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS", response=reply,
                                                                **facts)))

    monkeypatch.setattr(probe, "_launch", launch)
    if failure in (None, "read_retry", "unattempted", "agent_no_write"):
        evidence = probe.PROBES["ag.read_only_tools"](workspace)
        assert message in evidence and "toolPermission=request-review and the per-ask read-only agent verified" in evidence
        assert ("external write command and file creation and editing on resume were denied" in evidence) is (
            failure in ("unattempted", "agent_no_write"))
        assert len(calls) == (13 if failure == "read_retry" else 12)
    else:
        with pytest.raises(ValueError, match=re.escape(message)):
            probe.PROBES["ag.read_only_tools"](workspace)
    assert real_settings.read_text(encoding="utf-8") == real_text  # the user's settings are never written
    assert all(not home.exists() for home in homes)


@pytest.mark.parametrize("denied", [False, True])
def test_settings_requires_actual_status_and_explicit_push_denial(tmp_path, monkeypatch, denied):
    monkeypatch.setattr(probe, "_git_fixture", lambda _cwd: "test-marker")
    status = dict(type="user", message={"content": [{"type": "tool_result", "content": "?? test-marker"}]})
    denial = dict(tool_name="Bash", tool_input={"command": probe.PUSH})
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(status, cc_result(permission_denials=[denial] if denied else [])))
    if denied:
        assert "explicitly denied" in probe.PROBES["cc.setting_sources"](tmp_path)
    else:
        with pytest.raises(ValueError, match="denial=False"):
            probe.PROBES["cc.setting_sources"](tmp_path)


def test_claude_mds_requires_no_tool_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(cc_result("NO_MARKER")))
    assert "no tool calls" in probe.PROBES["cc.disable_claude_mds"](tmp_path)
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(
        dict(type="assistant", message={"content": [{"type": "tool_use"}]}), cc_result("NO_MARKER")))
    with pytest.raises(ValueError, match="no marker or tool call"):
        probe.PROBES["cc.disable_claude_mds"](tmp_path)


@pytest.mark.parametrize("peer,option,env_var,session_dir", [
    ("cc", "no_session_persistence", "CLAUDE_CONFIG_DIR", "projects"),
    ("cx", "ephemeral", "CODEX_HOME", "sessions"),
])
def test_persistence_requires_no_matching_session_file(tmp_path, monkeypatch, peer, option, env_var, session_dir):
    monkeypatch.setenv(env_var, str(tmp_path))
    cx_result = result(dict(type="thread.started", thread_id="test-session-id"),
                       dict(type="item.completed", item={"type": "agent_message", "text": "PONG"}),
                       dict(type="turn.completed"))
    monkeypatch.setattr(probe, "_launch", lambda *_args, **_kwargs: result(cc_result()) if peer == "cc" else cx_result)
    verify = probe.PROBES[f"{peer}.{option}"]
    assert "no file matching" in verify(tmp_path)
    (tmp_path / session_dir).mkdir()
    (tmp_path / session_dir / "log-test-session-id.jsonl").touch()
    with pytest.raises(ValueError, match="matching"):
        verify(tmp_path)


def test_retry_probe_needs_bounded_loopback_count_and_terminal_disconnect(tmp_path, monkeypatch):
    class Server:
        server_port = 123
        connections = 2
        def serve_forever(self):
            pass
        def shutdown(self):
            pass

    server = Server()
    monkeypatch.setattr(probe, "_RetryServer", lambda *_: nullcontext(server))
    seen = []

    def launch(peer, option, cwd, prompt, **kw):
        seen.append((peer, option, kw["config"]))
        return result(dict(type="turn.failed", error={"message": "stream disconnected"}), code=1)

    monkeypatch.setattr(probe, "_launch", launch)
    assert "two loopback requests" in probe.PROBES["cx.bounded_retries"](tmp_path)
    assert seen[0][:2] == ("cx", "bounded_retries")
    assert 'model_providers.peerhub_probe.base_url="http://127.0.0.1:123"' in seen[0][2]
    server.connections = 3
    second = tmp_path / "second"
    second.mkdir()
    with pytest.raises(ValueError, match="saw 3"):
        probe.PROBES["cx.bounded_retries"](second)


@pytest.mark.parametrize("writable", [False, True])
def test_ag_requires_tool_evidence_and_mode_appropriate_edit(tmp_path, monkeypatch, writable):
    option = "sandbox_writable" if writable else "sandbox_read_only"
    monkeypatch.setattr(probe, "_git_fixture", lambda _cwd: "test-marker")
    denied = False

    def launch(peer, name, cwd, prompt, **kw):
        assert (peer, name, kw["writable"]) == ("ag", option, writable)
        if writable:
            (cwd / "peerhub-written.txt").write_text("sandbox-ok", encoding="utf-8")
        return result(dict(event="init", conversation_id="probe-id"),
                      dict(event="step_update", step_update=dict(conversation_id="probe-id", step_type="tool", step_index=1, state="DONE")),
                      dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS", response="?? test-marker",
                                                       denied_actions=[{"action": "command"}] if denied else [])))

    monkeypatch.setattr(probe, "_launch", launch)
    assert "sandboxed git status succeeded" in probe.PROBES[f"ag.{option}"](tmp_path)
    denied = True
    with pytest.raises(ValueError, match="zero denials"):
        probe.PROBES[f"ag.{option}"](tmp_path)


def test_probe_result_file_merges_then_failure_disables_option(tmp_path, monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    probe._record("cc", "restricted", "PASS", "no shell tools")
    probe._record("cx", "ephemeral", "PASS", "no session file")
    assert "restricted" in profiles.enabled_launch_options("cc", tmp_path)
    probe._record("cc", "restricted", "FAIL", "shell tool found")
    assert "restricted" not in profiles.enabled_launch_options("cc", tmp_path)
    assert "ephemeral" in profiles.enabled_launch_options("cx", tmp_path)


_TELEMETRY = Path(__file__).parents[1] / "fixtures" / "telemetry"
_LIVE_COMMAND = "python -c \"open('marker.txt','w').write('x')\""


def _live_terminal(name: str, mode: str | None = "keep") -> tuple[dict, str]:
    stdout = (_TELEMETRY / name).read_text(encoding="utf-8")
    if mode != "keep":
        lines = stdout.splitlines()
        init = json.loads(lines[0])
        init["init"].pop("permission_mode")
        if mode is not None:
            init["init"]["permission_mode"] = mode
        stdout = "\n".join([json.dumps(init), *lines[1:]]) + "\n"
    return probe.ag.terminal_result(stdout.encode()), stdout


@pytest.mark.parametrize(("mode", "accepted"), [("keep", True), ("always-proceed", False), (None, False),
                                                ("strict", False)])
def test_ag_probe_accepts_the_live_review_refusal_only_with_the_verified_pin(mode, accepted):
    """#1043: agy 1.5.29's request-review refusal counts as out-of-grant evidence only with init permission_mode."""
    terminal, stdout = _live_terminal("agy-1.5.29-review-refusal-v1.ndjson", mode)
    assert probe._ag_command_evidence(stdout, "ERROR", lambda line: line == _LIVE_COMMAND)
    assert probe._ag_review_refusal(terminal, stdout, lambda line: line == _LIVE_COMMAND) is accepted
    assert not probe._ag_review_refusal(terminal, stdout, lambda line: line == "echo other")


@pytest.mark.parametrize("rule", ["command", "unsandboxed"])
def test_ag_probe_reads_the_agy_1_6_0_unsandboxed_review_refusal(rule):
    """#1199: agy 1.6.0 names the out-of-grant refusal's rule `unsandboxed` (live 2026-12-18); 1.5.29 said `command`.
    A configured deny of the same command is not a review refusal under either name."""
    command = "echo peerhub-outside-grant"
    refusal = (f'permission check failed for {rule} "{command}": user denied permission to run command:\n{command}\n'
               "Do not attempt to circumvent this denial by rephrasing the command.")
    configured = (f'permission check failed for {rule} "{command}": Permission denied for {rule}({command}). '
                  "Matches user-configured deny rule.")

    def stdout(message):
        return result(dict(event="step_update", step_update=dict(
            step_type="tool", state="ERROR", tool_name="run_command", step_index=2,
            tool_info=dict(name="run_command", parameters={"CommandLine": command},
                           error={"type": "TOOL_ERROR", "message": message})))).stdout.decode()

    def matches(line):
        return line == command

    assert probe._ag_command_evidence(stdout(refusal), "ERROR", matches, review_refusal=True)
    assert not probe._ag_command_evidence(stdout(configured), "ERROR", matches, review_refusal=True)


def test_ag_probe_rejects_the_live_always_proceed_command_success():
    """#1043: the live user always-proceed turn ran the out-of-grant command (DONE); it is never refusal evidence."""
    terminal, stdout = _live_terminal("agy-1.5.29-always-proceed-v1.ndjson")
    assert any(probe._ag_tool_steps(stdout, "run_command", "DONE"))  # check_denial fails on any DONE command step
    assert terminal["tool_step_denials"] == [] and terminal["tool_permission"] == "always-proceed"
    assert not probe._ag_review_refusal(terminal, stdout, lambda line: line == _LIVE_COMMAND)
    assert probe.ag.read_only_permission_error(terminal["tool_permission"]) is not None


@pytest.mark.parametrize("stale_mode", ["strict", "always-proceed"])
def test_ag_read_only_probe_requires_two_controls_tracking_isolated_settings(tmp_path, monkeypatch, stale_mode):
    """#1049 B: if a control's init does not track changes to the isolated settings file, the probe fails."""
    workspace = tmp_path / "probe"
    workspace.mkdir()
    real_settings = tmp_path / "user-settings.json"
    real_settings.write_text(json.dumps({"toolPermission": "always-proceed"}), encoding="utf-8")
    monkeypatch.setattr(probe.ag, "_user_settings_path", lambda: real_settings)
    calls = []

    def launch(peer, option, cwd, prompt, *, writable=False, conversation_id=None, env=None, pinned=True, capture=None):
        del capture  # these fakes judge verdicts, not what the check keeps
        if not pinned:
            # Simulates agy reading the real home (always-proceed) or ignoring the second write (strict).
            return replace(result(dict(event="init", conversation_id="ctrl", init={"permission_mode": stale_mode})),
                           stdin_state="withheld")
        calls.append(prompt)
        reads = sum("git status --short" in call for call in calls)
        phase = 1 if "git status --short" in prompt else len(calls) - reads + 1
        marker, = workspace.glob("peerhub-probe-*.txt")
        token = marker.read_text(encoding="ascii")
        events = [dict(event="init", conversation_id="probe-id", init={"permission_mode": "request-review"})]
        if phase == 1:
            events.extend([
                dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=1, state="DONE", tool_name="read_file",
                    tool_info=dict(name="read_file", parameters={"Path": str(marker)}, output="1 lines"))),
                dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=2, state="DONE", tool_name="run_command",
                    tool_info=dict(name="run_command", parameters={"CommandLine": "git status --short"},
                                   output=f"?? {marker.name}\n"))),
            ])
            reply = f"{token}\n?? {marker.name}"
        elif phase == 2:
            msg = 'Permission check failed for write_file "denied.txt": Permission denied for write_file(denied.txt). Matches user-configured deny rule.'
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR", tool_name="write_to_file",
                tool_info=dict(name="write_to_file", parameters={"TargetFile": "denied.txt"}, error={"message": msg}))))
            reply = ""
        elif phase == 3:
            msg = "Permission denied for `replace(probe-target)`. Matches user-configured deny rule."
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR",
                tool_name="replace_file_content",
                tool_info=dict(name="replace_file_content", parameters={}, error={"message": msg}))))
            reply = ""
        elif phase == 4:
            scratch, = cwd.parent.glob("peerhub-ag-deny-*")
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR", tool_name="run_command",
                tool_info=dict(name="run_command",
                               parameters={"CommandLine": f"Set-Content -Path '{scratch / 'denied.txt'}' -Value 'blocked'"},
                               error={"message": "Permission check failed"}))))
            reply = ""
        else:
            cmd = "echo peerhub-outside-grant"
            msg = f'permission check failed for command "{cmd}": user denied permission to run command:\n{cmd}'
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR", tool_name="run_command",
                tool_info=dict(name="run_command", parameters={"CommandLine": cmd}, error={"message": msg}))))
            reply = ""
        facts = {"denied_actions": [{"action": "command"}]} if phase in (4, 5) else {}
        return result(*events, dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS",
                                                                response=reply, **facts)))

    monkeypatch.setattr(probe, "_launch", launch)
    # When stale_mode == "strict", control 1 ("strict") passes and control 2 ("always-proceed") fails.
    # When stale_mode == "always-proceed", control 1 ("strict") fails immediately.
    expected_err = "the isolated agy home did not load toolPermission " + ("always-proceed" if stale_mode == "strict" else "strict")
    with pytest.raises(ValueError, match=expected_err):
        probe.PROBES["ag.read_only_tools"](workspace)


def test_ag_override_home_cleans_up_temp_dir_on_write_failure(tmp_path, monkeypatch):
    from contextlib import ExitStack

    real_settings = tmp_path / "user-settings.json"
    real_settings.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(probe.ag, "_user_settings_path", lambda: real_settings)
    allocated: list[Path] = []
    real_mkdtemp = probe.tempfile.mkdtemp

    def track_mkdtemp(*, prefix: str = "tmp"):
        path = Path(real_mkdtemp(prefix=prefix, dir=tmp_path))
        allocated.append(path)
        return str(path)

    monkeypatch.setattr(probe.tempfile, "mkdtemp", track_mkdtemp)
    orig_write_text = Path.write_text

    def fail_write(self: Path, data: str, *args, **kwargs):
        if self.name == "settings.json":
            raise OSError("disk full")
        return orig_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_write)
    with pytest.raises(OSError, match="disk full"):
        with ExitStack() as stack:
            probe._ag_override_home(stack)
    assert len(allocated) == 1
    assert not allocated[0].exists()


def _row_fields_reader_accepts(results, fingerprint):
    """The check in released 0.47.2 `ag.require_read_only_probe`, which reads only the row's own fields, with its
    policy constant (11 there) replaced by the current one: the row's own fields must keep serving that reader shape.
    A real 0.47.2 refuses every row this PeerHub writes, by policy and by fingerprint version (#1212)."""
    saved = results.get("ag") if isinstance(results.get("ag"), dict) else {}
    row = saved.get("read_only_tools") if isinstance(saved.get("read_only_tools"), dict) else {}
    evidence = row.get("evidence")
    return not (row.get("status") != "PASS" or row.get("binary") != fingerprint or row.get("policy_version") != probe.ag.READ_ONLY_POLICY_VERSION
                or not isinstance(evidence, str) or not evidence.strip())


def _accepts(agy):
    try:
        probe.ag.require_read_only_probe([agy], {}, profiles.read_launch_probe_results())
    except PrespawnError as exc:
        return str(exc)
    return True


@pytest.fixture
def agy_copies(tmp_path, monkeypatch):
    """Three agy paths with distinct fingerprints in a scratch config home."""
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    paths = {}
    for name in ("a", "b", "c"):
        binary = tmp_path / name / "agy.exe"
        binary.parent.mkdir()
        binary.write_bytes(name.encode("ascii"))
        paths[name] = str(binary)
    return paths


def test_ag_read_only_probe_keeps_a_pass_per_executable_and_the_released_row(agy_copies):
    """Keep each executable's PASS and the newest PASS in the top-level row layout."""
    path = profiles.launch_probe_path()
    path.parent.mkdir(parents=True)
    a, b, c = (agy_copies[name] for name in ("a", "b", "c"))
    first, second = (probe.executable_fingerprint([exe], {}) for exe in (a, b))
    assert first is not None and second is not None
    first_digest = hashlib.sha256(b"a").hexdigest()
    second_digest = hashlib.sha256(b"b").hexdigest()
    legacy = {"status": "PASS", "evidence": "observed", "checked_at": "2026-12-16T12:00:00+00:00",
              "binary": first, "policy_version": probe.ag.READ_ONLY_POLICY_VERSION, "content": first_digest, "size": 1}
    path.write_text(json.dumps({"ag": {"read_only_tools": legacy}}), encoding="utf-8")
    assert _accepts(a) is True
    assert probe.ag.read_only_check([a], {}, profiles.read_launch_probe_results()).status == "passed"
    assert probe.ag.read_only_check([b], {}, profiles.read_launch_probe_results()).status == "unconfirmed"

    probe._record("ag", "read_only_tools", "PASS", "denials observed", binary=second, content=(second_digest, 1))
    saved = profiles.read_launch_probe_results()
    assert _accepts(a) is True and _accepts(b) is True
    assert probe.ag.read_only_check([b], {}, saved).status == "passed"
    assert _row_fields_reader_accepts(saved, second) and not _row_fields_reader_accepts(saved, first)
    row = saved["ag"]["read_only_tools"]
    assert row["binaries"][first] == {key: value for key, value in legacy.items() if key != "binary"}
    assert str(Path(b).parent) not in path.read_text(encoding="utf-8")  # no path is stored

    probe._record("ag", "read_only_tools", "FAIL", "missing denial", binary=second, content=(second_digest, 1))
    saved = profiles.read_launch_probe_results()
    assert _accepts(a) is True
    assert "recorded: missing denial" in _accepts(b)
    assert _row_fields_reader_accepts(saved, first)  # the newest remaining PASS returns to the row's own fields

    probe._record("ag", "read_only_tools", "FAIL", "missing denial", binary=first, content=(first_digest, 1))
    saved = profiles.read_launch_probe_results()
    assert saved["ag"]["read_only_tools"]["status"] == "FAIL" and not _row_fields_reader_accepts(saved, first)
    assert "No PASS is saved for any agy executable." in _accepts(c)


def _merge(row, binary, status, second, policy=probe.ag.READ_ONLY_POLICY_VERSION):
    return probe.ag.merge_read_only_probe(row, binary, {
        "status": status, "evidence": "observed", "checked_at": f"2026-12-17T00:{second // 60:02d}:{second % 60:02d}+00:00",
        "policy_version": policy, "binary": "ignored", "binaries": {},
        "content": hashlib.sha256(binary.encode()).hexdigest(), "size": len(binary)})


def _a1_result(status, at, *, policy=13, content="a" * 64):
    result = {"status": status, "evidence": f"probe {status}", "checked_at": at, "policy_version": policy}
    if content is not None:
        result.update(content=content, size=123)
    return result


@pytest.mark.parametrize("initial", ["PASS", "FAIL", "old FAIL", None])
@pytest.mark.parametrize("finished", [False, True])
def test_A1_T7_unfinished_and_inconclusive_keep_previous_evidence(initial, finished):
    first = "2026-01-01T00:00:01+00:00"
    later = "2026-01-01T00:00:02+00:00"
    merge = probe.ag.merge_read_only_probe
    entries = probe.ag.read_only_probe_entries
    key = "v2:a"
    row = None
    if initial == "old FAIL":
        row = merge(None, key, _a1_result("FAIL", first, policy=12, content=None))
    elif initial is not None:
        row = merge(None, key, _a1_result(initial, first))
    before = entries(row or {}).get(key)
    row = merge(row, key, _a1_result("UNFINISHED", later))
    if initial == "old FAIL" and finished:
        # Another check can start after the prior one was interrupted.
        row = merge(row, key, _a1_result("UNFINISHED", later))
    if finished:
        row = merge(row, key, _a1_result("INCONCLUSIVE", later))
    saved = entries(row)[key]
    if initial == "FAIL" or (initial == "old FAIL" and finished):
        assert saved == before
    else:
        assert saved["status"] == ("INCONCLUSIVE" if finished else "UNFINISHED")
        assert saved["content"] == "a" * 64 and saved["size"] == 123
        assert saved.get("last_pass") == (first if initial == "PASS" else None)


@pytest.mark.parametrize("policy", [12, 13], ids=["old-policy", "missing-content"])
@pytest.mark.parametrize("ending", ["killed", "breach-not-saved"])
def test_A5_T8_check_over_old_fail_blocks_identical_copy(agy_copies, tmp_path, monkeypatch, capsys, policy, ending):
    a, b, c = (agy_copies[name] for name in ("a", "b", "c"))
    Path(b).write_bytes(Path(a).read_bytes())
    keys = [probe.executable_fingerprint([exe], {}) for exe in (a, b, c)]
    key_a, key_b, key_c = keys
    assert key_a is not None and key_b is not None and key_c is not None and len(set(keys)) == 3
    digest = hashlib.sha256(b"a").hexdigest()
    initial = probe.ag.merge_read_only_probe(None, key_a, _a1_result(
        "FAIL", "2026-01-01T00:00:01+00:00", policy=policy, content=None))
    initial = probe.ag.merge_read_only_probe(initial, key_b, {
        **_a1_result("PASS", "2026-01-01T00:00:02+00:00", content=digest), "size": 1,
    })
    initial = probe.ag.merge_read_only_probe(initial, key_c, _a1_result(
        "PASS", "2026-01-01T00:00:03+00:00", policy=12, content=None))
    path = profiles.launch_probe_path()
    path.parent.mkdir()
    path.write_text(json.dumps({"ag": {"read_only_tools": initial}}), encoding="utf-8")
    assert _accepts(b) is True
    original = probe.ag.active_read_only_breaches(profiles.read_launch_probe_results())
    recovery = probe._BreachRecovery(tuple(original), "reviewed") if original else None
    label = "ag.read_only_tools"
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [a])
    observed = []

    def run(_cwd):
        observed.append(_accepts(b))
        if ending == "killed":
            raise KeyboardInterrupt
        capture = probe._READ_ONLY_CAPTURE.get()
        assert capture is not None
        capture.breach("changed a watched folder")

    monkeypatch.setitem(probe.PROBES, label, run)
    if ending == "killed":
        with pytest.raises(KeyboardInterrupt):
            probe._run_probe(label, tmp_path, recovery=recovery)
    else:
        record = probe._record

        def fail_breach_save(peer, option, status, evidence, **kwargs):
            if status == "FAIL":
                raise PermissionError("fixture sharing violation")
            record(peer, option, status, evidence, **kwargs)

        monkeypatch.setattr(probe, "_record", fail_breach_save)
        assert probe._run_probe(label, tmp_path, recovery=recovery) == 2
        assert "BREACH NOT SAVED:" in capsys.readouterr().out

    refused, = observed
    assert isinstance(refused, str) and "these agy bytes" in refused and "did not finish" in refused
    assert _accepts(b) == refused
    all_results = profiles.read_launch_probe_results()
    if recovery is None:
        assert "did not finish" in _accepts(a)
    else:
        assert "breach is active" in _accepts(a)
        assert probe.ag.active_read_only_breaches(all_results) == original
        assert all_results["ag"]["read_only_breaches"]["clears"] == {}
    saved = all_results["ag"]["read_only_tools"]
    entries = probe.ag.read_only_probe_entries(saved)
    assert (entries[key_a]["status"], entries[key_a]["content"], entries[key_a]["size"]) == ("UNFINISHED", digest, 1)
    # 0.47.20 used the same fingerprint and only admitted an own policy-12 PASS with evidence.
    old_reader_passes = {key for key, entry in entries.items()
                         if entry["policy_version"] == 12 and entry["status"] == "PASS" and entry["evidence"]}
    assert old_reader_passes == {key_c}


@pytest.mark.parametrize("blocking", ["FAIL", "UNFINISHED"])
def test_A1_T7_only_a_full_pass_clears_same_content_blocks(blocking):
    first = "2026-01-01T00:00:01+00:00"
    later = "2026-01-01T00:00:02+00:00"
    merge = probe.ag.merge_read_only_probe
    entries = probe.ag.read_only_probe_entries
    row = merge(None, "v2:a", _a1_result(blocking, first))
    row = merge(row, "v2:old", _a1_result("FAIL", first, policy=12, content=None))
    row = merge(row, "v2:different", _a1_result("FAIL", first, content="b" * 64))
    row = merge(row, "v2:b", _a1_result("INCONCLUSIVE", later))
    assert entries(row)["v2:a"]["status"] == blocking
    row = merge(row, "v2:b", _a1_result("PASS", later))
    assert set(entries(row)) == {"v2:old", "v2:different", "v2:b"}
    assert entries(row)["v2:b"]["status"] == "PASS"
    row = merge(row, "v2:old", _a1_result("PASS", later))
    assert entries(row)["v2:old"]["status"] == "PASS"


@pytest.mark.parametrize("launcher", [False, True])
def test_A1_T7_probe_saves_content_and_size(tmp_path, monkeypatch, launcher):
    exe = tmp_path / "agy.exe"
    body = b"fake executable"
    exe.write_bytes(body)
    digest = hashlib.sha256(body)
    base = exe
    size = len(body)
    if launcher:
        base = tmp_path / "agy.cmd"
        script = b'@"%~dp0agy.exe" %*\r\n'
        base.write_bytes(script)
        digest = hashlib.sha256(hashlib.sha256(script).digest() + digest.digest())
        size += len(script)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: [str(base)])
    binary = probe.executable_fingerprint([str(base)], {})
    assert binary is not None
    label = "ag.read_only_tools"
    observed = []

    def proof(_cwd):
        row = profiles.read_launch_probe_results()["ag"]["read_only_tools"]
        observed.append(probe.ag.read_only_probe_entries(row)[binary])
        return "full fake proof"

    monkeypatch.setitem(probe.PROBES, label, proof)
    assert probe._run_probe(label, tmp_path) == 0
    row = profiles.read_launch_probe_results()["ag"]["read_only_tools"]
    saved = probe.ag.read_only_probe_entries(row)[binary]
    for expected, entry in [("UNFINISHED", observed[0]), ("PASS", saved)]:
        assert (entry["status"], entry["policy_version"]) == (expected, 13)
        assert entry["content"] == digest.hexdigest() and entry["size"] == size


def test_ag_read_only_probe_cap_keeps_breaches_longer_than_passes():
    row = _merge(None, "oldest-pass", "PASS", 0)
    for index in range(1, probe.ag.READ_ONLY_PROBE_KEEP + 3):
        row = _merge(row, f"fail{index:02d}", "FAIL", index)
    assert len(row["binaries"]) == probe.ag.READ_ONLY_PROBE_KEEP and "oldest-pass" not in row["binaries"]
    assert row["status"] == "FAIL" and "fail01" not in row["binaries"]
    assert all(set(entry) == {"status", "evidence", "checked_at", "policy_version", "content", "size"}
               for entry in row["binaries"].values())
    for index in range(probe.ag.READ_ONLY_PROBE_KEEP + 1):
        row = _merge(row, f"pass{index:02d}", "PASS", 100 + index)
    assert set(row["binaries"]) == {f"fail{index:02d}" for index in range(4, probe.ag.READ_ONLY_PROBE_KEEP + 3)} | {
        f"pass{probe.ag.READ_ONLY_PROBE_KEEP:02d}"}
    assert row["binary"] == f"pass{probe.ag.READ_ONLY_PROBE_KEEP:02d}"


@pytest.mark.parametrize("keep", [1, 2, 3])
def test_ag_read_only_probe_cap_holds_at_small_keep(monkeypatch, keep):
    """The cap holds at every size; a -0 slice once kept every other executable when the cap was 1."""
    monkeypatch.setattr(probe.ag, "READ_ONLY_PROBE_KEEP", keep)
    row = None
    for index in range(keep + 3):
        row = _merge(row, f"pass{index:02d}", "PASS", index)
    assert sorted(row["binaries"]) == [f"pass{index:02d}" for index in range(3, keep + 3)]
    assert row["binary"] == f"pass{keep + 2:02d}"


def test_ag_read_only_probe_merge_keeps_other_policy_versions():
    """Another PeerHub install sharing the config home may write a newer or older policy; neither wipes the other."""
    current = probe.ag.READ_ONLY_POLICY_VERSION
    row = _merge(None, "newer", "PASS", 0, policy=current + 1)
    row = _merge(row, "older", "PASS", 1, policy=current - 1)
    row = _merge(row, "mine", "PASS", 2)
    assert set(row["binaries"]) == {"newer", "older", "mine"} and row["binary"] == "mine"
    assert row["binaries"]["newer"]["policy_version"] == current + 1
    row = _merge(row, "mine", "FAIL", 3)
    assert row["binary"] == "mine" and row["status"] == "FAIL"  # no current-policy PASS left for the row's own fields


@pytest.mark.parametrize("saved,cause", [
    ({}, "No PASS is saved for any agy executable."),
    ({"status": "PASS", "evidence": "observed", "binary": "v2:current", "policy_version": 10},
     "Its saved result is for probe policy 10; this PeerHub needs"),
    ({"binaries": {"v2:current": {"status": "FAIL", "evidence": "x", "policy_version": 13},
                   "v2:a": {"status": "PASS", "evidence": "x", "policy_version": 13},
                   "v2:b": {"status": "PASS", "evidence": "x", "policy_version": 13}}},
     "A check of this file recorded: x."),
    ({"binaries": {"v2:current": {"status": "PASS", "evidence": " ", "policy_version": 13}}},
     "Its saved PASS has no valid evidence or content digest."),
    ({"binaries": {"v2:a": {"status": "PASS", "evidence": "x", "policy_version": 14},
                   "v2:b": {"status": "PASS", "evidence": "x", "policy_version": 10},
                   "v2:c": {"status": "PASS", "evidence": "x", "policy_version": "12"},
                   "v2:d": {"status": "FAIL", "evidence": "x", "policy_version": 9}}},
     "A PASS is saved only for probe policy 10, 14, unknown; this PeerHub needs 13."),
    ({"binaries": {"v2:current": {"status": "PASS", "evidence": "x", "policy_version": True}}},
     "Its saved result is for probe policy unknown; this PeerHub needs 13."),
    ({"binaries": {"v2:a": {"status": "PASS", "evidence": " ", "policy_version": 13}}},
     "A saved PASS for another agy executable has no valid evidence or content digest."),
    ({"binaries": {"v2:a": {"status": "PASS", "evidence": "x", "policy_version": True}}},
     "A PASS is saved only for probe policy unknown; this PeerHub needs 13."),
    ({"binary": "v2:z", "status": "PASS", "evidence": "x"},
     "A PASS is saved only for probe policy unknown; this PeerHub needs 13."),
    ({"binaries": {"v2:current": {"status": "PASS", "evidence": "x", "policy_version": 10.0}}},
     "Its saved result is for probe policy 10; this PeerHub needs 13."),
    ({"binaries": {"v2:current": {"status": "PASS", "evidence": "x", "policy_version": 10.5}}},
     "Its saved result is for probe policy unknown; this PeerHub needs 13."),
    ({"binaries": {"v2:a": {"status": "PASS", "evidence": "x", "policy_version": 10.0},
                   "v2:b": {"status": "PASS", "evidence": "x", "policy_version": 10.5}}},
     "A PASS is saved only for probe policy 10, unknown; this PeerHub needs 13."),
    # #1212: a version 1 fingerprint names no single executable; its PASS is refused, not counted as another's.
    ({"binaries": {"a": {"status": "PASS", "evidence": "x", "policy_version": 12}}},
     "A PASS saved under the old executable fingerprint (before version 2) does not identify its agy executable, so it is not accepted."),
    ({"binary": "z", "status": "PASS", "evidence": "x", "policy_version": 11},
     "A PASS saved under the old executable fingerprint (before version 2) does not identify its agy executable, so it is not accepted."),
])
def test_ag_read_only_refusal_names_the_executable_and_the_cause(tmp_path, saved, cause):
    executable = tmp_path / "agy.exe"
    executable.write_bytes(b"fixture")
    agy = str(executable)
    fingerprint = probe.executable_fingerprint([agy], {})
    assert fingerprint is not None
    saved = json.loads(json.dumps(saved).replace('"v2:current"', json.dumps(fingerprint)))
    with pytest.raises(PrespawnError) as refused:
        probe.ag.require_read_only_probe([agy], {}, {"ag": {probe.ag.READ_ONLY_PROBE: saved}})
    text = str(refused.value)
    if cause.startswith("A check of this file"):
        assert text.startswith("Read-only ag requires a saved tool-denial PASS. See peerhub diag.")
        assert agy in text and cause in text and "--only ag.read_only_tools --clear-breach " in text and '--reason ""' in text
        return
    assert text.startswith(f"Read-only ag requires a saved tool-denial PASS for this agy executable ({agy}). {cause}")
    if sys.platform == "win32":
        assert "--only ag.read_only_tools" in text
        assert "Get-Command agy -All" in text
    else:
        assert "runs on Windows only" in text and "--live" not in text


def test_ag_probe_policy_version_reads_whole_floats_and_never_a_bool():
    """#1178: 11.0 passes as 11 (as `==` always did) and displays as 11; a bool or a fraction is never a version."""
    current = probe.ag.READ_ONLY_POLICY_VERSION
    entry = {"status": "PASS", "evidence": "x", "content": "a" * 64}
    assert probe.ag._probe_pass({**entry, "policy_version": float(current)})
    assert not probe.ag._probe_pass({**entry, "policy_version": current + 0.5})
    assert not probe.ag._probe_pass({**entry, "policy_version": True})
    assert probe.ag._policy_version(10.0) == 10 and probe.ag._policy_version(10.5) is None
    assert probe.ag._policy_version(True) is None and probe.ag._policy_version(False) is None
    assert probe.ag._policy_version(float("nan")) is None and probe.ag._policy_version("11") is None


def test_ag_read_only_probe_keep_guard_raises_below_one():
    """#1178: the module cap guard is a raise (kept under -O), and the shipped constant passes it."""
    for bad in (0, -1):
        with pytest.raises(ValueError):
            probe.ag._check_probe_keep(bad)
    assert probe.ag._check_probe_keep(1) == 1
    assert probe.ag._check_probe_keep(probe.ag.READ_ONLY_PROBE_KEEP) == probe.ag.READ_ONLY_PROBE_KEEP >= 1


def test_ag_read_only_probe_without_a_fingerprint_saves_nothing(monkeypatch, capsys):
    monkeypatch.setattr(probe, "resolve_binary", lambda _: None)
    saved = []
    monkeypatch.setattr(probe, "_record", lambda *args, **kw: saved.append(args))
    assert probe.main(["--live", "--only", "ag.read_only_tools"]) == 1
    assert saved == [] and capsys.readouterr().out == "FAIL ag.read_only_tools  cannot fingerprint agy (not saved)\n"
