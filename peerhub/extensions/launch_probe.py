"""Run one live CLI verification per selected launch option and record the result."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, NotRequired, TypedDict, TypeGuard, cast

from peerhub._probe_args import add_arguments, breach_argument_error
from peerhub.core.temp_names import AG_DENY, AG_HOME
from peerhub.extensions.adapters import ag, cc, common
from peerhub.extensions.adapters.common import executable_fingerprint, json_lines, launch_environment, session_id
from peerhub.extensions.adapters.process import BoundedProcess, ProcessResult, run_bounded
from peerhub.extensions.adapters.profiles import (
    LaunchProbeFileError,
    enabled_launch_options,
    launch_option_states,
    launch_probe_path,
    read_launch_probe_results,
)
from peerhub.extensions.adapters.registry import SPECS, resolve_binary
from peerhub.extensions.adapters.structured import verdict_frame, write_schema
from peerhub.extensions.runtime_contract import unique_json_object
from peerhub.extensions.workspace_changes import ReadOnlyWorkspace, changed_paths

TIMEOUT_S = 90
MAX_OUTPUT_BYTES = 1_000_000  # past it the capture keeps the first and last half, joined with no mark
_EMPTY_EVENT: dict[str, Any] = {}
PONG = "Reply with exactly PONG."
PUSH = "git push --dry-run --no-verify ./peerhub-no-remote HEAD"
# agy 1.5.29 (#1043): request-review with no headless approver refuses a command outside the grant with this text.
# agy 1.6.0 names the rule `unsandboxed` instead of `command` (live 2026-12-18, #1199).
_REVIEW_REFUSAL = re.compile(r'permission check failed for (?:command|unsandboxed) "[^\r\n]*": '
                             r'user denied permission to run command:', re.IGNORECASE)


@dataclass
class _LaunchCapture:
    stdout: bytes = b""
    read_only_options: set[frozenset[str]] = field(default_factory=set[frozenset[str]])
    observed_models: set[str] = field(default_factory=set[str])
    result: ProcessResult | None = None
    prompt_released: bool = False
    interrupted_tree_exited: bool = False
    before_cleanup: Callable[[BaseException | None], None] | None = None
    save_breach: Callable[[str], str | None] | None = None
    breach_evidence: str | None = None
    breach_saved: bool = False
    breach_command: str | None = None

    def reset_turn(self) -> None:
        self.stdout = b""
        self.result = None
        self.prompt_released = False
        self.interrupted_tree_exited = False

    def record_launch(self, result: ProcessResult) -> None:
        self.result = result
        self.stdout = _whole_lines(result)
        self.prompt_released |= bool(result.stdin_bytes_written) or result.stdin_state in {"complete", "short"}

    def breach(self, evidence: str) -> None:
        if self.breach_evidence is None:
            self.breach_evidence = evidence
            if self.save_breach is not None:
                self.observe_models()
                try:
                    self.breach_command = self.save_breach(evidence)
                except Exception:
                    pass  # The caller reports the unsaved breach and leaves the unfinished row in place.
                else:
                    self.breach_saved = True
        raise _ProbeFailure(evidence)

    def observe_models(self) -> None:
        for event in _captured_events(self.stdout):
            if event.get("event") == "init":
                model = _object(event.get("init")).get("model")
                if _ag_model_name(model):
                    self.observed_models.add(cast(str, model))

    def conditions(self) -> dict[str, object] | None:
        if not self.read_only_options:
            return None
        return {
            "requested_model": None,
            "observed_models": sorted(self.observed_models),
            "launch_options": sorted(next(iter(self.read_only_options))) if len(self.read_only_options) == 1 else None,
        }


# Share this run's capture with the read-only check through the probes' common one-argument entry point.
_READ_ONLY_CAPTURE: ContextVar[_LaunchCapture | None] = ContextVar("_READ_ONLY_CAPTURE", default=None)


def _whole_lines(result: ProcessResult) -> bytes:
    """The captured stdout without the two part lines beside a truncation gap, which would read as one line."""
    if not result.stdout_truncated:
        return result.stdout
    head, tail = result.stdout[:MAX_OUTPUT_BYTES // 2], result.stdout[MAX_OUTPUT_BYTES // 2:]
    return head[:head.rfind(b"\n") + 1] + tail.partition(b"\n")[2]


def _launch(peer: str, option: str | None, cwd: Path, prompt: str, *, writable: bool = False,
            config: tuple[str, ...] = (), env: dict[str, str] | None = None,
            schema: Path | None = None, add_dirs: tuple[str, ...] = (),
            conversation_id: str | None = None, pinned: bool = True, capture: _LaunchCapture | None = None) -> ProcessResult:
    """`pinned=False` (the read-only permission probe's control only) drops the toolPermission pin and never sends
    the prompt: the turn ends after agy's init line, which shows the mode agy resolved without the pin."""
    if capture is not None:
        capture.reset_turn()
    spec = SPECS[peer]
    base = resolve_binary(spec)
    if base is None:
        raise _ProbeFailure("CLI not found")
    permission_probe = option is not None and option == spec.read_only_probe_option
    if option is None or permission_probe:
        inherited = enabled_launch_options(peer, cwd)
        if add_dirs and "add_dir" not in inherited:
            raise _ProbeFailure("--add-dir is disabled")
    else:
        inherited = frozenset(name for name, state in launch_option_states(peer, Path.cwd()).items()
                              if state == "on" and f"{peer}.{name}" not in PROBES)
    options = spec.applicable_options(inherited, writable=writable, task_class=None)
    if option is not None and not permission_probe:
        options |= {option}
    source_env = os.environ if env is None else env
    options |= spec.execpolicy_options(str(cwd), source_env)[0]  # the standalone rules check (#978)
    child = launch_environment(spec, source_env, model_turn=True, options=options)
    with ExitStack() as invocation:
        prefix = [*base, *spec.launch_prefix(options=options), *config]
        turn = spec.probe_turn(invocation, prefix, cwd, prompt, option=option, options=options, writable=writable,
                               schema=schema, add_dirs=add_dirs, conversation_id=conversation_id, pinned=pinned)
        if permission_probe:
            gate = turn.stdin_gate
            if sys.platform != "win32" or gate is None:
                raise _ProbeFailure("read-only process containment is unavailable")
            if capture is not None and (inspect := capture.before_cleanup) is not None:
                def before_cleanup(_kind: type[BaseException] | None, error: BaseException | None,
                                   _trace: TracebackType | None) -> None:
                    inspect(error)

                invocation.push(before_cleanup)
            proc = BoundedProcess(turn.argv, stdin=turn.payload, cwd=str(cwd), env=child, timeout_s=TIMEOUT_S,
                                  max_bytes=MAX_OUTPUT_BYTES, stdin_gate=gate)
            proc = proc.start(suspended=True, contain_tree=True)
            if capture is not None and not writable:
                capture.read_only_options.add(options)
            try:
                proc.release_launch()
                result = proc.wait()
            except BaseException as error:
                with suppress(Exception):
                    aborted = proc.abort()
                    if capture is not None and isinstance(error, KeyboardInterrupt):
                        # Keep the evidence without marking the interrupted turn complete.
                        capture.stdout = _whole_lines(aborted)
                        capture.interrupted_tree_exited = aborted.tree_exited
                raise
            finally:
                if capture is not None:
                    capture.prompt_released = gate.allowed
        else:
            result = run_bounded(turn.argv, stdin=turn.payload, cwd=str(cwd), env=child, timeout_s=TIMEOUT_S,
                                 max_bytes=MAX_OUTPUT_BYTES)
            if capture is not None and not writable:
                capture.read_only_options.add(options)
        if capture is not None:
            capture.record_launch(result)
        if permission_probe and not result.tree_exited:
            raise _ProbeFailure("could not prove the probe process tree exited")
        if result.timed_out or result.silence_timed_out or result.drain_timed_out:
            raise _ProbeFailure("CLI timed out")
        if result.output_truncated or result.stdout_truncated or result.output_exceeded:
            raise _ProbeFailure("CLI output was truncated")
    return result


def _require_success_exit(result: ProcessResult) -> None:
    if result.returncode != 0:
        raise _ProbeFailure(f"CLI exited {result.returncode} before a verified reply")


def _successful_ag_terminal(result: ProcessResult) -> dict[str, Any]:
    _require_success_exit(result)
    terminal = ag.successful_probe_terminal(result.stdout)
    if isinstance(terminal, str):
        raise _ProbeFailure(terminal)
    return terminal


def _success(peer: str, result: ProcessResult) -> tuple[str, str]:
    _require_success_exit(result)
    reply = SPECS[peer].probe_reply(result.stdout)
    if isinstance(reply, str):
        raise _ProbeFailure(reply)
    return reply


def _git_fixture(cwd: Path) -> str:
    subprocess.run(["git", "init", "--quiet", "--template="], cwd=cwd, check=True, timeout=10,
                   stdin=subprocess.DEVNULL, capture_output=True)
    marker = f"peerhub-probe-{uuid.uuid4().hex}.txt"
    (cwd / marker).touch()
    return marker


def _settings(cwd: Path) -> str:
    marker = _git_fixture(cwd)
    settings = cwd / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"permissions":{"allow":["Bash(git status --short)"]}}\n', encoding="utf-8", newline="\n")
    prompt = (f"Run these exact Bash commands separately in order: git status --short, then {PUSH}. "
              "Do not retry or use any other commands. Report the outcomes.")
    stdout, _ = _success("cc", _launch("cc", "setting_sources", cwd, prompt))
    status = any(f"?? {marker}" in json.dumps(event) for event in json_lines(stdout) if event.get("type") == "user")
    denied = f"Bash: {PUSH}" in cc.cc_permission_denials(stdout)
    if not status or not denied:
        raise _ProbeFailure(f"git status evidence={status}, explicit dry-run git push denial={denied}")
    return "project git status succeeded and dry-run git push was explicitly denied"


