"""Local-only live provider gate: runs the real claude/codex/agy canaries (spends provider quota).

Never run from CI. Usage: python -m tools.live_gate --yes [--only live|slow|e2e|canary] [--peer cc|cx|ag] [--out DIR]
Writes one JUnit file per stage (g3.xml, g3-slow.xml, g3-e2e.xml) and binds each to the candidate commit (tools.release_evidence
stamp, gate G3), so the files can be attached to a release as the G3 evidence. A dirty working tree is refused: the stamped
revision must describe the code that was tested. A full passing run exits 1 when no evidence file <date>-v<version>.json
exists in .peerhub/work/live-gate; the "Live evidence to attach" line is printed only after a passing run that is not
--only canary. --only canary runs optional measurements separately,
writing canary.xml without a G3 stamp; it is excluded from the default release gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from xml.etree.ElementTree import ParseError

from peerhub.core.quota_policy import QUOTA_TTL_SECONDS

from tools.release_evidence import (
    G3_NODES, PROVIDER_CANARIES, RELEASE_POLICY_REL, candidate_quota_pools, g3_case_nodes, g3_stage_error,
    junit_passed, live_quota_record, quota_number, source_binding_errors, source_version,
)

ROOT = Path(__file__).resolve().parents[1]
STAGES = (("live", "runtime canaries", "g3.xml"), ("slow", "real adapter and quota probes", "g3-slow.xml"),
          ("e2e", "public ask scenarios", "g3-e2e.xml"))
STAGE_SELECTIONS = {"live": "live and not slow and not e2e", "slow": "slow and not e2e", "e2e": "e2e"}
CANARY_STAGE = ("canary", "optional public ask measurements (outside release catalog)", "canary.xml")
EVIDENCE_DIR = ROOT / ".peerhub" / "work" / "live-gate"  # the canaries write <date>-v<version>.json here (git-ignored)
PROVIDER_CLIS = ("agy", "claude", "codex")


class AllProviderQuotasExhausted(ValueError):
    """A successful quota read found no provider available for G3."""


def _g3_claude_binding(env: Mapping[str, str]) -> str | None:
    from peerhub.extensions.quota_probes.claude import claude_login_binding, claude_quota_env

    binding = claude_login_binding(env)
    # The slow stage uses the quota probe, while runtime and e2e use the ambient login.
    return binding if binding is not None and binding == claude_login_binding(claude_quota_env(env)) else None


def _latest_quota_rows(rows: list[dict[str, Any]], peer: str) -> dict[str | None, dict[str, Any]]:
    from peerhub.core.peer_kinds import CLI_PEER_ALIASES
    from peerhub.extensions.observation_model import instant_us

    def order(row: dict[str, Any]) -> tuple[int, int]:
        captured = row.get("captured_at") or row.get("observed_at")
        seq = row.get("capture_seq")
        if not isinstance(captured, str) or type(seq) is not int:
            raise ValueError("quota row lacks capture ordering information")
        return instant_us(captured), seq

    subjects = {peer, CLI_PEER_ALIASES.get(peer, peer)}
    candidates = [row for row in rows if row.get("subject_ref") in subjects and row.get("kind") == "quota"]
    try:
        candidates.sort(key=order, reverse=True)
    except (ValueError, OverflowError):
        return {}
    latest: dict[str | None, dict[str, Any]] = {}
    for row in candidates:
        latest.setdefault(row.get("resource_pool_ref"), row)
    return latest


def quota_snapshot(head: str, read_at: float, mapped: dict[str, set[str]],
                   rows: list[dict[str, Any]], *, unscoped_failures: dict[str, float] | None = None) -> dict[str, Any] | None:
    from peerhub.extensions.observation_model import DISABLED_REASON, instant_us
    from peerhub.extensions.quota_windows import quota_reset_at

    peers: dict[str, list[dict[str, Any]]] = {}
    claude_binding = _g3_claude_binding(os.environ) if "cc" in mapped else None
    for peer, expected in mapped.items():
        latest = _latest_quota_rows(rows, peer)
        newest = next(iter(latest.values()), {})
        payload = newest.get("payload")
        capture_id = payload.get("quota_capture_id") if isinstance(payload, dict) else None
        if not isinstance(capture_id, str) or not re.fullmatch(r"[0-9a-f]{32}", capture_id):
            continue
        failure_age = (unscoped_failures or {}).get(peer, float("inf"))
        pools: list[dict[str, Any]] = []
        for name in sorted(expected):
            ref = f"quota:{peer}:{name}"
            row = latest.get(ref)
            # A newer alias observation can invalidate quota for the built-in peer.
            if row is None or row.get("subject_ref") != peer:
                break
            try:
                age = quota_number(row.get("age_seconds"))
                ttl = quota_number(row.get("ttl_seconds"))
                if not (0 <= age < ttl and age < failure_age):
                    break
                source_observed_at = instant_us(row["observed_at"]) / 1_000_000
                if not 0 <= read_at - source_observed_at < min(ttl, QUOTA_TTL_SECONDS):
                    break
                payload = row["payload"]
                if payload.get("quota_capture_id") != capture_id:
                    break
                if peer == "cc" and (claude_binding is None or payload.get("claude_login_binding") != claude_binding):
                    break
                evidence = {"pool": name, "subject_ref": peer, "resource_pool_ref": ref,
                            "source_observed_at": source_observed_at, "expires_at": source_observed_at + ttl,
                            "quota_capture_id": capture_id}
                reason = payload.get("reason")
                if (row.get("state") == "ABSENT" and isinstance(reason, str)
                        and (reason == DISABLED_REASON or reason.startswith(f"{DISABLED_REASON}: "))):
                    pools.append({**evidence, "state": "disabled", "provider_disabled": True,
                                  "remaining_fraction": None, "resets_at": None})
                    continue
                if row.get("state") != "MEASURED" or quota_number(payload.get("remaining_fraction")) != 0:
                    break
                reset = quota_reset_at(row, payload, read_at)
                if reset is None or reset <= read_at:
                    break
            except (ValueError, OverflowError, KeyError, TypeError, AttributeError):
                break
            pools.append({**evidence, "state": "exhausted", "remaining_fraction": 0, "resets_at": reset})
        else:
            if any(pool["state"] == "exhausted" for pool in pools):
                peers[peer] = pools
    if peers.keys() == PROVIDER_CANARIES.keys():
        raise AllProviderQuotasExhausted("G3 requires at least one provider canary, but all provider quotas are exhausted")
    if not peers:
        return None
    snapshot = {"head": head, "read_at": read_at, "peers": peers,
                "mapped_pools": {peer: sorted(mapped[peer]) for peer in peers}}
    if "cc" in peers:
        snapshot["claude_login_binding"] = claude_binding
    return snapshot


def read_live_quota(root: Path, head: str) -> dict[str, Any] | None:
    try:
        from peerhub.cli.store_select import DEFAULT_DB_PATH, select_store
        from peerhub.core.peer_kinds import ALIASES
        from peerhub.extensions.diag_quota import read_quota_snapshot
        from peerhub.extensions.diag_read_model import plan_observations, report_number
        from peerhub.extensions.observation_model import INCONCLUSIVE_QUOTA_STATES

        report = read_quota_snapshot(select_store(DEFAULT_DB_PATH, cwd=root).path)
        if report.status != "OK" or any(section.errors for section in report.sections.values()):
            return None
        mapped = candidate_quota_pools(root)
        items = [dict(item) for item in plan_observations(report, current_only=True)]
        failures: dict[str, float] = {}
        for item in items:
            if item.get("resource_pool_ref") is None and item.get("state") in (*INCONCLUSIVE_QUOTA_STATES, "UNAVAILABLE"):
                subject = str(item.get("subject_ref"))
                age = report_number(item.get("age_seconds"))
                peer = ALIASES.get(subject, subject)
                failures[peer] = min(failures.get(peer, float("inf")), age if age is not None else 0)
        return quota_snapshot(head, report.read_at, mapped, items, unscoped_failures=failures)
    except AllProviderQuotasExhausted:
        raise
    except Exception:
        # Quota evidence is optional. If it cannot be read or interpreted, run every G3 test.
        return None


def canary_deselections(snapshot: dict[str, Any] | None, report: str = "g3.xml") -> list[str]:
    if snapshot is None:
        return []
    return [arg for case in sorted(g3_case_nodes(report, set(snapshot["peers"]), selected=False))
            for arg in ("--deselect", case)]


def quota_notice(snapshot: dict[str, Any], *, resumed: bool = False) -> None:
    for peer, pools in snapshot["peers"].items():
        reset = datetime.fromtimestamp(max(pool["resets_at"] for pool in pools if pool["state"] == "exhausted"),
                                       timezone.utc).isoformat()
        for report in G3_NODES:
            for node in sorted(g3_case_nodes(report, {peer}, selected=False)):
                status = "retains quota deferral for" if resumed else "skipped"
                print(f"G3 {status} {node.split('::', 1)[1]} due to exhausted quota. "
                      f"Rerun this case after the reset at {reset}.", flush=True)


def evidence_json_name(name: str, version: str) -> bool:
    return re.fullmatch(rf"[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}-v{re.escape(version)}\.json", name) is not None


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checkpoint_evidence(checkpoint: Path, out: Path, evidence_dir: Path, commit: str, version: str,
                        policy: Path, *, repo_root: Path = ROOT) -> dict[str, str]:
    if not checkpoint.exists():
        return {}
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    if saved.get("head") != commit:
        raise ValueError(f"live checkpoint HEAD differs from {commit}")
    hashes = saved["evidence_sha256"]
    reports = [out / name for _, _, name in STAGES if name in hashes]
    json_names = [name for name in hashes if evidence_json_name(name, version)]
    if (not reports or [p.name for p in reports] != [stage[2] for stage in STAGES[:len(reports)]]
            or len(json_names) != 1 or len(hashes) != len(reports) + 1):
        raise ValueError("live checkpoint must contain consecutive passing stages and one live evidence JSON")
    for path in (*reports, evidence_dir / json_names[0]):
        if not path.is_file() or file_digest(path) != hashes[path.name]:
            raise ValueError(f"live checkpoint SHA-256 mismatch for {path.name}")
    if errors := source_binding_errors(reports, commit, policy, repo_root=repo_root):
        raise ValueError("\n".join(errors))
    for report in reports:
        if not junit_passed(report):
            raise ValueError(f"{report.name} did not pass all live tests")
    return hashes


def write_checkpoint(checkpoint: Path, commit: str, hashes: dict[str, str]) -> None:
    write_json(checkpoint, {"head": commit, "evidence_sha256": hashes})


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(data).encode("utf-8"))
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true", help="acknowledge that this spends real provider quota")
    ap.add_argument("--only", choices=[s[0] for s in (*STAGES, CANARY_STAGE)], help="run a single stage")
    ap.add_argument("--peer", choices=("cc", "cx", "ag", "ca", "oa", "ga"),
                    help="with --only live/canary: select one peer to reduce quota use (ca, oa and ga exist in canary only; they spend API credits)")
    ap.add_argument("--out", type=Path, default=EVIDENCE_DIR, help="JUnit output directory")
    ap.add_argument("--checkpoint", type=Path, help="record hashes of completed full-gate stages for release_flow")
    ap.add_argument("--resume", action="store_true", help="reuse verified stages from --checkpoint")
    ap.add_argument("--quota-fallback", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.peer and args.only not in ("live", "canary"):
        ap.error("--peer requires --only live or --only canary (partial evidence is not a complete release gate)")
    if args.quota_fallback and not args.checkpoint:
        ap.error("--quota-fallback requires --checkpoint")
    if (args.checkpoint and args.only) or (args.resume and not args.checkpoint):
        ap.error("--checkpoint applies to the full gate and --resume requires --checkpoint")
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
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()
    if dirty:
        print("refusing: uncommitted changes would make live evidence untruthful (commit them before running)\n" + dirty,
              file=sys.stderr)
        return 2
    try:
        return run_stages(args, commit)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ParseError) as exc:
        print(f"live gate stopped: {exc}", file=sys.stderr)
        return 1


def run_stages(args: argparse.Namespace, commit: str) -> int:
    from tools.release_evidence import stamp_junit

    args.out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PEERHUB_LIVE": "1"}
    env.pop("PEERHUB_LIVE_DEFERRED_PROVIDERS", None)
    hashes: dict[str, str] = {}
    before_json: dict[str, str] = {}
    version = ""
    if args.checkpoint:
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("live checkpoint requires a full HEAD SHA")
        version = source_version(ROOT)
        if args.resume:
            hashes = checkpoint_evidence(args.checkpoint, args.out, EVIDENCE_DIR, commit, version,
                                        ROOT / RELEASE_POLICY_REL, repo_root=ROOT)
        else:
            args.checkpoint.unlink(missing_ok=True)
        before_json = {p.name: file_digest(p) for p in EVIDENCE_DIR.glob(f"*-v{version}.json")
                       if p.is_file() and evidence_json_name(p.name, version)}
    snapshot = None
    if "g3.xml" in hashes:
        snapshot = live_quota_record(args.out / "g3.xml", commit, ROOT)
        if snapshot and "cc" in snapshot["peers"] and any(name not in hashes for name in G3_NODES):
            if _g3_claude_binding(env) != snapshot["claude_login_binding"]:
                raise ValueError("Claude login changed since the deferred G3 checkpoint; restart G3 without --resume")
    elif args.quota_fallback:
        snapshot = read_live_quota(ROOT, commit)
    if snapshot is not None:
        quota_notice(snapshot, resumed="g3.xml" in hashes)
        env["PEERHUB_LIVE_DEFERRED_PROVIDERS"] = ",".join(sorted(snapshot["peers"]))
        env["PEERHUB_LIVE_EVIDENCE_DIR"] = str(EVIDENCE_DIR)
    worst = 0
    stages = (CANARY_STAGE,) if args.only == "canary" else STAGES
    stages = tuple(stage for stage in stages if (not args.only or args.only == stage[0]) and stage[2] not in hashes)
    for _, _, name in stages:
        (args.out / name).unlink(missing_ok=True)
    for marker, label, name in stages:
        selection = "canary" if marker == "canary" else STAGE_SELECTIONS[marker]
        if args.peer:
            selection = f"({selection}) and {args.peer}"
        print(f"== {label} (-m {selection})", flush=True)
        junit = args.out / name
        code = subprocess.call([sys.executable, "-u", "-m", "pytest", "-q", "-m", selection, f"--junitxml={junit}",
                                *canary_deselections(snapshot, name),
                                "tests/communication/live"], cwd=ROOT, env=env)
        worst = worst or code
        if marker != "canary" and junit.is_file():
            quota_metadata = {"quota_snapshot": snapshot} if marker == "live" and snapshot is not None else {}
            stamp_junit(junit, commit=commit, gate="G3", **quota_metadata)
        if code:
            break
        if args.checkpoint:
            if snapshot is not None:
                if marker == "live":
                    live_quota_record(junit, commit, ROOT)
                elif error := g3_stage_error(junit, set(snapshot["peers"])):
                    raise ValueError(error)
            if not junit_passed(junit):
                raise ValueError(f"{name} did not pass all live tests")
            if marker == STAGES[0][0]:
                changed = {p.name: digest for p in EVIDENCE_DIR.glob(f"*-v{version}.json")
                           if p.is_file() and evidence_json_name(p.name, version)
                           and (digest := file_digest(p)) != before_json.get(p.name)}
                if len(changed) != 1:
                    raise ValueError(f"expected one new or updated <date>-v{version}.json from the live gate")
                if snapshot is not None:
                    evidence_name = next(iter(changed))
                    path = EVIDENCE_DIR / evidence_name
                    doc = json.loads(path.read_text(encoding="utf-8"))
                    for peer in snapshot["peers"]:
                        doc["providers"].get(peer, {}).pop("canary", None)
                    write_json(path, doc)
                    changed[evidence_name] = file_digest(path)
                hashes.update(changed)
            hashes[name] = file_digest(junit)
            write_checkpoint(args.checkpoint, commit, hashes)
    if args.only == "canary":
        print(f"Canary JUnit written to {args.out} (outside release evidence)")
    else:
        print(f"JUnit written to {args.out} (bound to {commit[:12]}, gate G3)")
    if worst or args.only == "canary":
        return 1 if worst else 0
    from peerhub import __version__

    evidence_files = (sorted(EVIDENCE_DIR / name for name in hashes if evidence_json_name(name, version))
                      if args.checkpoint else sorted(EVIDENCE_DIR.glob(f"*-v{__version__}.json")))
    if not evidence_files and not args.only:
        print(f"missing live evidence: expected {EVIDENCE_DIR}{os.sep}<date>-v{__version__}.json "
              "(the release needs it as its fourth asset)", file=sys.stderr)
        return 1
    for evidence in evidence_files:
        print(f"Live evidence to attach to the release: {evidence}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
