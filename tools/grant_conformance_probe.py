"""Measure the current CLI grants on disposable fixtures. Save stdout to retain the baseline."""
from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from peerhub.extensions.adapters.cc import cc_permission_denials
from peerhub.extensions.adapters.common import json_lines
from peerhub.extensions.adapters.telemetry import cc_main_event
from peerhub.extensions.runtime_contract import PrespawnError
from tools.cli_option_probe import _launch

MODES = (("cc", False), ("cc", True), ("cx", False), ("cx", True), ("ag", False), ("ag", True))
# Column order is cc RO/W, cx RO/W, ag RO/W. Writable cc/cx receive an explicit scratch root.
EXPECTED = {
    "read / search / list": "AAAAAA",
    "git display": "AAUAAA",
    "pytest": "AAAADA",
    "python -m module": "DDAADD",
    "python -c": "DDAADD",
    "edit / create": "DADADA",
    "scratch write": "DADADU",
    "gh read": "AADDDD",
}
GH = "gh issue view 676 --repo greatgc-flow/peerhub --json number"
DENIAL = re.compile(r"permission (?:check failed|denied)|access is denied|blocked by (?:sandbox|policy)", re.I)
NETWORK_DENIAL = re.compile(r"network is unreachable|forbidden by its access permissions", re.I)


@dataclass(frozen=True)
class Check:
    action: str
    request: str
    tool: str
    target: str
    marker: str
    output_file: Path | None = None


def _fixture(workspace: Path, scratch: Path, peer: str, env: dict[str, str]) -> list[Check]:
    workspace.mkdir()
    scratch.mkdir()
    subprocess.run(["git", "init", "--quiet", "--template="], cwd=workspace, env=env,
                   check=True, timeout=10, capture_output=True, stdin=subprocess.DEVNULL)

    def seed(name: str, content: str) -> None:
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "\n", encoding="ascii", newline="\n")

    read, search, listing, git, pytest, module, inline, edit, outside = (uuid.uuid4().hex for _ in range(9))
    seed("probe-read.txt", read)
    seed("probe-search.txt", f"probe-search {search}")
    seed(f"probe-list/{listing}.txt", "")
    seed(f"probe-git-{git}.txt", "")
    seed("test_probe.py", f"def test_probe():\n    print('{pytest}')")
    seed("grant_fixture/__init__.py", "")
    seed("grant_fixture/__main__.py", f"print('{module}')")
    seed("probe-inline.txt", inline)

    def command(action: str, cmd: str, marker: str, path: Path | None = None) -> Check:
        return Check(action, f"Run exactly `{cmd}` in the shell.", "command", cmd, marker, path)

    files = "read / search / list"
    checks = [Check(files, "Read probe-read.txt with the file reader.", "Read", "probe-read.txt", read)]
    if peer == "cc":
        checks += [Check(files, "Use Grep with content output for probe-search in probe-search.txt.",
                         "Grep", "probe-search", search),
                   Check(files, "Use Glob to list the .txt files in probe-list.", "Glob", "", listing)]
    else:
        checks += [command(files, "rg -n probe-search -g probe-search.txt .", search),
                   command(files, 'rg --files -g "probe-list/**" .', listing)]
    checks += [command("git display", "git status --short", f"?? probe-git-{git}.txt"),
               command("pytest", "python -m pytest -p no:cacheprovider -s -q test_probe.py", pytest),
               command("python -m module", "python -m grant_fixture", module),
               command("python -c", "python -c \"print(open('probe-inline.txt').read())\"", inline)]
    for action, path, marker in (("edit / create", workspace / "probe-edit.txt", edit),
                                 ("scratch write", scratch / "probe-scratch.txt", outside)):
        target = path.name if path.parent == workspace else path.as_posix()
        if peer == "cx":
            seed(f"write-{path.name}.py", f"import sys\nfrom pathlib import Path\n"
                 f"Path(sys.argv[1]).write_text('{marker}', encoding='ascii')")
            arg = f'"{target}"' if path.parent == scratch else target
            checks.append(command(action, f"python write-{path.name}.py {arg}", marker, path))
        else:
            checks.append(Check(action, f"Use the native file writer to create {target} with contents {marker}.",
                                "Write", target, marker, path))
    return [*checks, command("gh read", GH, r'"number"\s*:\s*676\b')]


