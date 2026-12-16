"""Check that each installed provider CLI still yields a verified reply for a tool-using `peerhub ask`.

Opt-in: one read-only ask per family spends a little real quota, so it needs --yes and never runs in CI.
A new provider CLI version belongs in the cli-surface baseline and the packaged observed versions only after
this probe passes for that family (docs/release-workflow.md). On FAIL with --evidence DIR the sanitized ask
result and stored records are saved as a fixture candidate.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from peerhub.extensions.adapters.profiles import packaged_defaults_meta
from peerhub.extensions.mcp import mask_secrets

FAMILIES = ("cc", "cx", "ag")
TIMEOUT_S = 600
OK_STATUSES = frozenset({"delivered", "ok"})
PROMPT = ("Use your file-reading tool to read the two files {first} and {second} in the current directory. "
          "Reply with only a two-row markdown table with columns file and nonce, one row per file, "
          "copying each file's nonce exactly.")


def parse_ask_output(text: str) -> dict[str, Any]:
    """The ask JSON object, or ValueError when stdout is not one JSON object."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError("ask_json_malformed") from exc
    if not isinstance(data, dict):
        raise ValueError("ask_json_malformed")
    return data  # type: ignore[return-value]


def verdict(result: Mapping[str, Any], nonces: Sequence[str]) -> str | None:
    """None when the ask passes; otherwise the first failing check."""
    status = result.get("status")
    if status not in OK_STATUSES:
        return f"status={status}"
    if result.get("reply_complete") is not True:
        return "reply_complete=false"
    reply = result.get("response")
    if not isinstance(reply, str) or any(nonce not in reply for nonce in nonces):
        return "nonce_missing"
    if not result.get("usage"):
        return "usage_missing"
    return None


def verdict_from_text(text: str, nonces: Sequence[str]) -> str | None:
    try:
        return verdict(parse_ask_output(text), nonces)
    except ValueError as exc:
        return str(exc)


def failure_for(text: str | None, exc: BaseException | None, nonces: Sequence[str]) -> str | None:
    """The failing check for one launch: a launch exception names its class, otherwise the ask JSON decides."""
    if exc is not None:
        return f"ask_error={type(exc).__name__}"
    return verdict_from_text(text or "", nonces)


def verdict_line(peer: str, installed: str | None, tested: str | None, failure: str | None) -> str:
    return f"{peer} {installed or 'UNKNOWN'} (tested {tested or 'UNKNOWN'}): " + ("PASS" if failure is None else f"FAIL {failure}")


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {"result": "PASS" if rows and all(row["failure"] is None for row in rows) else "FAIL", "families": list(rows)}


def render(summary: Mapping[str, Any]) -> str:
    lines = [verdict_line(r["peer"], r["installed"], r["tested"], r["failure"]) for r in summary["families"]]
    return "\n".join([*lines, f"RESULT: {summary['result']}"])


def refusal(env: Mapping[str, str], yes: bool) -> str | None:
    if env.get("CI"):
        return "refusing to run in CI: the event-shape probe is local-only"
    if not yes:
        return "the event-shape probe spends real provider quota; re-run with --yes"
    return None


def binary_override(peer: str, env: Mapping[str, str]) -> str | None:
    """The first set variable that would make `profile check` report a different executable than the ask runs.

    The version line comes from quota_probes.common._real_binary, which honors these overrides; the ask resolves
    from PATH. With either set, a PASS could be attributed to the wrong executable, so the family is refused.
    """
    keys = [f"PEERHUB_{peer.upper()}_BINARY"] + (["PEERHUB_NPM_GLOBAL_DIR"] if peer in ("cc", "cx") else [])
    return next((key for key in keys if key in env), None)


def sanitize(data: Any, scratch: Path) -> Any:
    """Mask secrets and replace the scratch and home paths in a JSON-compatible value."""
    text = json.dumps(mask_secrets(data), ensure_ascii=False)
    for raw, label in ((str(scratch), "<SCRATCH>"), (str(Path.home()), "<HOME>")):
        # longest form first: the JSON-escaped form contains the raw form's separators
        for form in sorted({raw, raw.replace("\\", "\\\\"), raw.replace("\\", "/")}, key=len, reverse=True):
            text = re.sub(re.escape(form), lambda _: label, text, flags=re.I)
    return json.loads(text)


