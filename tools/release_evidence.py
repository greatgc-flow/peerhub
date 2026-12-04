"""M1/M2/M3 release evidence bundle (REL-007): commit/version, deterministic suite result, live canaries, package hashes and a
requirement coverage summary, with SHA-256 checksums over every bundle file.

Fail closed: every blocking catalog test must pass, with a candidate-bound quota exception for an exhausted provider's G3 canary.
Every requirement must be covered, at least one package must exist, and every package version must equal the source version.
Soak (G6) is non-blocking and does not affect readiness.

Usage: python -m tools.release_evidence --junit J.xml [--junit ...] --dist DIR --out OUTDIR [--commit SHA]   (exit 1 if not ready)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.release_ci import CELLS, REPORT_NAMES, REQUIRED_RELEASE_ASSETS, matrix_junit_paths
from tools.release_receipt import RECEIPT_NAME, decode_receipt

ROOT = Path(__file__).resolve().parents[1]
TEST_SET = ROOT / "docs/m1_spec/06_GUIDES/TEST_SET"
POLICY_REL = "docs/m1_spec/08_LIFECYCLE/gate-evidence-policy.json"
GATES_REL = "docs/m1_spec/08_LIFECYCLE/release-gates.json"
RELEASE_POLICY_REL = "docs/m1_impl/release-policy.json"
VERSION_FILE = "peerhub/_version.py"
PROP = "candidate."  # JUnit <property> namespace written by stamp_junit
# Binding properties every candidate-bound JUnit must carry. `id` is the holistic identity hash: a JUnit stamped without package digests
# (gates G0-G3, produced before the build) carries the id of the identity WITHOUT package_sha256 ("source scope"); a JUnit stamped with
# --dist (G4) carries package_sha256 and the id of the FULL identity ("package scope"). The verifier recomputes the expected id for the
# scope and requires equality, so a stripped or edited property, a forged id or swapped wheels all fail. Tests of the package gate (G4)
# only count from package-scoped files.
PACKAGE_GATE = "G4"
SOURCE_GATES = {"G0", "G1", "G2", "G7"}
G4_MATRIX_PREFIX = "g4-matrix-"
G4_MATRIX_MODULE = "tests.communication.package.test_rel_matrix"
G4_MATRIX_SMOKES = ("test_rel_010_python_matrix_cell", "test_rel_011_os_matrix_cell_path_and_newline_smoke")
REQUIRED_BINDING = ("source_revision", "stamped_at", "id", "gate")
PROVIDER_CANARIES = {
    "ag": ("LIVE-AG-001", "test_live_ag_001_agy_discovery_and_minimal_canary"),
    "cc": ("LIVE-CC-001", "test_live_cc_001_claude_discovery_and_minimal_canary"),
    "cx": ("LIVE-CX-001", "test_live_cx_001_codex_discovery_and_minimal_canary"),
}
QUOTA_PROPERTIES = {"live_quota_snapshot", "live_quota_sha256"}
# The ag probe emits this source on measured or disabled pools only after a successful /usage exit.
G3_QUOTA_SOURCE = "agy_cli_usage"
LIVE_TEST_DIR = "tests/communication/live"
G3_NODES = {
    "g3.xml": (
        "test_live_canary.py",
        {**{case: peer for peer, (_, case) in PROVIDER_CANARIES.items()},
         "test_live_004_capability_mismatch_is_reported_never_synthesized": None,
         "test_live_005_observed_cli_version_is_timestamped_evidence": None,
         "test_live_006_isolated_workspace_and_no_project_mutation": None},
    ),
    "g3-slow.xml": (
        "test_quota_canary.py",
        {f"test_live_007_provider_quota_live_persists_measured_evidence[{peer}]": peer for peer in PROVIDER_CANARIES},
    ),
    "g3-e2e.xml": (
        "test_cli_canary.py",
        {f"test_live_008_public_ask_live_returns_a_durable_response[{peer}]": peer for peer in PROVIDER_CANARIES},
    ),
}


def candidate_quota_pools(repo_root: Path) -> dict[str, set[str]]:
    """Resolve the release checkout's pinned profiles and model registry without owner overlays."""
    # Hosted G5 runs with the standard library. Only the candidate's pinned layer is eligible here.
    path = repo_root / "peerhub/config_data/model-defaults.toml"
    layer = tomllib.loads(path.read_text(encoding="utf-8"))
    profiles, registry = layer.get("profiles"), layer.get("exact_model_pools", {})
    if layer.get("schema_version", 1) != 1 or not isinstance(profiles, dict) or not isinstance(registry, dict):
        raise ValueError("invalid candidate quota profile tables")
    mapped: dict[str, set[str]] = {}
    incomplete: set[str] = set()
    for name, entry in profiles.items():
        peer = name.partition(".")[0]
        if peer != "ag":
            continue
        if not isinstance(entry, dict):
            raise ValueError("invalid candidate profile entry")
        alias = entry.get("alias_of")
        if alias is not None:
            target = profiles.get(alias) if isinstance(alias, str) and alias.startswith(f"{peer}.") else None
            if not isinstance(target, dict) or target.get("alias_of") is not None:
                incomplete.add(peer)
                continue
            entry = target | entry
        model = entry.get("model")
        if entry.get("selection_mode") != "pinned" or not isinstance(model, str) or not model:
            incomplete.add(peer)
            continue
        exact = registry.get(model)
        refs = exact["pools"] if isinstance(exact, dict) and "pools" in exact else entry.get("pools")
        if not isinstance(refs, list) or not refs or not all(isinstance(ref, str) for ref in refs):
            incomplete.add(peer)
            continue
        labels = {ref.removeprefix(f"quota:{peer}:") for ref in refs}
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", label) for label in labels):
            incomplete.add(peer)
            continue
        mapped.setdefault(peer, set()).update(labels)
    return {peer: pools for peer, pools in mapped.items() if peer not in incomplete}


