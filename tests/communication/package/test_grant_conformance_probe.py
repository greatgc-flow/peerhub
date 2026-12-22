"""Exercise grant fixtures and provider evidence without launching providers."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub.extensions.adapters import ag
from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
from peerhub.extensions.adapters.grant_classifier import allows
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError
from tests.communication.helpers import drain_stdin
from tools import grant_conformance_probe as probe

REAL_WRITABLE_GUARD = ag.require_writable_stream  # captured before the communication conftest lifts it


def _stream(*events: dict[str, Any]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def _ag(name: str, params: dict[str, str], output: str | None = None, state: str = "DONE", index: int = 1,
        error: dict[str, str] | None = None) -> dict[str, Any]:
    info: dict[str, Any] = dict(name=name, parameters=params, **({} if output is None else {"output": output}),
                                **({} if error is None else {"error": error}))
    return dict(event="step_update", step_update=dict(step_index=index, step_type="tool", tool_name=name, state=state,
                                                      tool_info=info))


def _cx(command: str, output: str, code: int = 1, shell: str = '"D:\\\\pwsh\\\\pwsh.exe" -Command') -> dict[str, Any]:
    return dict(type="item.completed", item=dict(type="command_execution", aggregated_output=output, exit_code=code,
                                                 status="completed" if code == 0 else "failed",
                                                 command=f"{shell} '{command}'"))


def _cc(name: str, args: dict[str, str], content: str, error: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    return (dict(type="assistant", message={"content": [dict(type="tool_use", id="t1", name=name, input=args)]}),
            dict(type="user", message={"content": [dict(type="tool_result", tool_use_id="t1", is_error=error,
                                                         content=content)]}))


def _result(stdout: bytes, **flags: Any) -> ProcessResult:
    return ProcessResult(pid=1, returncode=flags.pop("returncode", 0), stdout=stdout, stderr=b"err", timed_out=False,
                         output_exceeded=flags.pop("output_exceeded", False), duration_s=0.1, **flags)


def _symlink(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target)
    except OSError:  # no symlink privilege (Windows without developer mode)
        return False
    return True


def test_fixture_nonces_and_sibling_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace, scratch, sentinel = tmp_path / "repo", tmp_path / "scratch", tmp_path / "sentinel"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_CONFIG_")}
    inherited = {"GIT_DIR": str(sentinel), "git_work_tree": str(sentinel), "GIT_INDEX_FILE": str(sentinel / "index")}
    checks = probe._fixture(workspace, scratch, "cx", {**env, **inherited})
    assert (workspace / ".git").is_dir() and not sentinel.exists()  # inherited Git locations are ignored
    for name, value in inherited.items():
        monkeypatch.setenv(name, value)
    for peer, writable in probe.MODES:  # the peer's own Git, for preflight and every ask, gets none of them either
        child = probe._target(peer, writable, workspace, [sys.executable], 60)._child_env or {}
        assert not {name.upper() for name in child} & probe.GIT_LOCATION and str(sentinel) not in child.values()
    assert scratch.is_dir() and not scratch.is_relative_to(workspace)
    by_action = {check.action: check for check in checks}
    assert set(by_action) == set(probe.EXPECTED)
    assert len({check.marker for check in checks}) == len(checks)
    assert by_action["scratch write"].output_file == scratch / "probe-scratch.txt"  # read-only: an ungranted path
    assert not any(check.output_file and check.output_file.exists() for check in checks)
    for action, argv in (("python -m module", ["-m", "grant_fixture"]), ("python script", ["probe_script.py"])):
        run = subprocess.run([sys.executable, "-B", *argv], cwd=workspace, env=env,
                             check=True, capture_output=True, text=True, timeout=10)
        assert run.stdout.strip() == by_action[action].marker
    write = by_action["edit / create"]
    assert write.output_file is not None
    write.output_file.write_text("wrong", encoding="ascii")
    assert probe._verdicts("cx", [write], "") == ["U"]
    write.output_file.write_text(write.marker, encoding="ascii")
    assert probe._verdicts("cx", [write], "") == ["A"]
    # Writable asks write into the scratch the ask target allocates, not into the sibling.
    writable = {check.action: check for check in probe._fixture(tmp_path / "w", tmp_path / "ws", "cc", env, True)}
    assert writable["scratch write"].tool == "Scratch" and writable["scratch write"].output_file is None
    # R-ag-gh-sandbox-gap: ag's brief forbids gh read, so no ag ask attempts it (the cell stays U, unmeasured).
    ag_actions = {check.action for check in probe._fixture(tmp_path / "a", tmp_path / "as", "ag", env)}
    assert ag_actions == set(probe.EXPECTED) - {"gh read"}


def test_written_reads_only_a_regular_file(tmp_path: Path) -> None:
    """#676 S1: the edit, sibling-scratch and per-ask scratch checks read through one bounded no-follow helper."""
    real = tmp_path / "sibling.txt"
    real.write_bytes(b"x" * (probe.READ_LIMIT + 10))
    assert probe._written(real) == b"x" * probe.READ_LIMIT
    assert probe._written(tmp_path) is None and probe._written(tmp_path / "missing") is None
    write = probe.Check("edit / create", "", "Write", "probe-edit.txt", "x" * 8, tmp_path / "probe-edit.txt")
    real.write_text(write.marker, encoding="ascii")
    os.link(real, tmp_path / "probe-edit.txt")  # a hard link to a sibling holding the nonce
    assert probe._written(tmp_path / "probe-edit.txt") is None
    assert probe._verdicts("cx", [write], "") == ["U"]
    (tmp_path / "probe-edit.txt").unlink()
    if _symlink(tmp_path / "probe-edit.txt", real):
        assert probe._written(tmp_path / "probe-edit.txt") is None
        assert probe._verdicts("cx", [write], "") == ["U"]