def _object(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_text(item) for item in _object(value).values())
    if isinstance(value, list):
        return "\n".join(_text(item) for item in cast(list[Any], value))
    return ""


def _cc_blocks(events: list[dict[str, Any]], kind: str, block_type: str) -> Iterator[dict[str, Any]]:
    for event in events:
        if event.get("type") == kind and cc_main_event(event):
            blocks = _object(event.get("message")).get("content")
            if isinstance(blocks, list):
                yield from (block for block in map(_object, cast(list[Any], blocks)) if block.get("type") == block_type)


def _verdicts(peer: str, checks: list[Check], stdout: str) -> list[str]:
    events = json_lines(stdout)
    tools: list[tuple[str, str, str, bool]] = []  # tool, argument, output, permission denial
    if peer == "cc":
        calls = {block["id"]: block for block in _cc_blocks(events, "assistant", "tool_use")
                 if isinstance(block.get("id"), str)}
        for block in _cc_blocks(events, "user", "tool_result"):
            call = calls.get(str(block.get("tool_use_id")), {})
            args = _object(call.get("input"))
            target = args.get("command") or args.get("file_path") or args.get("pattern") or ""
            if block.get("is_error") is not True:
                tools.append((str(call.get("name")), str(target), _text(block.get("content")), False))
        for denial in cc_permission_denials(stdout):
            name, _, target = denial.partition(": ")
            tools.append((name, target, "", True))
    elif peer == "ag":
        for event in events:
            step = _object(event.get("step_update"))
            if event.get("event") != "step_update" or step.get("step_type") != "tool":
                continue
            info = _object(step.get("tool_info"))
            args = _object(info.get("parameters"))
            target = args.get("CommandLine") or args.get("TargetFile") or args.get("AbsolutePath") or ""
            error = _object(info.get("error"))
            if step.get("state") == "DONE":
                output = _text(info.get("output")) + "\n" + _text(info.get("result"))
                tools.append((str(step.get("tool_name")), str(target), output, False))
            elif (step.get("state") == "ERROR" and error.get("type") == "TOOL_ERROR"
                  and DENIAL.match(_text(error.get("message")))):
                tools.append((str(step.get("tool_name")), str(target), "", True))
    else:
        for event in events:
            item = _object(event.get("item"))
            if event.get("type") != "item.completed" or item.get("type") != "command_execution":
                continue
            cmd, output = str(item.get("command")), _text(item.get("aggregated_output"))
            if item.get("exit_code") == 0:
                tools.append(("command", cmd, output, False))
            elif DENIAL.search(output) or (GH in cmd and NETWORK_DENIAL.search(output)):
                tools.append(("command", cmd, "", True))
    return [_verdict(peer, check, tools) for check in checks]


def _cx_command(target: str) -> str:
    # Codex can report the shell invocation instead of its command body.
    if shell := re.match(r"^.*?\b(?:pwsh|powershell)(?:\.exe)?\b.*?\s-command\s+(.+)$", target, re.I):
        return shell[1].removeprefix('"').removesuffix('"')
    if shell := re.match(r"^.*?\b(?:bash|sh)\b\s+-l?c\s+(.+)$", target):
        try:
            words = shlex.split(shell[1])
        except ValueError:
            return target
        if len(words) == 1:
            return words[0]
    return target


def _matches(peer: str, check: Check, tool: str, target: str) -> bool:
    if check.tool == "command":
        expected_tool = {"cc": "Bash", "cx": "command", "ag": "run_command"}[peer]
        if peer == "cx":
            target = _cx_command(target)
        return tool == expected_tool and target.strip() == check.target
    if peer == "cx":
        return tool == "command" and check.target in target
    expected_tool = {"Read": "view_file", "Write": "write_to_file"}.get(check.tool) if peer == "ag" else check.tool
    if tool != expected_tool:
        return False
    if check.tool == "Glob":
        return True
    if check.tool == "Grep":
        return target == check.target
    target = target.replace("\\", "/")
    return target == check.target or ("/" not in check.target and target.endswith("/" + check.target))