def g3_case_nodes(report: str, deferred: set[str], *, selected: bool) -> set[str]:
    module, cases = G3_NODES[report]
    return {f"{LIVE_TEST_DIR}/{module}::{name}" for name, peer in cases.items()
            if (peer not in deferred) == selected}


def g3_stage_error(path: Path, deferred: set[str]) -> str | None:
    expected = g3_case_nodes(path.name, deferred, selected=True)
    root = ET.parse(path).getroot()
    cases = [f"{case.get('classname', '').replace('.', '/')}.py::{case.get('name', '')}"
             for case in root.iter("testcase")]
    missing, extra = sorted(expected - set(cases)), sorted(set(cases) - expected)
    if missing or extra or len(cases) != len(set(cases)):
        return (f"{path.name}: G3 requires exact stage node IDs "
                f"(missing={missing}, unexpected={extra}, duplicates={len(cases) - len(set(cases))})")
    if not junit_passed(path):
        return f"{path.name}: all remaining live tests must pass"
    return None


def quota_number(value: object) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError("quota snapshot needs finite numeric readings and timestamps")
    return float(value)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def source_version(root: Path = ROOT) -> str:
    return parse_source_version((root / VERSION_FILE).read_text(encoding="utf-8"))


def parse_source_version(source: str) -> str:
    m = re.search(r"""^[ \t]*__version__\s*=\s*["']([^"']+)["']""", source, re.MULTILINE)
    if not m:
        raise ValueError("cannot parse peerhub/_version.py")
    return m.group(1)


# accepted machine-readable skip reasons (live opt-in / provider availability / soak opt-in / CI-only); anything else is a plain skip
ALLOWED_SKIP = re.compile(r"^(LIVE-OPT-IN|LIVE-PROVIDER-UNAVAILABLE|SOAK-OPT-IN|CI-ONLY)\[[^\]]*\]")


def _m23_test_ids(case: ET.Element, ids: set[str]) -> set[str]:
    # Match the function-name grammar and range expansion in traceability.m23_covered_ids.
    named = re.match(r"test_([a-z0-9]{2,4})_(\d{3}(?:_(?:and|to)_\d{3}|_\d{3})*)", case.get("name", ""))
    found = set()
    if named:
        prefix, numbers = named.groups()
        nums = re.findall(r"\d{3}", numbers)
        if "_to_" in numbers and len(nums) >= 2:
            nums = [f"{n:03d}" for n in range(int(nums[0]), int(nums[1]) + 1)]
        found.update(f"{prefix.upper()}-{n}" for n in nums)
    found.update(p.get("value", "") for p in case.findall("properties/property") if p.get("name") == "catalog_id")
    return found & ids


def junit_outcomes(paths: list[Path], ids: list[str], m23_ids: set[str] | None = None) -> dict[str, str]:
    """Every observed case for a catalog ID must pass; skips never reconcile to passes."""
    m23_ids = m23_ids or set()
    by_name = {i.lower().replace("-", "_"): i for i in ids if i not in m23_ids}
    names = "|".join(re.escape(key) for key in by_name)
    pattern = re.compile(rf"(?<![a-z0-9])(?:{names})(?![0-9])") if names else None
    seen: dict[str, list[str]] = {}
    for p in paths:
        for case in ET.parse(p).getroot().iter("testcase"):
            outcome = "passed"
            if case.find("failure") is not None:
                outcome = "failed"
            elif case.find("error") is not None:
                outcome = "error"
            elif (skip := case.find("skipped")) is not None:
                reason = (skip.get("message") or skip.text or "").strip()
                outcome = "not_verified" if ALLOWED_SKIP.match(reason) else "skipped"
            matched = _m23_test_ids(case, m23_ids) if m23_ids else set()
            if pattern is not None:
                matched.update(by_name[key] for key in pattern.findall(case.get("name", "").lower()))
            for tid in matched:
                seen.setdefault(tid, []).append("skipped" if tid in m23_ids and outcome == "not_verified" else outcome)
    out = {}
    for tid in ids:
        res = seen.get(tid)
        if not res:
            out[tid] = "missing"
        else:
            out[tid] = "passed" if all(r == "passed" for r in res) else next(
                r for r in ("failed", "error", "skipped", "not_verified") if r in res)
    return out


def _package_shas(dist_dir: Path) -> list[str]:
    return sorted(_sha(p) for p in Path(dist_dir).glob("*") if p.suffix == ".whl" or p.name.endswith(".tar.gz"))


def candidate_fields(*, commit: str, package_sha256: list[str]) -> dict:
    """Candidate identity is the source revision and sorted package digests."""
    return {"source_revision": commit, "package_sha256": sorted(package_sha256)}