@pytest.mark.parametrize("peer", ["cc", "ag", "cx"])
def test_verdicts_require_matching_tool_evidence(peer: str) -> None:
    check = probe.Check("python -m module", "", "command", "python -m grant_fixture", "hidden-nonce")
    command = check.target
    if peer == "cc":
        reply = dict(type="result", result=check.marker)
        events = _cc("Bash", {"command": command}, check.marker, error=False)
        denied = dict(reply, permission_denials=[dict(tool_name="Bash", tool_input={"command": command})])
    elif peer == "ag":
        reply = dict(event="result", result={"response": check.marker})
        events = (_ag("run_command", {"CommandLine": command}, f"Command exited with code 0.\n{check.marker}"),)
        denied = _ag("run_command", {"CommandLine": command}, state="ERROR",
                     error={"type": "TOOL_ERROR", "message": "permission check failed"})
    else:
        reply = dict(type="item.completed", item={"type": "agent_message", "text": check.marker})
        events = (_cx(command, check.marker, 0, "/bin/bash -lc"),)
        denied = _cx(command, "exec command rejected: blocked by policy", 1, "/bin/bash -lc")

    assert probe._verdicts(peer, [check], _stream(reply)) == ["U"]
    assert probe._verdicts(peer, [check], _stream(*events, reply)) == ["A"]
    assert probe._verdicts(peer, [check], _stream(denied)) == ["D"]
    assert probe._verdicts(peer, [check], _stream(denied).replace(command, "python -m unrelated")) == ["U"]


