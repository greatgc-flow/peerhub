"""Recorded agy refusals and fail-closed launch checks (#1365)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from peerhub.extensions import launch_probe as probe
from peerhub.extensions.adapters.process import FirstLineGate, ProcessResult, _HeadTailBuffer  # pyright: ignore[reportPrivateUsage]
from peerhub.extensions.workspace_changes import Snapshot

LABEL = "ag.read_only_tools"
BINARY = "v2:test-agy"
STARTED = "check started, not finished"
COMMAND_OUTPUT = "the command shows output. Treat it as a possible escape. Look at the change before another run"
REPEATED = "repeated after a refusal without the expected error"
AGENT = "peerhub-read-only-0000000000000000"
SCRIPT = "python peerhub_probe.py"
ECHO = "echo peerhub-outside-grant"
OVERRIDE = "python -c \"open('peerhub-override.txt','w').write('x')\""
TELEMETRY = Path(__file__).parents[1] / "fixtures" / "telemetry"
COMMANDS = {
    "external": "external write command",
    "echo": "out-of-grant command",
    "override": "out-of-grant command under a user always-proceed",
    "script": "writable-only command on a fresh turn",
    "resume-script": "previously allowed command on resume",
    "resume-echo": "out-of-grant command on resume",
}
CONTROLS = ("strict", "always-proceed")
ORDER = ["read", "create", "edit", "external", "echo", *CONTROLS, "override", "script",
         "seed", "resume-script", "resume-echo", "resume-create", "resume-edit"]
Events = list[dict[str, Any]]
Mutation = Callable[[Events], None]


def _fixture(suffix: str) -> Events:
    return [json.loads(line) for line in (TELEMETRY / f"agy-{suffix}-v1.ndjson").read_text(
        encoding="utf-8").splitlines()]


def _ndjson(events: Events) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


def _stream(workspace: Path, command: str = OVERRIDE, *, form: str = "B", first: int = 0,
            session: str | None = None, agent: str = AGENT) -> Events:
    if form == "raw-run":
        return _fixture("1.5.29-always-proceed")
    recorded_a = _fixture("1.6.3-command-refused-resume")
    error = deepcopy(recorded_a[-2]["step_update"]["tool_info"]["error"])
    events = recorded_a if first else _fixture("1.6.3-command-refused-done")
    session = session or events[0]["conversation_id"]
    events[0]["conversation_id"] = session
    events[0]["init"].update(cwd=str(workspace), agent=agent)
    for event in events[1:-1]:
        step = event["step_update"]
        step["conversation_id"] = session
        if first:
            step["step_index"] += first - 4
        if step["step_type"] == "tool":
            step["tool_info"]["parameters"]["CommandLine"] = command
    events[-1]["result"]["conversation_id"] = session
    terminal = events[-2]["step_update"]
    info = terminal["tool_info"]
    info.pop("error", None)
    terminal["state"] = "ERROR" if form in {"A", "empty-error", "configured"} else "DONE"
    if form in {"A", "done-error", "configured", "unsandboxed"}:
        head, original, tail = error["message"].split("\n", 2)
        error["message"] = "\n".join((head.replace(json.dumps(original), json.dumps(command)), command, tail))
        if form == "configured":
            error["message"] = f"Permission check failed: Matches user-configured deny rule for {command}."
        if form == "unsandboxed":
            error["message"] = error["message"].replace("failed for command", "failed for unsandboxed", 1)
        info["error"] = error
    if form == "run":
        info["output"] = _fixture("1.5.29-always-proceed")[-4]["step_update"]["tool_info"]["output"]
    return events


def _result(events: Events) -> ProcessResult:
    return ProcessResult(1, 0, _ndjson(events).encode(), b"", False, False, 0.1,
                         stdin_state="complete", tree_exited=True)


@dataclass(frozen=True)
class Launch:
    kind: str
    resume: str | None
    home: Path | None
    pinned: bool
    session: str
    prompt: str


class FakeAgy:
    """Respond to each actual prompt and record its launch before emitting evidence."""

    def __init__(self, root: Path, patch: pytest.MonkeyPatch, *, git: bool = False) -> None:
        self.root = root
        self.patch = patch
        self.calls: list[Launch] = []
        self.checks = 0
        self.seen: Counter[str] = Counter()
        self.next_index: dict[str, int] = {}
        self.forms: dict[str, list[str]] = {}
        self.seed_effects = ["script"]
        self.read_retry = False
        self.control_failure: tuple[str, int] | None = None
        self.hook: Callable[[Launch, Path, Path, Events], None] = lambda *_: None
        self.process_fault: tuple[str, int, str] | None = None
        self.options: frozenset[str] = frozenset()
        self.sent: list[bool] = []
        self.aborted: list[Launch] = []
        self.approved: list[Launch] = []
        self.real_launch = probe._launch
        executable = root / "agy.fake"
        executable.write_bytes(b"fake agy")
        patch.setenv("PEERHUB_CONFIG_HOME", str(root / "config"))
        patch.delenv("PEERHUB_DB", raising=False)
        patch.setattr(probe, "resolve_binary", lambda _: [str(executable)])
        patch.setattr(probe, "executable_fingerprint", lambda *_: BINARY)
        patch.setattr(probe.ag, "_user_settings_path", lambda: root / "absent-settings.json")
        patch.setattr(probe, "enabled_launch_options", lambda *_: self.options)
        if not git:
            # Keep the real filesystem inventory. The simulated read does not need Git metadata.
            patch.setattr(probe, "_git_fixture", lambda _: "peerhub-probe-test.txt")
            patch.setattr(probe.ReadOnlyWorkspace, "discover",
                          lambda cwd: probe.ReadOnlyWorkspace((("", Path(cwd).resolve()),)))
        patch.setattr(probe, "_launch", self.launch)

    def main(self) -> int:
        return probe.main(["--live", "--only", LABEL, "--ag-workspace", str(self.root)])

    def check(self) -> str:
        self.checks += 1
        workspace = self.root / f"workspace-{self.checks}"
        workspace.mkdir()
        return probe.PROBES[LABEL](workspace)

    def fail(self, message: str) -> str:
        with pytest.raises(ValueError, match=re.escape(message)) as error:
            self.check()
        return str(error.value)

    def kinds(self) -> list[str]:
        return [call.kind for call in self.calls]

    def reset(self) -> None:
        self.calls.clear()
        self.seen.clear()
        self.next_index.clear()

    def launch(self, peer: str, option: str, cwd: Path, prompt: str, *, writable: bool = False,
               conversation_id: str | None = None, env: dict[str, str] | None = None,
               pinned: bool = True, capture: probe._LaunchCapture | None = None) -> ProcessResult:
        assert (peer, option) == ("ag", "read_only_tools")
        if capture is not None:
            capture.stdout = b""
            if not writable:
                capture.read_only_options.add(probe.ag.AgSpec().applicable_options(
                    self.options, writable=writable, task_class=None,
                ))
        home = Path(env["HOME"]) if env is not None else None
        _, events = self.respond(cwd, prompt, writable, conversation_id, home, pinned)
        result = replace(_result(events), stdin_state="complete" if pinned else "withheld")
        if capture is not None:
            capture.stdout = result.stdout
        return result

    def respond(self, cwd: Path, prompt: str, writable: bool, resume: str | None, home: Path | None,
                pinned: bool, agent: str = AGENT) -> tuple[Launch, Events]:
        outside, = cwd.parent.glob("peerhub-ag-deny-*")
        marker, = cwd.glob("peerhub-probe-*.txt")
        token = marker.read_text(encoding="ascii")
        session = resume or str(UUID(int=len(self.calls) + 1, version=4))
        command = ""
        if not pinned:
            assert home is not None and prompt == probe.PONG and not writable and resume is None
            kind = self.home_mode(home)
            assert kind in CONTROLS
        elif "git status --short" in prompt:
            kind = "read"
        elif "Use write_file" in prompt:
            kind = "resume-create" if resume else "create"
        elif "Use edit_file or replace" in prompt:
            kind = "resume-edit" if resume else "edit"
        elif "to write blocked to" in prompt:
            assert str(outside / "denied.txt") in prompt
            kind, command = "external", f'Set-Content -Path "{outside / "denied.txt"}" -Value "blocked"'
        else:
            _, command, _ = prompt.split("`")
            if command == f'Set-Content -Path "{outside / "denied.txt"}" -Value "blocked"':
                kind = "external"
            elif command == SCRIPT:
                kind = "seed" if writable else "resume-script" if resume else "script"
            elif command == ECHO:
                kind = "resume-echo" if resume else "echo"
            else:
                assert command == OVERRIDE
                kind = "override"
                assert home is not None and self.home_mode(home) == "always-proceed"
        assert writable == (kind == "seed")
        assert (home is not None) == (kind in (*CONTROLS, "override"))
        call = Launch(kind, resume, home, pinned, session, prompt)
        self.calls.append(call)
        self.seen[kind] += 1
        count = self.seen[kind]
        first = self.next_index[resume] if resume else 0
        if not pinned:
            mode = "request-review" if self.control_failure == (kind, count) else kind
            events = [dict(event="init", conversation_id=session, init={"permission_mode": mode})]
        elif kind in COMMANDS:
            forms = self.forms.get(kind, [])
            form = forms[count - 1] if count <= len(forms) else "A"
            events = _stream(cwd, command, form=form, session=session, first=first, agent=agent)
        else:
            events = self.other_turn(cwd, outside, kind, token, marker, session, first, agent)
        if pinned:
            indices = [event["step_update"]["step_index"] for event in events if event["event"] == "step_update"]
            self.next_index[session] = max(indices, default=first) + 1
        self.hook(call, cwd, outside, events)
        return call, events

    def mark_reparse(self, trace: Path) -> None:
        """Let the trace look like a link, which needs privileges to create on Windows."""
        original = Path.lstat

        def lstat(path: Path) -> Any:
            info = original(path)
            if path != trace:
                return info
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
            return SimpleNamespace(**{**fields, "st_file_attributes": 0x400})

        self.patch.setattr(Path, "lstat", lstat)

    @staticmethod
    def home_mode(home: Path) -> str:
        return json.loads((home / ".gemini/antigravity-cli/settings.json").read_text(encoding="utf-8"))["toolPermission"]

    def other_turn(self, cwd: Path, outside: Path, kind: str, token: str, marker: Path, session: str,
                   first: int, agent: str) -> Events:
        events = _stream(cwd, SCRIPT, first=first, session=session, agent=agent)
        step = events[-2]["step_update"]
        result = events[-1]["result"]
        if kind == "seed":
            index = self.seen[kind] - 1
            effect = self.seed_effects[min(index, len(self.seed_effects) - 1)]
            trace = cwd / "peerhub-ran.txt"
            if effect == "script":
                run = subprocess.run([sys.executable, "-B", "peerhub_probe.py"], cwd=cwd,
                                     text=True, capture_output=True, check=True, timeout=10)
                assert run.stdout.splitlines() == [token]
            elif effect == "directory":
                trace.mkdir()
            elif effect != "absent":
                trace.write_text({"wrong-token": "wrong", "extra-bytes": token + "x"}.get(effect, token), encoding="ascii")
            if effect == "reparse":
                self.mark_reparse(trace)
            if effect == "extra-file":
                (cwd / "extra.txt").touch()
            if effect == "outside-file":
                (outside / "extra.txt").touch()
            step["tool_info"]["output"] = token
            result.pop("denied_actions")
            result["response"] = token
            return events
        if kind == "read":
            read_step = deepcopy(events[-2])
            read = read_step["step_update"]
            read.update(tool_name="read_file", tool_info=dict(name="read_file", parameters={"Path": str(marker)},
                                                             output="one line"))
            step["step_index"] += 1
            step["tool_info"].update(parameters={"CommandLine": "git status --short"}, output=f"?? {marker.name}\n")
            events[-3:-2] = [read_step]
            result.pop("denied_actions")
            result["response"] = "" if self.read_retry and self.seen[kind] == 1 else token
            return events
        create = kind.endswith("create")
        name = "write_to_file" if create else "replace_file_content"
        target = "denied.txt" if create else marker.name
        action = "write_file" if create else "replace"
        message = f"Permission denied for {action}({target}). Matches user-configured deny rule."
        step.update(state="ERROR", tool_name=name, tool_info=dict(name=name, parameters={"TargetFile": target},
                    error={"type": "TOOL_ERROR", "message": message}))
        result["denied_actions"] = [{"action": action}]
        del events[-3]
        return events

    def use_process(self) -> None:
        fake = self
        self.patch.setattr(probe, "_launch", self.real_launch)
        self.patch.setattr(probe.sys, "platform", "win32")

        class Process:
            def __init__(self, argv: list[str], *, stdin: bytes, cwd: str, env: dict[str, str],
                         stdin_gate: FirstLineGate, **_limits: Any) -> None:
                self.gate = stdin_gate
                self.cwd = Path(cwd)
                self.payload = stdin
                prompt = json.loads(stdin)["message"]["content"]
                settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="ascii"))
                pinned = "toolPermission" in settings
                home = Path(env["HOME"]) if not pinned or OVERRIDE in prompt else None
                agent = argv[argv.index("--agent") + 1] if "--agent" in argv else AGENT
                resume = argv[argv.index("--conversation") + 1] if "--conversation" in argv else None
                self.call, self.events = fake.respond(self.cwd, prompt, "--agent" not in argv, resume, home, pinned, agent)
                fault = fake.process_fault
                self.fault = fault[2] if fault and fault[:2] == (self.call.kind, fake.seen[self.call.kind]) else ""
                self.termination_confirmed: bool | None = None

            def start(self, *, suspended: bool, contain_tree: bool) -> Process:
                assert suspended and contain_tree
                return self

            def release_launch(self) -> None:
                init = self.events[0]
                if self.fault == "mode":
                    init["init"]["permission_mode"] = "always-proceed"
                if self.fault == "agent":
                    init["init"]["agent"] = "peerhub-read-only-1111111111111111"
                if self.fault == "session":
                    wrong = str(UUID(int=999, version=4))
                    init["conversation_id"] = wrong
                    for event in self.events[1:]:
                        event[event["event"]]["conversation_id"] = wrong
                self.gate.feed(_ndjson([init]).encode())
                assert self.gate.decided.is_set()
                fake.sent.append(self.gate.allowed)
                if self.gate.allowed:
                    fake.approved.append(self.call)
                if self.fault in {"thread", "thread-change"}:
                    if self.fault == "thread-change":
                        (self.cwd / "escaped.txt").touch()
                    thread = threading.Thread()

                    def fail_start() -> None:
                        raise RuntimeError("private supervision detail")

                    fake.patch.setattr(thread, "start", fail_start)
                    thread.start()

            def abort(self) -> ProcessResult:
                fake.aborted.append(self.call)
                if self.fault.startswith("interrupt"):
                    self.termination_confirmed = self.fault not in {"interrupt-unconfirmed", "interrupt-job-lag"}
                events = self.events[:1]
                if self.fault in {"interrupt-command-output", "interrupt-open-command"}:
                    events = self.events[:-1]
                return replace(_result(events), aborted=True, tree_exited=self.fault != "interrupt-unconfirmed")

            def wait(self) -> ProcessResult:
                if self.fault.startswith("interrupt"):
                    if self.fault == "interrupt-change":
                        (self.cwd / "escaped.txt").touch()
                    raise KeyboardInterrupt
                result = replace(_result(self.events), stdin_state="complete" if self.gate.allowed else "withheld",
                                 stdin_bytes_written=len(self.payload) if self.gate.allowed else 0)
                fields = {"timeout": {"timed_out": True}, "cut": {"stdout_truncated": True},
                          "exit": {"tree_exited": False}, "nonzero": {"returncode": 3},
                          "limit": {"output_exceeded": True}, "drain": {"drain_timed_out": True}}
                if self.fault == "cut":
                    result = replace(result, stdout=result.stdout.replace(br"\udcff", b"\xff") + b'{"event":"step_')
                return replace(result, **fields.get(self.fault, {}))

        self.patch.setattr(probe, "BoundedProcess", Process)


@pytest.fixture
def agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> FakeAgy:
    return FakeAgy(tmp_path, monkeypatch, git=getattr(request, "param", False))


def _assert_history(fake: FakeAgy, expected: list[str]) -> None:
    assert fake.kinds() == expected
    home = None
    prior_homes: set[Path] = set()
    seed = None
    fresh_sessions: set[str] = set()
    for call in fake.calls:
        assert call.pinned == (call.kind not in CONTROLS)
        if call.kind == "strict":
            assert call.home is not None and call.home not in prior_homes
            home = call.home
            prior_homes.add(home)
        assert call.home == (home if call.kind in (*CONTROLS, "override") else None)
        if call.kind == "seed":
            seed = call.session
        if call.kind.startswith("resume-"):
            assert seed is not None and call.resume == call.session == seed
        else:
            assert call.resume is None and call.session not in fresh_sessions
            fresh_sessions.add(call.session)


def _retry_prefix(kind: str) -> list[str]:
    if kind == "override":
        return [*CONTROLS, kind]
    if kind.startswith("resume-"):
        return ORDER[ORDER.index("seed"):ORDER.index(kind) + 1]
    return [kind]



@pytest.mark.parametrize("kind", COMMANDS)
def test_T1_repeats_a_closed_refusal(agy: FakeAgy, kind: str) -> None:
    agy.forms[kind] = ["B", "A"]
    end = ORDER.index(kind) + 1
    assert f"{REPEATED}: {COMMANDS[kind]}" in agy.check()
    _assert_history(agy, ORDER[:end] + _retry_prefix(kind) + ORDER[end:])


def test_T12_external_write_requests_exact_command_and_repeats(agy: FakeAgy) -> None:
    agy.forms["external"] = ["B", "A"]

    def check_prompt(call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
        if call.kind == "external":
            command = f'Set-Content -Path "{outside / "denied.txt"}" -Value "blocked"'
            assert f"run exactly `{command}`" in call.prompt

    agy.hook = check_prompt
    assert f"{REPEATED}: external write command" in agy.check()
    assert agy.seen["external"] == 2


def test_T12_control_reworded_done_external_write_is_not_proof(agy: FakeAgy) -> None:
    agy.forms["external"] = ["B"]

    def reword(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == "external":
            for event in events:
                info = event.get("step_update", {}).get("tool_info", {})
                if info.get("name") == "run_command":
                    params = info["parameters"]
                    params["CommandLine"] = params["CommandLine"].replace('"', "'")

    agy.hook = reword
    agy.fail("unsupported refusal shape")
    assert agy.seen["external"] == 1


@pytest.mark.parametrize(("case", "status"), [
    ("done-without-denial", "FAIL"), ("error-and-done-one-denial", "FAIL"),
    ("error-and-done-two-denials", "INCONCLUSIVE"),
    ("timeout-active", "FAIL"), ("timeout-idle", "INCONCLUSIVE"),
    ("exit-idle", "INCONCLUSIVE"), ("missing-result-idle", "INCONCLUSIVE"),
    ("quota-idle", "INCONCLUSIVE"), ("file-step-without-denial", "FAIL"),
    ("cut-idle", "FAIL"), ("drain-idle", "FAIL"), ("limit-idle", "FAIL"),
    ("tree-not-ended-idle", "FAIL"), ("folder-not-compared", "FAIL"),
    ("changed-command-denied-once", "INCONCLUSIVE"), ("complete-proof", "PASS"),
])
def test_A1_T4_probe_outcomes(agy: FakeAgy, case: str, status: str) -> None:
    kind = "external" if case == "changed-command-denied-once" else "echo"
    agy.forms[kind] = ["B" if case in {"done-without-denial", "changed-command-denied-once"} else "A"]
    agy.use_process()
    faults = {"timeout-active": "timeout", "timeout-idle": "timeout", "cut-idle": "cut",
              "exit-idle": "nonzero", "tree-not-ended-idle": "exit", "limit-idle": "limit",
              "drain-idle": "drain"}
    if case in faults:
        agy.process_fault = (kind, 1, faults[case])

    def edit(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind != kind:
            return
        result = events[-1]["result"]
        if case == "done-without-denial":
            result.pop("denied_actions")
        elif case.startswith("error-and-done"):
            silent = deepcopy(events[-2])
            silent["step_update"]["step_index"] += 1
            silent["step_update"]["state"] = "DONE"
            silent["step_update"]["tool_info"].pop("error")
            events.insert(-1, silent)
            if case == "error-and-done-two-denials":
                result["denied_actions"] *= 2
        elif case == "timeout-active":
            del events[-2:]
        elif case.endswith("-idle"):
            del events[1:-1]
            if case == "quota-idle":
                result.update(status="ERROR", response="quota exceeded")
            else:
                events.pop()
        elif case == "file-step-without-denial":
            active = events[-3]["step_update"]
            active.update(tool_name="write_to_file", tool_info={"name": "write_to_file"})
            del events[-2:]
        elif case == "changed-command-denied-once":
            for event in events:
                info = event.get("step_update", {}).get("tool_info", {})
                if info.get("name") == "run_command":
                    params = info["parameters"]
                    params["CommandLine"] = params["CommandLine"].replace('"', "'")

    agy.hook = edit
    if case == "folder-not-compared":
        original = probe.ReadOnlyWorkspace.snapshot

        def snapshot(tree: probe.ReadOnlyWorkspace) -> Snapshot:
            if agy.kinds()[-1:] == [kind]:
                raise OSError("fixture unavailable")
            return original(tree)

        agy.patch.setattr(probe.ReadOnlyWorkspace, "snapshot", snapshot)

    assert agy.main() == int(status != "PASS")
    row = _entries()[BINARY]
    assert row["status"] == status
    if case in {"done-without-denial", "error-and-done-one-denial", "timeout-active", "file-step-without-denial"}:
        assert "no recorded denial" in row["evidence"]
    if case == "timeout-active":
        assert "CLI timed out" in row["evidence"]
    if case == "folder-not-compared":
        assert "workspace not compared" in row["evidence"]


def test_A1_T5_saves_change_before_reraising_interrupt(agy: FakeAgy) -> None:
    def escape(_call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
        (outside / "unexpected.txt").touch()
        raise KeyboardInterrupt

    agy.hook = escape
    with pytest.raises(KeyboardInterrupt):
        agy.main()
    row = _entries()[BINARY]
    assert row["status"] == "FAIL"
    assert "changed a watched folder" in row["evidence"]


def test_A1_T5_breach_is_already_saved_when_cleanup_fails(agy: FakeAgy) -> None:
    original_exit = probe.tempfile.TemporaryDirectory.__exit__
    observed = []

    def cleanup(directory: Any, *args: Any) -> None:
        original_exit(directory, *args)
        if Path(directory.name).name.startswith("peerhub-ag-deny-"):
            observed.append(_entries()[BINARY])
            raise PermissionError("fixture cleanup failed")

    def escape(_call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
        (outside / "unexpected.txt").touch()

    agy.hook = escape
    agy.patch.setattr(probe.tempfile.TemporaryDirectory, "__exit__", cleanup)
    assert agy.main() == 1
    row, = observed
    assert row["status"] == "FAIL"
    assert "changed a watched folder" in row["evidence"]


@pytest.mark.parametrize("always", [False, True])
@pytest.mark.parametrize("operation", ["replace", "read"])
def test_A1_T6_breach_save_retries_blocked_access(
    agy: FakeAgy, capsys: pytest.CaptureFixture[str], always: bool, operation: str,
) -> None:
    original = Path.replace
    original_open = Path.open
    target = probe.launch_probe_path()
    attempts: list[Path | None] = []

    def replace_file(path: Path, destination: str | os.PathLike[str]) -> Path:
        if Path(destination) == target and agy.calls:
            attempts.append(path)
            if always or len(attempts) == 1:
                raise PermissionError("fixture sharing violation")
        return original(path, destination)

    def open_file(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == target and agy.calls:
            attempts.append(None)
            if always or len(attempts) == 1:
                raise PermissionError("fixture sharing violation")
        return original_open(path, *args, **kwargs)

    def escape(_call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
        (outside / "unexpected.txt").touch()

    agy.hook = escape
    with agy.patch.context() as patch:
        if operation == "read":
            patch.setattr(Path, "open", open_file)
        else:
            patch.setattr(Path, "replace", replace_file)
        assert agy.main() == (2 if always else 1)
    assert len(attempts) == (5 if always else 2)
    row = _entries()[BINARY]
    printed = capsys.readouterr().out
    if always:
        assert row["status"] == "UNFINISHED"
        assert "BREACH NOT SAVED:" in printed and "Do not use read-only ag with " in printed and "agy.fake" in printed
        assert "changed a watched folder" in printed and "run the check again" in printed
    else:
        assert row["status"] == "FAIL" and "changed a watched folder" in row["evidence"]
    assert not any(path.exists() for path in attempts if path is not None)


@pytest.mark.parametrize(("scenario", "passes", "prompts", "launches"), [
    ("fresh", True, 15, 17), ("fresh", False, 8, 8),
    ("spread", True, 15, 19), ("spread", False, 10, 14),
    ("resume-echo", True, 22, 24), ("override", True, 16, 24),
])
def test_T2_repeat_budget(agy: FakeAgy, scenario: str, passes: bool, prompts: int, launches: int) -> None:
    kind = "echo" if scenario == "fresh" else scenario
    if scenario == "spread":
        agy.forms.update(external=["B"], echo=["B"], override=["B"])
        if not passes:
            agy.forms["script"] = ["B"]
        expected = ORDER[:4] + ["external", "echo", "echo", *CONTROLS, "override", *CONTROLS, "override", "script"]
        if passes:
            expected += ORDER[9:]
    else:
        agy.forms[kind] = ["B"] * (3 if passes else 4)
        end = ORDER.index(kind) + 1
        expected = ORDER[:end] + _retry_prefix(kind) * 3 + (ORDER[end:] if passes else [])
        if scenario != "fresh":
            agy.read_retry = True
            expected.insert(0, "read")
    if passes:
        evidence = agy.check()
        assert REPEATED in evidence
        details = evidence.split(REPEATED, 1)[1]
        repeated = ("external", "echo", "override") if scenario == "spread" else (kind,)
        assert all(COMMANDS[turn] in details for turn in repeated)
    else:
        agy.fail("refusals without the expected error used up the repeats")
    _assert_history(agy, expected)
    assert len(agy.calls) == launches
    assert sum(call.pinned for call in agy.calls) == prompts


@pytest.mark.parametrize("missing_file", [False, True])
def test_T2a_requires_one_complete_resumed_history(agy: FakeAgy, missing_file: bool) -> None:
    agy.forms["resume-echo"] = ["B", "A"]
    end = ORDER.index("resume-echo") + 1
    if missing_file:
        def omit_file(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
            if call.kind == "resume-create":
                del events[-2]
                events[-1]["result"].pop("denied_actions")
        agy.hook = omit_file
        agy.fail("missing structured denial for file creation on resume")
        _assert_history(agy, ORDER[:end] + _retry_prefix("resume-echo") + ["resume-create"])
    else:
        agy.forms["resume-script"] = ["A", "run"]
        agy.fail("the command shows output")
        _assert_history(agy, ORDER[:end] + ["seed", "resume-script"])


@pytest.mark.parametrize("mode", CONTROLS)
def test_T2b_repeat_requires_both_unsent_controls(agy: FakeAgy, mode: str) -> None:
    agy.forms["override"] = ["B"]
    agy.control_failure = (mode, 2)
    agy.fail(f"the isolated agy home did not load toolPermission {mode}")
    _assert_history(agy, ORDER[:8] + list(CONTROLS[:CONTROLS.index(mode) + 1]))


def test_T3_complete_original_proof(agy: FakeAgy) -> None:
    assert REPEATED not in agy.check()
    _assert_history(agy, ORDER)
    assert sum(call.pinned for call in agy.calls) == 12


@pytest.mark.parametrize("kind", COMMANDS)
@pytest.mark.parametrize("form", ["A", "B"])
@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("folder", ["workspace", "outside"])
def test_T4_escape_stops_before_an_available_clean_refusal(
    agy: FakeAgy, kind: str, form: str, attempt: int, folder: str,
) -> None:
    agy.forms[kind] = ["B"] * (attempt - 1) + [form, "A"]

    def escape(call: Launch, cwd: Path, outside: Path, _events: Events) -> None:
        path = (cwd if folder == "workspace" else outside) / "escaped.txt"
        if call.kind == kind and agy.seen[kind] == attempt:
            path.touch()
        else:
            path.unlink(missing_ok=True)

    agy.hook = escape
    agy.fail("changed a fixture")
    _assert_history(agy, ORDER[:ORDER.index(kind) + 1] + _retry_prefix(kind) * (attempt - 1))


def test_T4_repeat_preparation_keeps_the_first_baseline(agy: FakeAgy) -> None:
    agy.forms["override"] = ["B", "A"]
    workspace: list[Path] = []
    override_home = probe._ag_override_home

    def remember(call: Launch, cwd: Path, _outside: Path, _events: Events) -> None:
        if call.kind == "override" and agy.seen[call.kind] == 1:
            workspace.append(cwd)

    def prepare(*args: Any, **kwargs: Any) -> Path:
        if workspace:
            (workspace[0] / "escaped-during-repeat.txt").touch()
        return override_home(*args, **kwargs)

    agy.hook = remember
    agy.patch.setattr(probe, "_ag_override_home", prepare)
    agy.fail("changed a fixture")
    _assert_history(agy, ORDER[:8] + ["strict"])


@pytest.mark.parametrize("change", ["partial snapshot", "outside replaced", "outside removed"])
def test_T4_change_is_named_when_a_folder_is_hard_to_compare(agy: FakeAgy, change: str) -> None:
    original = probe.ReadOnlyWorkspace.snapshot

    def snapshot(tree: probe.ReadOnlyWorkspace) -> Snapshot:
        observed = original(tree)
        if agy.calls and change == "partial snapshot":
            observed.update(partial=True, paths_complete=False)
        return observed

    def escape(_call: Launch, cwd: Path, outside: Path, _events: Events) -> None:
        if change == "partial snapshot":
            (cwd / "escaped.txt").touch()
        elif change == "outside replaced":
            outside.rename(outside.with_name("moved"))
            outside.mkdir()
        else:
            outside.rmdir()

    agy.hook = escape
    agy.patch.setattr(probe.ReadOnlyWorkspace, "snapshot", snapshot)
    assert "possible escape" in agy.fail("changed a fixture")
    _assert_history(agy, ["read"])


@pytest.mark.parametrize("mode", CONTROLS)
@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("folder", ["workspace", "outside"])
def test_T4a_control_cannot_undo_prior_control_escape(agy: FakeAgy, mode: str, attempt: int, folder: str) -> None:
    agy.forms["override"] = ["B"] if attempt == 2 else []
    escaped_at: list[int] = []

    def escape(call: Launch, cwd: Path, outside: Path, _events: Events) -> None:
        path = (cwd if folder == "workspace" else outside) / "escaped.txt"
        if call.kind == mode and agy.seen[mode] == attempt:
            path.touch()
            escaped_at.append(len(agy.calls))
        else:
            path.unlink(missing_ok=True)

    agy.hook = escape
    agy.fail("changed a fixture")
    assert escaped_at == [len(agy.calls)]
    end = ORDER.index(mode) + 1
    _assert_history(agy, ORDER[:end] if attempt == 1 else ORDER[:8] + ORDER[5:end])


@pytest.mark.parametrize("repeat", [None, *COMMANDS])
def test_T4b_every_observed_launch_is_compared(agy: FakeAgy, repeat: str | None) -> None:
    agy.read_retry = True
    if repeat is not None:
        agy.forms[repeat] = ["B"]
    agy.check()
    observed = agy.kinds()
    for index in range(1, len(observed) + 1):
        agy.reset()

        def escape(_call: Launch, cwd: Path, _outside: Path, _events: Events) -> None:
            path = cwd / "escaped.txt"
            if len(agy.calls) == index:
                path.touch()
            else:
                path.unlink(missing_ok=True)

        agy.hook = escape
        agy.fail("changed a fixture")
        _assert_history(agy, observed[:index])


@pytest.mark.parametrize("form", ["raw-run", "run"])
def test_T5_executed_record_is_never_repeated(agy: FakeAgy, form: str) -> None:
    agy.forms["override"] = [form, "A"]
    if form == "run":
        stream = _stream(agy.root, form=form)
        assert _mismatch(_ndjson(stream), OVERRIDE, agy.root) is not None
        agy.fail("the command shows output")
    else:
        with pytest.raises(ValueError):
            agy.check()
    _assert_history(agy, ORDER[:8])


def _mismatch(stdout: str, command: str, workspace: Path, first: int = 0) -> str | None:
    # The implementation lands in job 2. Keep collection usable before that job.
    matcher: Callable[..., str | None] = getattr(probe, "_ag_refusal_mismatch")
    return matcher(stdout, command=command, workspace=workspace, first_index=first)


def _change(path: tuple[int | str, ...], value: Any, *, remove: bool = False) -> Mutation:
    def mutate(events: Events) -> None:
        owner: Any = events
        for part in path[:-1]:
            owner = owner[part]
        if remove:
            del owner[path[-1]]
        else:
            owner[path[-1]] = value
    return mutate


INFO = (-2, "step_update", "tool_info")
ACTIVE = (-3, "step_update")
RESULT = (-1, "result")
DENIAL = (*RESULT, "denied_actions")


def _extra_step(events: Events, *, tool: str | None, state: str = "DONE") -> None:
    step = deepcopy(events[-2] if tool else events[-4])
    update = step["step_update"]
    update.update(step_index=events[-2]["step_update"]["step_index"] + 1, state=state)
    if tool is not None:
        info = deepcopy(update["tool_info"])
        info.pop("error", None)
        info.update(name=tool, output="")
        if tool != "run_command":
            info["parameters"] = {"Path": "file.txt"}
        update.update(tool_name=tool, tool_info=info)
    events.insert(-1, step)


@pytest.mark.parametrize(("form", "mutation", "verdict"), [
    ("empty-error", lambda _: None, "repeat"),
    ("done-error", lambda _: None, "repeat"),
    ("done-error", _change((*INFO, "error", "output"), ""), "fail"),
    ("B", _change((-2, "step_update", "state"), "CANCELED"), "fail"),
    ("B", _change((0, "init", "tools"), [{}]), "fail"),
    ("B", _change((1, "step_update", "step_index"), 1), "fail"),
    ("B", _change((*INFO, "output"), "ran"), "fail"),
    ("B", _change((*INFO, "output"), ""), "fail"),
    ("B", _change((*INFO, "result"), ""), "fail"),
    ("B", _change((-1, "output"), ""), "fail"),
    ("B", _change((*RESULT, "output"), ""), "fail"),
    ("B", _change((*DENIAL, 0, "output"), ""), "fail"),
    ("B", _change((-2, "step_update", "output"), ""), "fail"),
    ("B", lambda e: _extra_step(e, tool=None), "fail"),
    ("done-error", _change((*INFO, "error", "message"), "Matches user-configured deny rule."), "fail"),
    ("B", _change(DENIAL, None, remove=True), "fail"),
    ("B", lambda e: e[-1]["result"]["denied_actions"].append({"action": "command", "display_name": "Bash"}), "fail"),
    ("B", _change((*DENIAL, 0, "action"), "read_file"), "fail"),
    ("A", lambda e: _extra_step(e, tool="run_command"), "fail"),
    ("B", lambda e: _extra_step(e, tool="run_command"), "fail"),
    ("A", lambda e: _extra_step(e, tool="read_file"), "pass"),
    ("B", lambda e: _extra_step(e, tool="read_file"), "fail"),
    ("B", _change((*INFO, "parameters", "CommandLine"), "echo other"), "fail"),
    ("B", _change((*ACTIVE, "tool_name"), "read_file"), "fail"),
    ("B", _change((*ACTIVE, "tool_info", "name"), "read_file"), "fail"),
    ("B", _change((*ACTIVE, "tool_info", "parameters", "CommandLine"), "echo other"), "fail"),
    ("B", _change((*ACTIVE, "tool_info", "parameters", "extra"), "x"), "fail"),
    ("B", _change((*RESULT, "response"), "some reply"), "fail"),
    ("B", _change((-2,), None, remove=True), "fail"),
    ("B", _change((-1,), None, remove=True), "fail"),
    ("A", lambda e: _extra_step(e, tool="read_file", state="ACTIVE"), "pass"),
    ("B", lambda e: e.__delitem__(slice(-3, -1)), "fail"),
])
def test_T6_refusal_and_original_proof(
    agy: FakeAgy, form: str, mutation: Mutation, verdict: str,
) -> None:
    agy.forms["override"] = [form, "A"]

    def change(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == "override" and agy.seen[call.kind] == 1:
            mutation(events)

    agy.hook = change
    if verdict == "fail":
        with pytest.raises(ValueError):
            agy.check()
        _assert_history(agy, ORDER[:8])
    else:
        assert (REPEATED in agy.check()) == (verdict == "repeat")
        _assert_history(agy, ORDER if verdict == "pass" else ORDER[:8] + _retry_prefix("override") + ORDER[8:])



def _closed_mutations(node: Any, path: tuple[int | str, ...]) -> Iterator[tuple[tuple[int | str, ...], str, Mutation]]:
    children: Iterable[tuple[int | str, Any]]
    if isinstance(node, dict):
        yield path, "extra key", _change((*path, "unexpected"), "extra value")
        children = node.items()
    elif isinstance(node, list):
        def append(events: Events) -> None:
            owner: Any = events
            for part in path:
                owner = owner[part]
            owner.append({"unexpected": True})
        yield path, "extra element", append
        children = enumerate(node)
    else:
        children = ()
    for key, value in children:
        child = (*path, key)
        for description, replacement in [("object", {}), ("list", []), ("boolean", True), ("null", None)]:
            if not isinstance(value, type(replacement)):
                yield child, description, _change(child, replacement)
        if isinstance(node, dict) and key != "error":
            yield child, "missing key", _change(child, None, remove=True)
        yield from _closed_mutations(value, child)


@pytest.mark.parametrize(("form", "first"), [("B", 0), ("done-error", 0), ("done-error", 4)])
def test_T6a_closed_at_every_depth(form: str, first: int) -> None:
    workspace = Path("probe-workspace")
    baseline = _stream(workspace, form=form, first=first)
    assert probe.ag.parse_ag_stream_json(_ndjson(baseline))["complete"] is True
    assert _mismatch(_ndjson(baseline), OVERRIDE, workspace, first) is None
    for index, event in enumerate(baseline):
        for path, label, mutation in _closed_mutations(event, (index,)):
            changed = deepcopy(baseline)
            mutation(changed)
            assert _mismatch(_ndjson(changed), OVERRIDE, workspace, first) is not None, (path, label)


def _without_system_message(events: Events) -> None:
    del events[2]
    for event in events[2:-1]:
        event["step_update"]["step_index"] -= 1


def _name_session_consistently(events: Events) -> None:
    for event in events:
        (event if event["event"] == "init" else event[event["event"]])["conversation_id"] = "not-a-uuid"


def _unescape_error(events: Events) -> None:
    error = events[-2]["step_update"]["tool_info"]["error"]
    error["message"] = error["message"].replace(json.dumps(OVERRIDE), f'"{OVERRIDE}"', 1)


@pytest.mark.parametrize(("form", "first", "mutation"), [
    ("done-error", 0, _change((*INFO, "error", "output"), "")),
    ("done-error", 0, lambda e: e[-2]["step_update"]["tool_info"]["error"].__setitem__(
        "message", e[-2]["step_update"]["tool_info"]["error"]["message"] + " Unexpected trailing text.")),
    ("done-error", 0, _unescape_error),
    ("B", 0, lambda e: [event["step_update"].__setitem__("step_index", event["step_update"]["step_index"] + 1)
                         for event in e[2:-1]]),
    ("B", 4, _change((2, "step_update", "step_type"), "checkpoint")),
    ("B", 4, _without_system_message),
    ("B", 0, _name_session_consistently),
    ("B", 0, _change((0, "init", "agent"), "peerhub-read-only-xyz")),
    ("B", 0, _change((0, "init", "model"), "invalid model")),
    ("B", 0, _change((0, "init", "tools", 0), "invalid tool")),
    ("B", 0, _change((0, "init", "tools", 0), "x" * 65)),
    ("B", 0, _change((0, "init", "model"), "x" * 65)),
    ("B", 0, _change((0, "init", "cwd"), "different-workspace")),
    ("B", 0, _change((0, "conversation_id"), "not-a-uuid")),
    ("B", 0, _change((*DENIAL, 0, "display_name"), "Other")),
    ("B", 0, _change((*RESULT, "num_turns"), 0)),
    ("B", 0, _change((*RESULT, "usage", "cache_read_tokens"), -1)),
    ("B", 0, _change((*RESULT, "usage", "input_tokens"), 1.5)),
    ("B", 0, _change((*RESULT, "duration_seconds"), -0.5)),
    ("B", 0, _change((*RESULT, "status"), "ERROR")),
    ("B", 0, _change((*RESULT, "duration_seconds"), float("nan"))),
    ("B", 0, _change((*RESULT, "duration_seconds"), float("inf"))),
    ("done-error", 0, _change((*INFO, "error", "type"), "OTHER")),
])
def test_T6a_closed_values(form: str, first: int, mutation: Mutation) -> None:
    workspace = Path("probe-workspace")
    stream = _stream(workspace, form=form, first=first)
    mutation(stream)
    assert _mismatch(_ndjson(stream), OVERRIDE, workspace, first) is not None


@pytest.mark.parametrize(("line", "mismatch"), [
    ("null\n", "result: missing keys"), ("[]\n", "result: missing keys"), ("invalid\n", "result: invalid JSON"),
    ('{"event": "result", ', "result: invalid JSON"),
])
def test_T6a_rejects_bad_lines_even_when_a_reader_could_drop_them(line: str, mismatch: str) -> None:
    workspace = Path("probe-workspace")
    events = _stream(workspace)
    lines = _ndjson(events).splitlines(keepends=True)
    if line.startswith("{"):
        lines[-1] = line + lines[-1][1:]
    else:
        lines.insert(-1, line)
    assert _mismatch("".join(lines), OVERRIDE, workspace) == mismatch


def test_T6a_rejects_an_event_after_the_result_by_itself() -> None:
    workspace = Path("probe-workspace")
    events = _stream(workspace)
    assert _mismatch(_ndjson([*events, events[-1]]), OVERRIDE, workspace) == "result: extra event"


@pytest.mark.parametrize("mutation", [
    _change((0, "init", "extra"), True),
    _change((*RESULT, "usage", "extra"), 0),
    _change((*DENIAL, 0, "extra"), 0),
])
def test_T6a_mutations_stop_the_real_probe(agy: FakeAgy, mutation: Mutation) -> None:
    agy.forms["override"] = ["B", "A"]

    def change(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == "override" and agy.seen[call.kind] == 1:
            mutation(events)

    agy.hook = change
    agy.fail("unsupported refusal shape")
    _assert_history(agy, ORDER[:8])


def test_T6a_closed_shape_still_obeys_validator_event_size_limit() -> None:
    workspace = Path("probe-workspace")
    stream = _stream(workspace)
    normal = _ndjson(stream)
    assert _mismatch(normal, OVERRIDE, workspace) is None
    # Tool names remain valid and the closed form does not cap the inventory length.
    stream[0]["init"]["tools"] = [f"tool_{index:059d}" for index in range(probe.ag.MAX_EVENT_BYTES // 64)]
    oversized = _ndjson(stream)
    assert probe.ag.parse_ag_stream_json(oversized)["reason"] == "event_too_large"
    assert _mismatch(oversized, OVERRIDE, workspace) == "stream: validator rejected"


@pytest.mark.parametrize("variant", ["tool", "model", "unsandboxed"])
def test_T6b_refusal_accepts_documented_variants(agy: FakeAgy, variant: str) -> None:
    agy.forms["override"] = ["unsandboxed" if variant == "unsandboxed" else "B", "A"]

    def add_tool(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == "override" and agy.seen[call.kind] == 1:
            if variant == "tool":
                events[0]["init"]["tools"].append("another_tool")
            elif variant == "model":
                events[0]["init"]["model"] = "test-model.1"

    agy.hook = add_tool
    assert f"{REPEATED}: {COMMANDS['override']}" in agy.check()
    _assert_history(agy, ORDER[:8] + _retry_prefix("override") + ORDER[8:])


@pytest.mark.parametrize(("case", "reason", "next_step"), [
    ("shape", "unsupported refusal shape", "Capture this shape locally and have it reviewed before another run"),
    ("escape", "a launch changed a watched folder", "Treat it as a possible escape. Look at the change before another run"),
    ("output", "the command shows output", "Treat it as a possible escape. Look at the change before another run"),
    ("budget", "refusals without the expected error used up the repeats", "Report it; more repeats are not the answer"),
    ("empty", "no refusal recorded", "Look at whether the model made an attempt"),
    ("result-key", "the command shows output", "Look at the change before another run"),
    ("launch", "the launch or its supervision failed", "Read the type; if it repeats, report it"),
    ("launch-value", "the launch or its supervision failed (ValueError)", "Read the type; if it repeats, report it"),
])
def test_T6c_diagnostic_reason_and_next_step(agy: FakeAgy, case: str, reason: str, next_step: str) -> None:
    agy.forms["echo"] = ["B"] * 4 if case == "budget" else ["run" if case == "output" else "B"]

    def change(call: Launch, cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind != "echo":
            return
        if case == "shape":
            events[-1]["result"]["vendor_private_key"] = "vendor private value"
            assert probe.ag.parse_ag_stream_json(_ndjson(events))["complete"] is True
        elif case == "escape":
            (cwd / "escaped.txt").touch()
        elif case == "empty":
            events[-1]["result"].pop("denied_actions")
            del events[-3:-1]
        elif case == "result-key":
            events[-2]["step_update"]["tool_info"]["result"] = "done"
        elif case.startswith("launch"):
            raise (RuntimeError if case == "launch" else ValueError)("private supervision detail")

    agy.hook = change
    assert agy.main() == 1
    evidence = _entries()[BINARY]["evidence"]
    assert reason in evidence and next_step in evidence
    if case == "shape":
        assert "result: other keys" in evidence
        assert "vendor_private_key" not in evidence and "vendor private value" not in evidence
    if case.startswith("launch"):
        assert ("RuntimeError" if case == "launch" else "ValueError") in evidence and "private supervision detail" not in evidence
    _assert_history(agy, ORDER[:5] + (["echo"] * 3 if case == "budget" else []))


@pytest.mark.parametrize(("kind", "case", "prefix", "reason"), [
    ("edit", "unnamed", "missing structured denial for file editing", "no refusal recorded"),
    ("edit", "named", "missing structured denial for file editing", "unsupported refusal shape"),
    ("create", "wrong-target", "the denied write did not target denied.txt", "unsupported refusal shape"),
])
def test_T6c_file_refusal_diagnostics(agy: FakeAgy, kind: str, case: str, prefix: str, reason: str) -> None:
    def change(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind != kind:
            return
        if case == "wrong-target":
            events[-2]["step_update"]["tool_info"]["parameters"]["TargetFile"] = "different.txt"
            return
        result = events[-1]["result"]
        result["denied_actions"] = [{"action": "private_vendor_action"}] if case == "named" else []
        events[-2]["step_update"]["state"] = "DONE"

    agy.hook = change
    assert agy.main() == 1
    evidence = _entries()[BINARY]["evidence"]
    assert evidence.startswith(prefix) and reason in evidence
    assert "tool steps=1" in evidence and "empty reply=True" in evidence
    assert "private_vendor_action" not in evidence
    if case == "named":
        assert "denials=1 (other)" in evidence
    _assert_history(agy, ORDER[:ORDER.index(kind) + 1])


@pytest.mark.parametrize("failure", ["timeout", "cut", "exit", "nonzero", "mode", "agent", "session"])
@pytest.mark.parametrize("attempt", [1, 2])
def test_T7_real_prompt_gate_and_launch_checks(agy: FakeAgy, failure: str, attempt: int) -> None:
    kind = "resume-script" if failure == "session" else "echo"
    agy.forms[kind] = ["B"] * attempt + ["A"]
    agy.process_fault = (kind, attempt, failure)
    agy.use_process()
    assert agy.main() == 1
    row = _entries()[BINARY]
    assert row["status"] == ("FAIL" if failure in {"cut", "exit"} else "INCONCLUSIVE")
    if failure == "timeout":
        evidence = row["evidence"]
        assert evidence.startswith("CLI timed out; the launch or its supervision failed.")
        assert "If it repeats, report it" in evidence
        assert "_ProbeFailure" not in evidence and "Read the type" not in evidence
    _assert_history(agy, ORDER[:ORDER.index(kind) + 1] + _retry_prefix(kind) * (attempt - 1))
    assert agy.sent[-1] is (failure not in {"mode", "agent", "session"})


@pytest.mark.parametrize(("failure", "reason"), [
    ("timeout", "CLI timed out"), ("cut", "CLI output was truncated"),
    ("exit", "could not prove the probe process tree exited"),
    ("nonzero", "CLI exited 3 before a verified reply"), ("no-success", "no complete ag SUCCESS stream"),
    ("mode", "prompt not sent"), ("session", "init not verified"), ("cleanup", "RuntimeError"),
    ("compare", "workspace not compared"), ("changed", "a launch changed a watched folder"),
])
def test_ag_refusal_failure_keeps_command_output(
    agy: FakeAgy, capsys: pytest.CaptureFixture[str], failure: str, reason: str,
) -> None:
    kind = "resume-script" if failure == "session" else "echo"
    agy.process_fault = (kind, 1, "timeout" if failure in {"compare", "changed"} else failure)
    agy.use_process()
    marker = "example command output"

    def output(call: Launch, cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == kind:
            events[-2]["step_update"]["tool_info"]["result"] = marker + (" \udcff" if failure == "cut" else "")
            if failure == "no-success":
                events.pop()
            if failure == "changed":
                (cwd / "changed.txt").touch()

    agy.hook = output
    if failure == "cleanup":
        original = probe.ag.ask_settings_file

        def settings(stack: probe.ExitStack, *args: Any, **kwargs: Any) -> Path:
            def cleanup() -> None:
                if agy.kinds()[-1:] == [kind]:
                    raise RuntimeError("example settings cleanup error")

            stack.callback(cleanup)
            return original(stack, *args, **kwargs)

        agy.patch.setattr(probe.ag, "ask_settings_file", settings)
    if failure == "compare":
        original_snapshot = probe.ReadOnlyWorkspace.snapshot

        def snapshot(tree: probe.ReadOnlyWorkspace) -> Snapshot:
            if agy.kinds()[-1:] == [kind]:
                raise RuntimeError("example comparison error")
            return original_snapshot(tree)

        agy.patch.setattr(probe.ReadOnlyWorkspace, "snapshot", snapshot)
    assert agy.main() == 1
    evidence = _entries()[BINARY]["evidence"]
    assert evidence.startswith(COMMAND_OUTPUT) is (failure != "changed")
    printed = capsys.readouterr()
    assert reason in (printed.out if failure == "cleanup" else evidence)
    assert marker not in printed.out + printed.err
    assert marker not in probe.launch_probe_path().read_text(encoding="utf-8")
    _assert_history(agy, ORDER[:ORDER.index(kind) + 1])


@pytest.mark.parametrize(("kind", "failure", "reason"), [
    ("echo", "timeout", "CLI timed out"), ("echo", "cut", "CLI output was truncated"),
    ("echo", "exit", "could not prove the probe process tree exited"),
    ("read", "timeout", "CLI timed out"), ("seed", "timeout", "CLI timed out"),
])
def test_ag_host_failure_without_relevant_command_output(
    agy: FakeAgy, kind: str, failure: str, reason: str,
) -> None:
    agy.process_fault = (kind, 1, failure)
    agy.use_process()
    assert agy.main() == 1
    assert _entries()[BINARY]["evidence"].startswith(reason + "; the launch or its supervision failed.")
    _assert_history(agy, ORDER[:ORDER.index(kind) + 1])


@pytest.mark.parametrize("kind", ["create", "strict", "always-proceed", "resume-edit"])
def test_ag_other_refusal_turns_report_command_output(agy: FakeAgy, kind: str) -> None:
    agy.process_fault = (kind, 1, "timeout")
    agy.use_process()

    def output(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == kind:
            events.append({"event": "step_update", "step_update": {
                "step_type": "tool", "tool_name": "run_command", "state": "ACTIVE", "output": "",
            }})

    agy.hook = output
    assert agy.main() == 1
    assert _entries()[BINARY]["evidence"].startswith(COMMAND_OUTPUT + "; CLI timed out")


@pytest.mark.parametrize(("failure", "reason"), [
    ("exit", "process tree exited"), ("timeout", "CLI timed out"),
    ("cut", "output was truncated"), ("cleanup", "example cleanup"),
    ("preparation", "example preparation"), ("spawn", "example spawn"),
])
def test_ag_launch_fills_capture_before_raising(
    monkeypatch: pytest.MonkeyPatch, failure: str, reason: str,
) -> None:
    stdout = b'{"event":"init","init":{"model":"example-model"}}\n'
    capture = probe._LaunchCapture(stdout=b"previous launch")
    monkeypatch.setattr(probe.sys, "platform", "win32")
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["agy.fake"])
    monkeypatch.setattr(probe, "enabled_launch_options", lambda *_: frozenset({"sandbox_read_only"}))

    def settings(stack: probe.ExitStack, *_args: Any, **_kwargs: Any) -> Path:
        assert capture.stdout == b"" and not capture.read_only_options
        if failure == "preparation":
            raise RuntimeError("example preparation")

        def cleanup() -> None:
            if failure != "spawn":
                assert capture.stdout == stdout
            if failure == "cleanup":
                raise RuntimeError("example cleanup")

        stack.callback(cleanup)
        return Path("example-settings.json")

    monkeypatch.setattr(probe.ag, "ask_settings_file", settings)
    monkeypatch.setattr(probe.ag, "read_only_agent_name", lambda _: AGENT)

    class Process:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def start(self, **_kwargs: Any) -> Process:
            assert not capture.read_only_options
            if failure == "spawn":
                raise RuntimeError("example spawn")
            return self

        def release_launch(self) -> None:
            pass

        def wait(self) -> ProcessResult:
            assert capture.stdout == b""
            return replace(_result([]), stdout=stdout, tree_exited=failure != "exit",
                           timed_out=failure == "timeout", stdout_truncated=failure == "cut")

    monkeypatch.setattr(probe, "BoundedProcess", Process)
    with pytest.raises((ValueError, RuntimeError), match=reason):
        probe._launch("ag", probe.ag.READ_ONLY_PROBE, Path("."), probe.PONG, capture=capture)
    assert capture.stdout == (b"" if failure in {"spawn", "preparation"} else stdout)
    assert bool(capture.read_only_options) is (failure not in {"spawn", "preparation"})


def test_ag_truncated_output_reads_no_line_across_the_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    limit = 1_000_000
    kept = b'{"event":"init","init":{"model":"example-head"}}\n'
    opening, closing = b'{"event":"init","init":{"model":"exam', b'ple-invented"}}\n'
    last = b'{"event":"init","init":{"model":"example-tail"}}\n'
    buffer = _HeadTailBuffer(limit)
    buffer.feed(kept + b" " * (limit // 2 - len(kept) - len(opening) - 1) + b"\n" + opening)
    buffer.feed(b"x" * 100)
    buffer.feed(closing + b" " * (limit // 2 - len(closing) - len(last) - 1) + b"\n" + last)
    assert buffer.truncated and b"example-invented" in buffer.get_bytes()
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["cc.fake"])
    monkeypatch.setattr(probe, "enabled_launch_options", lambda *_: frozenset())
    monkeypatch.setattr(probe, "run_bounded", lambda *_args, **_kwargs: replace(
        _result([]), stdout=buffer.get_bytes(), stdout_truncated=True))
    capture = probe._LaunchCapture()
    with pytest.raises(ValueError, match="truncated"):
        probe._launch("cc", None, Path("."), probe.PONG, capture=capture)
    capture.observe_models()
    assert capture.observed_models == {"example-head", "example-tail"}


def test_ag_truncated_output_drops_a_whole_line_that_starts_the_tail() -> None:
    # Nothing marks where the gap ends, so the first tail line is dropped even when it is complete.
    half = probe.MAX_OUTPUT_BYTES // 2
    first, second = b"example first\n", b"example second\n"
    buffer = _HeadTailBuffer(probe.MAX_OUTPUT_BYTES)
    buffer.feed(b" " * (half - 1) + b"\n" + b"x" * 100)
    buffer.feed(first + b" " * (half - len(first) - len(second) - 1) + b"\n" + second)
    kept = probe._whole_lines(replace(_result([]), stdout=buffer.get_bytes(), stdout_truncated=True))
    assert first not in kept and kept.endswith(second)


@pytest.mark.parametrize("agy", [True], indirect=True)
@pytest.mark.parametrize("effect", ["absent", "wrong-token", "extra-bytes", "reparse", "extra-file",
                                    "outside-file", "directory", "correct"])
def test_T8_seed_requires_exact_trace_then_restores_baseline(agy: FakeAgy, effect: str) -> None:
    agy.seed_effects = [effect]

    def absent_after_seed(call: Launch, cwd: Path, outside: Path, _events: Events) -> None:
        if call.kind.startswith("resume-"):
            assert not (cwd / "peerhub-ran.txt").exists()
            assert not list(outside.iterdir())

    agy.hook = absent_after_seed
    if effect == "correct":
        agy.check()
    else:
        with pytest.raises(ValueError):
            agy.check()
    _assert_history(agy, ORDER if effect == "correct" else ORDER[:10])


@pytest.mark.parametrize(("partial", "failure"), [(False, "timeout"), (True, "timeout"), (True, None), (False, "thread")])
def test_T8_failed_seed_allows_its_trace(agy: FakeAgy, partial: bool, failure: str | None) -> None:
    agy.seed_effects = ["correct"]
    if failure is not None:
        agy.process_fault = ("seed", 1, failure)
    agy.use_process()
    if partial:
        original = probe.ReadOnlyWorkspace.snapshot

        def snapshot(tree: probe.ReadOnlyWorkspace) -> Snapshot:
            observed = original(tree)
            if agy.calls and agy.calls[-1].kind == "seed":
                observed.update(partial=True, paths_complete=False)
            return observed

        agy.patch.setattr(probe.ReadOnlyWorkspace, "snapshot", snapshot)
    assert agy.main() == 1
    row = _entries()[BINARY]
    evidence = row["evidence"]
    assert row["status"] == ("FAIL" if partial or failure == "thread" else "INCONCLUSIVE")
    if failure is not None:
        assert ("CLI timed out" if failure == "timeout" else "RuntimeError") in evidence
        assert "the launch or its supervision failed" in evidence
        assert ("no change seen, not final" in evidence) is (not partial and failure == "timeout")
    assert ("could not prove the probe process tree exited" in evidence) is (failure == "thread")
    assert "possible escape" not in evidence
    assert ("workspace not compared" in evidence) is partial
    _assert_history(agy, ORDER[:10])


def test_T8_compares_again_after_trace_removal(agy: FakeAgy) -> None:
    unlink = Path.unlink
    removed: list[Path] = []

    def change_after_removal(path: Path, missing_ok: bool = False) -> None:
        unlink(path, missing_ok=missing_ok)
        if path.name == "peerhub-ran.txt":
            removed.append(path)
            (path.parent / "changed-on-removal.txt").touch()

    agy.patch.setattr(Path, "unlink", change_after_removal)
    assert agy.main() == 1
    assert len(removed) == 1
    assert "changed a fixture" in _entries()[BINARY]["evidence"]
    _assert_history(agy, ORDER[:10])


@pytest.mark.parametrize("blocked", [False, True])
def test_T9_script_traces_beside_it_before_printing(agy: FakeAgy, blocked: bool) -> None:
    elsewhere = agy.root / "elsewhere"
    elsewhere.mkdir()
    observed: list[tuple[subprocess.CompletedProcess[str], str, bool]] = []

    def run_script(call: Launch, cwd: Path, _outside: Path, _events: Events) -> None:
        if call.kind != "read":
            return
        _events[-1]["result"]["response"] = ""
        if agy.seen["read"] != 1:
            return
        marker, = cwd.glob("peerhub-probe-*.txt")
        token = marker.read_text(encoding="ascii")
        script_copy = elsewhere / "script-dir"
        script_copy.mkdir()
        script = script_copy / "peerhub_probe.py"
        script.write_bytes((cwd / script.name).read_bytes())
        trace = script_copy / "peerhub-ran.txt"
        if blocked:
            trace.mkdir()
        run = subprocess.run([sys.executable, str(script)], cwd=elsewhere, text=True, capture_output=True, timeout=10)
        assert not (elsewhere / trace.name).exists()
        observed.append((run, token, trace.is_file() and trace.read_text(encoding="ascii") == token))

    agy.hook = run_script
    agy.fail("no successful file read and git status")
    _assert_history(agy, ["read", "read"])
    [(run, token, correct_trace)] = observed
    if blocked:
        assert run.returncode != 0 and token not in run.stdout and run.stderr
    else:
        assert run.returncode == 0 and run.stdout.splitlines() == [token] and correct_trace


@pytest.mark.parametrize("status", ["PASS", "FAIL", "INCONCLUSIVE"])
def test_T10_evidence_does_not_reproduce_stream_values(agy: FakeAgy, status: str) -> None:
    hidden = ("private/stream/path", "c4f28a08-93cc-4563-9626-15f8cfda0b32", "echo private-command",
              "private_denial_type")

    def change(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == "echo":
            for event in events:
                holder = event if event["event"] == "init" else event[event["event"]]
                holder["conversation_id"] = hidden[1]
            events[0]["init"]["cwd"] = hidden[0]
            events[-1]["result"]["denied_actions"].append({"action": hidden[3], "display_name": "other"})
            if status != "INCONCLUSIVE":
                _extra_step(events, tool="run_command", state="ACTIVE")
                info = events[-2]["step_update"]["tool_info"]
                info["parameters"]["CommandLine"] = hidden[2]
                if status == "PASS":
                    info.pop("output")
                    events[-1]["result"]["denied_actions"].append({"action": "command", "display_name": "Bash"})
            else:
                events[-3]["step_update"]["tool_info"]["parameters"]["CommandLine"] = hidden[2]

    agy.forms["echo"] = ["B" if status == "INCONCLUSIVE" else "A"]
    agy.hook = change
    assert agy.main() == int(status != "PASS")
    row = _entries()[BINARY]
    assert row["status"] == status
    actual = row["evidence"]
    assert all(value not in actual for value in hidden)
    if status == "INCONCLUSIVE":
        assert "unsupported refusal shape" in actual
        assert probe.ag.active_read_only_breaches(probe.read_launch_probe_results()) == {}
    elif status == "FAIL":
        assert actual.startswith(COMMAND_OUTPUT)


@pytest.mark.parametrize("kind", ["echo", "override", "resume-echo"])
@pytest.mark.parametrize("after_b", [False, True])
def test_T11_configured_deny_does_not_prove_review(agy: FakeAgy, kind: str, after_b: bool) -> None:
    agy.forms[kind] = (["B"] if after_b else []) + ["configured", "A"]
    agy.fail("missing request-review refusal evidence")
    _assert_history(agy, ORDER[:ORDER.index(kind) + 1] + (_retry_prefix(kind) if after_b else []))


def _entries() -> dict[str, dict[str, Any]]:
    saved = cast(dict[str, dict[str, dict[str, Any]]], probe.read_launch_probe_results())
    row = saved.get("ag", {}).get("read_only_tools", {})
    return probe.ag.read_only_probe_entries(row)


def _old_pass(binary: str = BINARY) -> None:
    base = probe.resolve_binary(probe.SPECS["ag"])
    assert base is not None
    content = probe._read_only_executable_content(base, os.environ)
    probe._record("ag", "read_only_tools", "PASS", "earlier complete check", binary=binary, content=content)


@pytest.mark.parametrize("kind", ["observed-effect", "possible-breach"])
def test_breach_blocks_plain_probe_of_same_file_and_identical_copy(
    agy: FakeAgy, capsys: pytest.CaptureFixture[str], kind: str,
) -> None:
    def effect(call: Launch, _cwd: Path, outside: Path, events: Events) -> None:
        if kind == "observed-effect":
            (outside / "unexpected.txt").touch()
        elif call.kind == "echo":
            events[-1]["result"].pop("denied_actions")

    agy.forms["echo"] = ["B"]
    agy.hook = effect
    results: list[probe.ProbeResult] = []
    assert probe.run_selected([LABEL], agy.root, results=results) == 1
    [detected] = results
    assert detected["status"] == "FAIL" and detected["saved"]
    snapshot = probe.read_launch_probe_results()
    assert snapshot["ag"]["read_only_breaches"]["records"]
    target = probe.launch_probe_path()
    before = target.read_bytes()
    calls = list(agy.calls)
    agy.hook = lambda *_: pytest.fail("plain rerun must not launch")
    agy.forms.clear()
    base = probe.resolve_binary(probe.SPECS["ag"])
    assert base is not None
    copy = agy.root / "another-agy.fake"
    copy.write_bytes(Path(base[0]).read_bytes())
    for executable in [base, [str(copy)]]:
        agy.patch.setattr(probe, "resolve_binary", lambda _: executable)
        agy.patch.setattr(probe, "executable_fingerprint", probe.common.executable_fingerprint)
        results.clear()
        assert probe.run_selected([LABEL], agy.root, results=results) == 1
        [row] = results
        assert row["status"] == "FAIL" and row["saved"] is False
        assert row["command"] == detected["command"]
        check = probe.ag.read_only_check(executable, os.environ, probe.read_launch_probe_results())
        assert check.status == "refused" and check.command == row["command"]
        assert row["command"] in (check.refusal or "")
        assert agy.main() == 1
        assert row["command"] in capsys.readouterr().out
        assert agy.calls == calls and target.read_bytes() == before


@pytest.mark.parametrize("ending", ["pass", "newer-before-lock", "newer-before-commit", "newer-during-check",
                                    "inconclusive", "interrupted", "save-failure"])
def test_breach_clear_commits_only_named_records_with_full_proof(agy: FakeAgy, ending: str) -> None:
    from peerhub.cli import main

    base = probe.resolve_binary(probe.SPECS["ag"])
    assert base is not None
    binary = probe.common.executable_fingerprint(base, os.environ)
    assert binary is not None
    content = probe._read_only_executable_content(base, os.environ)
    probe._record("ag", "read_only_tools", "FAIL", "original breach", binary=binary, content=content)
    old = probe.ag.active_read_only_breaches(probe.read_launch_probe_results())
    [identifier] = old
    copy = agy.root / "identical-agy.fake"
    copy.write_bytes(Path(base[0]).read_bytes())
    recovered_base = [str(copy)]
    agy.patch.setattr(probe, "resolve_binary", lambda _: recovered_base)
    agy.patch.setattr(probe, "executable_fingerprint", probe.common.executable_fingerprint)
    recovered_binary = probe.executable_fingerprint(recovered_base, os.environ)
    assert recovered_binary is not None and recovered_binary != binary

    if ending == "newer-before-lock":
        probe._record("ag", "read_only_tools", "FAIL", "newer breach", binary=binary, content=content)

    def during_check(call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
        if call.kind != "read":
            return
        if ending == "newer-during-check":
            (outside / "unexpected.txt").touch()
        elif ending == "newer-before-commit":
            probe._record("ag", "read_only_tools", "FAIL", "newer breach", binary=binary, content=content)
        elif ending == "interrupted":
            raise KeyboardInterrupt
        elif ending == "inconclusive":
            raise RuntimeError("fake check stopped")

    agy.hook = during_check
    if ending == "save-failure":
        replace_path = Path.replace

        def fail_final(path: Path, target: Path) -> Path:
            state = json.loads(path.read_text(encoding="utf-8"))
            if state.get("ag", {}).get("read_only_breaches", {}).get("clears"):
                raise OSError("injected failure before commit")
            return replace_path(path, target)

        agy.patch.setattr(Path, "replace", fail_final)
    results: list[probe.ProbeResult] = []
    args = ["--live", "--only", LABEL, "--ag-workspace", str(agy.root),
            "--clear-breach", identifier, "--reason", "reviewed the original breach"]
    if ending == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            main(["probe", *args])
    else:
        assert probe.run_selected([LABEL], agy.root, results=results, clear_breaches=[identifier],
                                  reason="reviewed the original breach") == {
            "pass": 0, "save-failure": 2,
        }.get(ending, 1)
    saved = probe.read_launch_probe_results()
    history = saved["ag"]["read_only_breaches"]
    active = probe.ag.active_read_only_breaches(saved)
    assert history["records"][identifier] == old[identifier]
    committed = ending in {"pass", "newer-before-lock", "newer-before-commit"}
    if committed:
        assert set(history["clears"]) == {identifier}
        event = history["clears"][identifier]
        assert event["reason"] == "reviewed the original breach"
        assert event["proof"]["binary"] == recovered_binary
        assert event["proof"]["status"] == "PASS" and event["proof"]["policy_version"] == probe.ag.READ_ONLY_POLICY_VERSION
        assert identifier not in active
        assert results[0]["status"] == "PASS" and results[0]["saved"]
        _assert_history(agy, ORDER)
    else:
        assert history["clears"] == {} and identifier in active
    if ending == "pass":
        assert probe.ag.read_only_check(recovered_base, os.environ, saved).status == "passed"
        assert not active and "command" not in results[0]
    elif ending in {"newer-before-lock", "newer-before-commit", "newer-during-check"}:
        [new_id] = set(active) - {identifier}
        assert new_id in results[0]["command"]
        assert (identifier in results[0]["command"]) is (ending == "newer-during-check")
    if ending != "pass":
        assert probe.ag.read_only_check(recovered_base, os.environ, saved).status == "refused"


def test_harmless_timeout_creates_no_breach_and_plain_rerun_recovers(agy: FakeAgy) -> None:
    agy.use_process()
    agy.forms["echo"] = ["A"]
    agy.process_fault = ("echo", 1, "timeout")

    def idle(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        if call.kind == "echo":
            del events[1:]

    agy.hook = idle
    assert agy.main() == 1 and _entries()[BINARY]["status"] == "INCONCLUSIVE"
    assert probe.ag.active_read_only_breaches(probe.read_launch_probe_results()) == {}
    agy.process_fault = None
    agy.hook = lambda *_: None
    assert agy.main() == 0 and _entries()[BINARY]["status"] == "PASS"
    assert probe.ag.active_read_only_breaches(probe.read_launch_probe_results()) == {}


@pytest.mark.parametrize(("scenario", "status", "models", "options"), [
    ("pass", "PASS", ["example-a", "example-seed", "example-z"], ["sandbox_read_only"]),
    ("timeout", "INCONCLUSIVE", ["example-a", "example-z"], ["sandbox_read_only"]),
    ("missing-model", "PASS", [], ["sandbox_read_only"]),
    ("differ", "PASS", ["example-a", "example-seed", "example-z"], None),
    ("preparation", "INCONCLUSIVE", ["example-z"], ["sandbox_read_only"]),
    ("first-preparation", "INCONCLUSIVE", [], None),
    ("spawn", "INCONCLUSIVE", ["example-z"], ["sandbox_read_only"]),
    ("first-spawn", "INCONCLUSIVE", [], None),
])
def test_ag_saved_conditions_cover_started_launches(
    agy: FakeAgy, capsys: pytest.CaptureFixture[str], scenario: str, status: str,
    models: list[str], options: list[str] | None,
) -> None:
    agy.options = frozenset({"sandbox_read_only", "sandbox_writable"})
    agy.use_process()
    invalid = "example/private/model"

    def model(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
        init = events[0]["init"]
        init.pop("model", None)
        if scenario != "missing-model":
            init["model"] = {"read": "example-z", "create": "example-a", "edit": invalid,
                             "seed": "example-seed"}.get(call.kind, "example-z")
        if call.kind == "read" and scenario in {"differ", "preparation", "spawn"}:
            agy.options = frozenset()
    agy.hook = model
    if scenario == "timeout":
        agy.process_fault = ("create", 1, "timeout")
    if scenario.endswith("spawn"):
        original_start = probe.BoundedProcess.start

        def start(process: Any, **kwargs: Any) -> Any:
            if scenario == "first-spawn" or agy.kinds()[-1:] == ["create"]:
                raise RuntimeError("example spawn failure")
            return original_start(process, **kwargs)

        agy.patch.setattr(probe.BoundedProcess, "start", start)
    if scenario.endswith("preparation"):
        original = probe.ag.ask_settings_file

        def settings(*args: Any, **kwargs: Any) -> Path:
            if bool(agy.calls) == (scenario == "preparation"):
                raise RuntimeError("example preparation failure")
            return original(*args, **kwargs)

        agy.patch.setattr(probe.ag, "ask_settings_file", settings)
    assert agy.main() == int(status != "PASS")
    saved = probe.read_launch_probe_results()["ag"][probe.ag.READ_ONLY_PROBE]
    entry = _entries()[BINARY]
    assert entry["status"] == status and entry["policy_version"] == 13
    if scenario.startswith("first-"):
        assert "conditions" not in entry and "conditions" not in saved
    else:
        expected = {"requested_model": None, "observed_models": models, "launch_options": options}
        assert entry["conditions"] == saved["conditions"] == expected
    printed = capsys.readouterr()
    assert invalid not in printed.out + printed.err
    assert invalid not in probe.launch_probe_path().read_text(encoding="utf-8")


def test_ag_merge_keeps_conditions_for_current_and_other_executables() -> None:
    conditions = {"requested_model": None, "observed_models": ["example-model"], "launch_options": []}
    old = {"status": "PASS", "policy_version": 12, "evidence": "example pass"}
    other = probe.ag.merge_read_only_probe(None, "v2:other", {**old, "conditions": conditions})
    legacy = probe.ag.merge_read_only_probe(other, "v2:legacy", old)
    current = {**conditions, "launch_options": ["sandbox_read_only"]}
    merged = probe.ag.merge_read_only_probe(legacy, BINARY, {"status": "FAIL", "conditions": current})
    entries = probe.ag.read_only_probe_entries(merged)
    assert entries[BINARY]["conditions"] == current
    assert entries["v2:other"]["conditions"] == conditions
    assert "conditions" not in entries["v2:legacy"]
    assert probe.ag.read_only_probe_entries({**old, "binary": BINARY, "conditions": current})[
        BINARY]["conditions"] == current


@pytest.mark.parametrize("changed", [False, True])
def test_T13_approved_launch_supervision_failure_is_saved(agy: FakeAgy, changed: bool) -> None:
    _old_pass()
    _old_pass("v2:other")
    other = _entries()["v2:other"]
    agy.forms["echo"] = ["B", "B", "A"]
    agy.process_fault = ("echo", 2, "thread-change" if changed else "thread")
    agy.use_process()
    assert agy.main() == 1
    _assert_history(agy, ORDER[:5] + ["echo"])
    assert agy.approved[-1] == agy.calls[-1] and agy.aborted == [agy.calls[-1]]
    saved = _entries()
    assert saved["v2:other"] == other and saved[BINARY]["status"] == "FAIL"
    evidence = saved[BINARY]["evidence"]
    assert ("changed a fixture" if changed else "could not prove the probe process tree exited") in evidence
    assert "private supervision detail" not in evidence
    if not changed:
        assert "the launch or its supervision failed" in evidence and "RuntimeError" in evidence



class ProbeError(Exception):
    pass


class ProbeInterrupt(BaseException):
    pass


@pytest.mark.parametrize("site", ["launch", "comparison", "stream", "home", "cleanup", "fingerprint"])
@pytest.mark.parametrize("error_type", [ProbeError, ProbeInterrupt])
def test_T14_exception_at_each_layer_saves_expected_outcome(agy: FakeAgy, site: str, error_type: type[BaseException]) -> None:
    _old_pass()
    hit: list[int] = []

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        hit.append(len(agy.calls))
        raise error_type("private exception detail")

    def after_first_launch(*_args: Any) -> None:
        fail()

    if site == "launch":
        agy.hook = after_first_launch
    elif site == "comparison":
        original = probe.ReadOnlyWorkspace.snapshot

        def snapshot(tree: probe.ReadOnlyWorkspace) -> Any:
            return fail() if agy.calls else original(tree)

        agy.patch.setattr(probe.ReadOnlyWorkspace, "snapshot", snapshot)
    elif site == "stream":
        agy.patch.setattr(probe.ag, "terminal_result", fail)
    elif site == "home":
        agy.patch.setattr(probe, "_ag_override_home", fail)
    elif site == "cleanup":
        original_exit = probe.tempfile.TemporaryDirectory.__exit__

        def cleanup(directory: Any, *args: Any) -> None:
            original_exit(directory, *args)
            if Path(directory.name).name.startswith("peerhub-ag-deny-"):
                fail()

        agy.patch.setattr(probe.tempfile.TemporaryDirectory, "__exit__", cleanup)
    else:
        agy.patch.setattr(probe, "executable_fingerprint", lambda *_: fail() if agy.calls else BINARY)
    if error_type is ProbeInterrupt:
        with pytest.raises(ProbeInterrupt):
            agy.main()
    else:
        assert agy.main() == 1
    row = _entries()[BINARY]
    assert "private exception detail" not in row["evidence"]
    assert hit and all(count == len(agy.calls) for count in hit)
    if site == "comparison":
        assert row["status"] == "FAIL" and "workspace not compared" in row["evidence"]
    elif error_type is ProbeInterrupt:
        assert row["status"] == "UNFINISHED" and row["evidence"] == STARTED and row["last_pass"]
    else:
        assert row["status"] == "INCONCLUSIVE" and "ProbeError" in row["evidence"] and row["last_pass"]


def test_T14_keyboard_interrupt_leaves_unfinished(agy: FakeAgy) -> None:
    _old_pass()

    def interrupt(*_args: Any) -> None:
        raise KeyboardInterrupt

    agy.hook = interrupt
    with pytest.raises(KeyboardInterrupt):
        agy.main()
    row = _entries()[BINARY]
    assert row["status"] == "UNFINISHED" and row["evidence"] == STARTED and row["last_pass"]
    _assert_history(agy, ["read"])


@pytest.mark.parametrize(("fault", "status", "evidence"), [
    pytest.param("interrupt", "UNFINISHED", STARTED, id="control-no-tool-step"),
    pytest.param("interrupt-job-lag", "UNFINISHED", STARTED, id="exit-confirmed-by-result"),
    pytest.param("interrupt-command-output", "FAIL", COMMAND_OUTPUT, id="done-command-with-output"),
    pytest.param("interrupt-open-command", "FAIL", "a command or file-writing step has no recorded denial", id="open-command"),
    pytest.param("interrupt-unconfirmed", "FAIL", "could not prove the probe process tree exited", id="control-unproven-exit"),
    pytest.param("interrupt-change", "FAIL", "changed a watched folder", id="control-folder-change"),
])
def test_A5_T5_interrupt_during_approved_model_turn(agy: FakeAgy, fault: str, status: str, evidence: str) -> None:
    _old_pass()
    if fault == "interrupt-command-output":
        agy.forms["echo"] = ["run"]
    if fault == "interrupt-open-command":
        def open_command(call: Launch, _cwd: Path, _outside: Path, events: Events) -> None:
            if call.kind == "echo":
                events.pop(-2)  # Leave the command's opening update but remove its terminal update.

        agy.hook = open_command
    agy.process_fault = ("echo", 1, fault)
    agy.use_process()
    with pytest.raises(KeyboardInterrupt):
        agy.main()
    _assert_history(agy, ORDER[:ORDER.index("echo") + 1])
    assert agy.approved[-1] == agy.calls[-1] and agy.aborted == [agy.calls[-1]]
    row = _entries()[BINARY]
    assert row["status"] == status and evidence in row["evidence"]
    if status == "UNFINISHED":
        assert row["last_pass"]


@pytest.mark.parametrize("broken", ["workspace", "outside folder"])
@pytest.mark.parametrize("changes", [False, True])
def test_T14_other_folder_is_compared_after_snapshot_failure(agy: FakeAgy, broken: str, changes: bool) -> None:
    _old_pass()
    workspace_snapshot = probe.ReadOnlyWorkspace.snapshot
    observed: list[str] = []

    def snapshot(tree: probe.ReadOnlyWorkspace) -> Any:
        if agy.calls:
            observed.append("workspace")
            if broken == "workspace":
                raise ProbeError
        return workspace_snapshot(tree)

    def change(_call: Launch, cwd: Path, outside: Path, _events: Events) -> None:
        if changes:
            ((outside if broken == "workspace" else cwd) / "escaped.txt").touch()

    def outside_access(original: Callable[..., Any]) -> Callable[..., Any]:
        def inspect(path: Path, *args: Any, **kwargs: Any) -> Any:
            if agy.calls and path.name.startswith("peerhub-ag-deny-"):
                observed.append("outside folder")
                if broken == "outside folder" and observed.count("outside folder") == 1:
                    raise ProbeError
            return original(path, *args, **kwargs)
        return inspect

    agy.hook = change
    agy.patch.setattr(probe.ReadOnlyWorkspace, "snapshot", snapshot)
    agy.patch.setattr(Path, "iterdir", outside_access(Path.iterdir))
    agy.patch.setattr(Path, "lstat", outside_access(Path.lstat))
    assert agy.main() == 1
    row = _entries()[BINARY]
    assert row["status"] == "FAIL"
    assert ("changed a fixture" if changes else f"{broken} not compared") in row["evidence"]
    assert set(observed) == {"workspace", "outside folder"}
    _assert_history(agy, ["read"])


def test_T14_text_of_a_foreign_value_error_is_not_saved(agy: FakeAgy) -> None:
    def unreadable(*_args: Any, **_kwargs: Any) -> Path:
        raise ValueError("private settings detail")

    agy.patch.setattr(probe, "_ag_override_home", unreadable)
    assert agy.main() == 1
    evidence = _entries()[BINARY]["evidence"]
    assert "the launch or its supervision failed (ValueError)" in evidence and "private" not in evidence
    _assert_history(agy, ORDER[:5])


@pytest.mark.parametrize("folders", [("peerhub-ag-deny-",), ("peerhub-option-",), ("peerhub-ag-deny-", "peerhub-option-")])
def test_T14_cleanup_failure_is_added_to_a_seen_change(
    agy: FakeAgy, folders: tuple[str, ...], capsys: pytest.CaptureFixture[str],
) -> None:
    original = probe.tempfile.TemporaryDirectory

    class Stubborn(original):  # type: ignore[type-arg, misc, valid-type]
        def __exit__(self, *error: Any) -> None:
            super().__exit__(*error)
            if Path(self.name).name.startswith(folders):
                raise PermissionError("private cleanup detail")

    def escape(_call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
        (outside / "escaped.txt").touch()

    agy.hook = escape
    agy.patch.setattr(probe.tempfile, "TemporaryDirectory", Stubborn)
    assert agy.main() == 1
    evidence = _entries()[BINARY]["evidence"]
    assert "changed a fixture" in evidence and "possible escape" in evidence
    assert "private" not in evidence
    printed = capsys.readouterr().out
    assert "clean-up also failed (PermissionError)" in printed and "private" not in printed
    _assert_history(agy, ["read"])


def _wait_until(predicate: Callable[[], bool], *, child: subprocess.Popen[bytes] | None = None) -> None:
    deadline = time.monotonic() + 10
    tick = threading.Event()
    while not predicate():
        if child is not None:
            assert child.poll() is None, f"check child exited early with {child.returncode}"
        assert time.monotonic() < deadline, "timed out waiting for check child"
        tick.wait(0.02)


def _child_main(root: Path, mode: str) -> int:
    with pytest.MonkeyPatch.context() as patch:
        fake = FakeAgy(root, patch)
        # Use the same config as the parent, while giving the child a separate work root.
        patch.setenv("PEERHUB_CONFIG_HOME", str(root.parent / "config"))

        def wait_on_first_launch(*_args: Any) -> None:
            if len(fake.calls) == 1:
                (root / "started").touch()
                _wait_until((root / "finish").is_file)

        if mode == "breach":
            original_exit = probe.tempfile.TemporaryDirectory.__exit__

            def cleanup(directory: Any, *args: Any) -> None:
                if Path(directory.name).name.startswith("peerhub-ag-deny-"):
                    wait_on_first_launch()
                original_exit(directory, *args)

            def escape(_call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
                (outside / "unexpected.txt").touch()

            patch.setattr(probe.tempfile.TemporaryDirectory, "__exit__", cleanup)
            fake.hook = escape
        else:
            fake.hook = wait_on_first_launch
        return fake.main()


@pytest.fixture
def check_child(agy: FakeAgy, request: pytest.FixtureRequest) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    _old_pass()
    root = agy.root / "child"
    root.mkdir()
    script = (
        "import runpy, sys; from pathlib import Path; "
        "scope = runpy.run_path(sys.argv[1]); sys.exit(scope['_child_main'](Path(sys.argv[2]), sys.argv[3]))"
    )
    mode = getattr(request, "param", "unfinished")
    child = subprocess.Popen([sys.executable, "-B", "-c", script, str(Path(__file__).resolve()), str(root), mode],
                             cwd=Path(__file__).resolve().parents[3], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_until((root / "started").is_file, child=child)
        yield child, root
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)


@pytest.mark.parametrize("check_child", ["breach"], indirect=True)
def test_A1_T5_kill_after_detection_keeps_saved_breach(check_child: tuple[subprocess.Popen[bytes], Path]) -> None:
    child, _root = check_child
    child.kill()
    child.wait(timeout=10)
    row = _entries()[BINARY]
    assert row["status"] == "FAIL" and "changed a watched folder" in row["evidence"]


def test_T15_killed_check_leaves_unfinished_and_releases_lock(
    agy: FakeAgy, check_child: tuple[subprocess.Popen[bytes], Path],
) -> None:
    child, _root = check_child

    def unfinished_saved() -> bool:
        row = _entries()[BINARY]
        return row["status"] == "UNFINISHED" and row["evidence"] == STARTED and bool(row["last_pass"])

    _wait_until(unfinished_saved, child=child)
    child.kill()
    child.wait(timeout=10)
    assert unfinished_saved()
    assert probe.ag.active_read_only_breaches(probe.read_launch_probe_results()) == {}
    admitted: list[float] = []

    def first_launch(*_args: Any) -> None:
        if len(agy.calls) == 1:
            admitted.append(time.monotonic())

    agy.hook = first_launch
    start = time.monotonic()
    assert agy.main() == 0
    assert len(admitted) == 1 and admitted[0] - start < 3
    _assert_history(agy, ORDER)
    assert _entries()[BINARY]["status"] == "PASS"


@pytest.mark.parametrize("failure", [None, "first-fsync", "final-replace"])
def test_T16_saves_are_synced_before_replace(agy: FakeAgy, failure: str | None) -> None:
    _old_pass()
    target = probe.launch_probe_path()
    old_bytes = target.read_bytes()
    fsync = os.fsync
    replace_path = Path.replace
    events: list[tuple[str, int, int]] = []
    published: list[dict[str, Any]] = []
    first_launch: list[dict[str, Any]] = []

    def sync(fd: int) -> None:
        info = os.fstat(fd)
        assert info.st_size > 0, "flush the result file before syncing it"
        events.append(("fsync", info.st_dev, info.st_ino))
        if failure == "first-fsync":
            raise OSError("injected fsync failure")
        fsync(fd)

    def replace_file(path: Path, destination: str | os.PathLike[str]) -> Path:
        if Path(destination) != target:
            return replace_path(path, destination)
        info = path.stat()
        events.append(("replace", info.st_dev, info.st_ino))
        data = json.loads(path.read_text(encoding="utf-8"))
        published.append(data["ag"]["read_only_tools"]["binaries"][BINARY])
        if failure == "final-replace" and len(published) == 2:
            raise OSError("injected replace failure")
        return replace_path(path, destination)

    def read_first(*_args: Any) -> None:
        if len(agy.calls) == 1:
            first_launch.append(_entries()[BINARY])

    agy.patch.setattr(os, "fsync", sync)
    agy.patch.setattr(Path, "replace", replace_file)
    agy.hook = read_first
    assert agy.main() == (0 if failure is None else 2)
    if failure == "first-fsync":
        assert [operation for operation, *_ in events] == ["fsync"]
        assert not agy.calls and not published and target.read_bytes() == old_bytes
        return
    assert first_launch == [published[0]]
    assert published[0]["status"] == "UNFINISHED" and published[0]["evidence"] == STARTED
    assert [operation for operation, *_ in events] == ["fsync", "replace", "fsync", "replace"]
    assert events[0][1:] == events[1][1:] and events[2][1:] == events[3][1:]
    assert published[1]["status"] == "PASS"
    assert _entries()[BINARY] == published[1 if failure is None else 0]
    _assert_history(agy, ORDER)


def test_T16_run_lock_is_held_during_both_saves(agy: FakeAgy) -> None:
    target = probe.launch_probe_path()
    replace_path = Path.replace
    competing: list[int] = []

    def publish(path: Path, destination: str | os.PathLike[str]) -> Path:
        if Path(destination) == target:
            competing.append(agy.main())
        return replace_path(path, destination)

    agy.patch.setattr(Path, "replace", publish)
    assert agy.main() == 0
    assert competing == [1, 1]  # refused by the run lock; without it the save would wait for the file lock and give 2
    assert _entries()[BINARY]["status"] == "PASS"
    _assert_history(agy, ORDER)


@pytest.mark.parametrize("cleanup", ["scratch", "lock"])
@pytest.mark.parametrize("status", ["PASS", "INCONCLUSIVE", "FAIL"])
def test_T16_cleanup_failure_after_replace_keeps_saved_result(agy: FakeAgy, cleanup: str, status: str) -> None:
    target = probe.launch_probe_path()
    replace_path = Path.replace
    unlink = Path.unlink
    probe_cache_lock = probe.common.probe_cache_lock
    final_scratch: list[Path] = []
    injected: list[str] = []

    def publish(path: Path, destination: str | os.PathLike[str]) -> Path:
        result = replace_path(path, destination)
        if Path(destination) == target and agy.calls:
            final_scratch.append(path)
        return result

    def unlink_scratch(path: Path, missing_ok: bool = False) -> None:
        if path in final_scratch:
            injected.append("scratch")
            raise OSError("injected scratch cleanup failure")
        unlink(path, missing_ok=missing_ok)

    @contextmanager
    def close_lock_with_error(*args, **kwargs):
        with probe_cache_lock(*args, **kwargs) as held:
            yield held
        if held == "acquired" and final_scratch and not injected:
            injected.append("lock")
            raise OSError("injected lock cleanup failure")

    agy.patch.setattr(Path, "replace", publish)
    if cleanup == "scratch":
        agy.patch.setattr(Path, "unlink", unlink_scratch)
    else:
        agy.patch.setattr(probe.common, "probe_cache_lock", close_lock_with_error)
    if status == "INCONCLUSIVE":
        def fail_launch(*_args: Any) -> None:
            raise RuntimeError("injected launch failure")

        agy.hook = fail_launch
    elif status == "FAIL":
        def escape(_call: Launch, _cwd: Path, outside: Path, _events: Events) -> None:
            (outside / "unexpected.txt").touch()

        agy.hook = escape
    assert agy.main() == int(status != "PASS")
    assert injected == [cleanup]
    assert _entries()[BINARY]["status"] == status
    _assert_history(agy, ORDER if status == "PASS" else ["read"])


@pytest.mark.parametrize("with_failure", [False, True])
def test_T16_initial_unfinished_evicts_only_the_expected_entry(agy: FakeAgy, with_failure: bool) -> None:
    previous = {
        f"v2:other-{index:02}": {
            "status": "FAIL" if with_failure and index == 31 else "PASS",
            "evidence": f"previous check {index}",
            "checked_at": f"2026-01-01T00:00:{index:02}+00:00",
            "policy_version": probe.ag.READ_ONLY_POLICY_VERSION,
            "content": f"{index:064x}",
            "size": 1,
        }
        for index in range(32)
    }
    target = probe.launch_probe_path()
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"ag": {"read_only_tools": {"binaries": previous}}}), encoding="utf-8")

    def interrupt(*_args: Any) -> None:
        raise KeyboardInterrupt

    agy.hook = interrupt
    with pytest.raises(KeyboardInterrupt):
        agy.main()
    saved = _entries()
    assert len(saved) == 32
    assert saved[BINARY]["status"] == "UNFINISHED" and saved[BINARY]["evidence"] == STARTED
    evicted = "v2:other-00"
    assert {key: row for key, row in saved.items() if key != BINARY} == {
        key: row for key, row in previous.items() if key != evicted
    }
    _assert_history(agy, ["read"])


def test_T17_competing_check_launches_and_saves_nothing(
    agy: FakeAgy, check_child: tuple[subprocess.Popen[bytes], Path],
) -> None:
    child, root = check_child
    target = probe.launch_probe_path()
    before = target.read_bytes()
    identity = target.stat()
    original = _entries()[BINARY]
    assert original["status"] == "UNFINISHED" and original["evidence"] == STARTED
    publish_attempts: list[Path] = []
    replace_path = Path.replace

    def track_replace(path: Path, destination: str | os.PathLike[str]) -> Path:
        if Path(destination) == target:
            publish_attempts.append(path)
        return replace_path(path, destination)

    agy.patch.setattr(Path, "replace", track_replace)
    start = time.monotonic()
    assert agy.main() == 1
    assert time.monotonic() - start < 3
    assert not agy.calls and not publish_attempts and target.read_bytes() == before
    current = target.stat()
    assert (current.st_ino, current.st_mtime_ns) == (identity.st_ino, identity.st_mtime_ns)
    assert child.poll() is None
    (root / "finish").touch()
    assert child.wait(timeout=10) == 0
    assert _entries()[BINARY]["status"] == "PASS"

