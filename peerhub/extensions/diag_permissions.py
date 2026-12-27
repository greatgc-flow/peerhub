"""Static check of each peer CLI's own tool permissions (#518).

It reads the settings files the CLIs read and flags the risks docs/permissions.md describes: agy command rules that
can chain a second command or read any path, Codex sandbox settings that can weaken network isolation or prevent MXC
from starting, and broad Claude allow rules that write or publish. It never runs a provider and never edits a file.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

_CHAIN_SAFE = set(";&|`$\n")  # a negated class must exclude all of these to stop a second command
SAFE_CLASS = r"[^|;&<>$`()\r\n]"  # no chaining, redirection, substitution or line break
PATH_SAFE_CLASS = r"[^|;&<>$`()\r\n:~\\]"  # also no drive, home or backslash path
READER_DOTDOT_DENY = "command(regex:(cat|head|tail|grep|rg|find|markitdown|markitdown-gc) .*[.][.].*)"
_READER = re.compile(r"^\(?(cat|head|tail|grep|rg|find|markitdown|markitdown-gc)\b")
_CC_BROAD = re.compile(r"^Bash\((\*|gh (pr|release|repo|api)( \*|:\*)|gh pr (merge|close|create|edit|review)\b"
                       r"|gh release (create|upload|delete|edit)\b|git (push|reset|clean|checkout|rebase)\b|rm\b|curl\b|wget\b)")


def _read_json_object(path: Path) -> dict[str, Any]:
    value: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("settings must contain an object")
    return cast(dict[str, Any], value)


def _json(path: Path) -> dict[str, Any] | None:
    try:
        return _read_json_object(path)
    except (OSError, ValueError):
        return None


def _rules(settings: Mapping[str, Any], key: str) -> list[str]:
    raw: object = settings.get("permissions", {})
    permissions = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
    values: object = permissions.get(key, [])
    return [str(v) for v in cast(list[object], values)] if isinstance(values, list) else []


def _can_chain(pattern: str) -> bool:
    """A command regex that lets `;`, `&&`, `|`, substitution or a newline through matches a second command."""
    if re.search(r"(?<!\\)\.[*+]", pattern):
        return True
    for body in re.findall(r"\[\^([^\]]*)\]", pattern):
        excluded = set(body.replace("\\n", "\n").replace("\\r", "\r"))
        if not _CHAIN_SAFE <= excluded:
            return True
    return False


def _safe_command(pattern: str) -> str:
    """The same command rule with every open argument part limited to SAFE_CLASS."""
    pattern = pattern.replace("( .*)?", f"( {SAFE_CLASS}*)?")
    pattern = re.sub(r"(?<!\\)\.([*+])", lambda m: SAFE_CLASS + m.group(1), pattern)
    return re.sub(r"\[\^[^\]]*\]", lambda m: m.group(0) if _CHAIN_SAFE <= set(
        m.group(0)[2:-1].replace("\\n", "\n").replace("\\r", "\r")) else SAFE_CLASS, pattern)


def _rooted_reader(pattern: str, roots: list[str]) -> str:
    """A reader rule whose arguments stay relative or under a trusted root (absolute paths elsewhere are refused)."""
    allowed = "|".join([PATH_SAFE_CLASS, *(re.escape(root.replace("\\", "/").rstrip("/") + "/") for root in roots)])
    return re.sub(r"\[\^[^\]]*\]([*+])", lambda m: f"(?:{allowed}){m.group(1)}", _safe_command(pattern))


def _ag(home: Path, workspace: Path) -> dict[str, Any]:
    path = home / ".gemini" / "antigravity-cli" / "settings.json"
    settings = _json(path)
    if settings is None:
        return {"peer": "ag", "status": "UNKNOWN", "files": [], "findings": ["no readable agy settings.json"], "fixes": []}
    findings: list[str] = []
    fixes: list[dict[str, str]] = []
    raw_trusted: object = settings.get("trustedWorkspaces", [])
    trusted = [Path(str(p)) for p in cast(list[object], raw_trusted)] if isinstance(raw_trusted, list) else []
    readers = False
    for rule in _rules(settings, "allow"):
        match = re.fullmatch(r"command\(regex:(.*)\)", rule)
        if not match:
            continue
        pattern = match.group(1)
        reader = bool(_READER.match(pattern)) and "[" in pattern + _safe_command(pattern) and ":" not in pattern
        if _can_chain(pattern):
            findings.append(f"command rule can chain a second command: {pattern[:60]}")
        elif reader:
            findings.append(f"reader rule can open any path: {pattern[:60]}")
        else:
            continue
        replacement = _rooted_reader(pattern, [str(t) for t in trusted]) if reader else _safe_command(pattern)
        fixes.append({"replace": rule, "with": f"command(regex:{replacement})"})
        readers = readers or reader
    if readers and READER_DOTDOT_DENY not in _rules(settings, "deny"):
        fixes.append({"add_deny": READER_DOTDOT_DENY})
    real = os.path.normcase(os.path.realpath(workspace))
    if not any(real == os.path.normcase(os.path.realpath(t)) or real.startswith(os.path.normcase(os.path.realpath(t)) + os.sep)
               for t in trusted):
        findings.append("this workspace is not under agy trustedWorkspaces (the file reader cannot open its files)")
        fixes.append({"add_trusted_workspace": str(workspace)})
    return {"peer": "ag", "status": "WARN" if findings else "OK", "files": [str(path)], "findings": findings, "fixes": fixes}


def _table(config: Mapping[str, Any], name: str) -> dict[str, Any]:
    raw: object = config.get(name, {})
    return cast(dict[str, Any], raw) if isinstance(raw, dict) else {}


def _windows_mode(config: Mapping[str, Any]) -> str | None:
    """The `[windows] sandbox` mode the file sets, `unknown` for anything else; None outside Windows."""
    if sys.platform != "win32":
        return None
    value: object = _table(config, "windows").get("sandbox")
    return str(value) if value in ("elevated", "unelevated", "mxc", "prefer_mxc") else "unknown"


def _windows_sandbox(mode: str, *, mxc_disabled: bool) -> tuple[list[str], list[dict[str, str]]]:
    """Findings and fixes for `[windows] sandbox` (#1311); docs/permissions.md records what was measured."""
    if mode == "elevated":
        return [], []
    if mode in ("mxc", "prefer_mxc"):
        findings: list[str] = []
        fixes: list[dict[str, str]] = []
        if mode == "prefer_mxc":
            findings.append("[windows] sandbox = prefer_mxc can fall back when MXC is unavailable. "
                            "The fallback may allow outside TCP connections even with network_access = false.")
            fixes.append({"check": "[windows] sandbox",
                          "action": "Choose mxc (fails if unavailable, with no fallback) or elevated."})
        if mxc_disabled:
            findings.append("[windows] allow_mxc = false disables MXC. With these settings, the MXC sandbox cannot start.")
            fixes.append({"check": "[windows] allow_mxc",
                          "action": "Remove allow_mxc = false or choose elevated."})
        return findings, fixes
    if mode == "unelevated":
        finding = ("[windows] sandbox = unelevated does not isolate the network (a command could open an outside TCP "
                   "connection with network_access = false); set it to elevated. Elevated still reaches 127.0.0.1")
    else:
        finding = ("[windows] sandbox does not name a recognized mode, so what Codex isolates is unknown; "
                   "set it to elevated. Elevated still reaches 127.0.0.1")
    return [finding], [{"set": "[windows] sandbox", "to": "elevated"}]


def _cx(env: Mapping[str, str], home: Path) -> dict[str, Any]:
    codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
    path = codex_home / "config.toml"
    config: dict[str, Any] = {}
    files = [str(path)]
    unreadable = False
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not codex_home.is_dir():  # Codex is not configured here: nothing to check, as for cc without settings
            return {"peer": "cx", "status": "OK", "files": [], "findings": [], "fixes": []}
        files = []  # Codex defaults keep network off outside Windows
    except (OSError, ValueError):  # ValueError covers bad TOML and a file that is not UTF-8
        unreadable = True
    network = _table(config, "sandbox_workspace_write").get("network_access") is True
    findings = ["writable lanes have network ([sandbox_workspace_write] network_access = true)"] if network else []
    fixes = [{"set": "[sandbox_workspace_write] network_access", "to": "false"}] if network else []
    mode = _windows_mode(config)
    if unreadable:
        findings = ["config.toml is unreadable"]
    elif mode is not None:
        sandbox_findings, sandbox_fixes = _windows_sandbox(
            mode, mxc_disabled=_table(config, "windows").get("allow_mxc") is False)
        findings += sandbox_findings
        fixes += sandbox_fixes
    if unreadable or (mode == "unknown" and not network):
        status = "UNKNOWN"
    else:
        status = "WARN" if findings else "OK"
    peer: dict[str, Any] = {"peer": "cx", "status": status, "files": files, "findings": findings, "fixes": fixes}
    if mode is not None:
        note = "only this home is read; an account-bound ask uses its own"
        if mode == "mxc":
            note += (". The Windows MXC container uses no elevated sandbox logon accounts and fails if unavailable. "
                     "One workspace-write probe with network_access = false refused an outside write and a public "
                     "TCP 443 connection. Codex documents loopback access.")
        peer["windows_sandbox"] = {"home": str(codex_home), "mode": mode, "note": note}
    return peer


def _cc(env: Mapping[str, str], home: Path, workspace: Path) -> dict[str, Any]:
    candidates = [Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "settings.json"]
    for folder in (workspace, *workspace.parents):
        candidates += [folder / ".claude" / "settings.json", folder / ".claude" / "settings.local.json"]
    files: list[str] = []
    findings: list[str] = []
    fixes: list[dict[str, str]] = []
    unreadable = False
    for path in candidates:
        try:
            settings = _read_json_object(path)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            unreadable = True
            continue
        files.append(str(path))
        for rule in _rules(settings, "allow"):
            if _CC_BROAD.match(rule):
                findings.append(f"allow rule deletes, writes or publishes: {rule}")
                fixes.append({"remove": rule, "file": str(path), "or": "allow exact commands only"})
    status = "WARN" if findings else "UNKNOWN" if unreadable else "OK"
    if unreadable:
        findings.insert(0, "Claude settings file is unreadable; check permissions and JSON")
        fixes.insert(0, {"check": "Claude settings files", "action": "Check access and JSON, then rerun diag permissions"})
    return {"peer": "cc", "status": status, "files": files, "findings": findings, "fixes": fixes}


def permissions_report(*, env: Mapping[str, str] | None = None, home: Path | None = None,
                       workspace: Path | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    workspace = Path.cwd() if workspace is None else workspace
    peers = [_cc(env, home, workspace), _cx(env, home), _ag(home, workspace)]
    status = "WARN" if any(p["status"] == "WARN" for p in peers) else \
        "UNKNOWN" if any(p["status"] == "UNKNOWN" for p in peers) else "OK"
    return {"schema_version": "1.0", "status": status, "peers": peers, "guide": "docs/permissions.md"}


def format_permissions(report: Mapping[str, Any]) -> str:
    lines = [f"Peer permissions: {report['status']} (static read of each CLI's settings; never runs a provider; "
             "--json gives each fix)"]
    lines.append("Per-ask grants: peerhub explain cc-allow-rules | peerhub explain ag-recipe")
    for peer in report["peers"]:
        files = len(peer["files"])
        head = f"{peer['peer']:<3} {peer['status']:<7} {files} settings file{'s' if files != 1 else ''}"
        lines.append(head if not peer["findings"] else f"{head}: {peer['findings'][0]}")
        lines += [f"{'':<12}{finding}" for finding in peer["findings"][1:4]]
        if len(peer["findings"]) > 4:
            lines.append(f"{'':<12}+{len(peer['findings']) - 4} more (--json)")
        if isinstance(sandbox := peer.get("windows_sandbox"), dict):
            named = cast(dict[str, str], sandbox)
            lines.append(f"{'':<12}[windows] sandbox: {named['mode']} ({named['home']}; {named['note']})")
        if isinstance(check := peer.get("sandbox_bypass_check"), dict):  # #1147: composed by the CLI
            lines.append(f"{'':<12}{cast(dict[str, Any], check)['text']}")
        if isinstance(check := peer.get("read_only_check"), dict):
            fact = cast(dict[str, str], check)
            lines.append(f"{'':<12}read-only check: {fact['status']}. {fact['reason']}")
    return "\n".join(lines)