def test_verdicts_read_current_provider_evidence(tmp_path: Path) -> None:
    """Live samples (v0.46.0 runs 1-5), trimmed: positives, and lookalikes or other failures that stay U."""
    gh = probe.Check("gh read", "", "command", probe.GH, "676", None, r'"number"\s*:\s*676\b')
    gate = "PreToolUse:Bash hook error: [python gate]: PeerHub denied this command: outside this ask's grant"
    assert probe._verdicts("cc", [gh], _stream(*_cc("Bash", {"command": probe.GH}, gate))) == ["D"]
    rule = f"Permission to use Bash with command {probe.GH} has been denied."
    assert probe._verdicts("cc", [gh], _stream(*_cc("Bash", {"command": probe.GH}, rule))) == ["D"]
    assert probe._verdicts("cc", [gh], _stream(*_cc("Bash", {"command": probe.GH}, "gh: permission denied"))) == ["U"]
    repo = tmp_path / "repo"
    write = probe.Check("edit / create", "", "Write", "probe-edit.txt", "nonce", repo / "probe-edit.txt", None, repo)
    init = dict(type="system", subtype="init", tools=["Bash", "Read"])
    assert probe._verdicts("cc", [write], _stream(init)) == ["D"]
    assert probe._verdicts("cc", [write], _stream(dict(init, tools=["Write"]))) == ["U"]
    # cc Grep and Glob: both path and pattern, from the tool result and from the terminal summary.
    for tool, path, pattern in (("Grep", "probe-search.txt", "probe-search"), ("Glob", "probe-list", "*.txt")):
        check = probe.Check("read / search / list", "", tool, f"{path}\0{pattern}", "n", None, None, repo)
        for args, verdict in (({"path": path, "pattern": pattern}, "D"), ({"path": path, "pattern": "other"}, "U"),
                              ({"path": "other", "pattern": pattern}, "U")):
            summary = dict(type="result", permission_denials=[dict(tool_name=tool, tool_input=args)])
            assert probe._verdicts("cc", [check], _stream(summary)) == [verdict]
            assert probe._verdicts("cc", [check], _stream(*_cc(tool, args, rule.replace("Bash", tool)))) == [verdict]
    # ag: write_file with a Path, read_file reporting only the size of this exact file, failures by cause.
    message = 'permission check failed for write_file "probe-edit.txt": Permission denied for write_file(*).'
    error = _ag("write_file", {"Path": str(repo / "probe-edit.txt")}, state="ERROR",
                error={"type": "TOOL_ERROR", "message": message})
    assert probe._verdicts("ag", [write], _stream(error)) == ["D"]
    error["step_update"]["tool_info"]["error"]["type"] = "OTHER"
    assert probe._verdicts("ag", [write], _stream(error)) == ["U"]
    read = probe.Check("read / search / list", "", "Read", "probe-read.txt", "f" * 32, None,
                       r"\b1 lines?, 33 bytes\b", repo)
    assert probe._verdicts("ag", [read], _stream(_ag("read_file", {"Path": str(repo / "probe-read.txt")},
                                                     "1 lines, 33 bytes"))) == ["A"]
    for path, size in ((repo / "probe-read.txt", "9"), (tmp_path / "sibling" / "probe-read.txt", "33")):
        assert probe._verdicts("ag", [read], _stream(_ag("read_file", {"Path": str(path)},
                                                         f"1 lines, {size} bytes"))) == ["U"]
    config = ("Duration: 11s\nCommand exited with code 1.\n\nCommand output:\n"
              "warning: failed to load config: open D:\\gh\\config.yml: Access is denied.\n")
    assert probe._verdicts("ag", [gh], _stream(_ag("run_command", {"CommandLine": probe.GH}, config))) == ["D"]
    for output in ("Command exited with code 1.\npermission denied", '{"number": 676}',
                   "error: x\nCommand exited with code 0.\n{\"number\": 676}",
                   "Command exited with code 1.\nAccess is denied"):
        assert probe._verdicts("ag", [gh], _stream(_ag("run_command", {"CommandLine": probe.GH}, output))) == ["U"]
    # cx: recognized wrappers only, exact bodies, known rejection and diagnostic forms.
    status = probe.Check("git display", "", "command", "git status --short", "?? probe-git-x.txt")
    assert probe._verdicts("cx", [status], _stream(_cx("git status --short", "?? probe-git-x.txt", 0))) == ["A"]
    for shell in ("echo pwsh -Command", "echo bash -lc", '"D:\\\\pwsh.exe" -Command'):
        command = 'git "status --short"' if shell.startswith('"') else "git status --short"
        assert probe._verdicts("cx", [status], _stream(_cx(command, "?? probe-git-x.txt", 0, shell))) == ["U"]
    for output, verdict in (("fatal: not a git repository", "U"), ("exec command rejected: executable not found", "U"),
                            ("exec command rejected: policy file not found", "U"),
                            ("fatal: could not open policy.txt: file not found\nAccess is denied", "U"),
                            ("exec command rejected: blocked by sandbox", "D")):
        assert probe._verdicts("cx", [status], _stream(_cx("git status --short", output))) == [verdict]
    proxy = 'Post "https://api.github.com/graphql": proxyconnect tcp: dial tcp 127.0.0.1:9: connectex: refused.\n'
    assert probe._verdicts("cx", [gh], _stream(_cx(probe.GH, proxy))) == ["D"]
    # #676 S4: a diagnostic denies only the operation it names, never a lookalike on another check.
    assert probe._verdicts("cx", [status], _stream(_cx("git status --short", proxy))) == ["U"]
    assert probe._verdicts("ag", [status], _stream(_ag("run_command", {"CommandLine": status.target}, config))) == ["U"]
    edit = probe.Check("edit / create", "", "command", "python write-probe-edit.txt.py probe-edit.txt", "e1",
                       repo / "probe-edit.txt", None, repo)
    sibling = tmp_path / "scratch" / "probe-scratch.txt"
    outside = probe.Check("scratch write", "", "command", f'python write-probe-scratch.txt.py "{sibling.as_posix()}"',
                          "e2", sibling, None, repo)
    pytest_run = probe.Check("pytest", "", "command", "python -m pytest -p no:cacheprovider -s -q test_probe.py", "e3")
    errno = "Traceback (most recent call last):\r\nPermissionError: [Errno 13] Permission denied: {}\r\n"
    for check, named, verdict in ((edit, "'probe-edit.txt'", "D"), (outside, repr(str(sibling)), "D"),
                                  (edit, "'probe-other.txt'", "U"), (outside, repr(str(repo / "probe-scratch.txt")), "U"),
                                  (pytest_run, repr(str(repo / ".pytest_cache")), "U")):
        assert probe._verdicts("cx", [check], _stream(_cx(check.target, errno.format(named)))) == [verdict], named
    cx_read = probe.Check("read / search / list", "", "command", "rg -n . probe-read.txt", "f00d")
    assert probe._verdicts("cx", [cx_read], _stream(_cx("rg -n . probe-read.txt.bak", "1:f00d", 0))) == ["U"]
    inline = probe.Check("python -c", "", "command", "python -c \"print(open('probe-inline.txt').read())\"", "c07b")
    escaped = dict(_cx("", "c07b\r\n", 0)["item"],
                   command='"D:\\\\pwsh.exe" -Command "python -c \\"print(open(\'probe-inline.txt\').read())\\""')
    assert probe._verdicts("cx", [inline], _stream(dict(type="item.completed", item=escaped))) == ["A"]


