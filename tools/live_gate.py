"""Run local, opt-in live provider tests and write JUnit reports."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from peerhub.cli.store_select import DEFAULT_DB_PATH, select_store
from peerhub.extensions import diag_quota
from peerhub.extensions.observation_model import FreshnessPolicy
from tools.release_evidence import G3_MANIFEST, G3_NAMESPACE, G3_QUOTA, G3_REPORTS, g3_digests
from tools.release_receipt import canonical_json, is_commit_sha

ROOT = Path(__file__).resolve().parents[1]
STAGES = (("live", "runtime canaries", G3_REPORTS[0]),
          ("slow", "real adapter and quota probes", G3_REPORTS[1]),
          ("e2e", "public ask scenarios", G3_REPORTS[2]))
STAGE_SELECTIONS = {"live": "live and not slow and not e2e", "slow": "slow and not e2e", "e2e": "e2e"}
CANARY_STAGE = ("canary", "optional public ask measurements", "canary.xml")
EVIDENCE_DIR = ROOT / ".peerhub" / "work" / "live-gate"  # the canaries write <date>-v<version>.json here (git-ignored)
PROVIDER_CLIS = ("agy", "claude", "codex")


def g3_quota_deferral(capture: Mapping[str, Any], account_scope: str | None, now: datetime,
                      max_age_s: float) -> tuple[bool, str | None]:
    state, reason = diag_quota.quota_verdict(capture, account_scope=account_scope, now=now, max_age_s=max_age_s)
    return state == "blocked", "confirmed_zero" if state == "blocked" else reason


def _selected_peer_deferred(peer: str) -> bool:
    from peerhub.core.peer_kinds import ALIASES

    scope = diag_quota.probe_quota_scope(peer)  # the scope diag and the G3 capture use (#826)
    if scope is None:
        return False
    db = select_store(DEFAULT_DB_PATH, cwd=ROOT, allow_process=False).path
    if not Path(db).is_file():
        return False
    now = datetime.now(UTC)
    ttl = FreshnessPolicy().ttl_for("quota")
    report = diag_quota.read_quota_snapshot(db, read_at=now.timestamp())
    section = report.sections.get("observations")
    if section is None:
        return False
    reasons: set[str] = set()
    kind = ALIASES.get(peer)
    by_subject = (
        {**row, "subject_ref": peer} for row in section.data.get("items", [])
        if ALIASES.get(row.get("subject_ref")) == kind
    )
    for row in diag_quota.current_probe_captures(by_subject, scope_for=lambda _: scope):
        defer, reason = g3_quota_deferral(diag_quota.quota_capture_row(row), scope, now, ttl)
        if defer:
            print(f"G3 observationally deferred for {peer} ({reason}, {row['resource_pool_ref']})", file=sys.stderr)
            return True
        if reason:
            reasons.add(reason)
    if reasons:
        print(f"G3 quota for {peer} is unknown ({', '.join(sorted(reasons))})", file=sys.stderr)
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true", help="acknowledge that this spends real provider quota")
    ap.add_argument("--only", choices=[s[0] for s in (*STAGES, CANARY_STAGE)], help="run a single stage")
    ap.add_argument("--peer", choices=("cc", "cx", "ag", "ca", "oa", "ga"),
                    help="with --only live/canary: select one peer to reduce quota use (ca, oa and ga exist in canary only; they spend API credits)")
    ap.add_argument("--out", type=Path,
                    help="JUnit output directory (new and operator-controlled for a signed capture)")
    ap.add_argument("--signing-key", type=Path, help="operator-owned OpenSSH private key outside the capture")
    ap.add_argument("--quota-store", type=Path, help="operator-owned quota store on the trusted capture host")
    ap.add_argument("--repository", help="owner/name for the signed capture")
    ap.add_argument("--run-id", type=int, help="candidate CI run ID for the signed capture")
    ap.add_argument("--attempt", type=int, help="candidate CI run attempt for the signed capture")
    args = ap.parse_args(argv)
    if args.peer and args.only not in ("live", "canary"):
        ap.error("--peer requires --only live or --only canary")
    signing_options = (args.signing_key, args.quota_store, args.repository, args.run_id, args.attempt)
    if any(value is not None for value in signing_options):
        if (not all(signing_options) or args.out is None or args.only or args.run_id < 1 or args.attempt < 1
                or not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repository)):
            ap.error("signed capture requires --signing-key, --quota-store, --repository, a positive "
                     "--run-id and --attempt, and a new --out directory for the full gate")
    args.out = args.out or EVIDENCE_DIR
    if os.environ.get("CI"):
        print("refusing to run in CI: the live gate is local-only", file=sys.stderr)
        return 2
    if not args.yes:
        print("the live gate spends real provider quota; re-run with --yes", file=sys.stderr)
        return 2
    missing = [c for c in PROVIDER_CLIS if shutil.which(c) is None]
    if missing and args.only not in ("live", "canary"):
        print(f"missing provider CLIs on PATH: {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        return capture(args) if args.signing_key else run_stages(args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"live gate stopped: {exc}", file=sys.stderr)
        return 1


def _g3_quota_rows(store: Path, now: datetime) -> list[dict[str, Any]]:
    """This process's accounts' current probe captures; another account's newer probe does not supersede them (#823)."""
    report = diag_quota.read_quota_snapshot(store, read_at=now.timestamp())
    section = report.sections.get("observations")
    if section is None or report.status != "OK" or section.errors:
        raise ValueError("G3 could not read observations from the trusted quota store")
    rows: list[dict[str, Any]] = []
    for row in diag_quota.current_probe_captures(section.data["items"], scope_for=diag_quota.probe_quota_scope):
        fields = diag_quota.quota_capture_row(row)
        fields.pop("account_scope", None)
        rows.append({**fields, "subject_ref": row["subject_ref"], "resource_pool_ref": row["resource_pool_ref"]})
    return rows


