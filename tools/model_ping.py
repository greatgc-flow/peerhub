"""Probe one or more CLI model bindings for an exact PONG and record the evidence."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from peerhub.core.text import one_line_cause, strip_terminal_controls
from peerhub.extensions.adapters.common import (
    classify_refusal_text, executable_fingerprint, launch_environment, run_version_probe,
)
from peerhub.extensions.adapters.cx import NO_APPROVAL
from peerhub.extensions.adapters.cx_rules import RulesRefusal, ignore_rules_args
from peerhub.extensions.adapters.process import run_bounded
from peerhub.extensions.adapters.profiles import enabled_launch_options, list_profiles
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.adapters.sanitize import Sanitizer, env_secrets, path_secrets
from peerhub.extensions.quota_probes import real_command, resolve_sys_dir
from tools.profile_evidence import EVIDENCE, PROBE_VERSION, record_attempt

PROMPT = "Reply with exactly: PONG"
TIMEOUT_S = 240
OUTPUT_LIMIT = 1024 * 1024
CLI_PEERS = ("ag", "cc", "cx")


@dataclass(frozen=True)
class Observation:
    model: str | None = None
    effort: str | None = None
    replied: bool = False
    cause: str | None = None
    quota: bool = False
    conflicting_selection: bool = False
    timed_out: bool = False


def _run(peer: str, command: list[str], args: list[str], cwd: Path,
         options: frozenset[str]) -> subprocess.CompletedProcess[str]:
    spec = SPECS[peer]
    ping_options = options & spec.ping_option_names
    argv = [*command, *spec.launch_prefix(options=options), *args, *spec.model_turn_args(ping_options)]
    result = run_bounded(argv, cwd=str(cwd), stdin=None, timeout_s=TIMEOUT_S, max_bytes=OUTPUT_LIMIT,
                         env=launch_environment(spec, os.environ, model_turn=True, options=ping_options))
    if result.timed_out or result.drain_timed_out:
        raise subprocess.TimeoutExpired(argv, TIMEOUT_S, output=result.stdout)
    if result.output_exceeded or result.output_truncated or result.stdout_truncated:
        return subprocess.CompletedProcess(argv, 1, "", "CLI output exceeded the probe limit")
    return subprocess.CompletedProcess(argv, result.returncode if result.returncode is not None else 1,
                                       result.stdout.decode("utf-8", errors="replace"),
                                       result.stderr.decode("utf-8", errors="replace"))


def _turn(peer: str, command: list[str], args: list[str], cwd: Path,
          options: frozenset[str]) -> tuple[subprocess.CompletedProcess[str], bool]:
    try:
        return _run(peer, command, args, cwd, options), False
    except subprocess.TimeoutExpired as exc:
        # Keep any selection evidence captured before the deadline. The partial reply cannot pass.
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else _text(exc.stdout)
        return subprocess.CompletedProcess(args, 1, stdout, ""), True


def _object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _json_object(text: str) -> dict[str, Any]:
    try:
        return _object(json.loads(text))
    except ValueError:
        return {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _token(value: object) -> str | None:
    text = _text(value)
    return text if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_:./-]{0,159}", text) else None


def _error_lines(value: object) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [line for item in cast(list[object], value) for line in _error_lines(item)]
    if type(value) is int:
        return [str(value)]
    fields = _object(value)
    return [line for key in ("message", "details", "error", "error_message", "status", "code") if key in fields
            for line in _error_lines(fields[key])]


def _is_quota(detail: str) -> bool:
    if re.search(r"\b(?:429|RESOURCE_EXHAUSTED|credits_required)\b", detail, re.IGNORECASE):
        return True
    refusal = classify_refusal_text(detail)
    return bool(refusal and refusal["reason"] in ("quota_exhausted", "usage_limit"))


def _failure(proc: subprocess.CompletedProcess[str], *details: object) -> tuple[str, bool]:
    lines = [line for detail in details for line in _error_lines(detail)
             if line.strip().upper() not in {"ERROR", "FAIL", "FAILED", "FAILURE"}]
    stderr = strip_terminal_controls(proc.stderr)
    first_stderr = next((line.strip() for line in stderr.splitlines() if line.strip()), "")
    if first_stderr:
        lines.append(first_stderr)
    for line in lines:
        if _is_quota(line):
            return line, True
    return (lines[0] if lines else f"CLI exit {proc.returncode}" if proc.returncode else "NO EVIDENCE from CLI"), False


def ping_cc(model: str, effort: str | None, cwd: Path, command: list[str], options: frozenset[str]) -> Observation:
    argv = ["-p", PROMPT, "--model", model, "--output-format", "json"]
    if effort:
        argv += ["--effort", effort]
    proc, timed_out = _turn("cc", command, argv, cwd, options)
    out = _json_object(proc.stdout)
    used = _object(out.get("modelUsage"))
    seen = _token(next(iter(used))) if len(used) == 1 else None
    if timed_out:
        return Observation(seen, timed_out=True)
    if proc.returncode or out.get("is_error") or not out:
        cause, quota = _failure(proc, _text(out.get("api_error")), str(out.get("api_error_status") or ""),
                                out.get("error"), out.get("result") if out.get("is_error") else None)
        return Observation(seen, cause=cause, quota=quota, conflicting_selection=len(used) > 1)
    return Observation(seen, replied=_text(out.get("result")).strip() == "PONG",
                       conflicting_selection=len(used) > 1)


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _codex_selection(thread: str) -> tuple[str | None, str | None]:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", thread):
        return None, None
    logs = list((_codex_home() / "sessions").rglob(f"*{thread}.jsonl"))
    if len(logs) != 1:
        return None, None
    with logs[0].open(encoding="utf-8") as stream:
        for line in stream:
            event = _json_object(line)
            if event.get("type") == "turn_context":
                payload = _object(event.get("payload"))
                return _token(payload.get("model")), _token(payload.get("effort"))
    return None, None


def ping_cx(model: str, effort: str | None, cwd: Path, command: list[str], options: frozenset[str]) -> Observation:
    try:  # #978: same guard as cx asks; refuses before launch when ignoring rules would drop a non-allow rule
        rules = ignore_rules_args(cwd, os.environ)
    except RulesRefusal as exc:
        return Observation(cause=str(exc))
    argv = ["exec", "--json", "-m", model, "--skip-git-repo-check", "-s", "read-only", *rules,
            "-c", NO_APPROVAL, "-c", "web_search='disabled'"]  # #978: no web tool
    if effort:
        argv += ["-c", f"model_reasoning_effort={effort}"]
    proc, timed_out = _turn("cx", command, [*argv, PROMPT], cwd, options)
    thread, reply = "", ""
    completed = False
    failures: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        event = _json_object(line)
        kind = event.get("type")
        if kind == "thread.started":
            thread = _text(event.get("thread_id"))
        elif kind == "turn.completed":
            completed = True
        elif kind in ("turn.failed", "error"):
            failures.append(event)
        item = _object(event.get("item"))
        if kind == "item.completed" and item.get("type") == "agent_message":
            reply = _text(item.get("text"))
    seen, seen_effort = _codex_selection(thread)
    if timed_out:
        return Observation(seen, seen_effort, timed_out=True)
    if failures or proc.returncode:
        cause, quota = _failure(proc, *failures)
        return Observation(seen, seen_effort, cause=f"REJECTED: {cause}", quota=quota)
    return Observation(seen, seen_effort, replied=completed and reply.strip() == "PONG",
                       cause=None if completed and reply.strip() else "NO EVIDENCE of a completed reply")


# The request also appears in the startup log. Only the selection and resolver records prove selection.
_AG_SELECTION = re.compile(
    r"^(?:selected model|I\d{4} \d{2}:\d{2}:\d{2}\.\d+[ \t]+\d+[ \t]+model_resolver\.go:\d+\] Resolving model)"
    r"[ \t]+(\S[^\r\n]*?)[ \t]*$", re.MULTILINE,
)


def ping_ag(model: str, effort: str | None, cwd: Path, command: list[str], options: frozenset[str]) -> Observation:
    log = cwd / "agy.log"
    argv = ["-p", PROMPT, "--model", model, "--output-format", "json", "--log-file", str(log)]
    if effort:
        argv += ["--effort", effort]
    proc, timed_out = _turn("ag", command, argv, cwd, options)
    logged = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    selections = {token.strip(".") or token for token in _AG_SELECTION.findall(logged)}
    seen = _token(next(iter(selections))) if len(selections) == 1 else None
    if timed_out:
        return Observation(seen, timed_out=True)
    out = _json_object(proc.stdout)
    if proc.returncode or out.get("status") != "SUCCESS":
        result = _object(out.get("result"))
        cause, quota = _failure(proc, out, result)
        return Observation(seen, cause=cause, quota=quota, conflicting_selection=len(selections) > 1)
    return Observation(seen, replied=_text(out.get("response")).strip() == "PONG",
                       conflicting_selection=len(selections) > 1)


PINGS = {"cc": ping_cc, "cx": ping_cx, "ag": ping_ag}


def _clean_cause(text: str, cwd: Path) -> str:
    secrets = [*env_secrets(), *path_secrets(str(Path.home())), *path_secrets(str(Path.cwd())),
               *path_secrets(str(cwd.absolute()))]
    san = Sanitizer(secrets, (PROMPT,))
    text = san.clean(strip_terminal_controls(san.clean(text)))
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", "[REDACTED]", text)
    text = re.sub(r"(https?://[^\s?]+)\?\S+", r"\1?[REDACTED]", text)
    return one_line_cause(text.encode("ascii", errors="replace").decode("ascii"))


def _classify(peer: str, model: str, effort: str | None, observed: Observation) -> tuple[str, str | None]:
    if observed.timed_out:
        return "timeout", f"No CLI reply in {TIMEOUT_S}s"
    if observed.conflicting_selection:
        return "mismatch", "CONFLICTING model selections"
    if observed.model is not None and observed.model != model:
        return "mismatch", observed.cause or "MODEL MISMATCH"
    check_effort = peer == "cx" and effort is not None
    if check_effort and observed.effort is not None and effort != observed.effort:
        return "mismatch", observed.cause or "EFFORT MISMATCH"
    if observed.quota and observed.model == model:
        return "pending-quota", observed.cause
    if observed.cause is not None:
        return "fail", observed.cause
    if observed.model is None:
        return "fail", "NO EVIDENCE of model selection"
    if check_effort and observed.effort is None:
        return "fail", "NO EVIDENCE of effort"
    if not observed.replied:
        return "fail", "Reply did not equal PONG"
    return "pass", None


def probe(peer: str, profile: str | None, model: str, effort: str | None, *,
          workspace: Path | None = None) -> dict[str, Any]:
    """Run one attempt on the same resolved executable used to collect its identity and version."""
    now = datetime.now(timezone.utc)
    observed = Observation()
    identity = version = None
    cwd = Path.cwd()
    try:
        if _token(model) is None or effort is not None and _token(effort) is None:
            raise ValueError("invalid binding identifier")
        options = enabled_launch_options(peer, workspace if workspace is not None else cwd)
        with tempfile.TemporaryDirectory(prefix="model_ping_") as tmp:
            cwd = Path(tmp)
            command = real_command(peer, resolve_sys_dir())
            if not command:
                raise FileNotFoundError
            spec = SPECS[peer]
            env = launch_environment(spec, os.environ)
            identity = executable_fingerprint(command, env)
            version = run_version_probe([*command, *spec.launch_prefix(options=options)], env=env, cwd=tmp, timeout_s=5,
                                        max_bytes=4096).version
            observed = PINGS[peer](model, effort, cwd, command, options)
            outcome, cause = _classify(peer, model, effort, observed)
            if identity and executable_fingerprint(command, env) != identity:
                outcome, cause = "mismatch", "CLI executable changed during the probe"
            elif outcome in {"pass", "pending-quota"} and (identity is None or version is None):
                missing = "NO EVIDENCE of CLI identity or version"
                outcome, cause = "fail", f"{missing}; {cause}" if cause else missing
    except subprocess.TimeoutExpired:
        outcome, cause = "timeout", "CLI version probe timed out"
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        outcome, cause = "fail", "CLI not found" if isinstance(exc, FileNotFoundError) else type(exc).__name__
    sanitized = _clean_cause(cause, cwd) if cause else None
    finished = datetime.now(timezone.utc)
    return {"probe_version": PROBE_VERSION, "peer": peer, "profile": profile,
            "requested": {"model": model, "effort": effort},
            "observed": {"model": observed.model, "effort": observed.effort},
            "cli": {"binary": SPECS[peer].binary, "identity": identity, "version": version},
            "started_at": now.isoformat(), "finished_at": finished.isoformat(),
            "outcome": outcome, "provider_cause": sanitized}


def _ping_one(peer: str, profile: str | None, model: str, effort: str | None, evidence: Path,
              alias: str | None = None, *, workspace: Path) -> int:
    attempt = probe(peer, profile, model, effort, workspace=workspace)
    if alias is not None:
        attempt["alias_of"] = alias
    record_attempt(evidence, attempt)
    observed = attempt["observed"]
    answered = observed["model"] or "?"
    if observed["effort"]:
        answered += "/" + observed["effort"]
    outcome = attempt["outcome"]
    status = {"pass": "PASS", "pending-quota": "PENDING/QUOTA", "timeout": "TIMEOUT",
              "mismatch": "MISMATCH", "fail": "FAIL"}[outcome]
    cause = attempt["provider_cause"] or "PONG"
    print(f"{status}  {profile or peer:<14} want={model}/{effort or '-'}  answered={answered}  {cause}")
    return int(outcome != "pass")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("profiles", nargs="*", help="profile ids such as cx.effort (default: all)")
    ap.add_argument("--peer", choices=CLI_PEERS, help="only this peer")
    ap.add_argument("--model", help="ping exactly this model once (requires --peer and skips profile binding resolution)")
    ap.add_argument("--effort", help="reasoning effort for --model")
    ap.add_argument("--workspace", type=Path, default=Path.cwd(), help="workspace for profiles and launch options")
    ap.add_argument("--evidence", type=Path, default=EVIDENCE, help="append attempts to this JSON evidence file")
    args = ap.parse_args(argv)
    if args.effort and not args.model:
        ap.error("--effort requires --model")
    if any(value is not None and _token(value) is None for value in (args.model, args.effort)):
        ap.error("--model and --effort must be model and effort identifiers")
    if args.model and (not args.peer or args.profiles):
        ap.error("--model requires --peer and no profile ids")
    try:
        if args.model:
            return _ping_one(args.peer, None, args.model, args.effort, args.evidence, workspace=args.workspace)
        return _ping_profiles(ap, args)
    except (OSError, ValueError) as exc:
        print(f"model_ping: {type(exc).__name__}", file=sys.stderr)
        return 1


def _ping_profiles(ap: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    profiles = {item["profile"]: item["fields"] for item in list_profiles(args.workspace, include_meta=True)}
    unknown = sorted(set(args.profiles) - profiles.keys())
    if unknown:
        ap.error(f"unknown profile ids: {', '.join(unknown)}")
    chosen = [p for p in profiles if (not args.profiles or p in args.profiles)
              and (not args.peer or p.startswith(args.peer + "."))]
    if not chosen:
        ap.error("no profiles selected")
    failed = 0
    ran = False
    no_handler: list[str] = []
    no_pinned_model: list[str] = []
    for pid in chosen:
        peer = pid.partition(".")[0]
        if peer not in PINGS:
            no_handler.append(pid)
            continue
        fields = profiles[pid]
        model = fields["model"]["value"]
        if fields["selection_mode"]["value"] != "pinned" or not model:
            no_pinned_model.append(pid)
            continue
        ran = True
        failed += _ping_one(peer, pid, model, fields["effort"]["value"], args.evidence,
                            fields["alias_of"]["value"], workspace=args.workspace)
    if no_handler:
        print(f"SKIP  no CLI ping handler: {', '.join(no_handler)}")
    if no_pinned_model:
        print(f"SKIP  no pinned model: {', '.join(no_pinned_model)}")
    return 1 if failed or ((args.profiles or args.peer) and not ran) else 0


if __name__ == "__main__":
    sys.exit(main())
