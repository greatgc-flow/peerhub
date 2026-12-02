"""Ping every effective profile (peerhub profile list: packaged plus workspace/global opt-ins) once and check WHICH model really answered.

Direct one-shot CLI calls (uses a little quota), each in an empty temp directory:
  cc  claude -p ... --output-format json   -> evidence: the `modelUsage` keys of the result
  cx  codex exec --json ...                -> evidence: agent_message + turn.completed (no turn.failed/error), plus model/effort in the session log (CODEX_HOME/sessions)
  ag  agy -p ... --output-format json      -> evidence: the selected-model line in the CLI log file
Usage: python -m tools.model_ping [profile_id ...] [--peer cc|cx|ag]     (exit 1 when any profile fails or a different model answered)
       python -m tools.model_ping --peer cc --model MODEL [--effort E]   (one exact model; no profile binding is resolved)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPT = "Reply with exactly: PONG"
TIMEOUT_S = 240


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    exe = shutil.which(argv[0])
    if exe is None:
        raise FileNotFoundError(f"{argv[0]} is not on PATH")
    # R-cli-no-self-update: a provider CLI PeerHub launches runs with its self-update switched off.
    from peerhub.extensions.adapters.common import launch_environment
    from peerhub.extensions.adapters.profiles import enabled_launch_options
    from peerhub.extensions.adapters.registry import SPECS

    spec = next(s for s in SPECS.values() if s.binary == Path(argv[0]).stem)
    options = enabled_launch_options(spec.kind, Path.cwd())
    ping_options = options & spec.ping_option_names
    return subprocess.run([exe, *spec.launch_prefix(options=options), *argv[1:], *spec.model_turn_args(ping_options)],
                          cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S, stdin=subprocess.DEVNULL,
                          env=launch_environment(spec, os.environ, model_turn=True, options=ping_options))


def ping_cc(model: str, effort: str | None, cwd: Path) -> tuple[bool, str, str]:
    argv = ["claude", "-p", PROMPT, "--model", model, "--output-format", "json"] + (["--effort", effort] if effort else [])
    out = json.loads(_run(argv, cwd).stdout)
    used = sorted(out.get("modelUsage", {}))
    if out.get("is_error"):  # e.g. 429 credits_required: the account cannot use this model, which is not a wrong profile
        return False, "", f"API ERROR {out.get('api_error_status')} {out.get('api_error')}: {str(out.get('result'))[:80]}"
    return "PONG" in str(out.get("result", "")), ",".join(used), "ok" if model in used else "MODEL MISMATCH"


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def ping_cx(model: str, effort: str | None, cwd: Path) -> tuple[bool, str, str]:
    argv = ["codex", "exec", "--json", "-m", model, "--skip-git-repo-check", "-s", "read-only"]
    if effort:
        argv += ["-c", f"model_reasoning_effort={effort}"]
    proc = _run(argv + [PROMPT], cwd)
    thread, reply = "", ""
    completed, failed, message = False, False, ""
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "thread.started":
            thread = event.get("thread_id", "")
        if event.get("type") == "turn.completed":
            completed = True
        if event.get("type") in {"turn.failed", "error"}:
            failed = True
            error = event.get("error")
            detail = error.get("message") if isinstance(error, dict) else error
            detail = detail or event.get("message")
            if isinstance(detail, str) and detail.strip():
                message = detail
        item = event.get("item") or {}
        if item.get("type") == "agent_message":
            reply = item.get("text", "")
    if failed:
        message = " ".join("".join(char if 32 <= ord(char) <= 126 else " " for char in message).split())[:160]
        return False, "-", f"REJECTED: {message or 'provider turn failed'}"
    if not completed or not reply.strip():
        return False, "-", "NO EVIDENCE (requires agent_message and turn.completed)"
    logs = list((_codex_home() / "sessions").rglob(f"*{thread}*.jsonl")) if thread else []
    for line in (logs[0].read_text(encoding="utf-8").splitlines() if logs else []):
        if '"turn_context"' in line:
            payload = json.loads(line)["payload"]
            seen = f"{payload.get('model')}/{payload.get('effort')}"
            good = payload.get("model") == model and (effort is None or payload.get("effort") == effort)
            return "PONG" in reply, seen, "ok" if good else "MODEL MISMATCH"
    return "PONG" in reply, "", "NO EVIDENCE (session log not found)"


def ping_ag(model: str, effort: str | None, cwd: Path) -> tuple[bool, str, str]:
    log = cwd / "agy.log"
    argv = ["agy.exe" if os.name == "nt" else "agy", "-p", PROMPT, "--model", model, "--output-format", "json", "--log-file", str(log)]
    if effort:
        argv += ["--effort", effort]
    out = json.loads(_run(argv, cwd).stdout)
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    # agy 1.5.21 logs a bare selection. In 1.5.22 the model resolver logs the slug used for the backend override.
    # Match that source explicitly. The startup log also prints the requested slug, which is not selection evidence.
    selections = re.findall(
        r"^(?:selected model|I\d{4} \d{2}:\d{2}:\d{2}\.\d+[ \t]+\d+[ \t]+model_resolver\.go:\d+\] Resolving model)"
        r"[ \t]+(\S[^\r\n]*?)[ \t]*$", text, re.MULTILINE,
    )
    selected = {token.strip(".") or token for token in selections}
    replied = out.get("status") == "SUCCESS" and "PONG" in str(out.get("response", ""))
    if not selected:
        return replied, "", "NO EVIDENCE (CLI log has no model selection)"
    if len(selected) > 1:
        return replied, "", "CONFLICTING model selections in CLI log"
    seen, = selected
    return replied, seen, "ok (log)" if seen == model else "MODEL MISMATCH"


PINGS = {"cc": ping_cc, "cx": ping_cx, "ag": ping_ag}


def _ping_one(peer: str, label: str, model: str, effort: str | None) -> int:
    """Ping one model, print the result line, return 1 on failure (0 on pass)."""
    with tempfile.TemporaryDirectory(prefix="model_ping_") as tmp:
        try:
            replied, seen, verdict = PINGS[peer](model, effort, Path(tmp))
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            replied, seen, verdict = False, "", f"ERROR {type(exc).__name__}: {exc}"
    good = replied and verdict.startswith("ok")
    print(f"{'PASS' if good else 'FAIL'}  {label:<14} want={model}/{effort or '-'}  answered={seen or '?'}  {verdict}"
          f"{'' if replied else '  (no PONG)'}")
    return 0 if good else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n")[0] if __doc__ else None)
    ap.add_argument("profiles", nargs="*", help="profile ids such as cx.effort (default: all)")
    ap.add_argument("--peer", choices=sorted(PINGS), help="only this peer")
    ap.add_argument("--model", help="ping exactly this model once (requires --peer; no profile binding is resolved)")
    ap.add_argument("--effort", help="reasoning effort for --model")
    args = ap.parse_args(argv)
    if args.effort and not args.model:
        ap.error("--effort requires --model")
    if args.model:
        if not args.peer or args.profiles:
            ap.error("--model requires --peer and no profile ids")
        return _ping_one(args.peer, f"{args.peer}.{args.model}", args.model, args.effort)
    from peerhub.extensions.adapters.profiles import list_profiles

    profiles = {item["profile"]: item["fields"] for item in list_profiles(Path.cwd())}
    unknown = sorted(set(args.profiles) - profiles.keys())
    if unknown:
        ap.error(f"unknown profile ids: {', '.join(unknown)}")
    chosen = [p for p in profiles if (not args.profiles or p in args.profiles) and (not args.peer or p.startswith(args.peer + "."))]
    if not chosen:
        ap.error("no profiles selected")
    failed = 0
    ran = False
    no_handler = []
    no_pinned_model = []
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
        failed += _ping_one(peer, pid, model, fields["effort"]["value"])
    if no_handler:
        print(f"SKIP  no CLI ping handler: {', '.join(no_handler)}")
    if no_pinned_model:
        print(f"SKIP  no pinned model: {', '.join(no_pinned_model)}")
    return 1 if failed or ((args.profiles or args.peer) and not ran) else 0


if __name__ == "__main__":
    sys.exit(main())
