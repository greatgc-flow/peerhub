"""Capture and compare installed provider CLI help without sending prompts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TypedDict, cast

from peerhub.extensions.adapters.common import PROBE_TIMEOUT_FLAGS, launch_environment, parse_cli_version
from peerhub.extensions.adapters.process import DEFAULT_MAX_BYTES
from peerhub.extensions.adapters.registry import SPECS, resolve_binary
from tools.provider_probe import run_provider_probe, timeout_detail

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "docs" / "adapters" / "cli-surface"
PEERS = ("cx", "ag", "cc")
MAX_DEPTH = 4

ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])")
HEADING = re.compile(r"[A-Za-z][A-Za-z /-]*:")
# Go's flag package lists top-level flags under "Usage of <binary>:" (agy).
GO_USAGE = re.compile(r"Usage of \S+:")
COMMAND_HEADINGS = {"commands", "available commands", "subcommands", "available subcommands", "sub-commands"}
OPTION_HEADINGS = {"options", "global options", "flags", "global flags", "optional arguments"}
COMMAND = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
ALIASES = re.compile(r"\[(?:(?:visible )?aliases|alias):\s*([^\]]+)\]", re.IGNORECASE)
FLAG = r"(?:--[A-Za-z0-9][A-Za-z0-9_-]*|-[A-Za-z0-9])(?![\w-])"
FLAG_DECL = re.compile(rf"{FLAG}(?:(?:\s*[,|/]\s*|\s+){FLAG})*")
METAVAR = re.compile(r"\s*(?:=\s*)?(\[?<[^<>]+>\]?|\[[\w|.-]+\]|\{[^{}]+\}|[A-Z][A-Z0-9_-]*)(\.{3})?")
VALUE_TYPE = re.compile(r"(\[(?:string|array|number)\])(?=(?:\s+\[[^\]]*\])*\s*$)")
ENV_VAR = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
SIMPLE_ENV = re.compile(r"(?:\benv(?:ironment variable)?[: ]+|\$\{|\$|%)"
                        r"([A-Z][A-Z0-9]*)(?![\w-])", re.IGNORECASE)


class CommandSurface(TypedDict):
    flags: dict[str, str | None]
    env_vars: list[str]
    help_sha256: str


class Surface(TypedDict):
    version: str
    commands: dict[str, CommandSurface]


class ScanError(RuntimeError):
    pass


def _sections(help_text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    rows: list[str] = []
    heading_indent = 0
    for line in help_text.expandtabs().splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if GO_USAGE.fullmatch(stripped) and indent == 0:
            rows = sections.setdefault("options", [])
            heading_indent = indent
        elif HEADING.fullmatch(stripped) and (not rows or indent <= heading_indent):
            rows = sections.setdefault(stripped[:-1].lower(), [])
            heading_indent = indent
        elif stripped and line[:1].isspace():
            rows.append(line.rstrip())
        elif stripped:
            rows = []
    return sections


def _children(sections: Mapping[str, list[str]], binary: str, path: tuple[str, ...]) -> list[str]:
    children: set[str] = set()
    for heading in COMMAND_HEADINGS:
        rows = sections.get(heading, [])
        if not rows:
            continue
        indent = min(len(row) - len(row.lstrip()) for row in rows)
        starts = [i for i, row in enumerate(rows) if len(row) - len(row.lstrip()) == indent]
        for start, end in zip(starts, [*starts[1:], len(rows)]):
            # Yargs includes the executable in each command declaration.
            declaration = re.split(r"\s{2,}", rows[start].strip(), maxsplit=1)[0]
            parts = declaration.split()
            if parts and parts[0] in {binary, f"{binary}.exe"}:
                parts = parts[1:]
                if tuple(parts[:len(path)]) == path:
                    parts = parts[len(path):]
            names = parts[0].split("|") if parts else []
            for aliases in ALIASES.findall(" ".join(rows[start:end])):
                names.extend(re.split(r"[,|\s]+", aliases))
            children.update(name for name in names if COMMAND.fullmatch(name))
    return sorted(children)


def _flags(sections: Mapping[str, list[str]]) -> dict[str, str | None]:
    flags: dict[str, str | None] = {}
    for heading in sorted(OPTION_HEADINGS):
        rows = sections.get(heading, [])
        starts = [i for i, row in enumerate(rows) if FLAG_DECL.match(row.lstrip())]
        for start, end in zip(starts, [*starts[1:], len(rows)]):
            row = rows[start].strip()
            declaration = re.split(r"\s{2,}", row, maxsplit=1)[0]
            aliases = FLAG_DECL.match(declaration)
            if aliases is None:
                continue
            metavar = METAVAR.match(declaration, aliases.end())
            value_type = VALUE_TYPE.search(" ".join(rows[start:end]))
            value = metavar[0].lstrip("= ") if metavar else value_type[1] if value_type else None
            flags.update(dict.fromkeys(re.findall(FLAG, aliases[0]), value))
    return flags


def _help_surface(help_text: str, binary: str, path: tuple[str, ...] = ()) -> tuple[CommandSurface, list[str]]:
    clean = ANSI.sub("", help_text)
    # Formatting varies with terminal width, including blank lines and indentation.
    normalized = " ".join(clean.split())
    sections = _sections(clean)
    env = set(ENV_VAR.findall(normalized))
    env.update(name for name in SIMPLE_ENV.findall(normalized) if name.isupper())
    return {
        "flags": _flags(sections),
        "env_vars": sorted(env),
        "help_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
    }, _children(sections, binary, path)


def _probe(peer: str, base: list[str], args: tuple[str, ...]) -> str:
    spec = SPECS[peer]
    env = launch_environment(spec, os.environ)
    label = f"{peer} {' '.join(args)}"
    try:
        result = run_provider_probe([*base, *spec.launch_args], list(args), env=env, cwd=os.getcwd(),
                                    max_bytes=DEFAULT_MAX_BYTES)
    except OSError:
        raise ScanError(f"{label}: could not launch executable") from None
    if any(getattr(result, flag) for flag in PROBE_TIMEOUT_FLAGS):
        raise ScanError(f"{label}: {timeout_detail('timed_out')}")
    if result.output_exceeded or result.stdout_truncated or result.output_truncated or result.aborted:
        raise ScanError(f"{label}: incomplete output")
    if result.returncode != 0:
        raise ScanError(f"{label}: exit {result.returncode}")
    output = (result.stdout if result.stdout.strip() else result.stderr).decode("utf-8", errors="replace")
    if not ANSI.sub("", output).strip():
        raise ScanError(f"{label}: empty output")
    return output


def _resolve(peer: str) -> list[str]:
    base = resolve_binary(SPECS[peer])
    if not base:
        raise ScanError(f"{peer}: executable not found")
    return base


def _version(peer: str, base: list[str]) -> str:
    version = parse_cli_version(ANSI.sub("", _probe(peer, base, ("--version",)))).version
    if version is None:
        raise ScanError(f"{peer}: unrecognized version output")
    return version


def _capture_peer(peer: str) -> Surface:
    base = _resolve(peer)
    version = _version(peer, base)
    commands: dict[str, CommandSurface] = {}

    def visit(path: tuple[str, ...]) -> None:
        # Claude Code exposes subcommand help as `<subcommand> --help`;
        # `claude help <subcommand>` is interpreted as a prompt.
        try:
            text = _probe(peer, base, (*path, "--help"))
        except ScanError as error:
            if not path or "exit" not in str(error):
                raise
            # A leaf whose help exits non-zero is recorded, so a later fix shows up as a change.
            commands[" ".join(path)] = {"flags": {}, "env_vars": [], "help_sha256": f"error:{error}"}
            return
        surface, children = _help_surface(text, SPECS[peer].binary, path)
        commands[" ".join(path)] = surface
        if len(path) < MAX_DEPTH:
            # `help` entries only repeat their parent's help (and `X help --help` can exit 2).
            for child in children:
                if child != "help":
                    visit((*path, child))

    visit(())
    return {"version": version, "commands": commands}


def _capture(out: Path) -> None:
    # Finish all probes before replacing any files, including on baseline updates.
    captured = {peer: _capture_peer(peer) for peer in PEERS}
    out.mkdir(parents=True, exist_ok=True)
    for peer, surface in captured.items():
        payload = json.dumps(surface, indent=2, sort_keys=True) + "\n"
        (out / f"{peer}.json").write_text(payload, encoding="utf-8", newline="\n")


def _load(directory: Path) -> dict[str, Surface]:
    try:
        return {peer: cast(Surface, json.loads((directory / f"{peer}.json").read_text(encoding="utf-8")))
                for peer in PEERS}
    except FileNotFoundError:
        raise ScanError(f"missing CLI surface in {directory}; run update on the provider host") from None


def _source_text() -> dict[str, str]:
    paths = sorted((ROOT / "peerhub" / "extensions" / "adapters").glob("*.py"))
    paths.append(ROOT / "peerhub" / "config_data" / "model-defaults.toml")
    return {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in paths}


def _references(token: str, sources: Mapping[str, str]) -> list[str]:
    exact = re.compile(rf"(?<![\w-]){re.escape(token)}(?![\w-])")
    return sorted(Path(path).as_posix() for path, content in sources.items() if exact.search(content))


def _version_change(peer: str, old: str, new: str) -> str:
    return f"{peer}: version {old} -> {new}" if old != new else ""


def _diff(before: Mapping[str, Surface], after: Mapping[str, Surface], sources: Mapping[str, str]) -> list[str]:
    changes: list[str] = []
    used: list[str] = []

    def record(label: str, detail: str, token: str) -> None:
        line = f"{label}: {detail}"
        changes.append(line)
        paths = _references(token, sources)
        if paths:
            used.append(f"{line} ({', '.join(paths)})")

    for peer in PEERS:
        if version := _version_change(peer, before[peer]["version"], after[peer]["version"]):
            changes.append(version)
        old, new = before[peer]["commands"], after[peer]["commands"]
        for path in sorted(old.keys() | new.keys()):
            label = f"{peer} {path}" if path else f"{peer} (root)"
            previous, current = old.get(path), new.get(path)
            if previous is None:
                changes.append(f"{label}: + command")
            elif current is None:
                changes.append(f"{label}: - command")
            elif previous["help_sha256"] != current["help_sha256"]:
                changes.append(f"{label}: help changed")

            old_flags = previous["flags"] if previous else {}
            new_flags = current["flags"] if current else {}
            for flag in sorted(old_flags.keys() | new_flags.keys()):
                if flag not in old_flags:
                    record(label, f"+ flag {flag} {new_flags[flag] or ''}".rstrip(), flag)
                elif flag not in new_flags:
                    record(label, f"- flag {flag} {old_flags[flag] or ''}".rstrip(), flag)
                elif old_flags[flag] != new_flags[flag]:
                    record(label, f"~ flag {flag}: {old_flags[flag] or '(switch)'} -> "
                                  f"{new_flags[flag] or '(switch)'}", flag)
            old_env = set(previous["env_vars"]) if previous else set()
            new_env = set(current["env_vars"]) if current else set()
            for sign, tokens in (("-", old_env - new_env), ("+", new_env - old_env)):
                for token in sorted(tokens):
                    record(label, f"{sign} env {token}", token)

    if changes:
        changes.extend(["USED-BY", *(used or ["(no matching adapter or profile tokens)"])])
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="write the installed surface to an output directory")
    capture.add_argument("--out", type=Path, required=True)
    commands.add_parser("check", help="compare installed help and versions to the baseline")
    commands.add_parser("status", help="compare installed versions only")
    commands.add_parser("update", help="replace the baseline with the installed surface")
    args = parser.parse_args(argv)

    try:
        if args.command == "capture":
            _capture(args.out)
            return 0
        if args.command == "update":
            _capture(BASELINE)
            return 0
        before = _load(BASELINE)
        if args.command == "status":
            changes = [_version_change(peer, before[peer]["version"], _version(peer, _resolve(peer)))
                       for peer in PEERS]
            changes = [line for line in changes if line]
        else:
            with tempfile.TemporaryDirectory(prefix="peerhub-cli-surface-") as scratch:
                _capture(Path(scratch))
                changes = _diff(before, _load(Path(scratch)), _source_text())
        if changes:
            print("\n".join(changes))
            return 1
        return 0
    except (ScanError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"cli_surface: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