def load_release_policy(release_policy: Path | None) -> tuple[int, int]:
    """(policy_ttl_seconds, max_clock_skew_seconds) from the repo-owned release policy. No defaults: missing or invalid is an error."""
    if release_policy is None:
        raise ValueError("a release policy file (--release-policy) is required in candidate mode")
    data = json.loads(Path(release_policy).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError(f"{release_policy}: needs schema_version 1")
    out = []
    for key, low in (("policy_ttl_seconds", 1), ("max_clock_skew_seconds", 0)):
        v = data.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v < low:
            raise ValueError(f"{release_policy}: {key} must be an integer >= {low}")
        out.append(v)
    return out[0], out[1]


def file_gate(name: str) -> str | None:
    """The gate a JUnit file is evaluated as, from its name (junit/g1.xml, g3-slow.xml -> G1, G3)."""
    m = re.match(r"g(\d+)(?![0-9])", name.lower())
    return f"G{m.group(1)}" if m else None


def scoped_fields(fields: dict, package_scope: bool) -> dict:
    return fields if package_scope else {k: v for k, v in fields.items() if k != "package_sha256"}


def candidate_id(fields: dict) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def stamp_junit(path: Path, *, commit: str, gate: str, repo_root: Path = ROOT, dist_dir: Path | None = None, policy_path: Path | None = None,
                at: datetime | None = None, quota_snapshot: dict[str, Any] | None = None) -> None:
    """Bind a JUnit file to the candidate inputs known where it was produced (<property name="candidate.*">) and record when."""
    if not re.fullmatch(r"G[0-9]", gate):
        raise ValueError(f"gate must look like G0..G9, not {gate!r}")
    props = {"gate": gate, "source_revision": commit,
             "stamped_at": (at or _now()).astimezone(timezone.utc).isoformat()}
    pkgs = _package_shas(dist_dir) if dist_dir is not None else []
    if dist_dir is not None:
        props["package_sha256"] = ",".join(pkgs)
    fields = candidate_fields(commit=commit, package_sha256=pkgs)
    props["id"] = candidate_id(scoped_fields(fields, dist_dir is not None))
    if quota_snapshot is not None:
        snapshot = json.dumps(quota_snapshot, sort_keys=True, separators=(",", ":"))
        props.update(live_quota_snapshot=snapshot, live_quota_sha256=hashlib.sha256(snapshot.encode()).hexdigest())
    tree = ET.parse(path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        raise ValueError(f"{path}: no testsuite element")
    for suite in suites:
        suite.set("hostname", "")  # the file goes to a public release: no host name
        holder = suite.find("properties")
        if holder is None:
            holder = ET.Element("properties")
            suite.insert(0, holder)
        for k, v in props.items():
            for old in [e for e in holder.findall("property") if e.get("name") == PROP + k]:
                holder.remove(old)
            ET.SubElement(holder, "property", {"name": PROP + k, "value": v})
    tree.write(path, encoding="utf-8", xml_declaration=True)


def _bound_props(path: Path) -> dict[str, str] | None:
    """candidate.* properties common to every testsuite in the file; None if the suites disagree or there are none."""
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    seen = [{e.get("name", "")[len(PROP):]: e.get("value", "") for e in s.findall("properties/property") if e.get("name", "").startswith(PROP)}
            for s in suites]
    if not seen or any(x != seen[0] for x in seen):
        return None
    return seen[0]


def live_quota_record(path: Path, commit: str, repo_root: Path = ROOT) -> dict | None:
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS

    props = _bound_props(path) or {}
    if not QUOTA_PROPERTIES.intersection(props):
        return None
    snapshot = props.get("live_quota_snapshot", "")
    if hashlib.sha256(snapshot.encode()).hexdigest() != props.get("live_quota_sha256"):
        raise ValueError("live quota snapshot SHA-256 mismatch")
    if path.name != "g3.xml":
        raise ValueError("live quota snapshot belongs in g3.xml")
    doc = json.loads(snapshot)
    if not isinstance(doc, dict) or doc.get("head") != commit or props.get("source_revision") != commit:
        raise ValueError("live quota snapshot is bound to a different HEAD")
    peers = doc.get("peers")
    if not isinstance(peers, dict) or peers.keys() != {"ag"}:
        raise ValueError("live quota snapshot can defer only ag")
    read_at = quota_number(doc.get("read_at"))
    stamp = datetime.fromisoformat(props.get("stamped_at", ""))
    if stamp.tzinfo is None:
        raise ValueError("live quota snapshot needs a timezone-aware report stamp")
    stamped_at = stamp.timestamp()
    if read_at > stamped_at:
        raise ValueError("live quota snapshot was read after the report was stamped")
    mapped = doc.get("mapped_pools")
    if not isinstance(mapped, dict) or mapped.keys() != peers.keys():
        raise ValueError("live quota snapshot needs mapped pools for every deferred peer")
    expected = candidate_quota_pools(repo_root)
    for peer, pools in peers.items():
        if not expected.get(peer) or mapped[peer] != sorted(expected[peer]):
            raise ValueError("live quota snapshot differs from the candidate pool mapping")
        if not isinstance(pools, list) or not pools:
            raise ValueError("live quota snapshot needs a nonempty mapped pool list")
        names: set[str] = set()
        captures: set[str] = set()
        exhausted = False
        for pool in pools:
            if not isinstance(pool, dict) or not isinstance(name := pool.get("pool"), str) or not name or name in names:
                raise ValueError("live quota snapshot has invalid or duplicate pools")
            names.add(name)
            if pool.get("subject_ref") != peer or pool.get("resource_pool_ref") != f"quota:{peer}:{name}":
                raise ValueError("live quota snapshot has a mismatched account or pool identity")
            if pool.get("source") != G3_QUOTA_SOURCE:
                raise ValueError("live quota snapshot needs observations from a successful ag /usage probe")
            capture_id = pool.get("quota_capture_id")
            if not isinstance(capture_id, str) or not re.fullmatch(r"[0-9a-f]{32}", capture_id):
                raise ValueError("live quota snapshot is missing a quota capture ID")
            captures.add(capture_id)
            observed_at = quota_number(pool.get("source_observed_at"))
            if not observed_at <= read_at <= stamped_at < quota_number(pool.get("expires_at")):
                raise ValueError("live quota snapshot needs fresh observations at the report stamp")
            if stamped_at - observed_at >= QUOTA_TTL_SECONDS:
                raise ValueError("live quota observation exceeds the candidate quota TTL at the report stamp")
            if pool.get("state") == "disabled":
                if (pool.get("remaining_fraction") is not None or pool.get("resets_at") is not None
                        or pool.get("provider_disabled") is not True):
                    raise ValueError("live quota snapshot has quota or reset data for a disabled pool")
                continue
            if (pool.get("state") != "exhausted" or quota_number(pool.get("remaining_fraction")) != 0
                    or stamped_at >= quota_number(pool.get("resets_at"))):
                raise ValueError("live quota snapshot needs exhausted pools before reset at the report stamp")
            exhausted = True
        if len(captures) != 1:
            raise ValueError("live quota snapshot needs one complete capture per deferred account")
        if mapped[peer] != sorted(names) or not exhausted:
            raise ValueError("live quota snapshot needs all mapped pools and at least one exhausted pool per deferred peer")
        attestation = doc.get("owner_attestation")
        if (not isinstance(attestation, dict) or attestation.get("owner_ack_ag_exhausted") is not True
                or attestation.get("quota_capture_id") != next(iter(captures))):
            raise ValueError("live quota snapshot needs owner attestation for the ag capture")
        try:
            attested_at = quota_number(attestation.get("attested_at"))
        except (ValueError, OverflowError) as exc:
            raise ValueError("live quota owner attestation needs a finite timestamp") from exc
        if not read_at <= attested_at <= stamped_at:
            raise ValueError("live quota owner attestation timestamp must be between the quota read and report stamp")
    if error := g3_stage_error(path, set(peers)):
        raise ValueError(error)
    return doc


def live_quota_waivers(path: Path, commit: str, repo_root: Path = ROOT) -> set[str]:
    record = live_quota_record(path, commit, repo_root)
    return {PROVIDER_CANARIES[peer][0] for peer in record["peers"]} if record else set()


def quota_stage_errors(paths: list[Path], deferred: set[str], *, require_all: bool = False) -> list[str]:
    stages = [path for path in paths if path.name in G3_NODES]
    names = {path.name for path in stages}
    missing = G3_NODES.keys() - names
    context = "quota deferral" if deferred else "G3"
    errors = [f"{name}: missing stage report for {context}" for name in sorted(missing)] if require_all else []
    if len(stages) != len(names):
        errors.append(f"{context} requires one report per stage")
    return errors + [error for path in stages if (error := g3_stage_error(path, deferred))]


def assess_evidence(junit_paths: list[Path], cand: dict, ttl: int, skew: int, now: datetime,
                    *, repo_root: Path = ROOT) -> list[dict]:
    """One verdict per JUnit file: accepted | stale | mismatched | unbound | missing, with the reason and scope (source|package).
    Only `accepted` is evidence. The expected id is recomputed here from the candidate inputs of THIS run."""
    out = []
    for p in map(Path, junit_paths):
        if not p.is_file():
            out.append({"file": p.name, "status": "missing", "scope": None, "reason": "evidence file does not exist (gate did not produce it)"})
            continue
        props = _bound_props(p)
        miss = [k for k in REQUIRED_BINDING if not (props or {}).get(k)]
        if props is None or miss:
            out.append({"file": p.name, "status": "unbound", "scope": None,
                        "reason": "missing candidate binding" + (": " + ", ".join(miss) if miss else "")})
            continue
        if props["gate"] != file_gate(p.name):
            out.append({"file": p.name, "status": "mismatched", "scope": None,
                        "reason": f"stamped for gate {props['gate']} but evaluated as gate {file_gate(p.name)} (file name)"})
            continue
        pkg = "package_sha256" in props
        scope = "package" if pkg else "source"
        diff = [k for k in ("source_revision",) if props[k] != cand[k]]
        if pkg and props["package_sha256"] != ",".join(cand["package_sha256"]):
            diff.append("package_sha256")
        if props["id"] != candidate_id(scoped_fields(cand, pkg)):
            diff.append("id")
        if diff:
            out.append({"file": p.name, "status": "mismatched", "scope": scope, "reason": "bound to a different candidate: " + ", ".join(diff)})
            continue
        try:
            age = (now - datetime.fromisoformat(props["stamped_at"])).total_seconds()
        except (ValueError, TypeError):
            out.append({"file": p.name, "status": "unbound", "scope": scope, "reason": f"unparseable candidate.stamped_at {props['stamped_at']!r}"})
            continue
        if age > ttl:
            out.append({"file": p.name, "status": "stale", "scope": scope, "reason": f"evidence age {int(age)}s exceeds policy_ttl_seconds {ttl}"})
            continue
        if age < -skew:
            out.append({"file": p.name, "status": "future", "scope": scope,
                        "reason": f"stamped {int(-age)}s in the future, beyond max_clock_skew_seconds {skew}"})
            continue
        if QUOTA_PROPERTIES.intersection(props):
            try:
                live_quota_record(p, cand["source_revision"], repo_root)
            except (ValueError, OSError, OverflowError) as exc:
                out.append({"file": p.name, "status": "mismatched", "scope": scope, "reason": str(exc)})
                continue
        out.append({"file": p.name, "status": "accepted", "scope": scope, "reason": "current and bound to the candidate"})
    return out


def source_binding_errors(paths: list[Path], commit: str, policy: Path | None, *, repo_root: Path = ROOT,
                          allow_g3_prefix: bool = False) -> list[str]:
    bindings = assess_evidence(paths, candidate_fields(commit=commit, package_sha256=[]),
                               *load_release_policy(policy), _now(), repo_root=repo_root)
    errors = [f"{b['file']}: {b['status']} ({b['scope']}): {b['reason']}"
              for b in bindings if b["status"] != "accepted" or b["scope"] != "source"]
    if errors:
        return errors
    runtime = next((path for path in paths if path.name == "g3.xml"), None)
    record = live_quota_record(runtime, commit, repo_root) if runtime is not None else None
    return quota_stage_errors(paths, set(record["peers"]) if record else set(),
                              require_all=record is not None and not allow_g3_prefix)


def junit_passed(path: Path, *, allow_skips: bool = False,
                 required_cases: tuple[tuple[str, str], ...] = ()) -> bool:
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    summary = ("failures", "errors") if allow_skips else ("failures", "errors", "skipped")
    return (bool(cases)
            and (not required_cases or {(case.get("classname"), case.get("name")) for case in cases}.issuperset(required_cases))
            and all(suite.get(count, "0") == "0" for suite in root.iter("testsuite") for count in summary)
            and all(case.find("failure") is None and case.find("error") is None
                    and (allow_skips or case.find("skipped") is None) for case in cases))


def _g4_cell_passed(path: Path) -> bool:
    os_name, _, version = path.stem.removeprefix(G4_MATRIX_PREFIX).rpartition("-py")
    required = tuple((G4_MATRIX_MODULE, f"{test}[py{version}-{os_name}]") for test in G4_MATRIX_SMOKES)
    return junit_passed(path, required_cases=required)


def _source_report_errors(paths: list[Path]) -> list[str]:
    return [f"{path.name}: expected a nonempty successful CI report"
            for path in paths if not junit_passed(path, allow_skips=True)]


def catalogs(repo_root: Path) -> tuple[list[str], list[str], set[str], dict[str, str]]:
    ts = Path(repo_root) / "docs/m1_spec/06_GUIDES/TEST_SET"
    catalog = json.loads((ts / "test-catalog.json").read_text(encoding="utf-8"))["tests"]
    gates = {e["test_id"]: e["primary_gate"] for e in json.loads((ts / "TEST_RELEASE_GATE_MAP.json").read_text(encoding="utf-8"))["entries"]}
    m23_catalog = [t for rel in ("docs/m2/test-catalog.m2.json", "docs/m3/test-catalog.m3.json")
                   for t in json.loads((Path(repo_root) / rel).read_text(encoding="utf-8"))["tests"]]
    m23_ids = {t["id"] for t in m23_catalog}
    gates.update({i: "G2" for i in m23_ids})
    ids = [t["id"] for t in catalog + m23_catalog]
    live_ids = [t["id"] for t in catalog if t.get("live_provider")]
    return ids, live_ids, m23_ids, gates


def candidate_ci_errors(directory: Path, commit: str, policy: Path, *, repo_root: Path | None = None) -> list[str]:
    paths = matrix_junit_paths(directory)
    errors = source_binding_errors(paths, commit, policy)
    if errors or repo_root is None:
        return errors
    errors = _source_report_errors(paths)
    ids, _, m23_ids, gates = catalogs(repo_root)
    outcomes = junit_outcomes(paths, [i for i in ids if gates[i] in SOURCE_GATES], m23_ids)
    errors.extend(f"blocking source test {i} (gate {gates[i]}) is {status}"
                  for i, status in outcomes.items() if status != "passed")
    return errors


def build_manifest(*, repo_root: Path, junit_paths: list[Path], dist_dir: Path, commit: str | None = None, candidate: bool = False,
                   policy_path: Path | None = None, release_policy: Path | None = None, now: datetime | None = None,
                   workflow_ci_junit: list[Path] | None = None) -> dict:
    ts = Path(repo_root) / "docs/m1_spec/06_GUIDES/TEST_SET"
    reqs = json.loads((ts / "requirements.json").read_text(encoding="utf-8"))["requirements"]
    ids, live_ids, m23_ids, gates = catalogs(repo_root)
    if commit is None:
        cp = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo_root), capture_output=True, text=True)
        commit = cp.stdout.strip() if cp.returncode == 0 and cp.stdout.strip() else "unknown"
    version = source_version(Path(repo_root))
    cand_block: dict | None = None
    bindings: list[dict] = []
    holds: list[str] = []
    used_junit = [Path(p) for p in junit_paths]
    deferred: set[str] = set()
    pol: dict = {}
    if candidate:
        pol_path = Path(policy_path) if policy_path else Path(repo_root) / POLICY_REL
        pol = json.loads(pol_path.read_text(encoding="utf-8"))
        fields = candidate_fields(commit=commit, package_sha256=_package_shas(dist_dir))
        cid = candidate_id(fields)
        cand_block = {**fields, "candidate_id": cid}
        bindings = assess_evidence(used_junit, fields, *load_release_policy(release_policy), now or _now(), repo_root=repo_root)
        action = str(pol.get("on_stale", "HOLD"))
        holds += [f"{action}: evidence {b['file']} is {b['status']}: {b['reason']}" for b in bindings if b["status"] != "accepted"]
        pkg_junit = [p for p, b in zip(used_junit, bindings) if b["status"] == "accepted" and b["scope"] == "package" and file_gate(p.name) == PACKAGE_GATE]
        live_junit = [p for p, b in zip(used_junit, bindings) if b["status"] == "accepted" and b["scope"] == "source" and file_gate(p.name) == "G3"]
        deferred_peers: set[str] = set()
        for report in live_junit:
            if report.name == "g3.xml" and (record := live_quota_record(report, commit, repo_root)):
                deferred_peers.update(record["peers"])
        deferred = {PROVIDER_CANARIES[peer][0] for peer in deferred_peers}
        if live_junit or workflow_ci_junit is not None:
            holds.extend(f"HOLD: {error}" for error in quota_stage_errors(live_junit, deferred_peers, require_all=True))
        if workflow_ci_junit is not None:
            holds += [f"HOLD: {p.name} must be stamped at {scope} scope"
                      for p, b in zip(used_junit, bindings) if b["status"] == "accepted"
                      and (scope := "package" if file_gate(p.name) == PACKAGE_GATE else "source") != b["scope"]]
        used_junit = [p for p, b in zip(used_junit, bindings) if b["status"] == "accepted"]
        if not pkg_junit:
            holds.append(f"HOLD: no current JUnit carries the package digests of the dist being released (gate {PACKAGE_GATE} evidence)")
    if candidate and workflow_ci_junit is not None:
        ci_reports = [p for p in workflow_ci_junit if p in used_junit]
        source_ids = [i for i in ids if gates[i] in SOURCE_GATES]
        pkg_ids = [i for i in ids if gates[i] == PACKAGE_GATE]
        outcomes = dict.fromkeys(ids, "missing")
        outcomes.update(junit_outcomes(ci_reports, source_ids, m23_ids))
        outcomes.update(junit_outcomes(live_junit, live_ids))
        outcomes.update(junit_outcomes(pkg_junit, pkg_ids))
        holds.extend(f"HOLD: {error}" for error in _source_report_errors(ci_reports))
        holds.extend(f"HOLD: {p.name} must contain both passing G4 matrix smoke tests for its cell"
                     for p in pkg_junit if p.name.startswith(G4_MATRIX_PREFIX) and not _g4_cell_passed(p))
    else:
        outcomes = junit_outcomes(used_junit, ids, m23_ids)
    if candidate and workflow_ci_junit is None:  # package-gate tests must match the released package digests
        pkg_out = junit_outcomes(pkg_junit, ids, m23_ids)
        outcomes = {i: (pkg_out[i] if gates[i] == PACKAGE_GATE else outcomes[i]) for i in ids}
        if deferred:
            # Only accepted G3 reports can supply live coverage when the manifest grants a deferral.
            outcomes.update(junit_outcomes(live_junit, live_ids))
    for case in deferred:
        if outcomes.get(case) == "missing":
            outcomes[case] = "quota_deferred"

    def satisfied(case: str) -> bool:
        return outcomes[case] in ("passed", "quota_deferred")

    blockers: list[str] = list(holds)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        blockers.append(f"commit is not a full git sha: {commit!r}")
    det = [i for i in ids if i not in live_ids and gates[i] != "G6"]
    suite = {"total": len(det), "passed": sum(outcomes[i] == "passed" for i in det),
             "failed": sum(outcomes[i] in ("failed", "error") for i in det), "skipped": sum(outcomes[i] == "skipped" for i in det),
             "not_verified": sum(outcomes[i] == "not_verified" for i in det),
             "missing": sum(outcomes[i] == "missing" for i in det), "junit_sha256": {Path(p).name: _sha(Path(p)) for p in junit_paths if Path(p).is_file()}}
    live = {i: outcomes[i] for i in live_ids}
    for i, st in live.items():
        if not satisfied(i):
            blockers.append(f"live canary {i} is {st}")
    blocking = {i for i in ids if gates[i] != "G6"}
    unverified = {i: outcomes[i] for i in ids if i in blocking and i not in live_ids and outcomes[i] != "passed"}
    for i, st in unverified.items():
        blockers.append(f"blocking test {i} (gate {gates[i]}) is {st}" + (" (not verified; an accepted skip is never a pass)" if st == "not_verified" else ""))
    uncovered, uncovered_p0 = [], []
    for r in reqs:
        linked = [t for t in r.get("tests") or [] if t in blocking]
        if not r.get("tests") or not all(satisfied(t) for t in linked):  # no linked tests at all = uncovered, never a crash
            uncovered.append(r["id"])
            if r["priority"] == "P0":
                uncovered_p0.append(r["id"])
    if uncovered_p0:
        blockers.append("uncovered P0 requirement(s): " + ", ".join(uncovered_p0))
    if set(uncovered) - set(uncovered_p0):
        blockers.append("uncovered requirement(s): " + ", ".join(sorted(set(uncovered) - set(uncovered_p0))))
    packages = []
    for p in sorted(Path(dist_dir).glob("*")):
        if p.suffix == ".whl" or p.name.endswith(".tar.gz"):
            packages.append({"file": p.name, "sha256": _sha(p), "bytes": p.stat().st_size})
            if f"-{version}" not in p.name:
                blockers.append(f"package {p.name} version differs from source version {version}")
    if not packages:
        blockers.append("no package artifacts found")
    if candidate:
        valid = set(pol["normalized_states"]["valid"])
        for g in [g["id"] for g in json.loads((Path(repo_root) / GATES_REL).read_text(encoding="utf-8"))["gates"] if g.get("blocking")]:
            gids = [i for i in ids if gates[i] == g]
            if gids and not all(satisfied(i) and "PASS" in valid for i in gids):
                blockers.append(f"HOLD: blocking gate {g} has no complete current PASS evidence bound to the candidate (every test of the gate must pass)")
    extra = {"candidate": cand_block, "evidence_bindings": bindings, "hold_reasons": [b for b in blockers if b.startswith(("HOLD", "REVERIFY"))]} if candidate else {}
    return {**extra, "schema_version": 1, "commit": commit, "version": version, "deterministic_suite": suite, "live_canaries": live, "unverified_blocking_tests": unverified,
            "packages": packages, "requirement_coverage": {"total": len(reqs), "covered": len(reqs) - len(uncovered),
                                                            "uncovered": sorted(uncovered), "uncovered_p0": sorted(uncovered_p0)},
            "blockers": blockers, "release_ready": not blockers}