# ---- live side (not unit-tested) ----

def _peerhub(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "peerhub", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False)


def installed_versions(scratch: Path, db: Path) -> dict[str, str | None]:
    try:
        done = _peerhub("--db", str(db), "profile", "check", "--json", "-w", str(scratch), cwd=scratch)
        found = json.loads(done.stdout).get("installed_versions") or {}
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return {}
    return {peer: found.get(peer) for peer in FAMILIES}


def probe_family(peer: str, evidence: Path | None) -> dict[str, Any]:
    tested = packaged_defaults_meta()["observed_versions"].get(peer)
    if key := binary_override(peer, os.environ):
        return {"peer": peer, "installed": None, "tested": tested, "failure": f"binary_override_set:{key}"}
    # Not tempfile.mkdtemp: Python 3.13+ gives its directories an owner-only ACL on Windows, which the Codex sandbox
    # identity cannot enter (cx then reports read access denied). On Windows a plain mkdir (no mode: 3.13+ turns
    # mode 0o700 into the same owner-only ACL) inherits the parent's ACL; on POSIX the scratch stays owner-only.
    scratch = Path(tempfile.gettempdir()).resolve() / f"peerhub-shape-{peer}-{uuid.uuid4().hex[:12]}"
    if os.name == "nt":
        scratch.mkdir()
    else:
        scratch.mkdir(mode=0o700)
    try:
        nonces = [secrets.token_hex(8), secrets.token_hex(8)]
        names = ("shape-a.txt", "shape-b.txt")
        workspace = scratch / "ws"  # the store must stay outside the read-only workspace root
        workspace.mkdir()
        for name, nonce in zip(names, nonces):
            (workspace / name).write_text(f"nonce: {nonce}\n", encoding="utf-8", newline="\n")
        (scratch / "query.md").write_text(PROMPT.format(first=names[0], second=names[1]) + "\n",
                                          encoding="utf-8", newline="\n")
        db = scratch / "probe.db"
        token = uuid.uuid4().hex[:12]
        stream, request = f"shape-{peer}-{token}", f"shape-req-{token}"
        installed = installed_versions(workspace, db).get(peer)
        error: BaseException | None = None
        try:
            done = _peerhub("--db", str(db), "ask", peer, "-w", str(workspace), "--fresh", "--stream", stream,
                            "--request-id", request, "--json", "--class", "lookup",
                            "--query-file", str(scratch / "query.md"), cwd=scratch)
            text = done.stdout
        except (OSError, subprocess.SubprocessError) as exc:
            error, text = exc, f"<ask did not complete: {type(exc).__name__}>"
        failure = failure_for(text, error, nonces)
        if failure and evidence is not None:
            _save_evidence(peer, text, stream, db, scratch, evidence)
        return {"peer": peer, "installed": installed, "tested": tested, "failure": failure}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _save_evidence(peer: str, ask_text: str, stream: str, db: Path, scratch: Path, evidence: Path) -> None:
    bundle: dict[str, Any] = {"peer": peer, "ask": None, "ask_text": None, "records": None}
    try:
        bundle["ask"] = parse_ask_output(ask_text)
    except ValueError:
        bundle["ask_text"] = ask_text[:20000]
    try:
        done = _peerhub("--db", str(db), "record", "read", "--stream", stream, "--after", "0", "--limit", "500",
                        "--json", cwd=scratch)
        bundle["records"] = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / f"{peer}-event-shape.json").write_text(
        json.dumps(sanitize(bundle, scratch), indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true", help="acknowledge that this spends real provider quota")
    ap.add_argument("--peer", action="append", choices=FAMILIES, help="family to probe (repeatable; default all)")
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    ap.add_argument("--evidence", type=Path, help="directory for the sanitized fixture candidate of a FAIL")
    args = ap.parse_args(argv)
    if message := refusal(os.environ, args.yes):
        print(message, file=sys.stderr)
        return 2
    peers = list(dict.fromkeys(args.peer or FAMILIES))
    summary = summarize([probe_family(peer, args.evidence) for peer in peers])
    print(json.dumps(summary, indent=2) if args.json else render(summary))
    return 0 if summary["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