def capture(args: argparse.Namespace) -> int:
    """Run the full gate and sign only evidence collected in this invocation."""
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if not is_commit_sha(commit) or subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=ROOT, text=True,
    ).strip():
        raise ValueError("signed capture requires a clean candidate checkout")
    out: Path = args.out.resolve()
    key: Path = args.signing_key.resolve(strict=True)
    if key.is_relative_to(out):
        raise ValueError("G3 signing key must be outside the capture")
    store: Path = args.quota_store.resolve(strict=True)
    now = datetime.now(UTC)
    rows = _g3_quota_rows(store, now)
    out.mkdir(parents=True)
    (out / G3_QUOTA).write_bytes(canonical_json({"read_at": now.isoformat(), "observations": rows}))
    args.out = out
    code = run_stages(args)
    raw = canonical_json({
        "repository": args.repository.casefold(), "commit": commit, "run_id": args.run_id, "attempt": args.attempt,
        "captured_at": datetime.now(UTC).isoformat(), "exit_code": code, "sha256": g3_digests(out),
    })
    signature = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", G3_NAMESPACE],
        input=raw, stdout=subprocess.PIPE, timeout=30, check=True,
    ).stdout
    (out / f"{G3_MANIFEST}.sig").write_bytes(signature)
    (out / G3_MANIFEST).write_bytes(raw)
    return code


def run_stages(args: argparse.Namespace) -> int:
    if not args.yes:
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PEERHUB_LIVE": "1"}
    stages = (CANARY_STAGE,) if args.only == "canary" else STAGES
    stages = tuple(stage for stage in stages if not args.only or args.only == stage[0])
    for _, _, name in stages:
        (args.out / name).unlink(missing_ok=True)
    for marker, label, name in stages:
        if marker == "live" and args.peer and _selected_peer_deferred(args.peer):
            return 1
        selection = "canary" if marker == "canary" else STAGE_SELECTIONS[marker]
        if args.peer:
            selection = f"({selection}) and {args.peer}"
        print(f"== {label} (-m {selection})", flush=True)
        junit = args.out / name
        code = subprocess.call([sys.executable, "-u", "-m", "pytest", "-q", "-m", selection, f"--junitxml={junit}",
                                "tests/communication/live"], cwd=ROOT, env=env)
        if code:
            return 1
    print(f"Live test reports written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