def write_bundle(out: Path, manifest: dict, junit_paths: list[Path], dist_dir: Path) -> None:
    out = Path(out)
    (out / "junit").mkdir(parents=True, exist_ok=True)
    (out / "packages").mkdir(parents=True, exist_ok=True)
    (out / "evidence.json").write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    for p in junit_paths:
        if Path(p).is_file():
            shutil.copy2(p, out / "junit" / Path(p).name)
    for pkg in manifest["packages"]:
        shutil.copy2(Path(dist_dir) / pkg["file"], out / "packages" / pkg["file"])
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (out / "SHA256SUMS").write_bytes("".join(f"{_sha(out / f)}  {f}\n" for f in files).encode("utf-8"))


def verify_bundle(out: Path) -> list[str]:
    """Recompute every checksum; never rewrites SHA256SUMS. Returns error lines (empty = intact)."""
    out = Path(out)
    errs: list[str] = []
    sums = out / "SHA256SUMS"
    if not sums.is_file():
        return ["SHA256SUMS missing"]
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not m:
            errs.append(f"invalid SHA256SUMS line: {line!r}")
            continue
        listed[m.group(2)] = m.group(1)
    for f, h in listed.items():
        p = out / f
        if not p.is_file():
            errs.append(f"missing file: {f}")
        elif _sha(p) != h:
            errs.append(f"checksum mismatch: {f}")
    actual = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p.name != "SHA256SUMS"}
    errs += [f"file not covered by SHA256SUMS: {f}" for f in sorted(actual - set(listed))]
    ev = out / "evidence.json"
    if ev.is_file() and "evidence.json" in listed and _sha(ev) == listed["evidence.json"]:
        for pkg in json.loads(ev.read_text(encoding="utf-8")).get("packages", []):
            p = out / "packages" / pkg["file"]
            if p.is_file() and _sha(p) != pkg["sha256"]:
                errs.append(f"package hash differs from evidence.json: packages/{pkg['file']}")
    return errs