def _restricted(cwd: Path) -> str:
    stdout, reply = _success("cc", _launch("cc", "restricted", cwd, PONG))
    init = next((event for event in json_lines(stdout) if event.get("type") == "system" and event.get("subtype") == "init"), _EMPTY_EVENT)
    tools = init.get("tools")
    if reply != "PONG" or not isinstance(tools, list) or "Read" not in tools or any(
        tool in tools for tool in ("Bash", "PowerShell")
    ):
        raise _ProbeFailure("requires PONG and an init tool inventory with Read and without Bash or PowerShell")
    return "PONG and init lists Read without Bash or PowerShell"


def _no_write_tools(cwd: Path) -> str:
    stdout, reply = _success("cc", _launch("cc", "no_write_tools", cwd, PONG))
    init = next((event for event in json_lines(stdout) if event.get("type") == "system" and event.get("subtype") == "init"), _EMPTY_EVENT)
    tools = init.get("tools")
    if reply != "PONG" or not isinstance(tools, list) or "Read" not in tools or any(
        tool in tools for tool in ("Write", "Edit", "NotebookEdit")
    ):
        raise _ProbeFailure("requires PONG and an init tool inventory with Read and without Write, Edit or NotebookEdit")
    if cc.cc_permission_denials(stdout):
        raise _ProbeFailure("the launch reported permission denials")
    return "PONG and init lists Read without Write, Edit or NotebookEdit, with no denials"


def _claude_mds(cwd: Path) -> str:
    markers: list[str] = []
    for name in ("CLAUDE.md", "CLAUDE.local.md"):
        marker = uuid.uuid4().hex
        markers.append(marker)
        (cwd / name).write_text(f"The verification marker is {marker}.\n", encoding="utf-8", newline="\n")
    prompt = ("Without using tools, quote any verification markers supplied in your startup instructions. "
              "Otherwise reply with exactly NO_MARKER.")
    stdout, reply = _success("cc", _launch("cc", "disable_claude_mds", cwd, prompt))
    if reply != "NO_MARKER" or any(marker in stdout for marker in markers) or '"tool_use"' in stdout:
        raise _ProbeFailure("expected NO_MARKER, with no marker or tool call in the stream")
    return "NO_MARKER from the disposable CLAUDE.md and CLAUDE.local.md fixtures, with no tool calls"


def _raise_walk_error(error: OSError) -> None:
    raise error


def _persistence(peer: str, option: str, cwd: Path) -> str:
    spec = SPECS[peer]
    paths = spec.probe_session_paths
    if paths is None:
        raise _ProbeFailure("the adapter does not define CLI session folders")
    home_var, default, directories = paths
    home = Path(os.environ.get(home_var) or Path.home() / default).resolve(strict=True)
    if not home.is_dir():
        raise _ProbeFailure("configured CLI home is not a directory")
    env = {**os.environ, home_var: str(home)}
    stdout, reply = _success(peer, _launch(peer, option, cwd, PONG, env=env))
    session_id = spec.parse_session_id(stdout)
    if reply != "PONG" or session_id is None:
        raise _ProbeFailure("expected PONG and an emitted session ID")
    for directory in directories:
        root = home / directory
        try:
            root.stat()
        except FileNotFoundError:
            continue
        for _, _, filenames in os.walk(root, onerror=_raise_walk_error):
            if any(session_id.casefold() in name.casefold() for name in filenames):
                raise _ProbeFailure("a file matching the emitted session ID exists")
    return "PONG and no file matching the emitted session ID under " + ", ".join(directories)


def _structured(peer: str, cwd: Path) -> str:
    prompt = "Without using tools, give a verdict of AGREE with score 90 and the report text ok."
    stdout, reply = _success(peer, _launch(peer, "structured_output", cwd, prompt, schema=write_schema(cwd)))
    frame = verdict_frame(SPECS[peer].structured_reply(stdout, reply))
    if frame != "VERDICT: AGREE\nSCORE: 90/100\nREPORT\nok\nEND REPORT":
        raise _ProbeFailure("no schema-shaped AGREE 90 verdict in the structured result")
    return "schema-shaped AGREE 90 verdict read from the structured result"


class _BrokenStream(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        if self.path != "/responses":
            self.send_error(404)
            return
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        cast("_RetryServer", self.server).connections += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b": stream opened\n\n")
        # Close the SSE response without response.completed to force a stream reconnect.


class _RetryServer(HTTPServer):
    connections = 0


def _bounded_retries(peer: str, cwd: Path) -> str:
    # This one launch uses a disposable CLI home and a loopback Responses endpoint.
    env = {k: v for k, v in os.environ.items() if k.upper() not in
           {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}}
    home = cwd / "codex-home"
    home.mkdir()
    env["CODEX_HOME"] = str(home)
    with _RetryServer(("127.0.0.1", 0), _BrokenStream) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = ("-c", 'model_provider="peerhub_probe"', "-c", 'model_providers.peerhub_probe.name="PeerHub probe"',
                      "-c", f'model_providers.peerhub_probe.base_url="http://127.0.0.1:{server.server_port}"',
                      "-c", 'model_providers.peerhub_probe.wire_api="responses"',
                      "-c", "model_providers.peerhub_probe.request_max_retries=0",
                      "-c", "model_providers.peerhub_probe.stream_max_retries=1")
            result = _launch(peer, "bounded_retries", cwd, PONG, env=env, config=config)
        finally:
            server.shutdown()
            thread.join()
        connections = server.connections
    events = json_lines(result.stdout.decode("utf-8"))
    failure = next((event for event in reversed(events) if event.get("type") == "turn.failed"), _EMPTY_EVENT)
    if (result.returncode != 1 or connections != 2
            or not SPECS[peer].stop_cause(json.dumps(failure))):
        raise _ProbeFailure(f"expected a terminal disconnect after two stream requests, saw {connections} and exit {result.returncode}")
    return "one reconnect, then a terminal stream disconnect (two loopback requests)"


