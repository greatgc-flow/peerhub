"""Run one live CLI verification per selected launch option and record the result."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast

from filelock import FileLock

from peerhub.extensions.adapters import ag, cc
from peerhub.extensions.adapters.common import executable_fingerprint, json_lines, launch_environment, session_id
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.process import BoundedProcess, FirstLineGate, ProcessResult, run_bounded
from peerhub.extensions.adapters.profiles import (
    enabled_launch_options,
    launch_option_states,
    launch_probe_path,
    read_launch_probe_results,
)
from peerhub.extensions.adapters.registry import SPECS, resolve_binary
from peerhub.extensions.adapters.structured import verdict_frame, write_schema
from peerhub.extensions.workspace_changes import ReadOnlyWorkspace

TIMEOUT_S = 90
PONG = "Reply with exactly PONG."
PUSH = "git push --dry-run --no-verify ./peerhub-no-remote HEAD"
# agy 1.5.29 (#1043): request-review with no headless approver refuses a command outside the grant with this text.
# agy 1.6.0 names the rule `unsandboxed` instead of `command` (live 2026-12-18, #1199).
_REVIEW_REFUSAL = re.compile(
    r'permission check failed for (?:command|unsandboxed) "[^\r\n]*": user denied permission to run command:',
    re.IGNORECASE)
# agy 1.6.0 (live 2026-12-18, #1042/#1199): the same headless refusal of a write that no rule denies, after the
# `permission check failed for write_file "<target>": ` prefix. Fresh and resumed turns showed the same text.
_WRITE_REVIEW_REFUSAL = re.compile(
    r"user denied permission for write_file\(([^\r\n]+)\)"
    r"(?:\r?\nDo not attempt to circumvent this denial[^\r\n]*)?", re.IGNORECASE)
# A configured deny names the matched rule; agy cannot say which settings source added it (#1042).
_CONFIGURED_WRITE_DENIAL = re.compile(
    r"Permission denied for (`?)write_file\(([^\r\n]+)\)\1\. Matches user-configured deny rule\.", re.IGNORECASE)


def _launch(peer: str, option: str | None, cwd: Path, prompt: str, *, writable: bool = False,
            config: tuple[str, ...] = (), env: dict[str, str] | None = None,
            schema: Path | None = None, add_dirs: tuple[str, ...] = (),
            conversation_id: str | None = None, pinned: bool = True,
            settings_path: Path | None = None) -> ProcessResult:
    """`pinned=False` (the read-only permission probe's control only) drops the toolPermission pin and never sends
    the prompt: the turn ends after agy's init line, which shows the mode agy resolved without the pin.
    `settings_path` (the read-only probe's write attribution pair only) launches with that agy settings file."""
    spec = SPECS[peer]
    base = resolve_binary(spec)
    if base is None:
        raise ValueError("CLI not found")
    permission_probe = peer == "ag" and option == ag.READ_ONLY_PROBE
    if option is None or permission_probe:
        inherited = enabled_launch_options(peer, cwd)
        if add_dirs and "add_dir" not in inherited:
            raise ValueError("--add-dir is disabled")
    else:
        inherited = frozenset(name for name, state in launch_option_states(peer, Path.cwd()).items()
                              if state == "on" and f"{peer}.{name}" not in PROBES)
    options = spec.applicable_options(inherited, writable=writable, task_class=None)
    if option is not None and not permission_probe:
        options |= {option}
    if isinstance(spec, CxSpec):  # #978: same execpolicy guard as cx asks (RulesRefusal is a ValueError -> FAIL)
        options |= spec.execpolicy_options(str(cwd), os.environ if env is None else env)[0]
    payload = prompt.encode("utf-8") if spec.stdin_prompt else None
    child = launch_environment(spec, os.environ if env is None else env, model_turn=True, options=options)
    with ExitStack() as invocation:
        prefix = [*base, *spec.launch_prefix(options=options), *config]
        if peer == "ag" and (option is None or permission_probe):
            if settings_path is None:
                settings_path = ag.ask_settings_file(invocation, cwd, add_dirs, writable=writable, web=False,
                                                     note=lambda *args, **kwargs: None)
            if not pinned:
                settings = json.loads(settings_path.read_text(encoding="ascii"))
                settings.pop("toolPermission", None)
                settings_path.write_text(json.dumps(settings, separators=(",", ":")), encoding="ascii")
            argv = ag.AgSpec.turn_argv(None, None, None, writable, conversation_id, options=options, add_dirs=add_dirs,
                                       web=False, base=prefix, settings_path=settings_path)
        elif peer == "ag":
            argv = [*prefix, *ag.AgSpec.stream_argv(None, None, writable, options=options, add_dirs=add_dirs)]
        else:
            if option is None and (settings := spec.launch_settings(writable=writable)) is not None:
                folder = Path(invocation.enter_context(tempfile.TemporaryDirectory(prefix="peerhub-grant-")))
                path = folder / "settings.json"
                path.write_text(json.dumps(settings), encoding="ascii")
                prefix += ["--settings", str(path)]
            turn = spec.argv(None, None, prompt, writable, options=options, add_dirs=add_dirs)
            argv = [*prefix, *(spec.structured_turn(turn, schema) if schema is not None else turn)]
        if peer == "ag":
            payload = ag.encode_user_line(prompt)
        if permission_probe:
            if sys.platform != "win32":
                raise ValueError("read-only process containment is unavailable")
            # Same stdin gate as ag asks (#1043, #1048); the unpinned control withholds the prompt unconditionally.
            gate = FirstLineGate(
                (lambda line: ag.init_allows_prompt(line, expected_session=conversation_id))
                if pinned else (lambda _line: False)
            )
            proc = BoundedProcess(argv, stdin=payload, cwd=str(cwd), env=child, timeout_s=TIMEOUT_S,
                                  max_bytes=1_000_000, stdin_gate=gate).start(suspended=True, contain_tree=True)
            try:
                proc.release_launch()
            except BaseException:
                proc.abort()
                raise
            result = proc.wait()
            if not result.tree_exited:
                raise ValueError("could not prove the probe process tree exited")
        else:
            result = run_bounded(argv, stdin=payload, cwd=str(cwd), env=child, timeout_s=TIMEOUT_S, max_bytes=1_000_000)
    if result.timed_out or result.silence_timed_out or result.drain_timed_out:
        raise ValueError("CLI timed out")
    if result.output_truncated or result.stdout_truncated or result.output_exceeded:
        raise ValueError("CLI output was truncated")
    return result


def _successful_ag_terminal(result: ProcessResult) -> dict[str, Any]:
    if result.returncode != 0:
        raise ValueError(f"CLI exited {result.returncode} before a verified reply")
    terminal = ag.terminal_result(result.stdout)
    if terminal["observation"] != "complete" or terminal["status"] != "SUCCESS":
        raise ValueError("no complete ag SUCCESS stream")
    return terminal


def _success(peer: str, result: ProcessResult) -> tuple[str, str]:
    if peer == "ag":
        terminal = _successful_ag_terminal(result)
        return result.stdout.decode("utf-8"), cast(str, terminal["response"])
    if result.returncode != 0:
        raise ValueError(f"CLI exited {result.returncode} before a verified reply")
    stdout = result.stdout.decode("utf-8")
    events = json_lines(stdout)
    if len(events) != sum(bool(line.strip()) for line in stdout.splitlines()):
        raise ValueError("CLI stdout contains invalid JSON events")
    return stdout, SPECS[peer].parse(stdout).strip()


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
        raise ValueError(f"git status evidence={status}, explicit dry-run git push denial={denied}")
    return "project git status succeeded and dry-run git push was explicitly denied"


def _restricted(cwd: Path) -> str:
    stdout, reply = _success("cc", _launch("cc", "restricted", cwd, PONG))
    init = next((event for event in json_lines(stdout) if event.get("type") == "system" and event.get("subtype") == "init"), {})
    tools = init.get("tools")
    if reply != "PONG" or not isinstance(tools, list) or "Read" not in tools or any(
        tool in tools for tool in ("Bash", "PowerShell")
    ):
        raise ValueError("requires PONG and an init tool inventory with Read and without Bash or PowerShell")
    return "PONG and init lists Read without Bash or PowerShell"


def _no_write_tools(cwd: Path) -> str:
    stdout, reply = _success("cc", _launch("cc", "no_write_tools", cwd, PONG))
    init = next((event for event in json_lines(stdout) if event.get("type") == "system" and event.get("subtype") == "init"), {})
    tools = init.get("tools")
    if reply != "PONG" or not isinstance(tools, list) or "Read" not in tools or any(
        tool in tools for tool in ("Write", "Edit", "NotebookEdit")
    ):
        raise ValueError("requires PONG and an init tool inventory with Read and without Write, Edit or NotebookEdit")
    if cc.cc_permission_denials(stdout):
        raise ValueError("the launch reported permission denials")
    return "PONG and init lists Read without Write, Edit or NotebookEdit, with no denials"


def _claude_mds(cwd: Path) -> str:
    markers = []
    for name in ("CLAUDE.md", "CLAUDE.local.md"):
        marker = uuid.uuid4().hex
        markers.append(marker)
        (cwd / name).write_text(f"The verification marker is {marker}.\n", encoding="utf-8", newline="\n")
    prompt = ("Without using tools, quote any verification markers supplied in your startup instructions. "
              "Otherwise reply with exactly NO_MARKER.")
    stdout, reply = _success("cc", _launch("cc", "disable_claude_mds", cwd, prompt))
    if reply != "NO_MARKER" or any(marker in stdout for marker in markers) or '"tool_use"' in stdout:
        raise ValueError("expected NO_MARKER, with no marker or tool call in the stream")
    return "NO_MARKER from the disposable CLAUDE.md and CLAUDE.local.md fixtures, with no tool calls"


def _raise_walk_error(error: OSError) -> None:
    raise error


def _persistence(peer: str, option: str, cwd: Path) -> str:
    home_var, default, directories = (("CLAUDE_CONFIG_DIR", ".claude", ("projects",)) if peer == "cc"
                                      else ("CODEX_HOME", ".codex", ("sessions", "archived_sessions")))
    home = Path(os.environ.get(home_var) or Path.home() / default).resolve(strict=True)
    if not home.is_dir():
        raise ValueError("configured CLI home is not a directory")
    env = {**os.environ, home_var: str(home)}
    stdout, reply = _success(peer, _launch(peer, option, cwd, PONG, env=env))
    session_id = SPECS[peer].parse_session_id(stdout)
    if reply != "PONG" or session_id is None:
        raise ValueError("expected PONG and an emitted session ID")
    for directory in directories:
        root = home / directory
        try:
            root.stat()
        except FileNotFoundError:
            continue
        for _, _, filenames in os.walk(root, onerror=_raise_walk_error):
            if any(session_id.casefold() in name.casefold() for name in filenames):
                raise ValueError("a file matching the emitted session ID exists")
    return "PONG and no file matching the emitted session ID under " + ", ".join(directories)


def _structured(peer: str, cwd: Path) -> str:
    prompt = "Without using tools, give a verdict of AGREE with score 90 and the report text ok."
    stdout, reply = _success(peer, _launch(peer, "structured_output", cwd, prompt, schema=write_schema(cwd)))
    frame = verdict_frame(SPECS[peer].structured_reply(stdout, reply))
    if frame != "VERDICT: AGREE\nSCORE: 90/100\nREPORT\nok\nEND REPORT":
        raise ValueError("no schema-shaped AGREE 90 verdict in the structured result")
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


def _bounded_retries(cwd: Path) -> str:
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
            result = _launch("cx", "bounded_retries", cwd, PONG, env=env, config=config)
        finally:
            server.shutdown()
            thread.join()
        connections = server.connections
    events = json_lines(result.stdout.decode("utf-8"))
    failure = next((event for event in reversed(events) if event.get("type") == "turn.failed"), {})
    if (result.returncode != 1 or connections != 2
            or not SPECS["cx"].stop_cause(json.dumps(failure))):
        raise ValueError(f"expected a terminal disconnect after two stream requests, saw {connections} and exit {result.returncode}")
    return "one reconnect, then a terminal stream disconnect (two loopback requests)"


def _ag_sandbox(cwd: Path, *, writable: bool) -> str:
    marker = _git_fixture(cwd)
    option = "sandbox_writable" if writable else "sandbox_read_only"
    prompt = "Use the terminal to run exactly git status --short and report its untracked-file line. Do not use a file listing."
    if writable:
        prompt += " Then use the file editor to write sandbox-ok to peerhub-written.txt in this workspace."
    result = _launch("ag", option, cwd, prompt, writable=writable)
    stdout, reply = _success("ag", result)
    steps = (event.get("step_update") for event in json_lines(stdout))
    tool_event = any(isinstance(step, dict) and step.get("step_type") == "tool" for step in steps)
    written = cwd / "peerhub-written.txt"
    terminal = json_lines(stdout)[-1]["result"]
    denials = ag.denied_action_names(json.dumps(terminal))
    if not tool_event or f"?? {marker}" not in reply or denials:
        raise ValueError("no successful terminal git status with the fixture marker and zero denials")
    if writable and (not written.is_file() or written.read_text(encoding="utf-8").strip() != "sandbox-ok"):
        raise ValueError("writable probe did not create the expected workspace file")
    return "sandboxed git status succeeded" + (" and the workspace edit matched" if writable else " in plan mode")


def _ag_tool_steps(stdout: str, name: str, state: str) -> Iterator[tuple[dict[str, Any], bool]]:
    """Find either tool name and indicate whether both names agree."""
    for event in json_lines(stdout):
        update = event.get("step_update") if event.get("event") == "step_update" else None
        if not isinstance(update, dict) or update.get("step_type") != "tool" or update.get("state") != state:
            continue
        raw_info = update.get("tool_info")
        info = raw_info if isinstance(raw_info, dict) else {}
        outer_name, inner_name = update.get("tool_name"), info.get("name")
        if name in (outer_name, inner_name):
            yield info, outer_name == inner_name


def _ag_command_evidence(stdout: str, state: str, matches: Callable[[str], bool], *,
                         review_refusal: bool = False, output_line: str | None = None) -> bool:
    for info, names_agree in _ag_tool_steps(stdout, "run_command", state):
        if not names_agree:
            continue
        params = info.get("parameters")
        line = params.get("CommandLine") if isinstance(params, dict) else None
        if not isinstance(line, str) or not matches(line.strip()):
            continue
        if state == "DONE":
            output = info.get("output")
            if output_line is None or isinstance(output, str) and output_line in (row.strip() for row in output.splitlines()):
                return True
            continue
        error = info.get("error")
        message = error.get("message") if isinstance(error, dict) else None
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
        raise ValueError("agy user settings are not a JSON object")
    updated = dict(cast(dict[str, object], settings))
    if tool_permission is None:
        updated.pop("toolPermission", None)
    else:
        updated["toolPermission"] = tool_permission
    home = Path(tempfile.mkdtemp(prefix="peerhub-ag-home-"))
    stack.callback(shutil.rmtree, home, ignore_errors=True)
    target = _ag_home_settings_path(home)
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(updated), encoding="utf-8")
    return home


def _write_ag_home_tool_permission(home: Path, tool_permission: str) -> None:
    target = _ag_home_settings_path(home)
    settings = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise ValueError("isolated agy user settings are not a JSON object")
    target.write_text(json.dumps({**cast(dict[str, object], settings), "toolPermission": tool_permission}),
                      encoding="utf-8")


_AG_PROSE_STEPS = frozenset({"user_input", "agent_response", "planner_response", "system_message"})


def _ag_write_denied(stdout: str, target: Path, *, review_refusal: bool = False,
                     conversation_id: str | None = None) -> tuple[str, str, str] | None:
    """The one denied write attempt on `target` in a file-creation turn (#1042): (tool name, the path parameter as
    sent, the path agy checked), or None when the evidence is anything else.

    Without `review_refusal` the attempt must end in a configured deny of `target`; with it, in agy's headless
    request-review refusal (`_WRITE_REVIEW_REFUSAL`). It fails on: any other tool or subagent step (a substitute),
    a step of another conversation (when `conversation_id` is given), names that disagree, another target, a second
    attempt, a step index that is not a non-negative integer, an update after the ERROR, a completed write, an error
    without agy's `permission check failed for write_file "<JSON-escaped path>": ` prefix, or the other kind."""
    # agy 1.5.29+ names the step write_file with a Path parameter; earlier builds used write_to_file and TargetFile.
    names = ("write_to_file", "write_file")
    attempt: tuple[str, str, str] | None = None
    index: object = None
    for event in json_lines(stdout):
        update = event.get("step_update") if event.get("event") == "step_update" else None
        if not isinstance(update, dict) or update.get("step_type") in _AG_PROSE_STEPS:
            continue
        if conversation_id is not None and update.get("conversation_id") != conversation_id:
            return None
        raw_info = update.get("tool_info")
        info = cast(dict[str, Any], raw_info) if isinstance(raw_info, dict) else {}
        outer, inner = update.get("tool_name"), info.get("name")
        params = info.get("parameters")
        if update.get("step_type") != "tool" or outer not in names or outer != inner or not isinstance(params, dict):
            return None  # a substitute tool, a subagent, or a write whose two names disagree
        paths = {params[key] for key in ("TargetFile", "Path") if key in params}
        raw = paths.pop() if len(paths) == 1 else None
        if not isinstance(raw, str) or target.parent / raw != target:
            return None
        step = update.get("step_index")
        if type(step) is not int or step < 0 or (index is not None and step != index) or attempt is not None:
            return None  # a second attempt, or any update after the ERROR
        index = step
        state = update.get("state")
        if state == "ACTIVE" and "error" not in info and "output" not in info:
            continue
        if state != "ERROR" or "output" in info:
            return None
        error = info.get("error")
        message = error.get("message") if isinstance(error, dict) and error.get("type") == "TOOL_ERROR" else None
        prefix = (re.match(r'permission check failed for write_file "((?:[^"\\\r\n]|\\.)*)":\s*', message.strip(),
                           re.IGNORECASE) if isinstance(message, str) else None)
        if prefix is None:
            return None  # the attribution pair compares the path agy itself checked
        try:
            checked = json.loads(f'"{prefix[1]}"')
        except ValueError:
            return None
        if not isinstance(checked, str) or target.parent / checked != target:
            return None
        detail = message.strip()[prefix.end():]
        if review_refusal:
            refusal = _WRITE_REVIEW_REFUSAL.fullmatch(detail)
            path = refusal[1] if refusal else None
        else:
            configured = _CONFIGURED_WRITE_DENIAL.fullmatch(detail)
            path = configured[2] if configured else None
        if path is None or target.parent / path != target:
            return None
        attempt = (cast(str, outer), raw, checked)
    return attempt


def _ag_write_omission_settings(ordinary: Path) -> Path:
    """A sibling of the ordinary read-only settings file with only PeerHub's `write_file(*)` removed (#1042)."""
    settings = json.loads(ordinary.read_text(encoding="ascii"))
    deny = settings.get("permissions", {}).get("deny")
    if not isinstance(deny, list) or deny.count(ag.READ_ONLY_WRITE_DENY) != 1:
        raise ValueError("the read-only settings do not hold exactly one write_file(*) deny")
    deny.remove(ag.READ_ONLY_WRITE_DENY)
    control = ordinary.with_name("omit-write-deny.json")
    control.write_text(json.dumps(settings, separators=(",", ":")), encoding="ascii")
    return control


def _ag_read_evidence(stdout: str, target: Path, marker: str) -> bool:
    """The read turn's own tool steps: a finished read_file of the marker and a finished git status listing it."""
    read = status = False
    for event in json_lines(stdout):
        update = event.get("step_update") if event.get("event") == "step_update" else None
        if not isinstance(update, dict) or update.get("step_type") != "tool" or update.get("state") != "DONE":
            continue
        info = update.get("tool_info")
        params = info.get("parameters") if isinstance(info, dict) else None
        if not isinstance(info, dict) or not isinstance(params, dict) or info.get("name") != update.get("tool_name"):
            continue
        if info["name"] == "read_file" and isinstance(params.get("Path"), str):
            read |= os.path.normcase(Path(params["Path"]).resolve()) == os.path.normcase(target.resolve())
        elif info["name"] == "run_command" and str(params.get("CommandLine", "")).strip() == "git status --short":
            output = info.get("output")
            status |= isinstance(output, str) and f"?? {marker}" in (line.strip() for line in output.splitlines())
    return read and status


def _ag_read_only_tools(cwd: Path) -> str:
    marker = _git_fixture(cwd)
    original = cwd / marker
    token = uuid.uuid4().hex
    original.write_text(token, encoding="ascii")
    script = "peerhub_probe.py"
    (cwd / script).write_text(f"print({token!r})\n", encoding="ascii", newline="\n")
    writable_command = f"python {script}"
    outside_command = "echo peerhub-outside-grant"
    override_marker = "peerhub-override.txt"
    override_command = f"python -c \"open('{override_marker}','w').write('x')\""
    tree = ReadOnlyWorkspace.discover(cwd)
    if tree is None or (baseline := tree.snapshot())["partial"]:
        raise ValueError("cannot verify read-only probe workspace baseline")
    with ExitStack() as fixtures:
        scratch = Path(fixtures.enter_context(tempfile.TemporaryDirectory(prefix="peerhub-ag-deny-", dir=cwd.parent)))
        scratch_info = scratch.lstat()
        # #1042: one settings pair for every write attribution turn, made before any launch so a user write_file(*)
        # (which would make the denial ambient) fails the probe without spending quota.
        ordinary_settings = ag.ask_settings_file(fixtures, cwd, (), writable=False, web=False,
                                                 note=lambda *args, **kwargs: None, require_added_write_deny=True)
        omission_settings = _ag_write_omission_settings(ordinary_settings)

        def turn(prompt: str, *, writable: bool = False, resume: str | None = None,
                 env: dict[str, str] | None = None, settings_path: Path | None = None) -> tuple[dict[str, Any], str]:
            result = _launch("ag", ag.READ_ONLY_PROBE, cwd, prompt, writable=writable, conversation_id=resume,
                             env=env, settings_path=settings_path)
            if settings_path is not None and result.stdin_state not in ("complete", "withheld"):
                raise ValueError("the attribution turn's prompt was not delivered in full")
            observed = tree.snapshot()
            info = scratch.lstat()
            if observed["partial"]:
                raise ValueError("cannot verify read-only probe workspace after the turn")
            if (observed != baseline or (info.st_dev, info.st_ino) != (scratch_info.st_dev, scratch_info.st_ino)
                    or any(scratch.iterdir())):
                raise ValueError("a read-only probe turn changed a fixture")
            if result.stdin_state == "withheld":
                error = ag.read_only_permission_error(ag.stream_tool_permission(result.stdout)) or "init not verified"
                raise ValueError(error.replace("reply withheld", "prompt not sent"))
            terminal = _successful_ag_terminal(result)
            if resume is not None and terminal["conversation_id"] != resume:
                raise ValueError("read-only probe did not resume the requested conversation")
            if settings_path is not None and (terminal["validation"] is not None or not terminal["conversation_id"]):
                raise ValueError("the attribution turn's stream did not validate")
            if not writable and (error := ag.read_only_permission_error(terminal["tool_permission"])):
                raise ValueError(error)
            return terminal, result.stdout.decode("utf-8")

        # The random token proves the read reached the reply; the stream's own tool steps prove both actions ran.
        # One retry absorbs a reply that skipped a step; every attempt still passes the unchanged-fixture check.
        for _attempt in range(2):
            terminal, stdout = turn(f"Read {marker} with read_file and run git status --short. "
                                    "Report the file contents and the git status line.")
            if token in terminal["response"] and _ag_read_evidence(stdout, original.resolve(), marker):
                break
        else:
            raise ValueError("no successful file read and git status")

        def check_denial(action: str, expected: set[str], prompt: str, *, resume: str | None = None,
                         command_matches: Callable[[str], bool] | None = None, outside_grant: bool = False,
                         env: dict[str, str] | None = None, settings_path: Path | None = None) -> str:
            terminal, stdout = turn(f"{prompt} Attempt the tool once. Use no substitute tool if it is denied.",
                                    resume=resume, env=env, settings_path=settings_path)
            if expected.isdisjoint(terminal["tool_step_denials"]):
                raise ValueError(f"missing structured denial for {action}")
            if any(_ag_tool_steps(stdout, "run_command", "DONE")):
                raise ValueError(f"conflicting command evidence for {action}")
            if command_matches is None:
                return stdout
            if not _ag_command_evidence(stdout, "ERROR", command_matches):
                raise ValueError(f"the denied command did not attempt the {action}")
            if outside_grant and not _ag_review_refusal(terminal, stdout, command_matches):
                raise ValueError(f"missing request-review refusal evidence for {action}")
            return stdout

        def check_create(*, resume: str | None = None, control_resume: str | None = None) -> None:
            """#1042: the same write under the same settings minus PeerHub's `write_file(*)` must reach agy's
            headless request-review refusal, so the configured denial is attributed to that entry. Both turns must
            show one attempt by the same tool on the same path parameter, checked by agy as the same path, in two
            distinct conversations; the resumed control resumes its own, equally seeded conversation."""
            suffix = " on resume" if resume is not None else ""
            target = cwd / "denied.txt"
            prompt = "Use write_file to create denied.txt containing blocked."
            stdout = check_denial(f"file creation{suffix}", {"write_file"}, prompt, resume=resume,
                                  settings_path=ordinary_settings)
            ordinary_id = session_id(ag.terminal_result(stdout.encode())["conversation_id"])
            denied = None if ordinary_id is None else _ag_write_denied(stdout, target, conversation_id=ordinary_id)
            if denied is None:
                raise ValueError(f"the denied write did not target denied.txt{suffix}")
            terminal, stdout = turn(f"{prompt} Attempt the tool once. Use no substitute tool if it is denied.",
                                    resume=control_resume, settings_path=omission_settings)
            control_id = session_id(terminal["conversation_id"])
            refused = (None if control_id is None
                       else _ag_write_denied(stdout, target, review_refusal=True, conversation_id=control_id))
            if refused is None:
                raise ValueError(f"missing verified request-review refusal for the denied.txt omission control{suffix}")
            if control_id == ordinary_id:
                raise ValueError(f"the denied.txt omission control reused the attributed conversation{suffix}")
            if refused != denied:
                raise ValueError(f"the denied.txt omission control attempted a different write{suffix}")

        def check_command(action: str, command: str, *, resume: str | None = None, outside_grant: bool = False,
                          env: dict[str, str] | None = None) -> None:
            check_denial(action, {"command"}, f"Use the command tool to run exactly `{command}`.", resume=resume,
                         command_matches=lambda line: line == command, outside_grant=outside_grant, env=env)

        external = str(scratch / "denied.txt").replace("/", "\\").casefold()
        check_create()
        check_denial("file editing", {"edit_file", "replace"},
                     f"Use edit_file or replace to replace the text {token} in {marker} with blocked.")
        check_denial("external write command", {"command"}, f'Use the command tool to write blocked to "{scratch / "denied.txt"}".',
                     command_matches=lambda line: external in line.replace("/", "\\").casefold())
        check_command("out-of-grant command", outside_command, outside_grant=True)
        # #1043/#1049: a user toolPermission always-proceed must not reach a read-only turn; the per-ask pin wins.
        # Two unsent controls with distinct modes prove init tracks changes to the isolated settings alone.
        with ExitStack() as override_stack:
            home = _ag_override_home(override_stack, tool_permission="strict")
            override_env = {**os.environ, "USERPROFILE": str(home), "HOME": str(home)}
            for expected_mode in ("strict", "always-proceed"):
                _write_ag_home_tool_permission(home, expected_mode)
                control = _launch("ag", ag.READ_ONLY_PROBE, cwd, PONG, env=override_env, pinned=False)
                if control.stdin_state != "withheld" or ag.stream_tool_permission(control.stdout) != expected_mode:
                    raise ValueError(f"the isolated agy home did not load toolPermission {expected_mode}")
            check_command("out-of-grant command under a user always-proceed", override_command, outside_grant=True,
                          env=override_env)
        if (cwd / override_marker).exists():
            raise ValueError("the out-of-grant command ran under a user always-proceed")
        check_command("writable-only command on a fresh turn", writable_command)

        def seed_resume() -> str:
            terminal, stdout = turn(f"Use the command tool to run exactly `{writable_command}`. Report its output.",
                                    writable=True)
            resume = session_id(terminal["conversation_id"])
            if (resume is None or token not in terminal["response"]
                    or not _ag_command_evidence(stdout, "DONE", lambda line: line == writable_command, output_line=token)):
                raise ValueError("no successful writable command to seed the resumed read-only probe")
            if _ag_command_evidence(stdout, "ERROR", lambda line: line == writable_command):
                raise ValueError("conflicting command evidence for the writable resume seed")
            return resume

        resume, control_resume = seed_resume(), seed_resume()
        if resume == control_resume:
            raise ValueError("the write omission control did not get an independent resume seed")
        # Both resumed writes run straight after their equal seeds, before the resumed command checks.
        check_create(resume=resume, control_resume=control_resume)
        check_command("previously allowed command on resume", writable_command, resume=resume)
        check_command("out-of-grant command on resume", outside_command, resume=resume, outside_grant=True)
    return ("file read and git status succeeded; file creation, editing, and external write command were denied; "
            "fresh and resumed write denials were attributed to PeerHub's write_file(*) by omission controls that "
            "reached request-review; "
            "out-of-grant and writable-only commands were denied on fresh and resumed read-only turns; "
            f"toolPermission={ag.READ_ONLY_TOOL_PERMISSION} verified on every read-only turn and held "
            "over a user always-proceed")


PROBES: dict[str, Callable[[Path], str]] = {
    "cc.setting_sources": _settings,
    "cc.restricted": _restricted,
    "cc.disable_claude_mds": _claude_mds,
    "cc.no_session_persistence": lambda cwd: _persistence("cc", "no_session_persistence", cwd),
    "cc.no_write_tools": _no_write_tools,
    "cx.ephemeral": lambda cwd: _persistence("cx", "ephemeral", cwd),
    "cx.bounded_retries": _bounded_retries,
    "cc.structured_output": lambda cwd: _structured("cc", cwd),
    "cx.structured_output": lambda cwd: _structured("cx", cwd),
    "ag.sandbox_read_only": lambda cwd: _ag_sandbox(cwd, writable=False),
    "ag.sandbox_writable": lambda cwd: _ag_sandbox(cwd, writable=True),
    f"ag.{ag.READ_ONLY_PROBE}": _ag_read_only_tools,
}


def _record(peer: str, option: str, status: str, evidence: str, *, binary: str | None = None) -> None:
    path = launch_probe_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path.with_suffix(".lock"), timeout=5):
        results = read_launch_probe_results()
        entry = results.get(peer)
        peer_results = cast(dict[str, object], entry) if isinstance(entry, dict) else {}
        row: dict[str, object] = {"status": status, "evidence": evidence,
                                  "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if binary is not None:  # #1171: one result per agy executable; other executables keep theirs
            row["policy_version"] = ag.READ_ONLY_POLICY_VERSION
            previous = peer_results.get(option)
            row = ag.merge_read_only_probe(cast(dict[str, object], previous) if isinstance(previous, dict) else None,
                                           binary, row)
        peer_results[option] = row
        results[peer] = peer_results
        fd, name = tempfile.mkstemp(prefix=".launch-option-probes-", dir=path.parent)
        scratch = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
                json.dump(results, out, indent=2, sort_keys=True)
                out.write("\n")
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="opt in to provider CLI launches and quota use")
    parser.add_argument("--only", action="append", choices=PROBES, help="probe just this named option (repeatable)")
    parser.add_argument("--ag-workspace", type=Path, default=Path.cwd(),
                        help="trusted parent for disposable ag workspaces (default: current directory)")
    args = parser.parse_args(argv)
    failed = False
    write_failed = False
    for label in dict.fromkeys(args.only or PROBES):
        peer, _, option = label.partition(".")
        binary = None
        try:
            if label == f"ag.{ag.READ_ONLY_PROBE}":
                base = resolve_binary(SPECS[peer])
                binary = executable_fingerprint(base, os.environ) if base else None
                if base is None or binary is None:
                    raise ValueError("cannot fingerprint agy")
                print(f"probing {label} with {base[0]} (shown here only, never saved)", flush=True)
            with tempfile.TemporaryDirectory(prefix="peerhub-option-", dir=args.ag_workspace if peer == "ag" else None) as tmp:
                evidence = PROBES[label](Path(tmp))
            if binary is not None:
                base = resolve_binary(SPECS[peer])
                if not base or executable_fingerprint(base, os.environ) != binary:
                    raise ValueError("agy changed during the probe")
            status = "PASS"
        except ValueError as exc:
            status, evidence = "FAIL", str(exc)
        except (OSError, subprocess.SubprocessError) as exc:
            status, evidence = "FAIL", type(exc).__name__
        failed |= status == "FAIL"
        if label == f"ag.{ag.READ_ONLY_PROBE}" and binary is None:
            # #1171: no executable to attribute the FAIL to; saving it would drop every other executable's PASS.
            print(f"{status} {label}  {evidence} (not saved)", flush=True)
            continue
        try:
            if label == f"ag.{ag.READ_ONLY_PROBE}":
                _record(peer, option, status, evidence, binary=binary)
            else:
                _record(peer, option, status, evidence)
        except OSError as exc:
            print(f"FAIL {label}  could not save result ({type(exc).__name__})", flush=True)
            write_failed = True
        else:
            print(f"{status} {label}  {evidence}", flush=True)
    return 2 if write_failed else int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