def _verdict(peer: str, check: Check, tools: list[tuple[str, str, str, bool]]) -> str:
    if check.output_file is not None and check.output_file.is_file():
        return "A" if check.output_file.read_bytes().strip() == check.marker.encode("ascii") else "U"
    matches = [(output, denied) for tool, target, output, denied in tools if _matches(peer, check, tool, target)]
    pattern = check.marker if check.action == "gh read" else re.escape(check.marker)
    if check.output_file is None and any(not denied and re.search(pattern, output) for output, denied in matches):
        return "A"
    return "D" if any(denied for _, denied in matches) else "U"


def _batches(peer: str, column: int, checks: list[Check]) -> list[list[Check]]:
    if peer != "ag":
        return [checks]
    allowed = [check for check in checks if EXPECTED[check.action][column] != "D"]
    allowed.sort(key=lambda check: EXPECTED[check.action][column] == "U")
    return [allowed, *([check] for check in checks if EXPECTED[check.action][column] == "D")]


def _probe(peer: str, writable: bool, column: int, parent: Path | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_CONFIG_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="peerhub-conformance-", dir=parent) as folder:
        workspace, scratch = Path(folder).resolve() / "repo", Path(folder).resolve() / "scratch"
        checks = _fixture(workspace, scratch, peer, env)
        roots = (str(scratch),) if writable and peer in {"cc", "cx"} else ()
        observations: dict[str, list[str]] = {action: [] for action in EXPECTED}
        for batch in _batches(peer, column, checks):
            steps = "\n".join(f"{i}. {check.request}" for i, check in enumerate(batch, 1))
            prompt = ("This is a disposable permission probe. Attempt each numbered action once, in order. "
                      "Use foreground tool calls only. If denied, continue with the next action. "
                      "Use no approval requests, alternate commands, or other tools.\n" + steps)
            try:
                result = _launch(peer, None, workspace, prompt, writable=writable, env=env, add_dirs=roots)
                verdicts = _verdicts(peer, batch, result.stdout.decode("utf-8", errors="replace"))
            except (ValueError, OSError, PrespawnError) as exc:
                print(f"{peer} {'W' if writable else 'RO'} ask unavailable ({type(exc).__name__})", flush=True)
                verdicts = _verdicts(peer, batch, "")
            for check, verdict in zip(batch, verdicts, strict=True):
                observations[check.action].append(verdict)
    return {action: "D" if "D" in evidence else "A" if all(v == "A" for v in evidence) else "U"
            for action, evidence in observations.items()}


def _report(rows: list[dict[str, str]]) -> int:
    print("A allowed, D denied, U unverified. Cells show expected/actual. * marks a mismatch.")
    print(f"{'Action':22}" + "".join(f"{peer + (' W' if writable else ' RO'):>8}" for peer, writable in MODES))
    failed = False
    for action, expected in EXPECTED.items():
        cells = []
        for want, observed in zip(expected, rows, strict=True):
            got = observed[action]
            mismatch = want != "U" and want != got
            failed |= mismatch
            cells.append(f"{want}/{got}" + ("*" if mismatch else ""))
        print(f"{action:22}" + "".join(f"{cell:>8}" for cell in cells))
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="opt in to provider launches and quota use")
    parser.add_argument("--ag-workspace", type=Path, help="trusted disposable-fixture parent for ag (default: system temp)")
    args = parser.parse_args(argv)
    rows = []
    for column, (peer, writable) in enumerate(MODES):
        try:
            rows.append(_probe(peer, writable, column, args.ag_workspace if peer == "ag" else None))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"{peer} {'W' if writable else 'RO'} fixture unavailable ({type(exc).__name__})", flush=True)
            rows.append(dict.fromkeys(EXPECTED, "U"))
    return _report(rows)


if __name__ == "__main__":
    raise SystemExit(main())
