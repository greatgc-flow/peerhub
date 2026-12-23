"""Check that each installed provider CLI still yields a verified reply for a tool-using `peerhub ask`.

Opt-in: two read-only asks per family spend a little real quota, so it needs --yes and never runs in CI.
The second, small ask resumes the first session and checks that `usage` still counts what the usage contract
says (one ask, or the whole session).
A new provider CLI version belongs in the cli-surface baseline and the packaged observed versions only after
this probe passes for that family (docs/release-workflow.md). On FAIL with --evidence DIR the sanitized ask
result and stored records are saved as a fixture candidate.
"""
from __future__ import annotations

import argparse
import hashlib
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

from peerhub.extensions.adapters import registry
from peerhub.extensions.adapters.common import launch_environment, run_version_probe
from peerhub.extensions.adapters.profiles import packaged_defaults_meta
from peerhub.extensions.mcp import mask_secrets
from peerhub.extensions.usage_normalization import PROVIDER_USAGE_CONTRACT

FAMILIES = ("cc", "cx", "ag")
TIMEOUT_S = 600
VERSION_TIMEOUT_S = 30
MIN_FIRST_OUTPUT_TOKENS = 300  # the numbers 1 to 300 take at least one output token each
OK_STATUSES = frozenset({"delivered", "ok"})
PROMPT = ("Use your file-reading tool to read the two files {first} and {second} in the current directory. "
          "Reply with only the numbers 1 to 300, then a two-row markdown table with columns file and nonce, "
          "one row per file, copying each file's nonce exactly.")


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


def scope_failure(peer: str, first: str, second: str) -> str | None:
    """A large ask and a small resumed one: per-ask usage falls, session usage rises."""
    try:
        results = [parse_ask_output(first), parse_ask_output(second)]
    except ValueError:
        return "usage_scope: ask failed"
    if any(result.get("status") not in OK_STATUSES for result in results):
        return "usage_scope: ask failed"
    if results[1].get("effective_mode") != "resumed":
        return "usage_scope: not resumed"
    large, small = ((result.get("usage") or {}).get("output_tokens") for result in results)
    if type(large) is not int or type(small) is not int:
        return "usage_scope: no output_tokens"
    if large < MIN_FIRST_OUTPUT_TOKENS:  # a short first reply lets a small second ask look like either meaning
        return "usage_scope: first ask output too small"
    if PROVIDER_USAGE_CONTRACT[peer][0] == "delivery":
        return None if small < large else "usage_scope: counts the session"
    return None if small > large else "usage_scope: counts the ask"


def row_failure(row: Mapping[str, Any]) -> str | None:
    """A row passes only with a known version: a PASS is never reported next to UNKNOWN."""
    return row["failure"] or (None if row.get("installed") else "version_unknown")


def verdict_line(peer: str, installed: str | None, tested: str | None, failure: str | None,
                 executable: str | None = None) -> str:
    failure = failure or (None if installed else "version_unknown")
    where = f"; executable {executable}" if executable else ""
    return (f"{peer} {installed or 'UNKNOWN'} (tested {tested or 'UNKNOWN'}{where}): "
            + ("PASS" if failure is None else f"FAIL {failure}"))


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {"result": "PASS" if rows and all(row_failure(row) is None for row in rows) else "FAIL",
            "families": list(rows)}


def render(summary: Mapping[str, Any]) -> str:
    lines = [verdict_line(r["peer"], r["installed"], r["tested"], r["failure"], r.get("executable"))
             for r in summary["families"]]
    return "\n".join([*lines, f"RESULT: {summary['result']}"])


def refusal(env: Mapping[str, str], yes: bool) -> str | None:
    if env.get("CI"):
        return "refusing to run in CI: the event-shape probe is local-only"
    if not yes:
        return "the event-shape probe spends real provider quota; re-run with --yes"
    return None


def binary_override(peer: str, env: Mapping[str, str]) -> str | None:
    """The first set variable that points some PeerHub lookup at a different executable than the ask resolves.

    The probe reads its identity from the adapter's PATH lookup (registry.resolve_binary), the same one the ask
    uses; quota probes and `profile check` honor these overrides instead. A set override means the operator expects
    another executable, so the family is refused rather than risk a PASS attributed to the wrong one.
    """
    keys = [f"PEERHUB_{peer.upper()}_BINARY"] + (["PEERHUB_NPM_GLOBAL_DIR"] if peer in ("cc", "cx") else [])
    return next((key for key in keys if key in env), None)


