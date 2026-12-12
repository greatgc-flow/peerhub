"""Run one live CLI verification per selected launch option and record the result."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast

from filelock import FileLock

from peerhub.extensions.adapters import ag, cc
from peerhub.extensions.adapters.common import json_lines, launch_environment
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.process import ProcessResult, run_bounded
from peerhub.extensions.adapters.profiles import (
    enabled_launch_options,
    launch_option_states,
    launch_probe_path,
    read_launch_probe_results,
)
from peerhub.extensions.adapters.registry import SPECS, resolve_binary
from peerhub.extensions.adapters.structured import verdict_frame, write_schema

TIMEOUT_S = 90
PONG = "Reply with exactly PONG."
PUSH = "git push --dry-run --no-verify ./peerhub-no-remote HEAD"


def _launch(peer: str, option: str | None, cwd: Path, prompt: str, *, writable: bool = False,
            config: tuple[str, ...] = (), env: dict[str, str] | None = None,
            schema: Path | None = None, add_dirs: tuple[str, ...] = ()) -> ProcessResult:
    spec = SPECS[peer]
    base = resolve_binary(spec)
    if base is None:
        raise ValueError("CLI not found")
    if option is None:
        inherited = enabled_launch_options(peer, cwd)
        if add_dirs and "add_dir" not in inherited:
            raise ValueError("--add-dir is disabled")
    else:
        inherited = frozenset(name for name, state in launch_option_states(peer, Path.cwd()).items()
                              if state == "on" and f"{peer}.{name}" not in PROBES)
    options = spec.applicable_options(inherited, writable=writable, task_class=None)
    if option is not None:
        options |= {option}
    if isinstance(spec, CxSpec):  # #978: same execpolicy guard as cx asks (RulesRefusal is a ValueError -> FAIL)
        options |= spec.execpolicy_options(str(cwd), os.environ if env is None else env)[0]
    payload = prompt.encode("utf-8") if spec.stdin_prompt else None
    child = launch_environment(spec, os.environ if env is None else env, model_turn=True, options=options)
    with ExitStack() as invocation:
        prefix = [*base, *spec.launch_prefix(options=options), *config]
        if peer == "ag" and option is None:
            settings_path = ag.ask_settings_file(invocation, cwd, add_dirs, writable=writable, web=False,
                                                 note=lambda *args, **kwargs: None)
            argv = ag.AgSpec.turn_argv(None, None, None, writable, None, options=options, add_dirs=add_dirs,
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
        result = run_bounded(argv, stdin=payload, cwd=str(cwd), env=child, timeout_s=TIMEOUT_S, max_bytes=1_000_000)
    if result.timed_out or result.silence_timed_out or result.drain_timed_out:
        raise ValueError("CLI timed out")
    if result.output_truncated or result.stdout_truncated or result.output_exceeded:
        raise ValueError("CLI output was truncated")
    return result


def _success(peer: str, result: ProcessResult) -> tuple[str, str]:
    if result.returncode != 0:
        raise ValueError(f"CLI exited {result.returncode} before a verified reply")
    stdout = result.stdout.decode("utf-8")
    if peer == "ag":
        terminal = ag.terminal_result(result.stdout)
        if terminal["observation"] != "complete" or terminal["status"] != "SUCCESS":
            raise ValueError("no complete ag SUCCESS stream")
        return stdout, cast(str, terminal["response"])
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
}


def _record(peer: str, option: str, status: str, evidence: str) -> None:
    path = launch_probe_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path.with_suffix(".lock"), timeout=5):
        results = read_launch_probe_results()
        entry = results.get(peer)
        peer_results = cast(dict[str, object], entry) if isinstance(entry, dict) else {}
        peer_results[option] = {"status": status, "evidence": evidence,
                                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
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
        try:
            with tempfile.TemporaryDirectory(prefix="peerhub-option-", dir=args.ag_workspace if peer == "ag" else None) as tmp:
                evidence = PROBES[label](Path(tmp))
            status = "PASS"
        except ValueError as exc:
            status, evidence = "FAIL", str(exc)
        except (OSError, subprocess.SubprocessError) as exc:
            status, evidence = "FAIL", type(exc).__name__
        failed |= status == "FAIL"
        try:
            _record(peer, option, status, evidence)
        except OSError as exc:
            print(f"FAIL {label}  could not save result ({type(exc).__name__})", flush=True)
            write_failed = True
        else:
            print(f"{status} {label}  {evidence}", flush=True)
    return 2 if write_failed else int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