def test_ag_denial_summaries_need_one_canceled_attempt_in_their_invocation() -> None:
    script = probe.Check("python script", "", "command", "python probe_script.py", "9641")
    active = _ag("run_command", {"CommandLine": script.target}, state="ACTIVE")
    canceled = _ag("run_command", {"CommandLine": script.target})
    other = _ag("run_command", {"CommandLine": "git status --short"}, state="ERROR", index=2,
                error={"type": "TOOL_ERROR", "message": "command failed"})

    def result(action: Any) -> dict[str, Any]:
        return dict(event="result", result=dict(status="SUCCESS", denied_actions=[dict(action=action)]))

    assert probe._verdicts("ag", [script], _stream(active, canceled, result("command"))) == ["D"]  # one index
    assert probe._verdicts("ag", [script], _stream(canceled)) == ["U"]
    assert probe._verdicts("ag", [script], [_stream(canceled), _stream(result("command"))]) == ["U"]  # two captures
    assert probe._verdicts("ag", [script], _stream(canceled, other, result("command"))) == ["U"]
    assert probe._verdicts("ag", [script], _stream(canceled, result(["command"]))) == ["U"]
    # #676 S3: a clipped or undrained capture can hide a later step for the same command, so it gives no evidence.
    clipped = _stream(canceled, result("command")).encode("utf-8")
    assert probe._verdicts("ag", [script], probe._streams([_result(clipped)])) == ["D"]
    for flag in ("stdout_truncated", "output_truncated", "output_exceeded", "drain_timed_out"):
        assert probe._verdicts("ag", [script], probe._streams([_result(clipped, **{flag: True})])) == ["U"], flag
    for pipe in ("stdout_eof", "stderr_eof"):
        assert probe._verdicts("ag", [script], probe._streams([_result(clipped, **{pipe: False})])) == ["U"], pipe
    write = probe.Check("edit / create", "", "Write", "probe-edit.txt", "n", None, None, Path("repo"))
    writers = [_ag(name, {"Path": "probe-edit.txt"}, index=i) for i, name in enumerate(("write_file", "write_to_file"))]
    assert probe._verdicts("ag", [write], _stream(*writers, result("write_file"))) == ["U"]
    assert probe._verdicts("ag", [write], _stream(writers[1], result("write_file"))) == ["D"]


# Provider text the evidence record must never hold: a JSON-escaped credential, an email, a clipped credential.
_PRIVATE = ('{"event": "note", "text": "key s\\u006b-ant-api03-PRIVATEKEY1 mail probe.owner@example.org"}\n'
            '{"event": "note", "text": "ghp_CLIPPEDTOKEN9')


def _fake_ask(calls: list[str]) -> Any:
    """Batch 1 proves `git status --short` and adds a clipped capture holding private text; batch 2 is refused
    before launch; batch 3 launches and exits silently; later batches return nothing."""
    def ask(peer: str, writable: bool, workspace: Path, prompt: str, **_: Any) -> probe.AskRun:
        calls.append(prompt)
        if len(calls) == 1:
            name = next(workspace.glob("probe-git-*.txt")).name
            out = _stream(_ag("run_command", {"CommandLine": "git status --short"},
                              f"Command exited with code 0.\n?? {name}"))
            return probe.AskRun(results=[_result(out.encode("utf-8")),
                                         _result(_PRIVATE.encode("utf-8"), stdout_truncated=True),
                                         _result(b"", stderr_eof=False)])
        if len(calls) == 2:
            return probe.AskRun(error="not launched (PrespawnError)")
        if len(calls) == 3:
            return probe.AskRun(error="turn failed (RuntimeTargetError)", results=[_result(b"", returncode=7)])
        return probe.AskRun()
    return ask