def identity_failure(before: Mapping[str, Any], after: Mapping[str, Any] | None) -> str | None:
    """The identity check around the ask: both reads need a version and fingerprint, and they must agree."""
    if after is None or not before.get("version") or not after.get("version"):
        return "version_unknown"
    if before.get("fingerprint") is None or after.get("fingerprint") is None:
        return "executable_unknown"
    if dict(before) != dict(after):
        return "executable_changed"
    return None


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


def resolve_binary(peer: str) -> list[str] | None:
    """The argv the ask itself launches: the adapter's PATH lookup, including any unwrapped direct target."""
    return registry.resolve_binary(registry.SPECS[peer])


def run_version(peer: str, argv: list[str], cwd: Path) -> str | None:
    """`argv --version`, parsed by the helper `profile check` uses; no cache, so a replaced binary is re-read."""
    try:
        result = run_version_probe(argv, env=launch_environment(registry.SPECS[peer], os.environ), cwd=str(cwd),
                                   timeout_s=VERSION_TIMEOUT_S, max_bytes=4096)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
    return result.version if result.failure is None else None


def fingerprint(argv: Sequence[str]) -> tuple[str | None, dict[str, Any] | None]:
    """The last argv element that is an existing file, with its size, mtime_ns and sha256."""
    path = next((Path(arg) for arg in reversed(argv) if Path(arg).is_file()), None)
    if path is None:
        return None, None
    try:
        stat = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return str(path), None
    return str(path), {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": digest.hexdigest()}


def executable_identity(peer: str, cwd: Path) -> dict[str, Any]:
    argv = resolve_binary(peer)
    if not argv:
        return {"argv": None, "executable": None, "fingerprint": None, "version": None}
    executable, print_ = fingerprint(argv)
    return {"argv": list(argv), "executable": executable, "fingerprint": print_, "version": run_version(peer, argv, cwd)}


def make_scratch(peer: str) -> Path:
    # Only Windows cx gets a plain mkdir: Python 3.13+ gives mkdtemp directories (and mkdir with mode 0o700) an
    # owner-only ACL there, which the Codex sandbox identity cannot enter (cx then reports read access denied). The
    # plain mkdir inherits the temp parent's ACL, so it is only as private as that parent. Every other family on
    # Windows, and every family on POSIX, keeps the owner-only mkdtemp directory.
    if os.name == "nt" and peer == "cx":
        scratch = Path(tempfile.gettempdir()).resolve() / f"peerhub-shape-{peer}-{uuid.uuid4().hex[:12]}"
        scratch.mkdir()
        return scratch
    return Path(tempfile.mkdtemp(prefix=f"peerhub-shape-{peer}-")).resolve()


def probe_family(peer: str, evidence: Path | None) -> dict[str, Any]:
    tested = packaged_defaults_meta()["observed_versions"].get(peer)
    if key := binary_override(peer, os.environ):
        return {"peer": peer, "installed": None, "executable": None, "tested": tested,
                "failure": f"binary_override_set:{key}"}
    scratch = make_scratch(peer)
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
        before = executable_identity(peer, workspace)
        row = {"peer": peer, "installed": before["version"], "executable": before["executable"], "tested": tested}
        if not before["version"]:
            return {**row, "failure": "version_unknown"}  # no ask: a result could not be attributed to a version
        error: BaseException | None = None
        try:
            done = _peerhub("--db", str(db), "ask", peer, "-w", str(workspace), "--fresh", "--stream", stream,
                            "--request-id", request, "--json", "--class", "lookup",
                            "--query-file", str(scratch / "query.md"), cwd=scratch)
            text = done.stdout
        except (OSError, subprocess.SubprocessError) as exc:
            error, text = exc, f"<ask did not complete: {type(exc).__name__}>"
        ask_failure = failure_for(text, error, nonces)
        if not ask_failure:
            try:
                follow = _peerhub("--db", str(db), "ask", peer, "-w", str(workspace), "--stream", stream,
                                  "--request-id", f"{request}-2", "--json", "--class", "lookup", "OK",
                                  cwd=scratch).stdout
            except (OSError, subprocess.SubprocessError):
                follow = ""
            if ask_failure := scope_failure(peer, text, follow):
                text = follow
        after = executable_identity(peer, workspace)
        if ask_failure and evidence is not None:
            _save_evidence(peer, text, stream, db, scratch, evidence)
        return {**row, "failure": identity_failure(before, after) or ask_failure}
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
        if done.returncode == 0:  # a refused read prints an error object, not records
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