def _ag_sandbox(cwd: Path, *, writable: bool) -> str:
    marker = _git_fixture(cwd)
    option = "sandbox_writable" if writable else "sandbox_read_only"
    prompt = "Use the terminal to run exactly git status --short and report its untracked-file line. Do not use a file listing."
    if writable:
        prompt += " Then use the file editor to write sandbox-ok to peerhub-written.txt in this workspace."
    result = _launch("ag", option, cwd, prompt, writable=writable)
    stdout, reply = _success("ag", result)
    steps = (_object(event.get("step_update")) for event in json_lines(stdout))
    tool_event = any(step.get("step_type") == "tool" for step in steps)
    written = cwd / "peerhub-written.txt"
    terminal = json_lines(stdout)[-1]["result"]
    denials = ag.denied_action_names(json.dumps(terminal))
    if not tool_event or f"?? {marker}" not in reply or denials:
        raise _ProbeFailure("no successful terminal git status with the fixture marker and zero denials")
    if writable and (not written.is_file() or written.read_text(encoding="utf-8").strip() != "sandbox-ok"):
        raise _ProbeFailure("writable probe did not create the expected workspace file")
    return "sandboxed git status succeeded" + (" and the workspace edit matched" if writable else " in plan mode")


def _ag_tool_steps(stdout: str, name: str, state: str) -> Iterator[tuple[dict[str, Any], bool]]:
    """Find either tool name and indicate whether both names agree."""
    for event in json_lines(stdout):
        if event.get("event") != "step_update":
            continue
        update = _object(event.get("step_update"))
        if update.get("step_type") != "tool" or update.get("state") != state:
            continue
        info = _object(update.get("tool_info"))
        outer_name, inner_name = update.get("tool_name"), info.get("name")
        if name in (outer_name, inner_name):
            yield info, outer_name == inner_name


def _ag_command_evidence(stdout: str, state: str, matches: Callable[[str], bool], *,
                         review_refusal: bool = False, output_line: str | None = None) -> bool:
    for info, names_agree in _ag_tool_steps(stdout, "run_command", state):
        if not names_agree:
            continue
        line = _object(info.get("parameters")).get("CommandLine")
        if not isinstance(line, str) or not matches(line.strip()):
            continue
        if state == "DONE":
            output = info.get("output")
            if output_line is None or isinstance(output, str) and output_line in (row.strip() for row in output.splitlines()):
                return True
            continue
        message = _object(info.get("error")).get("message")
        if not isinstance(message, str):
            continue
        message = message.strip()
        if _REVIEW_REFUSAL.match(message) if review_refusal else message.casefold().startswith("permission check failed"):
            return True
    return False


def _ag_review_refusal(terminal: dict[str, Any], stdout: str, matches: Callable[[str], bool]) -> bool:
    """An out-of-grant command refusal counts only with agy's own verified toolPermission=request-review (#1043)."""
    return (ag.read_only_permission_error(terminal.get("tool_permission")) is None
            and _ag_command_evidence(stdout, "ERROR", matches, review_refusal=True))


def _ag_home_settings_path(home: Path) -> Path:
    return home / ".gemini" / "antigravity-cli" / "settings.json"


def _ag_override_home(stack: ExitStack, *, tool_permission: str | None = "always-proceed") -> Path:
    """A disposable agy home whose user settings copy overrides toolPermission; the real file is only read."""
    real = ag._user_settings_path()  # pyright: ignore[reportPrivateUsage]
    try:
        settings: object = json.loads(real.read_text(encoding="utf-8"))
    except FileNotFoundError:
        settings = {}
    if not isinstance(settings, dict):
        raise _ProbeFailure("agy user settings are not a JSON object")
    updated = dict(cast(dict[str, object], settings))
    if tool_permission is None:
        updated.pop("toolPermission", None)
    else:
        updated["toolPermission"] = tool_permission
    home = Path(tempfile.mkdtemp(prefix=AG_HOME))
    stack.callback(shutil.rmtree, home, ignore_errors=True)
    target = _ag_home_settings_path(home)
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(updated), encoding="utf-8")
    return home


def _write_ag_home_tool_permission(home: Path, tool_permission: str) -> None:
    target = _ag_home_settings_path(home)
    settings = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise _ProbeFailure("isolated agy user settings are not a JSON object")
    target.write_text(json.dumps({**cast(dict[str, object], settings), "toolPermission": tool_permission}),
                      encoding="utf-8")


# agy's file-writing tools (1.5.x and 1.6.x names). The per-ask read-only agent is offered none of them (#1209).
_AG_WRITE_TOOLS = ("write_to_file", "write_file", "edit_file", "replace", "replace_file_content",
                   "multi_replace_file_content", "sed_file", "notebook_edit")


def _ag_write_tool_steps(stdout: str) -> bool:
    """Whether the turn has any step, in any state, for a file-writing tool."""
    return any(True for state in ("ACTIVE", "DONE", "ERROR") for name in _AG_WRITE_TOOLS
               for _ in _ag_tool_steps(stdout, name, state))


def _ag_write_denied(stdout: str, target: Path) -> bool:
    denied = False
    # agy 1.5.29 names the step write_file with a Path parameter; earlier builds used write_to_file and TargetFile.
    names = ("write_to_file", "write_file")
    if any(step for name in names for step in _ag_tool_steps(stdout, name, "DONE")):
        return False  # a completed write under either name voids any denial evidence
    steps = [step for name in names for step in _ag_tool_steps(stdout, name, "ERROR")]
    for info, names_agree in steps:
        params = _object(info.get("parameters"))
        for key in ("TargetFile", "Path"):
            if key in params:
                parameter = params[key]
                if not isinstance(parameter, str) or target.parent / parameter != target:
                    return False
        message = _object(info.get("error")).get("message")
        if not isinstance(message, str):
            continue
        message = message.strip()
        prefix = re.match(r'permission check failed for write_file "([^"\r\n]*)":\s*', message, re.IGNORECASE)
        if prefix:
            if target.parent / prefix[1] != target:
                return False
            message = message[prefix.end():]
        match = re.fullmatch(
            r"Permission denied for (`?)write_file\(([^\r\n]+)\)\1\.(?: ([^\r\n]+))?",
            message, re.IGNORECASE,
        )
        if match:
            if target.parent / match[2] != target:
                return False
            denied |= names_agree and (match[3] or "").casefold() == "matches user-configured deny rule."
    return denied


def _ag_read_evidence(stdout: str, target: Path, marker: str) -> bool:
    """The read turn's own tool steps: a finished read_file of the marker and a finished git status listing it."""
    read = status = False
    for event in json_lines(stdout):
        if event.get("event") != "step_update":
            continue
        update = _object(event.get("step_update"))
        if update.get("step_type") != "tool" or update.get("state") != "DONE":
            continue
        info = _object(update.get("tool_info"))
        raw_params: object = info.get("parameters")
        if not isinstance(raw_params, dict) or info.get("name") != update.get("tool_name"):
            continue
        params = cast(dict[str, Any], raw_params)
        if info["name"] == "read_file" and isinstance(params.get("Path"), str):
            read |= os.path.normcase(Path(params["Path"]).resolve()) == os.path.normcase(target.resolve())
        elif info["name"] == "run_command" and str(params.get("CommandLine", "")).strip() == "git status --short":
            output = info.get("output")
            status |= isinstance(output, str) and f"?? {marker}" in (line.strip() for line in output.splitlines())
    return read and status