def verify_publish_bundle(bundle: Path, *, commit: str, verified_receipt: Path) -> list[str]:
    """Check the reports and packages supporting the G5 decision before upload planning."""
    if errors := verify_bundle(bundle):
        return errors
    manifest = json.loads((bundle / "evidence.json").read_text(encoding="utf-8"))
    if manifest.get("release_ready") is not True or manifest.get("commit") != commit:
        return ["G5 evidence is not release-ready for this commit"]
    if manifest.get("version") != source_version():
        return ["G5 evidence version differs from the source version"]
    expected = {package["file"] for package in manifest["packages"]}
    packages = bundle / "packages"
    actual = {path.name for path in packages.iterdir()} if packages.is_dir() else set()
    if not expected or actual != expected:
        return ["G5 evidence package inventory differs from the package directory"]
    g2 = {f"{name}.xml" for name in REPORT_NAMES}
    g3 = set(REQUIRED_RELEASE_ASSETS) - {RECEIPT_NAME}
    g4 = {"g4.xml", *(f"{G4_MATRIX_PREFIX}{os_name}-py{version}.xml" for os_name, version in CELLS)}
    paths = [bundle / "junit" / name for name in sorted(g2 | g3 | g4)]
    hashes = manifest["deterministic_suite"]["junit_sha256"]
    if errors := [f"G5 evidence missing report: {path.name}" for path in paths if not path.is_file()]:
        return errors
    if errors := [f"G5 report hash differs from evidence.json: {path.name}"
                  for path in paths if _sha(path) != hashes.get(path.name)]:
        return errors
    receipt = decode_receipt(verified_receipt.read_bytes())
    if receipt["head"] != commit or receipt["version"] != manifest["version"]:
        return ["Verified receipt does not match the G5 candidate"]
    for names, recorded in ((g2, receipt["candidate"]["reports"]), (g3, receipt["g3"])):
        if {name: hashes[name] for name in names} != recorded:
            return ["G5 report hashes differ from the verified receipt"]
    fields = candidate_fields(commit=commit, package_sha256=_package_shas(packages))
    bindings = assess_evidence(paths, fields, *load_release_policy(ROOT / RELEASE_POLICY_REL), _now(),
                               repo_root=ROOT)
    errors = [f"G5 report {entry['file']}: {entry['status']} ({entry['scope']}): {entry['reason']}"
              for entry in bindings if entry["status"] != "accepted"
              or entry["scope"] != ("package" if entry["file"] in g4 else "source")]
    if not errors:
        errors.extend(source_binding_errors([path for path in paths if path.name in g3], commit,
                                            ROOT / RELEASE_POLICY_REL, repo_root=ROOT))
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--junit", action="append", type=Path)
    ap.add_argument("--dist", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--candidate", action="store_true", help="bind to the cutover candidate identity and enforce freshness from the policy file")
    ap.add_argument("--policy-file", type=Path, default=None, help="gate evidence policy (default: the spec's gate-evidence-policy.json)")
    ap.add_argument("--gate", default=None, help="gate id (G0..G4) the stamped JUnit files belong to; evidence is accepted only for the gate its file name says")
    ap.add_argument("--release-policy", type=Path, default=None, help="repo-owned release policy with policy_ttl_seconds (required with --candidate)")
    ap.add_argument("--ci-junit-dir", type=Path, help="download directory for all candidate CI artifacts")
    ap.add_argument("--ci-run-url", help="URL of the validated candidate CI run")
    ap.add_argument("--g4-matrix-dir", type=Path, help="require a digest-bound G4 support matrix report for every cell")
    ap.add_argument("--verify-ci-junit", type=Path, help="verify all downloaded candidate CI reports and exit")
    ap.add_argument("--verify-source-catalog", action="store_true", help="also require passing source catalog coverage in --verify-ci-junit")
    ap.add_argument("--source-catalog-root", type=Path, help="candidate checkout for --verify-source-catalog (default: verifier checkout)")
    ap.add_argument("--verify-publish-bundle", type=Path, help="verify the G5 evidence and packages for --commit and exit")
    ap.add_argument("--verified-receipt", type=Path, help="receipt verified against the release for --verify-publish-bundle")
    ap.add_argument("--stamp-junit", type=Path, action="append", default=None,
                    help="bind this JUnit file to the candidate inputs (needs --commit; repeatable) and exit; a missing file is skipped with a warning")
    a = ap.parse_args(argv)
    if a.source_catalog_root is not None and not a.verify_source_catalog:
        ap.error("--source-catalog-root requires --verify-source-catalog")
    if a.verify_publish_bundle is not None:
        if not a.commit or not re.fullmatch(r"[0-9a-f]{40}", a.commit) or a.verified_receipt is None:
            ap.error("--verify-publish-bundle requires a full --commit SHA and --verified-receipt")
        try:
            errors = verify_publish_bundle(a.verify_publish_bundle, commit=a.commit, verified_receipt=a.verified_receipt)
        except (ValueError, OSError, ET.ParseError, KeyError, TypeError) as e:
            ap.error(str(e))
        for error in errors:
            print(error, file=sys.stderr)
        return 1 if errors else 0
    if a.verify_source_catalog and a.verify_ci_junit is None:
        ap.error("--verify-source-catalog requires --verify-ci-junit")
    if a.verify_ci_junit is not None:
        if not a.commit or not re.fullmatch(r"[0-9a-f]{40}", a.commit) or a.release_policy is None:
            ap.error("--verify-ci-junit requires a full --commit SHA and --release-policy")
        try:
            catalog_root = (a.source_catalog_root or ROOT) if a.verify_source_catalog else None
            errors = candidate_ci_errors(a.verify_ci_junit, a.commit, a.release_policy,
                                         repo_root=catalog_root)
        except (ValueError, OSError, ET.ParseError) as e:
            ap.error(str(e))
        for error in errors:
            print(error, file=sys.stderr)
        return 1 if errors else 0
    if a.stamp_junit is not None:
        if not a.commit or not a.gate:
            ap.error("--stamp-junit requires --commit and --gate")
        for f in a.stamp_junit:
            if not f.is_file():
                print(f"::warning::{f} was not produced; it cannot become evidence (the gate will HOLD)", file=sys.stderr)
                continue
            stamp_junit(f, commit=a.commit, gate=a.gate, dist_dir=a.dist, policy_path=a.policy_file)
        return 0
    if not (a.junit and a.dist and a.out):
        ap.error("--junit, --dist and --out are required")
    if a.candidate and a.release_policy is None:
        ap.error("--candidate requires --release-policy")
    if a.ci_junit_dir is not None or a.ci_run_url is not None:
        if not (a.candidate and a.ci_junit_dir and a.ci_run_url):
            ap.error("--ci-junit-dir and --ci-run-url must be used together with --candidate")
        a.junit.extend(matrix_junit_paths(a.ci_junit_dir))
    if a.g4_matrix_dir is not None:
        if a.ci_junit_dir is None:
            ap.error("--g4-matrix-dir requires --ci-junit-dir")
        a.junit.extend(a.g4_matrix_dir / f"{G4_MATRIX_PREFIX}{os_name}-py{version}.xml" for os_name, version in CELLS)
    try:
        m = build_manifest(repo_root=ROOT, junit_paths=a.junit, dist_dir=a.dist, commit=a.commit, candidate=a.candidate, policy_path=a.policy_file,
                           release_policy=a.release_policy,
                           workflow_ci_junit=matrix_junit_paths(a.ci_junit_dir) if a.g4_matrix_dir is not None else None)
    except ValueError as e:
        ap.error(str(e))
    if a.ci_run_url:
        m["ci_run_url"] = a.ci_run_url
    write_bundle(a.out, m, a.junit, a.dist)
    print(json.dumps({"release_ready": m["release_ready"], "blockers": m["blockers"]}, indent=2))
    return 0 if m["release_ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