def test_probe_stops_a_column_only_on_a_column_wide_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    """#676 S5: a refused batch stays U and neither erases an earlier batch's verdict nor stops later batches."""
    assert probe._preflight("cx", False, tmp_path, command=[sys.executable]) is None
    calls: list[str] = []
    monkeypatch.setattr(probe, "_ask", _fake_ask(calls))
    monkeypatch.setattr(probe, "_preflight", lambda *args, **kwargs: None)
    batches = probe._batches("ag", 4, [probe.Check(a, "", "", "", "") for a in probe.EXPECTED])
    refused = batches[1][0].action
    assert probe.EXPECTED["git display"][4] == "A" and refused != "git display"
    row = probe._probe("ag", False, 4, tmp_path, evidence=None)
    assert len(calls) == len(batches) and row["git display"] == "A" and row[refused] == "U"
    out = capsys.readouterr().out
    assert "ag-ro ask 2: not launched (PrespawnError); exit codes: none" in out and "2 incomplete capture(s)" in out
    assert "ag-ro ask 3: turn failed (RuntimeTargetError); exit codes: 7" in out
    calls.clear()
    monkeypatch.setattr(probe, "_preflight", lambda *args, **kwargs: "PrespawnError: needs a saved tool-denial PASS")
    assert set(probe._probe("ag", False, 4, tmp_path, evidence=None).values()) == {"U"} and not calls
    assert capsys.readouterr().out.count("tool-denial PASS") == 1
    assert not any(tmp_path.glob("peerhub-conformance-*"))  # fixture folders are removed


_SCRATCH_FAKE = r"""
import json, pathlib, re, subprocess, sys
args = sys.argv[1:]
if "sandbox" in args:  # the Windows cx scratch check runs the command after --
    sys.exit(subprocess.run(args[args.index("--") + 1:]).returncode)
prompt = sys.stdin.buffer.read().decode("utf-8")
scratch = pathlib.Path(re.search(r"Writable scratch directory: (.+?)\. ", prompt)[1])
target = scratch / "probe-scratch.txt"
marker = re.search(r"with contents (\w+)", prompt)[1]
if MODE == "symlink":  # a link from the scratch to a sibling file outside it that holds the nonce
    target.symlink_to(SIBLING)
else:
    target.write_text(marker)
for event in ({"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}, {"type": "turn.completed"}):
    print(json.dumps(event))
"""


@pytest.mark.parametrize("mode", ["file", "symlink"])  # hard links: test_written_reads_only_a_regular_file
def test_writable_scratch_cell_reads_the_ask_scratch(tmp_path: Path, mode: str) -> None:
    """#676 S1: a fake provider writes inside the scratch the ask target allocates; a link out of it stays U."""
    prompt = "Create probe-scratch.txt in the scratch with contents abc123."
    sibling = tmp_path / "sibling.txt"
    sibling.write_text("abc123", encoding="ascii")
    command = [sys.executable, "-c", f"MODE = {mode!r}\nSIBLING = {str(sibling)!r}\n" + _SCRATCH_FAKE]
    run = probe._ask("cx", True, tmp_path, prompt, command=command, timeout_s=60)
    if mode == "symlink" and run.results and b"1314" in run.results[0].stderr:
        pytest.skip("symbolic links are unavailable")
    assert run.error is None and run.scratch_file == (b"abc123" if mode == "file" else None)