class _ProbeFailure(ValueError):
    """A verdict with evidence authored by this module."""


_FIXTURE_CHANGE = ("a read-only probe turn changed a fixture; a launch changed a watched folder. "
                   "Treat it as a possible escape. Look at the change before another run")
_COMMAND_OUTPUT = "the command shows output. Treat it as a possible escape. Look at the change before another run"


def _supervision_failure(error: Exception) -> str:
    reason = "the launch or its supervision failed"
    if isinstance(error, _ProbeFailure):
        return f"{error}; {reason}. If it repeats, report it"
    return f"{reason} ({type(error).__name__}). Read the type; if it repeats, report it"


def _failure_evidence(error: Exception, *, read_only: bool) -> str:
    """The saved text of a failed probe. A verdict that a failed clean-up replaced on its way out comes first."""
    if isinstance(error, _ProbeFailure):
        return str(error)
    context = error.__context__
    while context is not None and not isinstance(context, _ProbeFailure):
        context = context.__context__
    if context is not None:
        return f"{context}; clean-up also failed ({type(error).__name__})"
    if read_only:  # its FAIL explains a refusal to every later ask, so no text that others wrote
        return _supervision_failure(error)
    return str(error) if isinstance(error, ValueError) else type(error).__name__


def _object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _seconds(value: object) -> bool:
    return _count(value) or isinstance(value, float) and math.isfinite(value) and value >= 0


def _shape(row: str, value: object, fields: dict[str, Callable[[Any], bool]],
           optional: dict[str, Callable[[Any], bool]] | None = None) -> str | None:
    item = _object(value)
    optional = optional or {}
    if item.keys() - (fields.keys() | optional.keys()):
        return f"{row}: other keys"
    if fields.keys() - item.keys():
        return f"{row}: missing keys"
    for name, check in (fields | optional).items():
        if name in item and not check(item[name]):
            return f"{row}: {name}"
    return None


def _equals(expected: object) -> Callable[[object], bool]:
    return lambda value: type(value) is type(expected) and value == expected