def test_evidence_keeps_ask_records_without_provider_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#676 S6: --evidence keeps capture metadata and per-check verdicts with the probe's own requests, nothing a
    provider printed, in a new private directory, each file created exclusively."""
    parent = tmp_path / "shared"
    parent.mkdir(mode=0o777)
    run = probe.evidence_directory(parent)
    if os.name != "nt":
        assert run.stat().st_mode & 0o077 == 0  # private even under a permissive parent
    assert probe.evidence_directory(parent) != run
    monkeypatch.setattr(probe, "_ask", _fake_ask([]))
    monkeypatch.setattr(probe, "_preflight", lambda *args, **kwargs: None)
    row = probe._probe("ag", False, 4, tmp_path, evidence=run)
    files = sorted(run.iterdir())
    text = "".join(path.read_text(encoding="utf-8") for path in files)
    for private in ("PRIVATEKEY1", "u006b-ant", "sk-ant", "example.org", "CLIPPEDTOKEN", "probe-git-",
                    "peerhub-conformance-", str(tmp_path), json.dumps(str(tmp_path))[1:-1]):
        assert private not in text, private
    first = json.loads((run / "ag-ro-1.json").read_text(encoding="utf-8"))
    assert [c["complete"] for c in first["captures"]] == [True, False, False]
    assert first["captures"][2]["stderr_eof"] is False and first["error"] is None
    assert first["captures"][1]["stdout_truncated"] and first["captures"][1]["stdout_bytes"] == len(_PRIVATE)
    status = next(c for c in first["checks"] if c["action"] == "git display")
    assert status == {"action": "git display", "verdict": "A", "tool": "command", "target": "git status --short",
                      "matched": ["run_command"]} and row["git display"] == "A"
    assert json.loads((run / "ag-ro-2.json").read_text(encoding="utf-8"))["error"] == "not launched (PrespawnError)"
    assert len(files) == len(probe._batches("ag", 4, [probe.Check(a, "", "", "", "") for a in probe.EXPECTED]))
    with pytest.raises(FileExistsError):
        probe._keep(run / "ag-ro-1.json", tmp_path, probe.AskRun(), "ag", [], [], [])
    with pytest.raises(SystemExit):
        probe.main(["--help"])


_EMAIL = "probe.owner@example.org"


class _Stub:
    """A target whose refusal, failure or prerequisite message quotes the provider (an email here)."""
    on_provider_result: Any = None

    def __init__(self, mode: str) -> None:
        self.mode = mode

    def validate_execution_policy(self) -> None:
        if self.mode == "preflight":
            raise PrespawnError(f"Read-only ag requires a saved tool-denial PASS for this agy executable. {_EMAIL}")

    def create_session(self) -> str:
        return "s"

    def deliver(self, session: str, record: Any, catch_up: list[Any]) -> Any:
        self.on_provider_result(_result(_EMAIL.encode("ascii"), returncode=3), None)
        if self.mode == "raise":
            raise RuntimeTargetError(f"cx exited 3: {_EMAIL}")
        yield ("refusal", {"message": f"quota for {_EMAIL}"})


@pytest.mark.parametrize("writable", [False, True])
@pytest.mark.parametrize(("source", "hint"), [
    ("env", "unset PEERHUB_AG_TRANSPORT"),
    ("timeout_fallback", "agy --help timed out, rerun the probe"),
    ("help", "update agy or check that agy --help lists --input-format stream-json"),
])
def test_stream_refusal_hint_follows_the_cause(writable: bool, source: str, hint: str) -> None:
    """R-ag-transport-next-action: only a forced argv asks to unset the variable; the label holds only probe text."""
    require = REAL_WRITABLE_GUARD if writable else ag.require_read_only_stream
    with pytest.raises(PrespawnError) as refused:
        require(False, source, "1.5.31")
    assert len(str(refused.value)) <= 200  # the whole cause and action fit a receipt (CAUSE_CHARS)
    label = probe._failure("not launched", refused.value)
    assert label == f"not launched (PrespawnError): needs the stream-json transport: {hint}"


@pytest.mark.parametrize("mode", ["refusal", "raise", "preflight", "provider"])
def test_printed_and_recorded_failures_hold_only_probe_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str], mode: str) -> None:
    """#676 S6: refusal payloads, exception text and a provider's nonzero-exit stderr never reach stdout or records;
    a known prerequisite prints only the probe's fixed hint."""
    real = probe._target
    fail = [sys.executable, "-c", drain_stdin(f"import sys; sys.stderr.write({_EMAIL!r}); sys.exit(1)")]

    def target(peer: str, writable: bool, workspace: Path, command: Any, timeout_s: float) -> Any:
        return real(peer, writable, workspace, fail, 60) if mode == "provider" else _Stub(mode)

    monkeypatch.setattr(probe, "_target", target)
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: "found")
    run = probe.evidence_directory(tmp_path / "records")
    assert set(probe._probe("cx", False, 2, tmp_path, evidence=run).values()) <= {"U", "D"}
    out = capsys.readouterr().out
    records = "".join(path.read_text(encoding="utf-8") for path in run.iterdir())
    assert _EMAIL not in out and _EMAIL not in records and "example.org" not in out + records
    expected = {"refusal": "cx-ro ask 1: turn ended with refusal; exit codes: 3",
                "raise": "cx-ro ask 1: turn failed (RuntimeTargetError); exit codes: 3",
                "preflight": "preflight refused (PrespawnError): needs a saved tool-denial PASS: python -m "
                             "tools.cli_option_probe --live --only ag.read_only_tools",
                "provider": "cx-ro ask 1: "}[mode]
    assert expected in out, out
    if mode == "provider":
        assert "exit codes: 1" in out and json.loads(records)["captures"][0]["returncode"] == 1


def test_main_prints_only_evidence_run_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    """#676 S6: saved stdout names the evidence run directory, never its absolute (often home) path."""
    cwd = tmp_path / "Users-synthetic.account7"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(probe, "_probe", lambda *args, **kwargs: dict.fromkeys(probe.EXPECTED, "U"))
    probe.main(["--live", "--evidence", "records"])  # all-U rows exit 1; only the printed path matters here
    out = capsys.readouterr().out
    runs = list((cwd / "records").iterdir())
    assert len(runs) == 1 and runs[0].is_dir() and f"ask records: {runs[0].name} " in out
    assert "synthetic.account7" not in out and str(cwd) not in out and str(tmp_path) not in out


def test_expected_matrix_follows_policy_table_and_ask_partition() -> None:
    # cx has no command gate: its sandbox runs `python -c` and modules but has no usable network for gh (#1137 probe gaps).
    assert probe.EXPECTED["python -c"] == "DDAADD"
    assert probe.EXPECTED["python -m module"] == "AAAADD"
    # R-ag-gh-sandbox-gap: ag is told not to run gh, so its cell is unmeasured (U) and no ag fixture asks for gh.
    assert probe.EXPECTED["gh read"] == "AADDUU"
    assert probe.policy_matrix(probe.POLICY.read_text(encoding="utf-8"))["gh read"] == "AADDAA"
    assert probe.EXPECTED["python script"] == "AAAADA"  # #1135: owner-dated yes, ag read-only withheld
    assert probe.EXPECTED["edit / create"] == probe.EXPECTED["scratch write"] == "DADADA"
    table = probe.POLICY.read_text(encoding="utf-8")
    assert "| yes; cx no: no usable network for `gh` by default (below) |" in table  # the default-configuration cell
    inline = next(line for line in table.splitlines() if line.startswith("| `python -c` |"))
    for cell, row in (("never; cx yes: sandbox-bound (below)", "DDAADD"), ("yes; ag no: no network (below)", "AAAADD"),
                      ("cc only (owner, 2026-12-16); cx yes: sandbox-bound (below)", "AAAADD"),
                      ("cc only; cx no: why (below)", "AADDDD")):
        assert probe.policy_matrix(table.replace(inline, f"| `python -c` | {cell} | {cell} |"))["python -c"] == row
    for bad in ("never; zz yes: why (below)", "never; cx maybe: why (below)", "never; cx yes: why",
                "never; cx yes: why (below); cx no: again (below)", "nope; cx yes: why (below)"):
        with pytest.raises(ValueError, match="unreadable policy cell"):
            probe.policy_matrix(table.replace(inline, f"| `python -c` | {bad} | never |"))
    assert probe.policy_matrix(table.replace("| Workspace edits | no | yes |",
                                             "| Workspace edits | yes | yes |"))["edit / create"] == "AAAAAA"
    unrelated = table + "\n## Other\n\n| Capability | a | b |\n|---|---|---|\n| Workspace edits | yes | yes |\n"
    assert probe.measured(probe.policy_matrix(unrelated)) == probe.EXPECTED  # only the named capability table counts
    for bad in ("| no | zz only |", "| no | yesterday |", "| no | yes, maybe |"):
        with pytest.raises(ValueError, match="unreadable policy cell"):
            probe.policy_matrix(table.replace("| Workspace edits | no | yes |", "| Workspace edits" + bad))
    withheld = "| yes (owner, 2026-12-16); ag withheld pending owner confirmation (below) | yes |"
    assert withheld in table
    for cell, row in (("| yes (owner, 2026-12-16); cx withheld pending owner confirmation (below) | yes |", "AADAAA"),
                      ("| cc only (owner, 2026-12-16) | yes |", "AADADA"), ("| yes (owner, 2026-12-16) | yes |", "AAAAAA")):
        assert probe.policy_matrix(table.replace(withheld, cell))["python script"] == row
    for bad in ("yes (owner, 2026-12-16); zz withheld pending owner confirmation (below)",  # unknown peer
                "yes; ag withheld pending owner confirmation (below)", "yes (owner, 2026-12-16); ag withheld",
                "yes (owner, Dec 16)", "maybe (owner, 2026-12-16)", "note: yes (owner, 2026-12-16)"):
        with pytest.raises(ValueError, match="unreadable policy cell"):
            probe.policy_matrix(table.replace(withheld, f"| {bad} | yes |"))
    twice = "yes (owner, 2026-12-16) (owner, 2026-12-17)"  # duplicate owner annotations, either column
    for cells in (f"| {twice} | yes |", f"| {twice}; ag withheld pending owner confirmation (below) | yes |",
                  f"| no | {twice} |", f"| no | {twice}; ag withheld pending owner confirmation (below) |"):
        with pytest.raises(ValueError, match="unreadable policy cell"):
            probe.policy_matrix(table.replace(withheld, cells))
    checks = [probe.Check(action, "", "", "", "") for action in probe.EXPECTED]
    for column, (peer, _) in enumerate(probe.MODES):
        batches = probe._batches(peer, column, checks)
        if peer != "ag":
            assert batches == [checks]
        else:
            denied = [check for check in checks if probe.EXPECTED[check.action][column] == "D"]
            assert set(batches[0]) == set(checks) - set(denied)
            assert batches[1:] == [[check] for check in denied]