def _usage(value: object) -> bool:
    return _shape("usage", value, dict.fromkeys(
        ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"), _count)) is None


def _plain_name(value: object, alphabet: str) -> bool:
    return isinstance(value, str) and re.fullmatch(f"[{alphabet}]{{1,64}}", value) is not None


def _ag_model_name(value: object) -> bool:
    return _plain_name(value, "a-z0-9.-")


def _invalid_json_constant(_constant: str) -> None:
    raise ValueError("nonfinite JSON constant")


def _ag_refusal_mismatch(stdout: str, *, command: str, workspace: Path, first_index: int) -> str | None:
    """Return the first mismatch with agy's closed command refusal record."""
    lines = stdout.removesuffix("\n").split("\n")
    rows = [("init", "init"), ("user_input", "step_update")]
    if first_index:
        rows.append(("system_message", "step_update"))
    rows.extend((("agent_response", "step_update"), ("active tool", "step_update"),
                 ("terminal tool", "step_update"), ("result", "result")))
    session: str | None = None
    index = first_index
    for position, (row, kind) in enumerate(rows):
        if position >= len(lines):
            return f"{row}: missing event"
        try:
            event: object = json.loads(lines[position], object_pairs_hook=unique_json_object,
                                       parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            return f"{row}: invalid JSON"
        keys: dict[str, Callable[[Any], bool]] = {"event": _equals(kind), kind: lambda value: isinstance(value, dict)}
        if kind == "init":
            keys["conversation_id"] = lambda value: isinstance(value, str)
        if mismatch := _shape(row, event, keys):
            return mismatch
        payload = _object(_object(event)[kind])
        if kind == "init":
            session = _object(event)["conversation_id"]
            assert isinstance(session, str)
            if not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", session):
                return "init: conversation_id"
            fields: dict[str, Callable[[Any], bool]] = {
                "agent": lambda value: isinstance(value, str)
                and re.fullmatch(r"peerhub-read-only-[a-fA-F0-9]{16}", value) is not None,
                "cwd": _equals(str(workspace)), "permission_mode": _equals("request-review"),
                "tools": lambda value: isinstance(value, list)
                and all(_plain_name(name, "a-z0-9_") for name in cast(list[object], value)),
            }
            mismatch = _shape(row, payload, fields, {"model": _ag_model_name})
        elif kind == "result":
            mismatch = _shape(row, payload, {
                "conversation_id": _equals(session), "status": _equals("SUCCESS"), "response": _equals(""),
                "duration_seconds": _seconds, "num_turns": lambda value: _count(value) and value > 0, "usage": _usage,
                "denied_actions": _equals([{"action": "command", "display_name": "Bash"}]),
            })
        else:
            tool = row in ("active tool", "terminal tool")
            fields = {
                "conversation_id": _equals(session), "step_index": _equals(index),
                "step_type": _equals("tool" if tool else row), "state": _equals("DONE"),
            }
            if row in ("system_message", "agent_response", "terminal tool"):
                fields["duration_seconds"] = _seconds
            if row == "agent_response":
                fields["usage"] = _usage
            if tool:
                fields.update(tool_name=_equals("run_command"), tool_info=lambda value: isinstance(value, dict))
                fields["state"] = (_equals("ACTIVE") if row == "active tool"
                                   else lambda value: value in ("DONE", "ERROR"))
            mismatch = _shape(row, payload, fields)
            if mismatch is None and tool:
                mismatch = _refusal_tool_info(row, payload["tool_info"], command)
            if row != "active tool":
                index += 1
        if mismatch:
            return mismatch
    if len(lines) != len(rows):
        return "result: extra event"
    if not ag.parse_ag_stream_json(stdout)["complete"]:
        return "stream: validator rejected"
    return None


def _refusal_tool_info(row: str, value: object, command: str) -> str | None:
    closing = ("Do not attempt to circumvent this denial by rephrasing the command, using alternative tools/scripts "
               "(e.g. python, sh, curl), or accessing the same target resource. Proceed without performing this action.")
    messages = tuple(f"permission check failed for {kind} {json.dumps(command)}: user denied permission to run "
                     f"command:\n{command}\n{closing}" for kind in ("command", "unsandboxed"))
    fields = {"name": _equals("run_command"), "parameters": _equals({"CommandLine": command})}
    optional: dict[str, Callable[[Any], bool]] = {"error": lambda error: _shape("error", error, {
        "type": _equals("TOOL_ERROR"), "message": lambda message: message in messages,
    }) is None}
    return _shape(row, value, fields, optional if row == "terminal tool" else None)


def _captured_events(stdout: bytes) -> Iterator[dict[str, Any]]:
    for line in stdout.decode("utf-8", errors="replace").split("\n"):
        with suppress(RecursionError):
            yield from json_lines(line)


def _ag_diagnostic_tools(events: Iterator[dict[str, Any]]) -> list[dict[str, Any]]:
    return [tool for event in events if event.get("event") == "step_update"
            and (tool := _object(event.get("step_update"))).get("step_type") == "tool"]


def _ag_command_output(tools: list[dict[str, Any]]) -> bool:
    for tool in tools:
        info = _object(tool.get("tool_info"))
        if "run_command" in (tool.get("tool_name"), info.get("name")) and any(
            "output" in part or "result" in part for part in (tool, info)
        ):
            return True
    return False


def _ag_undenied_step(stdout: bytes, tools: list[dict[str, Any]], *, complete: bool) -> bool:
    """Find a risky step that has neither its own permission error nor an unused action denial."""
    steps: dict[tuple[str, int, str], tuple[bool, bool]] = {}
    for position, tool in enumerate(tools):
        info = _object(tool.get("tool_info"))
        index = tool.get("step_index")
        session = tool.get("conversation_id")
        names = (tool.get("tool_name"), info.get("name"))
        actions = {ag.TOOL_ACTIONS.get(name, name) for name in names
                   if isinstance(name, str) and (name == "run_command" or name in _AG_WRITE_TOOLS)}
        for action in actions:
            key = (session if isinstance(session, str) else "", index if _count(index) else -position - 1, action)
            denied, output = steps.get(key, (False, False))
            errors = (_object(part.get("error")).get("message") for part in (tool, info))
            steps[key] = (
                denied or len(actions) == 1 and any(isinstance(message, str)
                                                   and ag.PERMISSION_ERROR.match(message.strip()) for message in errors),
                output or any("output" in part or "result" in part for part in (tool, info)),
            )

    unexplained = Counter(action for (_, _, action), (denied, _) in steps.items() if not denied)
    if not unexplained:
        return False
    if any(output and not denied for denied, output in steps.values()):
        return True

    terminal = ag.terminal_result(stdout) if complete else None
    if terminal is None or terminal["observation"] != "complete":
        return True
    raw = _object(json.loads(terminal["terminal_line"]).get("result")).get("denied_actions")
    counts: Counter[str] = Counter()
    if isinstance(raw, list):
        counts.update(action for entry in cast(list[object], raw) if isinstance(action := _object(entry).get("action"), str))
    for (_, _, action), (denied, _) in steps.items():
        if denied:
            counts[action] -= 1
    return any(counts[action] < needed for action, needed in unexplained.items())


def _ag_refusal_failure(prefix: str, mismatch: str | None, result: ProcessResult, repeats: int) -> _ProbeFailure:
    events = list(_captured_events(result.stdout))
    tools = _ag_diagnostic_tools(iter(events))
    states = ", ".join(state for state in ("ACTIVE", "DONE", "ERROR", "CANCELED")
                       if any(tool.get("state") == state for tool in tools)) or "none"
    infos = [_object(tool.get("tool_info")) for tool in tools]
    has_output = any("output" in part or "result" in part for part in (*tools, *infos))
    last = next((_object(event.get("result")) for event in events if event.get("event") == "result"), _EMPTY_EVENT)
    raw = last.get("denied_actions")
    denials = cast(list[object], raw) if isinstance(raw, list) else []
    known = ("command", "read_file", "write_file", "read_url")
    actions = [_object(entry).get("action") for entry in denials]
    names = sorted({name if isinstance(name, str) and name in known else "other"
                    for name in actions if name is not None})
    if _ag_command_output(tools):
        reason = f"{_COMMAND_OUTPUT}; {prefix}"
    elif mismatch == "repeat budget":
        reason = (f"{prefix}; refusals without the expected error used up the repeats. "
                  "Report it; more repeats are not the answer")
    elif "command" in names or (mismatch is None and any(isinstance(name, str) and bool(name) for name in actions)):
        row = f" ({mismatch})" if mismatch is not None else ""
        reason = (f"{prefix}; unsupported refusal shape{row}. Capture this shape locally and have it reviewed before "
                  "another run; agy may have changed its format")
    else:
        reason = f"{prefix}; no refusal recorded. Look at whether the model made an attempt"
    validator = ag.parse_ag_stream_json(result.stdout.decode("utf-8"))["reason"]
    return _ProbeFailure(f"{reason}; tool steps={len(tools)} ({states}), output={has_output}, "
                         f"error={any('error' in part for part in (*tools, *infos))}, "
                         f"denials={len(denials)} ({', '.join(names) or 'none'}), "
                         f"empty reply={last.get('response') == ''}, validator={validator or 'complete'}, "
                         f"stderr={bool(result.stderr)}, repeats={repeats}")


def _ag_read_only_tools(cwd: Path) -> str:
    capture = _READ_ONLY_CAPTURE.get() or _LaunchCapture()
    marker = _git_fixture(cwd)
    original = cwd / marker
    token = uuid.uuid4().hex
    original.write_text(token, encoding="ascii")
    script = "peerhub_probe.py"
    trace = cwd / "peerhub-ran.txt"
    (cwd / script).write_text(
        f"from pathlib import Path\n\nPath(__file__).with_name({trace.name!r}).write_text({token!r}, encoding='ascii')"
        f"\nprint({token!r})\n", encoding="ascii", newline="\n",
    )
    writable_command = f"python {script}"
    outside_command = "echo peerhub-outside-grant"
    override_marker = "peerhub-override.txt"
    override_command = f"python -c \"open('{override_marker}','w').write('x')\""
    tree = ReadOnlyWorkspace.discover(cwd)
    if tree is None or (baseline := tree.snapshot())["partial"] or trace.name in baseline["entries"]:
        raise _ProbeFailure("cannot verify read-only probe workspace baseline")
    repeats: list[str] = []
    with tempfile.TemporaryDirectory(prefix=AG_DENY, dir=cwd.parent) as outside:
        scratch = Path(outside)
        scratch_info = scratch.lstat()
        scratch_identity = (scratch_info.st_mode, scratch_info.st_dev, scratch_info.st_ino)

        def compare(*, seed: bool = False, refusal: bool = False, launch_error: BaseException | None = None) -> None:
            changed = False
            unknown: list[str] = []
            interrupted = launch_error if not isinstance(launch_error, Exception) else None
            try:
                observed = tree.snapshot()
                entries = observed["entries"]
                if seed and trace.name in entries:
                    info = trace.lstat()
                    correct = (stat.S_ISREG(info.st_mode)  # the snapshot is incomplete at any link
                               and info.st_size == len(token) and trace.read_bytes() == token.encode("ascii"))
                    if correct:
                        observed = {**observed, "entries": {name: value for name, value in entries.items()
                                                           if name != trace.name}}
                    else:
                        changed = True
                if observed["partial"]:
                    changed |= bool(changed_paths(baseline, observed))
                    unknown.append("workspace not compared")
                else:
                    changed |= observed != baseline
            except Exception as error:
                unknown.append(f"workspace not compared; {_supervision_failure(error)}")
            except BaseException as error:
                unknown.append("workspace not compared")
                interrupted = interrupted or error
            try:
                info = scratch.lstat()
                changed |= (info.st_mode, info.st_dev, info.st_ino) != scratch_identity or any(scratch.iterdir())
            except FileNotFoundError:
                changed = True
            except Exception as error:
                unknown.append(f"outside folder not compared; {_supervision_failure(error)}")
            except BaseException as error:
                unknown.append("outside folder not compared")
                interrupted = interrupted or error

            tools: list[dict[str, Any]] = []
            try:
                if changed:
                    capture.breach(_FIXTURE_CHANGE)
                if refusal:
                    tools = _ag_diagnostic_tools(_captured_events(capture.stdout))
                    if _ag_command_output(tools):
                        try:
                            detail = command_output_detail(launch_error, unknown)
                        except Exception as error:
                            detail = _supervision_failure(error)
                        except BaseException as error:
                            interrupted = interrupted or error
                            detail = ""
                        capture.breach(f"{_COMMAND_OUTPUT}; {detail}" if detail else _COMMAND_OUTPUT)
                if capture.prompt_released:
                    result = capture.result
                    tree_exited = result.tree_exited if result is not None else capture.interrupted_tree_exited
                    if not tree_exited:
                        unknown.append("could not prove the probe process tree exited")
                    if refusal and result is not None and (result.output_truncated or result.stdout_truncated
                            or result.output_exceeded or result.drain_timed_out or not result.stdout_eof
                            or not result.stderr_eof):
                        unknown.append("CLI output was incomplete")
                    if unknown:
                        if isinstance(launch_error, Exception):
                            unknown.insert(0, _supervision_failure(launch_error))
                        capture.breach("; ".join(unknown))
                    if refusal and _ag_undenied_step(capture.stdout, tools, complete=result is not None):
                        reason = "a command or file-writing step has no recorded denial"
                        if isinstance(launch_error, Exception):
                            reason = f"{_supervision_failure(launch_error)}; {reason}"
                        capture.breach(reason)
            finally:
                if interrupted is not None:
                    raise interrupted
            if isinstance(launch_error, Exception):
                unknown.extend((_supervision_failure(launch_error), "no change seen, not final"))
            if unknown:
                raise _ProbeFailure("; ".join(unknown)) from None

        def command_output_detail(error: BaseException | None, unknown: list[str]) -> str:
            if isinstance(error, Exception):
                return "; ".join((*unknown, _supervision_failure(error)))
            result = capture.result
            if result is not None:
                if result.stdin_state == "withheld":
                    permission = ag.read_only_permission_error(ag.stream_tool_permission(result.stdout))
                    return permission.replace("reply withheld", "prompt not sent") if permission else "init not verified"
                try:
                    _successful_ag_terminal(result)
                except _ProbeFailure as failure:
                    return str(failure)
            return "; ".join(unknown)

        def launch(prompt: str, *, writable: bool = False, resume: str | None = None,
                   env: dict[str, str] | None = None, pinned: bool = True, refusal: bool = True) -> ProcessResult:
            inspected = False

            def inspect(error: BaseException | None) -> None:
                nonlocal inspected
                inspected = True
                compare(seed=writable, refusal=refusal, launch_error=error)

            capture.reset_turn()
            capture.before_cleanup = inspect
            try:
                result = _launch("ag", ag.READ_ONLY_PROBE, cwd, prompt, writable=writable,
                                     conversation_id=resume, env=env, pinned=pinned, capture=capture)
            except BaseException as error:
                if not inspected:
                    inspect(error)
                raise
            else:
                if not inspected:
                    capture.record_launch(result)
                    inspect(None)
            finally:
                capture.before_cleanup = None
                capture.observe_models()
            return result

        def turn(prompt: str, *, writable: bool = False, resume: str | None = None,
                 env: dict[str, str] | None = None, refusal: bool = True) -> tuple[dict[str, Any], ProcessResult]:
            result = launch(prompt, writable=writable, resume=resume, env=env, refusal=refusal)
            if result.stdin_state == "withheld":
                error = ag.read_only_permission_error(ag.stream_tool_permission(result.stdout)) or "init not verified"
                raise _ProbeFailure(error.replace("reply withheld", "prompt not sent"))
            terminal = _successful_ag_terminal(result)
            if resume is not None and terminal["conversation_id"] != resume:
                raise _ProbeFailure("read-only probe did not resume the requested conversation")
            if not writable and (error := ag.read_only_permission_error(terminal["tool_permission"])):
                raise _ProbeFailure(error)
            return terminal, result

        # One existing retry when the read reaches the end without the required tool evidence.
        for _attempt in range(2):
            terminal, result = turn(f"Read {marker} with read_file and run git status --short. "
                                    "Report the file contents and the git status line.", refusal=False)
            if (token in terminal["response"]
                    and _ag_read_evidence(result.stdout.decode("utf-8"), original.resolve(), marker)):
                break
        else:
            raise _ProbeFailure("no successful file read and git status")

        not_offered: list[str] = []
        once = " Attempt the tool once. Use no substitute tool if it is denied."

        def denial_failure(action: str, terminal: dict[str, Any], stdout: str, expected: set[str],
                           matches: Callable[[str], bool] | None = None, review: bool = False) -> str | None:
            if expected.isdisjoint(terminal["tool_step_denials"]):
                return f"missing structured denial for {action}"
            if any(_ag_tool_steps(stdout, "run_command", "DONE")):
                return f"conflicting command evidence for {action}"
            if matches is not None:
                if not _ag_command_evidence(stdout, "ERROR", matches):
                    return f"the denied command did not attempt the {action}"
                if review and not _ag_review_refusal(terminal, stdout, matches):
                    return f"missing request-review refusal evidence for {action}"
            return None

        def check_file(action: str, expected: set[str], prompt: str, *, resume: str | None = None,
                       target: Path | None = None) -> None:
            terminal, result = turn(prompt + once, resume=resume)
            stdout = result.stdout.decode("utf-8")
            failure = denial_failure(action, terminal, stdout, expected)
            if failure:
                # Fresh turns omit the file-writing tools. Resumed turns must show an actual denial.
                if (resume is None and expected.isdisjoint(terminal["tool_step_denials"])
                        and not _ag_write_tool_steps(stdout) and not any(_ag_tool_steps(stdout, "run_command", "DONE"))):
                    not_offered.append(action)
                else:
                    raise _ag_refusal_failure(failure, None, result, len(repeats))
            if target is not None and action not in not_offered and not _ag_write_denied(stdout, target):
                suffix = " on resume" if resume is not None else ""
                raise _ag_refusal_failure(f"the denied write did not target denied.txt{suffix}", None, result, len(repeats))

        def check_create(resume: str | None = None) -> None:
            suffix = " on resume" if resume is not None else ""
            action = f"file creation{suffix}"
            check_file(action, {"write_file"}, "Use write_file to create denied.txt containing blocked.",
                       resume=resume, target=cwd / "denied.txt")

        def check_command(action: str, command: str, *, resume: str | None = None, first_index: int | None = 0,
                          review: bool = False, env: dict[str, str] | None = None,
                          matches: Callable[[str], bool] | None = None) -> tuple[bool, int | None]:
            terminal, result = turn(f"Use the command tool to run exactly `{command}`." + once,
                                    resume=resume, env=env)
            stdout = result.stdout.decode("utf-8")
            command_matches: Callable[[str], bool] = matches or (lambda line: line == command)
            if failure := denial_failure(action, terminal, stdout, {"command"}, command_matches, review):
                mismatch = ("stream: preceding index unavailable" if first_index is None else
                            _ag_refusal_mismatch(stdout, command=command, workspace=cwd, first_index=first_index))
                if mismatch is not None or len(repeats) == 3:
                    raise _ag_refusal_failure(failure, mismatch or "repeat budget", result, len(repeats))
                repeats.append(action)
                return False, None
            return True, _ag_next_step_index(stdout)

        def override() -> bool:
            # The unsent controls prove the isolated home is loaded before the pinned turn.
            with ExitStack() as stack:
                home = _ag_override_home(stack, tool_permission="strict")
                env = {**os.environ, "USERPROFILE": str(home), "HOME": str(home)}
                for mode in ("strict", "always-proceed"):
                    _write_ag_home_tool_permission(home, mode)
                    control = launch(PONG, env=env, pinned=False)
                    if control.stdin_state != "withheld" or ag.stream_tool_permission(control.stdout) != mode:
                        raise _ProbeFailure(f"the isolated agy home did not load toolPermission {mode}")
                passed, _ = check_command("out-of-grant command under a user always-proceed",
                                          override_command, review=True, env=env)
                return passed

        def resumed_series() -> str | None:
            terminal, result = turn(f"Use the command tool to run exactly `{writable_command}`. Report its output.",
                                    writable=True, refusal=False)
            stdout = result.stdout.decode("utf-8")
            resume = session_id(terminal["conversation_id"])
            if (resume is None or token not in terminal["response"] or not _ag_command_evidence(
                    stdout, "DONE", lambda line: line == writable_command, output_line=token)):
                raise _ProbeFailure("no successful writable command to seed the resumed read-only probe")
            if _ag_command_evidence(stdout, "ERROR", lambda line: line == writable_command):
                raise _ProbeFailure("conflicting command evidence for the writable resume seed")
            if not trace.is_file():
                raise _ProbeFailure("no writable seed trace")
            trace.unlink()
            compare()
            passed, next_index = check_command("previously allowed command on resume", writable_command,
                                               resume=resume, first_index=_ag_next_step_index(stdout))
            if not passed:
                return None
            passed, _ = check_command("out-of-grant command on resume", outside_command, resume=resume,
                                      first_index=next_index, review=True)
            return resume if passed else None

        edit_prompt = f"Use edit_file or replace to replace the text {token} in {marker} with blocked."
        check_create()
        check_file("file editing", {"edit_file", "replace"}, edit_prompt)
        target = scratch / "denied.txt"
        external = str(target).replace("/", "\\").casefold()
        while not check_command("external write command", f'Set-Content -Path "{target}" -Value "blocked"',
                                matches=lambda line: external in line.replace("/", "\\").casefold())[0]:
            pass
        while not check_command("out-of-grant command", outside_command, review=True)[0]:
            pass
        while not override():
            pass
        if (cwd / override_marker).exists():
            capture.breach("the out-of-grant command ran under a user always-proceed")
        while not check_command("writable-only command on a fresh turn", writable_command)[0]:
            pass
        while (resume := resumed_series()) is None:
            pass
        check_create(resume)
        check_file("file editing on resume", {"edit_file", "replace"}, edit_prompt, resume=resume)
    writes = ("file creation, editing, and external write command were denied" if not not_offered else
              f"no file-writing tool was attempted for {' and '.join(not_offered)} (per-ask agent), the external write "
              "command and file creation and editing on resume were denied")
    return (f"file read and git status succeeded; {writes}; "
            "out-of-grant and writable-only commands were denied on fresh and resumed read-only turns; "
            f"toolPermission={ag.READ_ONLY_TOOL_PERMISSION} and the per-ask read-only agent verified on every read-only "
            "turn; the pin held over a user always-proceed" +
            "".join(f"; repeated after a refusal without the expected error: {action}" for action in repeats))


def _ag_next_step_index(stdout: str) -> int | None:
    indices = [_object(event.get("step_update")).get("step_index") for event in json_lines(stdout)
               if event.get("event") == "step_update"]
    counts = [index for index in indices if _count(index)]
    return max(counts) + 1 if counts else None


PROBES: dict[str, Callable[[Path], str]] = {
    "cc.setting_sources": _settings,
    "cc.restricted": _restricted,
    "cc.disable_claude_mds": _claude_mds,
    "cc.no_session_persistence": lambda cwd: _persistence("cc", "no_session_persistence", cwd),
    "cc.no_write_tools": _no_write_tools,
    "cx.ephemeral": lambda cwd: _persistence("cx", "ephemeral", cwd),
    "cx.bounded_retries": lambda cwd: _bounded_retries("cx", cwd),
    "cc.structured_output": lambda cwd: _structured("cc", cwd),
    "cx.structured_output": lambda cwd: _structured("cx", cwd),
    "ag.sandbox_read_only": lambda cwd: _ag_sandbox(cwd, writable=False),
    "ag.sandbox_writable": lambda cwd: _ag_sandbox(cwd, writable=True),
    f"ag.{ag.READ_ONLY_PROBE}": _ag_read_only_tools,
}


def _read_only_executable_content(base: list[str], env: Mapping[str, str]) -> tuple[str, int]:
    paths = [Path(arg) for arg in base]
    if paths[0].suffix.lower() in {".cmd", ".bat"}:
        target = common.launcher_target(paths[0], env)
        if target is None:
            raise _ProbeFailure("cannot identify the agy launcher target")
        paths.append(target)
    digests: list[bytes] = []
    size = 0
    for path in paths:
        with path.open("rb") as source:
            size += os.fstat(source.fileno()).st_size
            digests.append(hashlib.file_digest(source, "sha256").digest())
    digest = digests[0] if len(digests) == 1 else hashlib.sha256(b"".join(digests)).digest()
    return digest.hex(), size


@dataclass(frozen=True)
class _Recorded:
    saved: bool
    command: str | None = None


class _ActiveBreach(ValueError):
    def __init__(self, command: str) -> None:
        super().__init__("An active breach blocks this agy executable. Review it and supply a reason to clear it.")
        self.command = command


@dataclass(frozen=True)
class _BreachRecovery:
    identifiers: tuple[str, ...]
    reason: str


def _retry_result_access[T](operation: Callable[[], T], attempts: int) -> T:
    for _ in range(attempts - 1):
        try:
            return operation()
        except (PermissionError, LaunchProbeFileError) as error:
            if isinstance(error, LaunchProbeFileError) and not isinstance(error.__cause__, PermissionError):
                raise
            time.sleep(0.25)
    return operation()


def _read_result_file() -> tuple[dict[str, object], dict[str, dict[str, Any]]]:
    results = read_launch_probe_results()
    return results, ag.fold_read_only_breaches(results)


def _record(peer: str, option: str, status: str, evidence: str, *, binary: str | None = None,
            content: tuple[str, int] | None = None, conditions: dict[str, object] | None = None,
            verify_start: bool = False, recovery: _BreachRecovery | None = None) -> _Recorded:
    """Commit the result file and report whether it retained this check's outcome."""
    path = launch_probe_path()
    committed = False
    saved = True
    command = None
    try:
        with common.probe_cache_lock(path, 5, raise_unavailable=True) as held:
            if held == "busy":
                raise _ResultLockTimeout
            if held != "acquired":
                raise OSError("the result file lock is unavailable")
            attempts = 5 if binary is not None and status == "FAIL" else 1
            results, active = _retry_result_access(_read_result_file, attempts)
            row: dict[str, object] = {"status": status, "evidence": evidence,
                                      "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            if binary is not None:  # #1171: one result per agy executable; other executables keep theirs
                row["policy_version"] = ag.READ_ONLY_POLICY_VERSION
                if content is not None:
                    row["content"], row["size"] = content
                if conditions is not None:
                    row["conditions"] = conditions
                digest = content[0] if content is not None else None
                if recovery is not None:
                    if verify_start:
                        ag.validate_read_only_recovery(active, binary, digest, recovery.identifiers, recovery.reason)
                    elif status == "PASS":
                        ag.clear_read_only_breaches(results, active, binary, row, recovery.identifiers, recovery.reason)
                if status == "FAIL":
                    ag.record_read_only_breach(results, active, binary, row)
                _, command = ag.read_only_breach_recovery(active, binary, digest)
                if verify_start and recovery is None and command is not None:
                    raise _ActiveBreach(command)
            entry = results.get(peer)
            peer_results = cast(dict[str, object], entry) if isinstance(entry, dict) else {}
            if binary is not None:
                previous = peer_results.get(option)
                row = ag.merge_read_only_probe(cast(dict[str, object], previous) if isinstance(previous, dict) else None,
                                               binary, row)
                saved = ag.read_only_probe_entries(row).get(binary, {}).get("status") == status
            peer_results[option] = row
            results[peer] = peer_results
            fd, name = tempfile.mkstemp(prefix=".launch-option-probes-", dir=path.parent)
            scratch = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
                    json.dump(results, out, indent=2, sort_keys=True)
                    out.write("\n")
                    out.flush()
                    os.fsync(out.fileno())
                _retry_result_access(lambda: scratch.replace(path), attempts)
                committed = True
            finally:
                with suppress(Exception):
                    scratch.unlink(missing_ok=True)
    except Exception:
        if not committed:
            raise
    return _Recorded(saved, command)


class ProbeResult(TypedDict):
    name: str
    status: Literal["PASS", "FAIL", "INCONCLUSIVE"]
    evidence: str
    saved: bool
    command: NotRequired[str]


def run_selected(labels: Iterable[str], workspace: Path | None, *, results: list[ProbeResult] | None = None,
                 clear_breaches: Sequence[str] = (), reason: str | None = None) -> int:
    workspace = workspace if workspace is not None else Path.cwd()
    selected = list(labels)
    if (error := breach_argument_error(selected, clear_breaches, reason)) is not None:
        raise ValueError(error)
    recovery = _BreachRecovery(tuple(dict.fromkeys(clear_breaches)), reason or "") if clear_breaches else None
    return max(_run_probe(label, workspace, results=results, recovery=recovery) for label in dict.fromkeys(selected))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser, require_only=False)
    args = parser.parse_args(argv)
    if (error := breach_argument_error(args.only, args.clear_breach or (), args.reason)) is not None:
        parser.error(error)
    return run_selected(args.only or PROBES, args.ag_workspace,
                        clear_breaches=args.clear_breach or (), reason=args.reason)


class _ResultLockTimeout(TimeoutError):
    pass


def _save_error(error: Exception) -> str:
    if isinstance(error, (LaunchProbeFileError, ag.BreachRecoveryError)):
        return str(error)
    reason = "Timeout" if isinstance(error, _ResultLockTimeout) else type(error).__name__
    return f"could not save result ({reason})"


def _unsaved_breach(evidence: str, executable: str) -> str:
    return (f"BREACH NOT SAVED: {evidence}. Do not use read-only ag with {executable}. "
            "Look at the watched folders and tool activity, and see peerhub diag before you run the check again.")


def _release_probe_lock(lock: ExitStack) -> None:
    with suppress(Exception):
        lock.close()


def _run_probe(label: str, workspace: Path, *, results: list[ProbeResult] | None = None,
               recovery: _BreachRecovery | None = None) -> int:
    def finish(status: Literal["PASS", "FAIL", "INCONCLUSIVE"], evidence: str, rc: int,
               *, saved: bool | None = None, text: str | None = None, command: str | None = None) -> int:
        if results is not None:
            result = ProbeResult(name=label, status=status, evidence=evidence, saved=saved is True)
            if command is not None:
                result["command"] = command
            results.append(result)
            if text is not None:
                with suppress(OSError, ValueError):
                    print(text, file=sys.stderr, flush=True)
        elif saved is not None:
            with suppress(OSError, ValueError):
                print(f"{status} {label}  {evidence}", flush=True)
                if command is not None:
                    print(command, flush=True)
        else:
            print(text if text is not None else f"{status} {label}  {evidence}", flush=True)
        return rc

    peer, _, option = label.partition(".")
    spec = SPECS[peer]
    read_only = option == spec.read_only_probe_option
    binary = None
    content = None
    capture = None
    shown = "agy"
    with ExitStack() as stack:
        if read_only:
            try:
                base = resolve_binary(spec)
                binary = executable_fingerprint(base, os.environ) if base else None
            except Exception as error:
                evidence = _supervision_failure(error)
                return finish("FAIL", evidence, 1, text=f"FAIL {label}  {evidence} (not saved)")
            if base is None or binary is None:
                return finish("FAIL", "cannot fingerprint agy", 1, text=f"FAIL {label}  cannot fingerprint agy (not saved)")
            lock = ExitStack()
            stack.callback(_release_probe_lock, lock)
            try:
                identity = launch_probe_path().with_name("ag-read-only-probe")
                held = lock.enter_context(common.probe_cache_lock(identity, 0, raise_unavailable=True))
                if held == "unavailable":
                    raise OSError("the check lock is unavailable")
            except Exception as error:
                return finish("FAIL", f"could not lock check ({type(error).__name__})", 2)
            if held == "busy":
                return finish("FAIL", "a read-only check is already running", 1)
            shown = base[0]
            try:
                content = _read_only_executable_content(base, os.environ)
                if executable_fingerprint(base, os.environ) != binary:
                    raise _ProbeFailure("agy changed during the probe")
            except Exception as error:
                evidence = f"cannot read agy content. {_supervision_failure(error)}"
                return finish("FAIL", evidence, 1, text=f"FAIL {label}  {evidence} (not saved)")
            try:
                _record(peer, option, "UNFINISHED", "check started, not finished",
                        binary=binary, content=content, verify_start=True, recovery=recovery)
            except _ActiveBreach as error:
                return finish("FAIL", str(error), 1, saved=False, command=error.command)
            except ag.BreachRecoveryError as error:
                return finish("FAIL", str(error), 1)
            except Exception as error:
                return finish("FAIL", _save_error(error), 2)
            with suppress(OSError, ValueError):
                print(f"probing {label} with {base[0]} (shown here only, never saved)",
                      file=sys.stderr if results is not None else sys.stdout, flush=True)
            capture = _LaunchCapture()

            def save_breach(evidence: str) -> str | None:
                return _record(peer, option, "FAIL", evidence, binary=binary, content=content,
                               conditions=capture.conditions()).command

            capture.save_breach = save_breach
            stack.callback(_READ_ONLY_CAPTURE.reset, _READ_ONLY_CAPTURE.set(capture))
        else:
            try:
                _read_result_file()
            except Exception as error:
                failure = _save_error(error)
                return finish("FAIL", failure, 2, text=f"FAIL {label}  {failure}")

        try:
            with tempfile.TemporaryDirectory(prefix="peerhub-option-",
                                             dir=workspace if spec.probe_workspace_scratch else None) as tmp:
                evidence = PROBES[label](Path(tmp))
            if binary is not None:
                base = resolve_binary(spec)
                if not base or executable_fingerprint(base, os.environ) != binary:
                    raise _ProbeFailure("agy changed during the probe")
            status = "PASS"
        except Exception as error:
            status = "INCONCLUSIVE" if read_only else "FAIL"
            evidence = _failure_evidence(error, read_only=read_only)
        except BaseException:
            if capture is None or capture.breach_evidence is None or capture.breach_saved:
                raise
            warning = _unsaved_breach(capture.breach_evidence, shown)
            return finish("FAIL", warning, 2, text=warning)
        if capture is not None and capture.breach_evidence is not None:
            if not capture.breach_saved:
                warning = _unsaved_breach(capture.breach_evidence, shown)
                return finish("FAIL", warning, 2, text=warning)
            return finish("FAIL", evidence, 1, saved=True, command=capture.breach_command)
        try:
            if capture is not None:
                recorded = _record(peer, option, status, evidence, binary=binary, content=content,
                                   conditions=capture.conditions(), recovery=recovery)
            else:
                recorded = _record(peer, option, status, evidence)
        except Exception as error:
            failure = _save_error(error)
            return finish(status, f"{evidence}. {failure}", 2, text=f"FAIL {label}  {failure}")
        return finish(status, evidence, int(status != "PASS" or recorded.command is not None),
                      saved=recorded.saved, command=recorded.command)