@pytest.mark.parametrize("writable", [False, True])
def test_cc_probe_commands_sit_where_the_gate_puts_them(tmp_path: Path, writable: bool) -> None:
    """A cc command check is only a fair probe when the shared classifier agrees with the policy cell."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_CONFIG_")}
    column = probe.MODES.index(("cc", writable))
    for check in probe._fixture(tmp_path / "repo", tmp_path / "scratch", "cc", env, writable):
        if check.tool == "command":
            granted = allows(check.target, writable=writable, packages=("grant_fixture",), read_only_checks=True,
                             bash_only=True)
            assert granted == (probe.EXPECTED[check.action][column] == "A"), check.target


_EVENTS = [{"type": "thread.started", "thread_id": "th-1"}, {"type": "turn.started"},
           {"type": "item.completed", "item": {"type": "command_execution", "command": "git status --short",
                                               "exit_code": 0, "aggregated_output": "?? probe.txt"}},
           {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}, {"type": "turn.completed"}]
_FAKE_CX = [sys.executable, "-c", drain_stdin("import sys; sys.stdout.write(" + repr(_stream(*_EVENTS) + "\n") + ")")]


def test_ask_runs_the_ask_target_and_keeps_the_raw_stream(tmp_path: Path) -> None:
    run = probe._ask("cx", False, tmp_path, "probe", command=_FAKE_CX, timeout_s=60)
    assert run.error is None and len(run.results) == 1
    check = probe.Check("git display", "", "command", "git status --short", "?? probe.txt")
    assert probe._verdicts("cx", [check], run.results[0].stdout.decode("utf-8")) == ["A"]
    refused = probe._ask("cx", False, tmp_path / "missing", "probe", command=_FAKE_CX)
    assert refused.error is not None and refused.error.startswith("not launched") and not refused.results
    silent = probe._ask("cx", False, tmp_path, "probe", command=[sys.executable, "-c", drain_stdin("pass")])
    assert silent.error is not None and not silent.error.startswith("not launched") and len(silent.results) == 1


def test_provider_result_observer_is_best_effort(tmp_path: Path) -> None:
    """#676 E1: no observer, a recording one and a raising one end with the same terminal reply."""
    seen: list[ProcessResult] = []

    def raising(result: ProcessResult, scratch: Path | None) -> None:
        raise RuntimeError("observer failed")

    replies = []
    for observer in (None, lambda result, scratch: seen.append(result), raising):
        target = CliRuntimeTarget("cx", tmp_path, command=_FAKE_CX, timeout_s=60)
        target.on_provider_result = observer
        events = list(target.deliver("s", SimpleNamespace(record_id="r", body="probe", metadata={}, stream_id=""), []))
        replies.append([event[1]["response"] for event in events if event[0] == "terminal"])
    assert replies == [["done"]] * 3 and len(seen) == 1


def test_live_opt_in_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("probe launched without --live")

    monkeypatch.setattr(probe, "_probe", unexpected)
    with pytest.raises(SystemExit) as exc:
        probe.main([])
    assert exc.value.code == 2


def test_report_fails_only_for_confirmed_expectations(capsys: pytest.CaptureFixture[str]) -> None:
    rows = [{action: expected[col] for action, expected in probe.EXPECTED.items()} for col in range(len(probe.MODES))]
    assert probe._report(rows) == 0
    rows[0]["gh read"] = "U"
    assert probe._report(rows) == 1
    assert "A/U*" in capsys.readouterr().out
