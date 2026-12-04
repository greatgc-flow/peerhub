"""Exercise the local release flow without GitHub or live providers."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from contextlib import closing, nullcontext
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.communication.harness.pkg_env import add_required_release_cases
from tools import ci_platform, live_gate, release_evidence, release_flow
from tools.release_ci import REPORT_PATTERN, REQUIRED_JOBS, candidate_runs_endpoint, matrix_junit_paths
from tools.release_evidence import RELEASE_POLICY_REL, stamp_junit

pytestmark = [pytest.mark.package, pytest.mark.release]
VERSION = "0.30.4"
TAG = f"v{VERSION}"
SHA = "a" * 40
OTHER_SHA = "b" * 40
REPO = "owner/peerhub"
RUN_ID = 42
RELEASE_ID = 217
RUN_URL = f"https://github.com/{REPO}/actions/runs/{RUN_ID}"
FETCH_MAIN = ("git", "fetch", "origin", "+refs/heads/main:refs/remotes/origin/main", "--tags")
NOW = datetime(2026, 11, 21, 4, 5, 6, 500, tzinfo=timezone.utc)
JSON_NAME = f"{NOW.date()}-{TAG}.json"
NAMES = (*release_flow.JUNIT_NAMES, JSON_NAME)
CELL = next(name for name in sorted(REQUIRED_JOBS) if name.startswith("candidate-shard ("))
PUBLISH = f"gh release edit {TAG} --draft=false"
NOTES = b"### Added\n\n- Candidate note.\n"


def test_g3_rejects_rehashed_invented_pool(monkeypatch):
    snapshot = live_gate.quota_snapshot(SHA, NOW.timestamp(), {"ag": {"invented"}}, [quota_pool("ag", "invented")])
    raw = json.dumps(snapshot)
    monkeypatch.setattr(release_evidence, "_bound_props", lambda _: {
        "live_quota_snapshot": raw, "live_quota_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        "source_revision": SHA, "stamped_at": NOW.isoformat(),
    })
    monkeypatch.setattr(release_evidence, "junit_outcomes",
                        lambda *_: {"LIVE-AG-001": "missing", "LIVE-CC-001": "passed", "LIVE-CX-001": "passed"})
    with pytest.raises(ValueError, match="candidate pool mapping"):
        release_evidence.live_quota_waivers(Path("g3.xml"), SHA)


def test_g3_candidate_pool_mapping_works_in_publish_python():
    from peerhub.extensions.adapters import profiles

    # Hosted G5 installs Python without installing the PeerHub package or its dependencies.
    script = ("import json; from tools.release_evidence import ROOT, candidate_quota_pools; "
              "print(json.dumps({k: sorted(v) for k, v in candidate_quota_pools(ROOT).items()}))")
    result = subprocess.run([sys.executable, "-S", "-c", script], cwd=release_flow.ROOT,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    layer = [("packaged", profiles.packaged_profile_layer())]
    registry = profiles.model_pools_from_layers(layer)
    expected = {}
    for profile in profiles.list_profiles_from_layers(layer, include_pool_source=True):
        peer = profile["profile"].partition(".")[0]
        if peer == "ag":
            refs, _ = profiles.profile_pool_mapping(profile["fields"], registry)
            expected.setdefault(peer, set()).update(refs)
    assert json.loads(result.stdout) == {peer: sorted(pools) for peer, pools in expected.items()}


def test_g3_rejects_caller_snapshot(monkeypatch, capsys):
    monkeypatch.setattr(live_gate, "run_stages", lambda *_: pytest.fail("caller supplied quota reached the gate"))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda _: "fake")
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **_: SHA if "rev-parse" in cmd else "")
    with pytest.raises(SystemExit):
        live_gate.main(["--yes", "--checkpoint", "checkpoint.json", "--quota-snapshot", '{"head":"forged"}'])
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.parametrize("defect", ["positive_child", "foreign_account", "foreign_subject", "newer_unknown", "disabled_only"])
def test_g3_requires_own_current_account_zero(defect):
    rows = [quota_pool("ag", "G-7D", subject_ref="ag", resource_pool_ref="quota:ag:G-7D", kind="quota",
                      state="MEASURED", payload={"remaining_fraction": 0, "resets_at": NOW.timestamp() + 900})]
    if defect == "positive_child":
        rows[0]["payload"]["remaining_fraction"] = 0.25
        rows[0]["left_pct"] = 25
        rows[0]["health"]["state"] = "blocked"
    elif defect == "foreign_account":
        rows[0]["resource_pool_ref"] = "quota:ag:other:G-7D"
    elif defect == "foreign_subject":
        rows[0]["subject_ref"] = "agy"
    elif defect == "newer_unknown":
        rows.append(dict(rows[0], state="UNKNOWN", age_seconds=30, capture_seq=2, payload={}))
    else:
        rows[0].update(state="ABSENT", provider_disabled=True, health={"state": "n/a"},
                       payload={"reason": "disabled by provider", "quota_capture_id": "a" * 32})
    assert live_gate.quota_snapshot(SHA, NOW.timestamp(), {"ag": {"G-7D"}}, rows) is None


def test_g3_defers_all_spending_nodes():
    snapshot = {"peers": {"ag": []}}
    for stage, suffix in (("g3.xml", "test_live_ag_001_agy_discovery_and_minimal_canary"),
                          ("g3-slow.xml", "test_live_007_provider_quota_live_persists_measured_evidence[ag]"),
                          ("g3-e2e.xml", "test_live_008_public_ask_live_returns_a_durable_response[ag]")):
        args = live_gate.canary_deselections(snapshot, stage)
        assert len(args) == 2 and args[0] == "--deselect" and args[1].endswith(f"::{suffix}")


@pytest.mark.parametrize("custom_dir", [False, True])
@pytest.mark.parametrize("deferred", ["ag", "cc", "ag,cc,cx"])
def test_g3_isolation_ignores_deferred_record(monkeypatch, custom_dir, deferred):
    from tests.communication.live import live_support

    path = SimpleNamespace(exists=lambda: True, read_text=lambda **_: json.dumps({"providers": {
        "ag": {"canary": {"project_tree_changed": ["stale"]}, "discovery": {}},
        "cc": {"canary": {"project_tree_changed": ["cc-write"]}},
        "cx": {"canary": {"project_tree_changed": []}},
    }}))
    monkeypatch.setenv("PEERHUB_LIVE_DEFERRED_PROVIDERS", deferred)
    monkeypatch.delenv("PEERHUB_LIVE_EVIDENCE_DIR", raising=False)
    if custom_dir:
        monkeypatch.setenv("PEERHUB_LIVE_EVIDENCE_DIR", "gate-evidence")
    providers = live_support.load_evidence(path)["providers"]
    assert ("canary" not in providers["ag"]) is (custom_dir and "ag" in deferred.split(","))
    assert providers["cc"]["canary"]["project_tree_changed"] == ["cc-write"]
    assert "canary" in providers["cx"]


@pytest.mark.parametrize(("new_peer", "new_pools", "remaining"), [
    ("ag", ("G-7D",), 0), ("ag", ("A-7D",), 0), ("ag", ("G-7D", "3P-7D"), 0),
    ("agy", ("G-7D",), 0), ("agy", ("G-7D", "3P-7D"), 0.2),
])
def test_g3_uses_latest_complete_store_capture(monkeypatch, new_peer, new_pools, remaining):
    from peerhub.cli import store_select
    from peerhub.extensions import diag_quota, observation, quota_capture
    from peerhub.extensions.diag import ReadonlyDiag
    from peerhub.extensions.observation_model import EvidenceState, effective_us

    uri = "file:g3-capture-test?mode=memory&cache=shared"

    def connect(_=""):
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    pools = ("G-7D", "3P-7D")
    pending = pools
    left = 0

    def poll(**_):
        # Two separate captures in the same second must stay separate.
        at = int(NOW.timestamp()) - 60
        return [SimpleNamespace(evidence=SimpleNamespace(
            state=EvidenceState.MEASURED, value=SimpleNamespace(quota_pool_scope=pool, remaining_fraction=left,
                                                    window_started_at=at - 100, resets_at=at + 900),
            evidence_ref="probe:ag:usage", source_tag="agy_cli_usage", observed_at=at, captured_at=at),
            extra={}) for pool in pending]

    with closing(connect()) as db:
        db.executescript(observation._DDL)  # pyright: ignore[reportPrivateUsage]
        for sql in observation._TRIGGERS:  # pyright: ignore[reportPrivateUsage]
            db.execute(sql)

        def persist(row):
            db.execute(
                "INSERT INTO observations (observation_id,subject_ref,resource_pool_ref,kind,source,state,"
                "payload_json,observed_at,captured_at,effective_at_us) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (row.observation_id, row.subject_ref, row.resource_pool_ref, row.kind, row.source, row.state.value,
                 json.dumps(row.payload), row.observed_at, row.captured_at, effective_us(row)),
            )

        def register(pool):
            db.execute("INSERT INTO resource_pools SELECT ?, ?, ?, '{}' "
                       "WHERE NOT EXISTS (SELECT 1 FROM resource_pools WHERE resource_pool_id = ?)",
                       (pool.resource_pool_id, pool.provider, pool.kind, pool.resource_pool_id))

        store = SimpleNamespace(read_tx=lambda: nullcontext(db), persist=persist, register_resource_pool=register)
        monkeypatch.setattr(quota_capture, "ObservationStore", lambda *_, **__: store)
        monkeypatch.setattr(store_select, "select_store", lambda *_, **__: SimpleNamespace(path=__file__))
        monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda _: ReadonlyDiag(
            ":memory:", connection_factory=connect).render(["resource_pools", "observations"], NOW.timestamp()))
        monkeypatch.setattr(live_gate, "candidate_quota_pools", lambda _: {"ag": set(pools)})

        def refresh(peer):
            return quota_capture.refresh_quota(__file__, [peer], pollers={"ag": poll}, version_checker=lambda _: None)

        first = refresh("ag")
        assert live_gate.read_live_quota(live_gate.ROOT, SHA) is not None
        pending = new_pools
        left = remaining
        second = refresh(new_peer)
        latest = live_gate.read_live_quota(live_gate.ROOT, SHA)
        assert (latest is not None) is (new_peer == "ag" and pending == pools)
        first_ids, second_ids = [
            {row["payload"]["quota_capture_id"] for row in report["observations"]} for report in (first, second)
        ]
        assert len(first_ids) == len(second_ids) == 1 and first_ids != second_ids
        if latest:
            assert {pool["quota_capture_id"] for pool in latest["peers"]["ag"]} == second_ids


@pytest.mark.parametrize("legacy", [False, True])
def test_g3_selects_newest_pool_row(legacy):
    latest = quota_pool("ag", "G-7D", capture_seq=2)
    if legacy:
        latest["payload"].pop("quota_capture_id")
    prior = dict(latest, capture_seq=1, state="UNKNOWN")
    snapshot = live_gate.quota_snapshot(SHA, NOW.timestamp(), {"ag": {"G-7D"}}, [latest, prior])
    assert (snapshot is not None) is (not legacy)


def quota_pool(peer, pool, **overrides):
    payload = overrides.pop("payload", {"remaining_fraction": 0, "resets_at": NOW.timestamp() + 900})
    return {"peer": peer, "pool": pool, "effective_left_pct": 0, "left_pct": 0, "stale": False,
            "age_seconds": 60, "ttl_seconds": 3600, "resets_in_seconds": 900,
            "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}", "kind": "quota", "state": "MEASURED",
            "source": "agy_cli_usage",
            "observed_at": (NOW - timedelta(seconds=60)).isoformat(),
            "captured_at": (NOW - timedelta(seconds=60)).isoformat(), "capture_seq": 1,
            "payload": {"quota_capture_id": "a" * 32, **payload},
            "health": {"state": "out", "effective_reset_in_seconds": 900}, **overrides}


def attest_quota(snapshot):
    return {**snapshot, "owner_attestation": {
        "owner_ack_ag_exhausted": True,
        "quota_capture_id": snapshot["peers"]["ag"][0]["quota_capture_id"],
        "attested_at": NOW.timestamp(),
    }}


def candidate_quota_snapshot(*, ttl=3600, disabled=False):
    mapped = release_evidence.candidate_quota_pools(release_flow.ROOT)["ag"]
    rows = [quota_pool("ag", pool, ttl_seconds=ttl) for pool in sorted(mapped)]
    if disabled:
        rows[0].update(state="ABSENT", payload={"reason": "disabled by provider", "quota_capture_id": "a" * 32})
    return attest_quota(live_gate.quota_snapshot(SHA, NOW.timestamp(), {"ag": mapped}, rows))


def add_g3_junit_case(suite, node):
    module, _, name = node.partition("::")
    if not name:
        return ET.SubElement(suite, "testcase", name=module)
    return ET.SubElement(suite, "testcase", classname=module.removesuffix(".py").replace("/", "."), name=name)


@pytest.mark.parametrize("change", ["fresh", "disabled", "absent", "omitted", "ambiguous_disabled", "stale", "partial", "unknown",
                                     "unknown_disabled", "failed_probe", "statusline", "missing_source",
                                     "reset", "normal"])
def test_release_live_quota_fallback(change, capsys):
    """R-release-live-quota-fallback."""
    mapped = {"ag": {"G-7D", "3P-7D"}, "cc": {"C-7D"}, "cx": {"X-7D"}}
    rows = [quota_pool("ag", "G-7D"), quota_pool("ag", "3P-7D")]
    if change == "stale":
        rows[1]["state"] = "STALE"
    elif change == "partial":
        rows.pop()
    elif change in ("unknown", "unknown_disabled"):
        rows[1]["state"] = "UNKNOWN"
        if change == "unknown_disabled":
            rows[1]["payload"] = {"quota_capture_id": "a" * 32, "reason": "disabled by provider"}
    elif change == "absent":
        rows[1].update(state="ABSENT", payload={"quota_capture_id": "a" * 32})
    elif change == "reset":
        rows[1]["payload"]["resets_at"] = NOW.timestamp()
    elif change == "normal":
        rows[1]["payload"]["remaining_fraction"] = 0.02
    elif change in ("disabled", "omitted", "ambiguous_disabled"):
        mapped["ag"].add("G-5H")
        reason = {"disabled": "disabled by provider: provider disabled this window",
                  "omitted": "not reported by provider", "ambiguous_disabled": "disabled by provider?"}[change]
        rows.append(quota_pool("ag", "G-5H", state="ABSENT", payload={"reason": reason}))
    elif change == "statusline":
        rows[1]["source"] = "agy_statusline"  # Can report zero even after a failed /usage run.
    elif change == "missing_source":
        rows[1].pop("source")

    failures = {"ag": 30} if change == "failed_probe" else {"ag": 120}
    snapshot = live_gate.quota_snapshot(SHA, NOW.timestamp(), mapped, rows, unscoped_failures=failures)
    if change not in ("fresh", "disabled"):
        assert snapshot is None
        assert live_gate.canary_deselections(snapshot) == []
        return
    assert live_gate.canary_deselections(snapshot) == [
        "--deselect", "tests/communication/live/test_live_canary.py::test_live_ag_001_agy_discovery_and_minimal_canary"]
    assert snapshot["head"] == SHA
    assert snapshot["mapped_pools"] == {"ag": sorted(mapped["ag"])}
    pools = {row["pool"]: row for row in snapshot["peers"]["ag"]}
    assert pools["G-7D"] == {
        "pool": "G-7D", "state": "exhausted", "remaining_fraction": 0, "source_observed_at": NOW.timestamp() - 60,
        "subject_ref": "ag", "resource_pool_ref": "quota:ag:G-7D", "source": "agy_cli_usage",
        "quota_capture_id": "a" * 32,
        "expires_at": NOW.timestamp() - 60 + 3600, "resets_at": NOW.timestamp() + 900}
    if change == "disabled":
        assert pools["G-5H"] == {
            "pool": "G-5H", "state": "disabled", "remaining_fraction": None, "source_observed_at": NOW.timestamp() - 60,
            "subject_ref": "ag", "resource_pool_ref": "quota:ag:G-5H", "provider_disabled": True, "source": "agy_cli_usage",
            "quota_capture_id": "a" * 32,
            "expires_at": NOW.timestamp() - 60 + 3600, "resets_at": None}
    live_gate.quota_notice(snapshot)
    output = capsys.readouterr().out
    assert "G3 skipped test_live_ag_001_agy_discovery_and_minimal_canary" in output
    assert "Rerun this case after the reset at 2026-11-21T04:20:06.000500+00:00" in output


def test_release_live_quota_snapshot_verification(monkeypatch):
    snapshot = candidate_quota_snapshot()
    suite = ET.Element("testsuite")
    for node in sorted(release_evidence.g3_case_nodes("g3.xml", {"ag"}, selected=True)):
        add_g3_junit_case(suite, node)
    tree = ET.ElementTree(suite)
    report = Path("g3.xml")
    original_write = ET.ElementTree.write
    output = BytesIO()
    monkeypatch.setattr(ET, "parse", lambda path: tree)
    monkeypatch.setattr(ET.ElementTree, "write", lambda self, path, **kw: original_write(self, output, **kw))
    stamp_junit(report, commit=SHA, gate="G3", at=NOW, quota_snapshot=snapshot)
    stamped = ET.fromstring(output.getvalue())
    tree = ET.ElementTree(stamped)
    assert release_evidence.live_quota_waivers(report, SHA) == {"LIVE-AG-001"}
    monkeypatch.setattr(Path, "is_file", lambda path: path == report)
    policy = release_flow.ROOT / RELEASE_POLICY_REL
    monkeypatch.setattr(release_evidence, "_now", lambda: NOW)
    assert release_evidence.source_binding_errors([report], SHA, policy) == [
        "g3-e2e.xml: missing stage report for quota deferral",
        "g3-slow.xml: missing stage report for quota deferral",
    ]
    with pytest.raises(ValueError, match="different HEAD"):
        release_evidence.live_quota_waivers(report, OTHER_SHA)
    cx = stamped.findall("testcase")[1]
    stamped.remove(cx)
    with pytest.raises(ValueError, match="exact stage node IDs"):
        release_evidence.live_quota_waivers(report, SHA)
    stamped.append(cx)
    prop = stamped.find("properties/property[@name='candidate.live_quota_snapshot']")
    assert prop is not None
    prop.set("value", prop.attrib["value"].replace("G-7D", "other"))
    with pytest.raises(ValueError, match="SHA-256"):
        release_evidence.live_quota_waivers(report, SHA)
    errors = release_evidence.source_binding_errors([report], SHA, policy)
    assert len(errors) == 1 and "quota snapshot SHA-256 mismatch" in errors[0]


@pytest.mark.parametrize(("change", "message"), [
    ("stale", "fresh"), ("expired", "before reset"), ("cc", "only ag"), ("custom", "only ag"),
    ("g4.xml", "belongs in g3.xml"), ("g3-slow.xml", "belongs in g3.xml"),
    ("missing_pool", "mapped pools"), ("invalid_disabled", "disabled"), ("mixed_capture", "one complete capture"),
    ("statusline", "successful ag /usage probe"),
])
def test_release_live_quota_rejects_invalid_snapshot(monkeypatch, change, message):
    snapshot = candidate_quota_snapshot(ttl=120, disabled=change == "invalid_disabled")
    stamped = NOW
    if change == "stale":
        stamped += timedelta(seconds=60)
    elif change == "expired":
        stamped += timedelta(seconds=10)
        snapshot["peers"]["ag"][0]["resets_at"] = stamped.timestamp()
    elif change in ("cc", "custom"):
        snapshot["peers"][change] = snapshot["peers"].pop("ag")
    elif change == "missing_pool":
        snapshot["peers"]["ag"].pop()
    elif change == "invalid_disabled":
        snapshot["peers"]["ag"][0]["remaining_fraction"] = 0.07
    elif change == "mixed_capture":
        snapshot["peers"]["ag"][0]["quota_capture_id"] = "b" * 32
    elif change == "statusline":
        snapshot["peers"]["ag"][0]["source"] = "agy_statusline"
    raw = json.dumps(snapshot)
    props = {"live_quota_snapshot": raw, "live_quota_sha256": hashlib.sha256(raw.encode()).hexdigest(),
             "source_revision": SHA, "stamped_at": stamped.isoformat()}
    monkeypatch.setattr(release_evidence, "_bound_props", lambda _: props)
    monkeypatch.setattr(release_evidence, "junit_outcomes",
                        lambda *_: {"LIVE-AG-001": "missing", "LIVE-CC-001": "passed", "LIVE-CX-001": "passed"})
    with pytest.raises(ValueError, match=message):
        release_evidence.live_quota_waivers(Path(change if change.endswith(".xml") else "g3.xml"), SHA)


@pytest.mark.parametrize("sample", ["current", "prior", "alias", "alias_failure", "registered", "registered_failure",
                                   "alias_of_canonical_failure", "alias_zero_newer_unknown", "disabled", "omitted"])
def test_release_live_quota_reads_current_subject(monkeypatch, sample):
    from peerhub.cli import store_select
    from peerhub.extensions import diag_quota
    from peerhub.extensions.diag import DiagnosticReport, Section
    from peerhub.extensions.diag_read_model import plan_pools
    from peerhub.extensions.observation_model import DISABLED_REASON, NOT_REPORTED_REASON

    subject = {"alias": "agy", "registered": "custom-ag"}.get(sample.removesuffix("_failure"), "ag")
    observed_at = (NOW - timedelta(seconds=60)).isoformat()
    measured = {"kind": "quota", "subject_ref": subject, "resource_pool_ref": "quota:ag:G-7D",
                "source": "agy_cli_usage",
                "state": "MEASURED", "observed_at": observed_at, "capture_seq": 1, "age_seconds": 60, "ttl_seconds": 300,
                "payload": {"quota_capture_id": "a" * 32, "remaining_fraction": 0, "resets_at": NOW.timestamp() + 900}}
    priors = [measured] if sample == "prior" else []
    items = [dict(measured, state="UNKNOWN", payload={})] if priors else [measured]
    if sample == "alias_zero_newer_unknown":
        items = [dict(measured, subject_ref="agy"), dict(measured, state="UNKNOWN", age_seconds=30, payload={})]
    if sample.endswith("_failure"):
        failed_subject = "agy" if sample == "alias_of_canonical_failure" else subject
        items += [{"kind": "quota", "subject_ref": failed_subject, "state": "ERROR", "age_seconds": 30}]
    mapped = ["quota:ag:G-7D"]
    if sample in ("disabled", "omitted"):
        mapped.append("quota:ag:G-5H")
        reason = DISABLED_REASON if sample == "disabled" else NOT_REPORTED_REASON
        items.append(dict(measured, state="ABSENT", stored_state="ABSENT", resource_pool_ref=mapped[-1],
                          payload={"reason": reason, "quota_capture_id": "a" * 32}))
    report = DiagnosticReport("OK", NOW.timestamp(), {}, {
        "observations": Section("observations", "OK", {"items": items, "conclusive_priors": priors})})
    workspace = live_gate.ROOT
    selected = str(workspace / "selected-quota.db")

    def select(path, *, cwd):
        assert path == store_select.DEFAULT_DB_PATH and cwd == workspace
        return SimpleNamespace(path=selected)

    def read(path):
        assert path == selected
        return report

    monkeypatch.setattr(store_select, "select_store", select)
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", read)
    monkeypatch.setattr(live_gate, "candidate_quota_pools", lambda _: {"ag": {ref.split(":")[2] for ref in mapped}})
    snapshot = live_gate.read_live_quota(workspace, SHA)
    if sample in ("current", "disabled"):
        assert set(snapshot["peers"]) == {"ag"}
    else:
        assert snapshot is None
    if priors:
        assert plan_pools(report)[0][1]["effective_left_pct"] == 0
        assert plan_pools(report, current_only=True)[0][1]["effective_left_pct"] is None


@pytest.mark.parametrize("peer", ["cc", "cx", "custom"])
def test_g3_keeps_non_ag_tests_selected_with_exhausted_capture(peer):
    row = quota_pool(peer, "P-7D")
    row["payload"]["claude_login_binding"] = "b" * 64
    snapshot = live_gate.quota_snapshot(SHA, NOW.timestamp(), {peer: {"P-7D"}}, [row])
    assert snapshot is None
    for report in release_evidence.G3_NODES:
        assert live_gate.canary_deselections(snapshot, report) == []


@pytest.mark.parametrize("source_age", [270, 300])
def test_g3_quota_ttl_uses_source_time(quota_artifacts, source_age):
    root, _, junit = quota_artifacts
    observed_at = NOW - timedelta(seconds=source_age)
    pools = release_evidence.candidate_quota_pools(live_gate.ROOT)["ag"]
    rows = [quota_pool("ag", pool, observed_at=observed_at.isoformat()) for pool in pools]
    snapshot = live_gate.quota_snapshot(SHA, NOW.timestamp(), {"ag": pools}, rows)
    if source_age == 300:
        assert snapshot is None
        return
    assert {pool["source_observed_at"] for pool in snapshot["peers"]["ag"]} == {observed_at.timestamp()}
    report = root / "g3.xml"
    junit(report, release_evidence.g3_case_nodes(report.name, {"ag"}, selected=True))
    stamp_junit(report, commit=SHA, gate="G3", at=NOW + timedelta(seconds=30), quota_snapshot=attest_quota(snapshot))
    with pytest.raises(ValueError, match="fresh|candidate quota TTL"):
        release_evidence.live_quota_record(report, SHA)


def test_release_live_quota_snapshot_documents_integrity():
    requirements = (release_flow.ROOT / "docs/requirements.md").read_text(encoding="utf-8")
    row = next(line for line in requirements.splitlines() if line.startswith("| R-release-live-quota-fallback |"))
    assert "does not authenticate its origin" in row


def test_g3_documents_which_nodes_and_capture_are_deferred():
    root = release_flow.ROOT
    contributing, requirements, changelog = [
        (root / path).read_text(encoding="utf-8") for path in
        ("CONTRIBUTING.md", "docs/requirements.md", "CHANGELOG.md")
    ]
    for document in (contributing, requirements, changelog):
        assert "successful ag" in " ".join(document.split())
        assert "`--owner-ack-ag-exhausted`" in document
    assert "Slow and e2e deselections inherit the runtime snapshot." in " ".join(requirements.split())


@pytest.mark.parametrize(("stage", "_label", "report"), live_gate.STAGES)
def test_g3_node_inventory_matches_pytest_collection(stage, _label, report):
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
         "-m", live_gate.STAGE_SELECTIONS[stage], "tests/communication/live"],
        cwd=release_flow.ROOT, capture_output=True, text=True, check=True,
    )
    nodes = {line for line in collected.stdout.splitlines() if line.startswith("tests/communication/live/")}
    assert nodes == release_evidence.g3_case_nodes(report, set(), selected=True)


@pytest.fixture
def quota_artifacts(monkeypatch):
    """Exercise release artifacts in memory while keeping real JUnit and manifest processing."""
    root = Path("quota-test-artifacts")
    files = {}
    exists, is_file = Path.exists, Path.is_file
    read_bytes, read_text, glob, stat = Path.read_bytes, Path.read_text, Path.glob, Path.stat
    parse, write = ET.parse, ET.ElementTree.write

    def in_test(path):
        return path.is_relative_to(root)

    monkeypatch.setattr(Path, "mkdir", lambda path, **_: None if in_test(path) else pytest.fail(f"unexpected mkdir: {path}"))
    monkeypatch.setattr(Path, "exists", lambda path: path in files if in_test(path) else exists(path))
    monkeypatch.setattr(Path, "is_file", lambda path: path in files if in_test(path) else is_file(path))
    monkeypatch.setattr(Path, "read_bytes", lambda path: files[path] if in_test(path) else read_bytes(path))
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: files[path].decode() if in_test(path) else read_text(path, **kw))
    monkeypatch.setattr(Path, "glob", lambda path, pattern: (p for p in files if p.parent == path and p.match(pattern))
                        if in_test(path) else glob(path, pattern))
    monkeypatch.setattr(Path, "stat", lambda path, **kw: SimpleNamespace(st_size=len(files[path]))
                        if in_test(path) else stat(path, **kw))
    monkeypatch.setattr(Path, "unlink", lambda path, **_: files.pop(path, None) if in_test(path)
                        else pytest.fail(f"unexpected unlink: {path}"))
    monkeypatch.setattr(ET, "parse", lambda source: parse(BytesIO(files[source])) if in_test(source) else parse(source))

    def write_xml(tree, target, **options):
        stream = BytesIO()
        write(tree, stream, **options)
        files[target] = stream.getvalue()

    def junit(path, names):
        suite = ET.Element("testsuite")
        for name in names:
            add_g3_junit_case(suite, name)
        write_xml(ET.ElementTree(suite), path, encoding="utf-8")

    monkeypatch.setattr(ET.ElementTree, "write", write_xml)
    monkeypatch.setattr(live_gate, "write_json", lambda path, data: files.__setitem__(path, json.dumps(data).encode()))
    monkeypatch.setattr(release_evidence, "_now", lambda: NOW)
    return root, files, junit


def test_release_live_quota_cli_requires_checkpoint(monkeypatch, capsys):
    monkeypatch.setattr(live_gate, "run_stages", lambda *_: pytest.fail("launched without a checkpoint"))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda _: "fake-cli")
    monkeypatch.setattr(live_gate.subprocess, "check_output",
                        lambda cmd, **_: SHA if "rev-parse" in cmd else "")
    with pytest.raises(SystemExit) as exc:
        live_gate.main(["--yes", "--owner-ack-ag-exhausted"])
    assert exc.value.code == 2
    assert "--owner-ack-ag-exhausted requires --checkpoint" in capsys.readouterr().err


@pytest.mark.parametrize("entrypoint", ["resume", "publish"])
@pytest.mark.parametrize("mode", ["full", "deferred", "stripped", "ttl_measured", "ttl_disabled", "inside_ttl",
                                  "ack_missing", "ack_false", "ack_capture", "ack_missing_time", "ack_future"])
def test_g3_rejects_stripped_quota_waiver(monkeypatch, quota_artifacts, entrypoint, mode):
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS

    bundle, files, junit = quota_artifacts
    reports = bundle / "junit"
    g3 = set(release_flow.JUNIT_NAMES)
    deferred = {"ag"} if mode != "full" else set()
    snapshot = candidate_quota_snapshot(disabled=mode == "ttl_disabled") if deferred else None
    if mode in ("ttl_measured", "ttl_disabled", "inside_ttl"):
        age = QUOTA_TTL_SECONDS - int(mode == "inside_ttl")
        snapshot["peers"]["ag"][0]["source_observed_at"] = NOW.timestamp() - age
        snapshot["peers"]["ag"][0]["expires_at"] = NOW.timestamp() + 3600
    if mode.startswith("ack_"):
        attestation = snapshot["owner_attestation"]
        if mode == "ack_missing":
            del snapshot["owner_attestation"]
        elif mode == "ack_false":
            attestation["owner_ack_ag_exhausted"] = False
        elif mode == "ack_capture":
            attestation["quota_capture_id"] = "b" * 32
        elif mode == "ack_missing_time":
            del attestation["attested_at"]
        elif mode == "ack_future":
            attestation["attested_at"] += 1
    error = ("exact stage node IDs" if mode == "stripped" else "candidate quota TTL"
             if mode.startswith("ttl_") else "owner attestation" if mode.startswith("ack_") else None)
    for name in g3:
        path = reports / name
        junit(path, release_evidence.g3_case_nodes(name, deferred, selected=True))
        stamp_junit(path, commit=SHA, gate="G3", quota_snapshot=snapshot if name == "g3.xml" else None)
    if mode == "stripped":
        path = reports / "g3.xml"
        tree = ET.parse(path)
        properties = tree.getroot().find("properties")
        removed = [prop for prop in properties if prop.get("name") in {
            "candidate.live_quota_snapshot", "candidate.live_quota_sha256"}]
        assert len(removed) == 2
        for prop in removed:
            properties.remove(prop)
        tree.write(path, encoding="utf-8")

    g3_hashes = {name: live_gate.file_digest(reports / name) for name in g3}
    policy = release_flow.ROOT / RELEASE_POLICY_REL
    if entrypoint == "resume":
        evidence = bundle / JSON_NAME
        files[evidence] = b"{}"
        checkpoint = bundle / "checkpoint.json"
        hashes = g3_hashes | {JSON_NAME: live_gate.file_digest(evidence)}
        live_gate.write_checkpoint(checkpoint, SHA, hashes)
        if error:
            with pytest.raises(ValueError, match=error):
                live_gate.checkpoint_evidence(checkpoint, reports, bundle, SHA, VERSION, policy)
        else:
            assert live_gate.checkpoint_evidence(checkpoint, reports, bundle, SHA, VERSION, policy) == hashes
    else:
        packages = bundle / "packages"
        wheel = packages / f"peerhub-{VERSION}-py3-none-any.whl"
        files[wheel] = b"package"
        g2 = {f"{name}.xml" for name in release_evidence.REPORT_NAMES}
        g4 = {"g4.xml", *(f"{release_evidence.G4_MATRIX_PREFIX}{os}-py{version}.xml"
                          for os, version in release_evidence.CELLS)}
        for name in g2 | g4:
            path = reports / name
            junit(path, ["test_passed"])
            stamp_junit(path, commit=SHA, gate="G2" if name in g2 else "G4",
                        dist_dir=packages if name in g4 else None)
        hashes = g3_hashes | {name: live_gate.file_digest(reports / name) for name in g2 | g4}
        manifest = {"release_ready": True, "commit": SHA, "version": VERSION,
                    "packages": [{"file": wheel.name, "sha256": live_gate.file_digest(wheel)}],
                    "deterministic_suite": {"junit_sha256": hashes}}
        files[bundle / "evidence.json"] = json.dumps(manifest).encode()
        receipt = {"head": SHA, "version": VERSION, "candidate": {"reports": {name: hashes[name] for name in g2}},
                   "g3": g3_hashes}
        receipt_path = bundle / "receipt.json"
        files[receipt_path] = json.dumps(receipt).encode()
        files[bundle / "SHA256SUMS"] = "".join(
            f"{live_gate.file_digest(path)}  {path.relative_to(bundle).as_posix()}\n" for path in files).encode()
        monkeypatch.setattr(Path, "is_dir", lambda path: path == packages)
        monkeypatch.setattr(Path, "iterdir", lambda path: iter((wheel,)))
        monkeypatch.setattr(Path, "rglob", lambda path, pattern: iter(files))
        monkeypatch.setattr(release_evidence, "source_version", lambda: VERSION)
        monkeypatch.setattr(release_evidence, "decode_receipt", json.loads)
        errors = release_evidence.verify_publish_bundle(bundle, commit=SHA, verified_receipt=receipt_path)
        if error:
            assert any("g3.xml" in message and error in message for message in errors), errors
        else:
            assert errors == []


@pytest.mark.parametrize("owner_ack", [False, True])
def test_g3_quota_reader_exception_runs_full_gate(monkeypatch, quota_artifacts, owner_ack):
    from peerhub.cli import store_select

    out, files, junit = quota_artifacts
    monkeypatch.setattr(live_gate, "EVIDENCE_DIR", out)
    monkeypatch.setattr(live_gate, "source_version", lambda _: VERSION)

    def broken_store(*_, **__):
        raise KeyError("quota mapping unavailable")

    if owner_ack:
        monkeypatch.setattr(store_select, "select_store", broken_store)
    else:
        snapshot = candidate_quota_snapshot()
        del snapshot["owner_attestation"]
        monkeypatch.setattr(live_gate, "read_live_quota", lambda *_: snapshot)
    seen = []

    def fake_pytest(cmd, **kwargs):
        path = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml=")))
        assert "--deselect" not in cmd
        seen.append(path.name)
        junit(path, release_evidence.g3_case_nodes(path.name, set(), selected=True))
        if path.name == "g3.xml":
            files[out / JSON_NAME] = b"{}"
        return 0

    monkeypatch.setattr(live_gate.subprocess, "call", fake_pytest)
    args = SimpleNamespace(out=out, checkpoint=out / "checkpoint.json", resume=False, only=None,
                           peer=None, owner_ack_ag_exhausted=owner_ack)
    assert live_gate.run_stages(args, SHA) == 0
    assert seen == list(release_flow.JUNIT_NAMES)


@pytest.mark.parametrize("fail_at", ["g3-slow.xml", "g3-e2e.xml"])
@pytest.mark.parametrize("resume_with_ack", [True, False])
def test_release_live_quota_stage_wiring_and_resume(monkeypatch, quota_artifacts, capsys, fail_at, resume_with_ack):
    out, files, junit = quota_artifacts
    monkeypatch.setattr(live_gate, "EVIDENCE_DIR", out)
    monkeypatch.setattr(live_gate, "source_version", lambda _: VERSION)
    snapshot = candidate_quota_snapshot(disabled=True)
    expected_attestation = snapshot.pop("owner_attestation")
    monkeypatch.setattr(live_gate, "read_live_quota", lambda *_: snapshot)
    monkeypatch.setattr(live_gate, "datetime", SimpleNamespace(
        now=lambda _: NOW, fromtimestamp=datetime.fromtimestamp))
    evidence = out / JSON_NAME
    checkpoint = out / "checkpoint.json"
    calls = []
    failure = fail_at
    deferred = {"ag"}

    def fake_pytest(cmd, **kwargs):
        path = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml=")))
        calls.append((path.name, cmd))
        assert kwargs["env"]["PEERHUB_LIVE"] == "1"
        assert kwargs["env"].get("PEERHUB_LIVE_DEFERRED_PROVIDERS") == ("ag" if deferred else None)
        junit(path, release_evidence.g3_case_nodes(path.name, deferred, selected=True))
        if path.name == "g3.xml":
            providers = {"ag": {"canary": {"old": True}, "discovery": {}}, "cx": {"canary": {"current": True}}}
            files[evidence] = json.dumps({"providers": providers}).encode()
        return int(path.name == failure)

    monkeypatch.setattr(live_gate.subprocess, "call", fake_pytest)
    args = SimpleNamespace(out=out, checkpoint=checkpoint, resume=False, only=None, peer=None, owner_ack_ag_exhausted=True)
    assert live_gate.run_stages(args, SHA) == 1
    stages = list(release_flow.JUNIT_NAMES)
    failed_index = stages.index(fail_at)
    assert [name for name, _ in calls] == stages[:failed_index + 1]
    pos = calls[0][1].index("--deselect")
    assert calls[0][1][pos + 1].endswith("::test_live_ag_001_agy_discovery_and_minimal_canary")
    assert any(arg.endswith("persists_measured_evidence[ag]") for arg in calls[1][1])
    assert json.loads(files[evidence])["providers"] == {"ag": {"discovery": {}}, "cx": {"canary": {"current": True}}}
    assert release_evidence.live_quota_waivers(out / "g3.xml", SHA) == {"LIVE-AG-001"}
    record = release_evidence.live_quota_record(out / "g3.xml", SHA)
    assert record["owner_attestation"] == expected_attestation
    policy = release_flow.ROOT / RELEASE_POLICY_REL
    assert f"{fail_at}: missing stage report for quota deferral" in release_evidence.source_binding_errors(
        [out / name for name in stages[:failed_index]], SHA, policy)
    args.resume = True
    args.owner_ack_ag_exhausted = resume_with_ack
    failure = None
    report = files[out / "g3.xml"]
    monkeypatch.setattr(live_gate, "read_live_quota", lambda *_: pytest.fail("reread quota for checkpointed G3"))
    if not resume_with_ack:
        deferred.clear()
    calls.clear()
    assert live_gate.run_stages(args, SHA) == 0
    assert [name for name, _ in calls] == (stages[failed_index:] if resume_with_ack else stages)
    assert all(("--deselect" in cmd) is resume_with_ack for _, cmd in calls)
    if not resume_with_ack:
        assert release_evidence.live_quota_record(out / "g3.xml", SHA) is None
        return
    calls.clear()
    assert live_gate.run_stages(args, SHA) == 0
    assert calls == []
    assert "retains quota deferral for" in capsys.readouterr().out
    assert files[out / "g3.xml"] == report

    e2e = out / "g3-e2e.xml"
    junit(e2e, {node for node in release_evidence.g3_case_nodes(e2e.name, {"ag"}, selected=True)
                if node.endswith("[cx]")})
    stamp_junit(e2e, commit=SHA, gate="G3")
    saved = json.loads(files[checkpoint])
    saved["evidence_sha256"][e2e.name] = live_gate.file_digest(e2e)
    live_gate.write_json(checkpoint, saved)
    calls.clear()
    with pytest.raises(ValueError, match=r"g3-e2e.xml: G3 requires exact stage node IDs.*\[cc\]"):
        live_gate.run_stages(args, SHA)
    assert calls == []


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("owner_ack", [False, True])
def test_release_flow_forwards_owner_ag_ack(monkeypatch, quota_artifacts, resume, owner_ack):
    root, _, _ = quota_artifacts
    calls = []

    def preflight(flow, resume, **_):
        flow.start_live(resume)
        raise release_flow.FlowError("stop after live launch")

    monkeypatch.setattr(release_flow.ReleaseFlow, "lock", lambda _: nullcontext())
    monkeypatch.setattr(release_flow.ReleaseFlow, "preflight", preflight)
    monkeypatch.setattr(release_flow.ReleaseFlow, "check_checkout", lambda _: None)
    monkeypatch.setattr(release_flow.ReleaseFlow, "_record_gate_owner", lambda *_: None)
    flags = (["--resume"] if resume else []) + (["--owner-ack-ag-exhausted"] if owner_ack else [])
    assert release_flow.main(["run", "--version", VERSION, *flags], root=root,
                             runner=lambda cmd, **_: calls.append(cmd) or SimpleNamespace(pid=1)) == 1
    assert len(calls) == 1
    assert ("--resume" in calls[0]) is resume
    assert ("--owner-ack-ag-exhausted" in calls[0]) is owner_ack


@pytest.mark.parametrize("deferred", [True, False])
@pytest.mark.parametrize("missing", [None, "slow", "e2e"])
def test_release_live_quota_manifest_keeps_other_tests_required(monkeypatch, quota_artifacts, missing, deferred):
    root, files, junit = quota_artifacts
    repo = release_flow.ROOT
    ids = ["LIVE-AG-001", "LIVE-CC-001", "LIVE-CX-001", "LIVE-004", "LIVE-007", "LIVE-008", "REL-005"]
    live_ids = ids[:-1]
    gates = dict.fromkeys(live_ids, "G3") | {"REL-005": "G4"}
    monkeypatch.setattr(release_evidence, "catalogs", lambda _: (ids, live_ids, set(), gates))
    requirements = repo / "docs/m1_spec/06_GUIDES/TEST_SET/requirements.json"
    read_text = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: '{"requirements":[]}'
                        if path == requirements else read_text(path, **kw))
    version = release_evidence.source_version(repo)
    files[root / f"peerhub-{version}-py3-none-any.whl"] = b"fake wheel"
    snapshot = candidate_quota_snapshot() if deferred else None
    peer = "cc" if deferred else "ag"
    runtime, slow, e2e, package = [root / name for name in ("g3.xml", "g3-slow.xml", "g3-e2e.xml", "g4.xml")]
    for report, stage in ((runtime, None), (slow, "slow"), (e2e, "e2e")):
        nodes = release_evidence.g3_case_nodes(report.name, {"ag"} if deferred else set(), selected=True)
        if stage and stage == missing:
            nodes = {node for node in nodes if not node.endswith(f"[{peer}]")}
        junit(report, nodes)
    junit(package, ("test_rel_005_passed",))
    stamp_junit(runtime, commit=SHA, gate="G3", quota_snapshot=snapshot)
    stamp_junit(slow, commit=SHA, gate="G3")
    stamp_junit(e2e, commit=SHA, gate="G3")
    stamp_junit(package, commit=SHA, gate="G4", dist_dir=root)
    manifest = release_evidence.build_manifest(
        repo_root=repo, junit_paths=[runtime, slow, e2e, package], dist_dir=root, commit=SHA, candidate=True,
        release_policy=repo / RELEASE_POLICY_REL, workflow_ci_junit=[])
    assert manifest["live_canaries"]["LIVE-AG-001"] == ("quota_deferred" if deferred else "passed")
    assert manifest["release_ready"] is (not missing)
    if missing == "slow":
        assert any("g3-slow.xml" in blocker and f"[{peer}]" in blocker for blocker in manifest["blockers"])
    if missing == "e2e":
        assert any("g3-e2e.xml" in blocker and f"[{peer}]" in blocker for blocker in manifest["blockers"])


def job(name, conclusion="success"):
    return {"name": name, "run_id": RUN_ID, "head_sha": SHA, "status": "completed",
            "conclusion": conclusion}


def draft(target=SHA, *, is_draft=True, names=NAMES, tag=TAG, release_id=RELEASE_ID):
    return {"id": release_id, "tag_name": tag, "draft": is_draft, "target_commitish": target,
            "assets": [{"name": name} for name in names]}


class FakeLive:
    pid = 54321

    def __init__(self, fake):
        self.fake = fake
        self.returncode = None
        self.terminated = False
        self.reaped = False

    def poll(self):
        if self.returncode is None and not (self.fake.hold_live or (self.fake.overlap and not self.fake.ci_polled)):
            return self.wait()
        return self.returncode

    def wait(self, timeout=None):
        assert self.fake.lock_path.is_file()
        if self.fake.live_stream is not None:
            assert self.fake.live_stream.closed
        if timeout is not None:
            self.fake.wait_timeouts.append(timeout)
            if self.returncode is None and self.fake.wait_errors:
                raise self.fake.wait_errors.pop(0)
            if self.returncode is None and self.fake.live_never_exits:
                self.fake.clock_seconds += timeout
                raise subprocess.TimeoutExpired("live_gate", timeout)
        self.reaped = True
        if self.returncode is None:
            self.returncode = self.fake.live_exit
            self.fake.complete_live()
        return self.returncode

    def stop(self):
        assert self.fake.lock_path.is_file()
        self.terminated = True
        self.returncode = -1


class Fake:
    def __init__(self, root):
        self.root = root
        self.previous_version = "1.2.2"
        self.evidence = root / release_flow.EVIDENCE_DIR.relative_to(release_flow.ROOT)
        self.state_path = self.evidence.with_name("release-flow") / f"state-{VERSION}.json"
        self.checkpoint = self.state_path.with_name(f"live-{VERSION}.json")
        self.lock_path = self.state_path.with_name(f"lock-{VERSION}")
        self.calls = []
        self.dirty = ""
        self.main_sha = SHA
        self.tag_sha = None
        self.remote_tag_sha = None
        self.remote_tag_reads = 0
        self.remote_tag_on_read = 1
        self.release = None
        self.created_release = draft()
        self.extra_releases = []
        self.omit_release_list = False
        self.omit_release_graph = False
        self.hidden_id_reads = 0
        self.initial_upload = False
        self.fail_initial_upload = None
        self.omit_digests = set()
        self.initial_upload_bytes = {}
        self.repair_upload_bytes = {}
        self.asset_bytes = {}
        self.next_asset_id = 100
        self.asset_download_exit = 0
        self.dispatched = False
        self.dispatch_output = f"{RUN_URL}\n".encode()
        self.sleeps = []
        self.run_sha = SHA
        self.event = "workflow_dispatch"
        self.conclusions = {1: "success", 2: "success"}
        self.jobs = {1: [job(name) for name in sorted(REQUIRED_JOBS)], 2: [job(CELL)]}
        self.attempt = 1
        self.run_overrides = {}
        self.listed_runs = []
        self.push_visible_after = 0
        self.discovery_reads = 0
        self.bad_ci_report = None
        self.raise_while_polling = None
        self.rerun_requested = False
        self.rerun_exit = 0
        self.stale_retry_polls = 0
        self.live_exit = 0
        self.live_sha = SHA
        self.write_json = True
        self.notes = NOTES
        self.overlap = False
        self.live_started = False
        self.ci_polled = False
        self.hold_live = False
        self.live_process = None
        self.live_runner = None
        self.live_completed = None
        self.live_stages_run = []
        self.resuming_live = False
        self.interrupt_at_launch = False
        self.live_stream = None
        self.wait_timeouts = []
        self.wait_errors = []
        self.clock_seconds = 0.0
        self.live_never_exits = False
        self.taskkill_exit = 0
        self.exit_during_taskkill = False
        self.run_reads = 0
        self.fetches = 0
        self.move_on_fetch = None

    def __call__(self, cmd, *, cwd, log=None, timeout=None):
        assert self.lock_path.is_file()
        self.calls.append(tuple(cmd))
        if cmd[0] == "git":
            return self.git(cmd, cwd)
        if cmd[:2] == ["gh", "api"]:
            return self.api(cmd, cwd)
        if cmd[0] == "gh":
            return self.gh(cmd, cwd)
        if cmd[0] == "taskkill":
            assert cwd == self.root
            assert cmd == ["taskkill", "/PID", str(FakeLive.pid), "/T", "/F"]
            assert timeout == release_flow.LIVE_STOP_SECONDS
            if not self.taskkill_exit:
                self.live_process.stop()
            elif self.exit_during_taskkill:
                self.live_process.returncode = 0
            return subprocess.CompletedProcess(cmd, self.taskkill_exit, b"", b"process not found")
        expected = [sys.executable, "-m", "tools.live_gate", "--yes", "--checkpoint", str(self.checkpoint)]
        assert cmd in (expected, [*expected, "--resume"])
        self.resuming_live = cmd[-1] == "--resume"
        assert cwd == self.root
        assert log == self.evidence / "release-flow-live.log"
        self.live_started = True
        if self.live_runner is None:
            log.write_bytes(b"Live gate output\n")
            self.live_process = FakeLive(self)
        else:
            self.live_process = self.live_runner(cmd, cwd=cwd, log=log)
        if self.interrupt_at_launch:  # Ctrl+C lands right after Popen returned, before the flow registered the child
            import signal as signal_module

            signal_module.getsignal(signal_module.SIGINT)(signal_module.SIGINT, None)
        return self.live_process

    def complete_live(self):
        limit = self.live_completed if self.live_completed is not None else (0 if self.live_exit else len(NAMES) - 1)
        hashes = json.loads(self.checkpoint.read_text(encoding="utf-8"))["evidence_sha256"] if self.checkpoint.exists() else {}
        for name in release_flow.JUNIT_NAMES[:limit]:
            if name in hashes:
                continue
            self.live_stages_run.append(name)
            path = self.evidence / name
            suite = ET.Element("testsuite")
            for node in sorted(release_evidence.g3_case_nodes(name, set(), selected=True)):
                add_g3_junit_case(suite, node)
            ET.ElementTree(suite).write(path, encoding="utf-8")
            stamp_junit(path, commit=self.live_sha, gate="G3", at=NOW)
            hashes[name] = live_gate.file_digest(path)
        if limit and (self.write_json or JSON_NAME in hashes):
            if JSON_NAME not in hashes:
                (self.evidence / JSON_NAME).write_bytes(b'{"providers": {}}\n')
                hashes[JSON_NAME] = live_gate.file_digest(self.evidence / JSON_NAME)
            live_gate.write_checkpoint(self.checkpoint, SHA, hashes)

    def git_output(self, cwd, *args):
        assert cwd == self.root
        versions = {f"{SHA}:peerhub/_version.py": VERSION,
                    f"{SHA}^:peerhub/_version.py": self.previous_version}
        command, rev = args
        assert command == "show"
        return f'__version__ = "{versions[rev]}"\n'

    def git(self, cmd, cwd):
        assert cwd == self.root
        match cmd[1:]:
            case ["fetch", "origin", refspec, "--tags"] if refspec == FETCH_MAIN[3]:
                self.fetches += 1
                if self.fetches == self.move_on_fetch:
                    self.main_sha = OTHER_SHA
                out = ""
            case ["status", "--porcelain", "--untracked-files=all"]:
                out = self.dirty
            case ["rev-parse", "HEAD"]:
                out = SHA
            case ["rev-parse", "--verify", "refs/remotes/origin/main^{commit}"]:
                out = self.main_sha
            case ["tag", "--list", which] if which == TAG:
                out = TAG if self.tag_sha else ""
            case ["rev-parse", "--verify", ref] if ref == f"refs/tags/{TAG}^{{commit}}":
                assert self.tag_sha is not None
                out = self.tag_sha
            case ["remote", "get-url", "origin"]:
                out = f"https://github.com/{REPO}.git"
            case ["ls-remote", "--tags", "origin", ref] if ref == f"refs/tags/{TAG}":
                self.remote_tag_reads += 1
                out = (f"{self.remote_tag_sha}\t{ref}"
                       if self.remote_tag_sha and self.remote_tag_reads >= self.remote_tag_on_read else "")
            case _:
                pytest.fail(f"Unexpected git command {cmd}")
        return subprocess.CompletedProcess(cmd, 0, (out + "\n").encode())

    def api(self, cmd, cwd, *, timeout=None):
        assert cwd == self.root
        assert cmd[2:4] == ["--hostname", "github.com"]
        base = f"repos/{REPO}/actions/runs/{RUN_ID}"
        if cmd[-1] == f"repos/{REPO}/releases" and cmd[4:6] == ["--method", "POST"]:
            assert cmd[6:-1] == ["-f", f"tag_name={TAG}", "-f", f"target_commitish={SHA}", "-f", f"name={TAG}",
                                 "-F", "draft=true", "-F", f"body=@{self.evidence / 'notes.md'}", "--include"]
            assert (self.evidence / "notes.md").read_bytes() == self.notes
            assert self.release is None
            self.initial_upload = True
            self.release = self.created_release | {"assets": []}
            return subprocess.CompletedProcess(cmd, 0, b"HTTP/2.0 201 Created\r\n\r\n"
                                               + json.dumps(self.release).encode())
        elif cmd[-1] == f"repos/{REPO}/releases":
            assert cmd[4:-1] == ["--paginate", "--slurp"]
            out = [[draft(tag="v1.2.2", is_draft=False, release_id=1)],
                   self.releases() if not self.omit_release_list else []]
        elif cmd[-1] == "graphql":
            assert cmd[4:-1] == ["--paginate", "--slurp", "-f", f"query={release_flow.RELEASES_QUERY}",
                                 "-f", "owner=owner", "-f", "name=peerhub"]
            rows = self.releases() if not self.omit_release_graph else []
            out = [{"data": {"repository": {"releases": {"nodes": [
                {"databaseId": row["id"], "tagName": row["tag_name"]} for row in page]}}}}
                   for page in (rows[:1], rows[1:])]
        elif cmd[-1] == f"repos/{REPO}/releases/tags/{TAG}":
            published = next((row for row in self.releases() if row["tag_name"] == TAG and not row["draft"]), None)
            return self.release_response(cmd, published)
        elif cmd[-1].startswith(f"https://uploads.github.com/repos/{REPO}/releases/"):
            return self.receive_asset(cmd)
        elif cmd[-1] == f"repos/{REPO}/{candidate_runs_endpoint(SHA)}":
            assert cmd[4:-1] == ["--paginate", "--slurp"]
            self.discovery_reads += 1
            out = [{"workflow_runs": self.listed_runs if self.discovery_reads > self.push_visible_after else []}]
        elif cmd[-1].startswith(f"repos/{REPO}/releases/assets/"):
            asset_id = int(cmd[-1].rsplit("/", 1)[-1])
            if cmd[4:-1] == ["--method", "DELETE"]:
                assert self.release["draft"]
                assets = self.release["assets"]
                assert any(asset["id"] == asset_id for asset in assets)
                assets[:] = [asset for asset in assets if asset["id"] != asset_id]
                return subprocess.CompletedProcess(cmd, 0, b"")
            assert cmd[4:-1] == ["-H", "Accept: application/octet-stream"]
            if self.asset_download_exit:
                return subprocess.CompletedProcess(cmd, self.asset_download_exit, b"", b"asset unavailable")
            return subprocess.CompletedProcess(cmd, 0, self.asset_bytes[asset_id])
        elif cmd[-1].startswith(f"repos/{REPO}/releases/"):
            release_id = int(cmd[-1].rsplit("/", 1)[-1])
            if self.hidden_id_reads:
                self.hidden_id_reads -= 1
                return self.release_response(cmd, None)
            release = next((row for row in self.releases() if row["id"] == release_id), None)
            return self.release_response(cmd, release)
        elif cmd[-1] == base:
            self.run_reads += 1
            if self.live_started and not self.ci_polled:
                if self.overlap:
                    assert self.live_process.poll() is None, "live gate already finished before CI polled"
                self.ci_polled = True
                if self.raise_while_polling is not None:
                    raise self.raise_while_polling
            if self.rerun_requested:
                if self.stale_retry_polls:
                    self.stale_retry_polls -= 1
                else:
                    self.attempt = 2
            out = {"id": RUN_ID, "head_sha": self.run_sha, "event": self.event,
                   "head_branch": "main", "path": ".github/workflows/ci.yml",
                   "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
                   "run_attempt": self.attempt, "status": "completed",
                   "conclusion": self.conclusions[self.attempt], **self.run_overrides.get(self.run_reads, {})}
        elif (push := next((row for row in self.listed_runs
                           if cmd[-1] == f"repos/{REPO}/actions/runs/{row['id']}"), None)) is not None:
            out = push
        else:
            attempt = next(number for number in self.jobs if cmd[-1] == f"{base}/attempts/{number}/jobs")
            assert cmd[4:-1] == ["--paginate", "--slurp"]
            out = [{"jobs": self.jobs[attempt][:3]}, {"jobs": self.jobs[attempt][3:]}]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out).encode())

    def releases(self):
        return ([self.release] if self.release is not None else []) + self.extra_releases

    @staticmethod
    def release_response(cmd, release):
        assert cmd[4:-1] == ["--include"]
        if release is None:
            return subprocess.CompletedProcess(cmd, 1, b"HTTP/2.0 404 Not Found\n\r\n{}", b"gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(cmd, 0, b"HTTP/2.0 200 OK\nContent-Type: application/json\r\n\r\n"
                                           + json.dumps(release).encode())

    def receive_asset(self, cmd):
        name = cmd[-1].split("?name=", 1)[1]
        release_id = self.release["id"]
        assert self.release["draft"] and self.state()["release_id"] == release_id
        assert cmd[-1] == f"https://uploads.github.com/repos/{REPO}/releases/{release_id}/assets?name={name}"
        assert cmd[4:-1] == ["--method", "POST", "--input", str(self.evidence / name),
                             "-H", "Content-Type: application/octet-stream"]
        assets = self.release["assets"]
        assert all(asset["name"] != name for asset in assets)
        if self.initial_upload:
            if name == self.fail_initial_upload:
                self.initial_upload = False
                return subprocess.CompletedProcess(cmd, 1, b"", b"upload failed")
            requested = next((asset for asset in self.created_release["assets"] if asset["name"] == name), None)
            if requested is not None:
                assets.append(self.upload_asset(name, self.initial_upload_bytes) | requested)
            if name == NAMES[-1]:
                self.initial_upload = False
        else:
            assets.append(self.upload_asset(name, self.repair_upload_bytes))
        return subprocess.CompletedProcess(cmd, 0, b"")

    def upload_asset(self, name, overrides):
        data = overrides.get(name, (self.evidence / name).read_bytes())
        asset_id = self.next_asset_id
        self.next_asset_id += 1
        self.asset_bytes[asset_id] = data
        asset = {"name": name, "id": asset_id, "size": len(data), "state": "uploaded"}
        if name not in self.omit_digests:
            asset["digest"] = f"sha256:{hashlib.sha256(data).hexdigest()}"
        return asset

    def gh(self, cmd, cwd):
        assert cmd[-2:] == ["--repo", f"github.com/{REPO}"]
        match cmd[1:-2]:
            case ["workflow", "run", "ci.yml", "--ref", "main", "-f", "full_matrix=true"]:
                assert not self.dispatched
                self.dispatched = True
                return subprocess.CompletedProcess(cmd, 0, self.dispatch_output)
            case ["run", "download", "42", "--pattern", pattern, "--dir", directory] if pattern == REPORT_PATTERN:
                for path in matrix_junit_paths(Path(directory)):
                    path.parent.mkdir()
                    if path.name == self.bad_ci_report:
                        continue
                    path.write_bytes(b'<testsuite><testcase name="test_ci_case"/></testsuite>')
                    stamp_junit(path, commit=SHA, gate="G2", at=NOW)
                return subprocess.CompletedProcess(cmd, 0, b"")
            case ["run", "rerun", "42", "--failed"]:
                assert not self.rerun_requested
                assert self.state()["retry_requested"] is False
                if self.rerun_exit:
                    return subprocess.CompletedProcess(cmd, self.rerun_exit, b"", b"rerun rejected")
                self.rerun_requested = True
                return subprocess.CompletedProcess(cmd, 0, b"")
            case _:
                pytest.fail(f"Unexpected gh command {cmd}")

    def invoke(self, *flags):
        return release_flow.main(["run", "--version", VERSION, *flags],
                                 runner=self, root=self.root, sleep=self.sleeps.append,
                                 clock=lambda: self.clock_seconds)

    def called(self, *prefix):
        return [call for call in self.calls if call[:len(prefix)] == prefix]

    def create_calls(self):
        return [call for call in self.called("gh", "api")
                if call[4:6] == ("--method", "POST") and call[-1] == f"repos/{REPO}/releases"]

    def uploaded_names(self):
        return [call[-1].split("?name=", 1)[1] for call in self.called("gh", "api")
                if call[-1].startswith("https://uploads.github.com/")]

    def deleted_assets(self):
        return [int(call[-1].rsplit("/", 1)[-1]) for call in self.called("gh", "api")
                if call[4:6] == ("--method", "DELETE") and "/releases/assets/" in call[-1]]

    def state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def replace_job(self, name, conclusion, attempt=1):
        jobs = self.jobs[attempt]
        jobs[:] = [item for item in jobs if item["name"] != name] + [job(name, conclusion)]


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(release_flow, "is_windows", lambda: True)
    monkeypatch.setattr(release_evidence, "_now", lambda: NOW)
    (tmp_path / "peerhub").mkdir()
    (tmp_path / "peerhub/_version.py").write_text(f'__version__ = "{VERSION}"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(f"## [{VERSION}]\n\n" + NOTES.decode(), encoding="utf-8")
    for rel, contents in {
        RELEASE_POLICY_REL: (release_flow.ROOT / RELEASE_POLICY_REL).read_text(encoding="utf-8"),
        "docs/m1_spec/06_GUIDES/TEST_SET/test-catalog.json": '{"tests": []}',
        "docs/m1_spec/06_GUIDES/TEST_SET/TEST_RELEASE_GATE_MAP.json": '{"entries": []}',
        "docs/m2/test-catalog.m2.json": '{"tests": []}',
        "docs/m3/test-catalog.m3.json": '{"tests": []}',
    }.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    flow_fake = Fake(tmp_path)
    monkeypatch.setattr(ci_platform, "git_output", flow_fake.git_output)
    return flow_fake


def test_fake_checkout_uses_pytest_tmp_path(fake, tmp_path):
    assert fake.root == tmp_path


def test_happy_path_binds_evidence_and_runs_ci_concurrently(fake, capsys):
    fake.overlap = True
    assert fake.invoke() == 0
    assert fake.calls[0] == FETCH_MAIN
    assert len(fake.create_calls()) == 1
    assert f"{PUBLISH} --repo github.com/{REPO}" in capsys.readouterr().out
    assert fake.state() == {
        "head": SHA, "ci_run_id": RUN_ID, "live_status": "passed", "retry_requested": False, "initial_ci_attempt": 1,
        "release_id": RELEASE_ID, "create_sent": False,
        "evidence_sha256": {name: hashlib.sha256((fake.evidence / name).read_bytes()).hexdigest() for name in NAMES},
    }


def test_preflight_refreshes_tracking_main_before_comparing_it_to_head(fake, capsys):
    assert fake.main_sha == SHA
    fake.move_on_fetch = 1
    assert fake.invoke() == 1
    assert fake.calls[0] == FETCH_MAIN
    assert f"origin/main is {OTHER_SHA}" in capsys.readouterr().err
    assert not fake.dispatched


@pytest.mark.parametrize(("attribute", "value", "message"), [
    ("dirty", "?? changed.py", "working tree is dirty"),
    ("main_sha", OTHER_SHA, "origin/main"),
    ("tag_sha", OTHER_SHA, f"tag {TAG} resolves to"),
    ("tag_sha", SHA, f"tag {TAG} already exists"),
    ("release", draft(), f"release {TAG} already exists"),
    ("release", draft(is_draft=False), f"release {TAG} already exists"),
])
def test_preflight_refuses_before_dispatch_or_live(fake, capsys, attribute, value, message):
    setattr(fake, attribute, value)
    assert fake.invoke() == 1
    output = capsys.readouterr()
    assert message in output.err
    assert PUBLISH not in output.out
    assert not fake.dispatched
    assert not fake.live_started
    assert not fake.state_path.exists()
    assert not fake.lock_path.exists()


@pytest.mark.parametrize(("path", "contents", "message"), [
    ("CHANGELOG.md", "## [Unreleased]\n", f"No CHANGELOG section for {VERSION}"),
    ("peerhub/_version.py", '__version__ = "2.0.0"\n',
     f"peerhub/_version.py is 2.0.0. Expected {VERSION}. "
     "Include the version bump, STATUS heading, changelog and NOW.md Updated/Released fields "
     "in the last feature PR for the release."),
])
def test_preflight_checks_version_and_notes(fake, capsys, path, contents, message):
    (fake.root / path).write_text(contents, encoding="utf-8")
    assert fake.invoke() == 1
    assert message in capsys.readouterr().err
    assert not fake.dispatched


@pytest.mark.parametrize(("attribute", "value", "message"), [
    ("run_sha", OTHER_SHA, "CI run 42 head SHA"),
    ("move_on_fetch", 3, "origin/main"),
    ("event", "push", "expected workflow_dispatch"),
])
def test_dispatch_binding_refuses_mismatches_before_live(fake, capsys, attribute, value, message):
    setattr(fake, attribute, value)
    assert fake.invoke() == 1
    assert message in capsys.readouterr().err
    assert fake.dispatched
    assert not fake.live_started
    assert not fake.state_path.exists()


def test_main_moving_after_preflight_refuses_before_dispatch(fake, capsys):
    fake.move_on_fetch = 2
    assert fake.invoke() == 1
    assert "origin/main" in capsys.readouterr().err
    assert not fake.dispatched


def test_dispatch_binds_stdout_url_with_crlf_and_invalid_utf8_elsewhere(fake):
    fake.dispatch_output = b"\xff\r\n" + f"{RUN_URL}\r\n".encode()
    assert fake.invoke("--ci-first") == 0
    assert not fake.called("gh", "run", "list")
    assert fake.state()["ci_run_id"] == RUN_ID


@pytest.mark.parametrize("stdout", [
    b"",
    b"https://github.com/other/peerhub/actions/runs/42\r\n",
    f"{RUN_URL}\n{RUN_URL.replace('/42', '/43')}\n".encode(),
    b"\xff error without a run URL",
])
def test_dispatch_without_one_matching_url_fails_closed(fake, capsys, stdout):
    fake.dispatch_output = stdout
    assert fake.invoke() == 1
    assert "did not return a single CI run URL" in capsys.readouterr().err
    assert fake.dispatched
    assert not fake.called("gh", "run", "list")
    assert not fake.run_reads
    assert not fake.state_path.exists()
    assert not fake.live_started


def test_release_lookup_uses_paginated_rest_for_preflight_and_verification(fake):
    assert fake.invoke("--ci-first") == 0
    assert sum(call[4:] == ("--paginate", "--slurp", f"repos/{REPO}/releases")
               for call in fake.called("gh", "api")) == 3
    assert sum(call[4:] == ("--include", f"repos/{REPO}/releases/{RELEASE_ID}")
               for call in fake.called("gh", "api")) == 2


def test_draft_notes_are_extracted_in_process_as_utf8(fake):
    notes = "### Added\n\n- Café and 한글.\n"
    (fake.root / "CHANGELOG.md").write_bytes((f"## [{VERSION}]\r\n\r\n" +
                                             notes.replace("\n", "\r\n")).encode())
    fake.notes = notes.encode("utf-8")
    assert fake.invoke("--ci-first") == 0
    assert (fake.evidence / "notes.md").read_bytes() == fake.notes
    assert not fake.called(sys.executable, "-m", "tools.release_notes")


def test_cancelled_jobs_retry_once_and_keep_earlier_successes(fake, capsys):
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.stale_retry_polls = 2
    assert fake.invoke("--ci-first") == 0
    assert len(fake.called("gh", "run", "rerun", str(RUN_ID), "--failed")) == 1
    assert "WARNING:" in capsys.readouterr().out
    assert fake.state()["retry_requested"] is True


def test_failed_rerun_command_does_not_persist_retry_ownership(fake, capsys):
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.rerun_exit = 37
    assert fake.invoke("--ci-first") == 1
    assert "exited 37" in capsys.readouterr().err
    assert len(fake.called("gh", "run", "rerun")) == 1
    assert not fake.state()["retry_requested"]


def test_resume_refuses_retry_after_interruption_before_the_flag_was_saved(fake, capsys, monkeypatch):
    assert fake.invoke("--ci-first") == 0
    capsys.readouterr()
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    save_state = release_flow.ReleaseFlow.save_state

    def interrupt_retry_save(flow, state):
        if state.retry_requested:
            assert fake.rerun_requested
            raise KeyboardInterrupt
        save_state(flow, state)

    monkeypatch.setattr(release_flow.ReleaseFlow, "save_state", interrupt_retry_save)
    assert fake.invoke("--resume") == 1
    assert not fake.state()["retry_requested"]
    assert "interrupted" in capsys.readouterr().err

    assert fake.invoke("--resume") == 1
    output = capsys.readouterr()
    assert "attempt 2 not started by this flow" in output.err
    assert PUBLISH not in output.out
    assert len(fake.called("gh", "run", "rerun")) == 1


@pytest.mark.parametrize("name", ["other-job", next(name for name in sorted(REQUIRED_JOBS)
                                                   if name.startswith("candidate-shard (") and name != CELL)])
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure", "neutral", "action_required"])
def test_failed_or_ambiguous_job_prevents_retry(fake, capsys, name, conclusion):
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.replace_job(name, conclusion)
    assert fake.invoke("--ci-first") == 1
    assert f"{name}={conclusion}" in capsys.readouterr().err
    assert not fake.rerun_requested
    assert not fake.live_started
    assert not fake.create_calls()


@pytest.mark.parametrize(("name", "conclusion"), [
    ("other-job", "cancelled"),
    ("ci-pass", "timed_out"),
    ("ci-pass", "cancelled"),
    ("ci-pass", "startup_failure"),
    ("ci-pass", "neutral"),
    ("ci-pass", "action_required"),
])
def test_ineligible_non_matrix_or_ci_pass_conclusion_blocks_retry(fake, capsys, name, conclusion):
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.replace_job(name, conclusion)
    assert fake.invoke("--ci-first") == 1
    assert f"{name}={conclusion}" in capsys.readouterr().err
    assert not fake.called("gh", "run", "rerun")
    assert not fake.live_started


def test_real_timeout_shape_retries_once(fake, capsys):
    """Run 44813266419 (0.26.0): run `cancelled`, one cell `cancelled`, `ci-pass` `failure`, the rest skipped."""
    fake.conclusions[1] = "cancelled"
    fake.replace_job(CELL, "cancelled")
    fake.replace_job("ci-pass", "failure")
    fake.replace_job("other-job", "skipped")
    fake.replace_job("ci-pass", "success", attempt=2)  # `rerun --failed` reruns the failed ci-pass too
    assert fake.invoke("--ci-first") == 0
    assert len(fake.called("gh", "run", "rerun")) == 1
    assert "WARNING: rerunning failed jobs ONCE" in capsys.readouterr().out


def test_a_failed_cell_beside_a_cancelled_one_prevents_retry(fake, capsys):
    other = next(name for name in sorted(REQUIRED_JOBS) if name.startswith("candidate-shard (") and name != CELL)
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.replace_job(other, "failure")
    fake.replace_job("ci-pass", "failure")
    assert fake.invoke("--ci-first") == 1
    assert f"{other}=failure" in capsys.readouterr().err
    assert not fake.rerun_requested


@pytest.mark.parametrize("reran_skipped_cell", [True, False])
def test_skipped_required_cell_allows_retry_but_must_end_green(fake, capsys, reran_skipped_cell):
    other = next(name for name in sorted(REQUIRED_JOBS) if name.startswith("candidate-shard (") and name != CELL)
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.replace_job(other, "skipped")
    if reran_skipped_cell:
        fake.replace_job(other, "success", attempt=2)
    assert fake.invoke("--ci-first") == (0 if reran_skipped_cell else 1)
    output = capsys.readouterr()
    assert len(fake.called("gh", "run", "rerun")) == 1
    if not reran_skipped_cell:
        assert f"{other}=skipped" in output.err
        assert PUBLISH not in output.out


@pytest.mark.parametrize("run_conclusion", ["failure", "success"])
def test_retry_still_red_stops_even_with_green_run_conclusion(fake, capsys, run_conclusion):
    fake.conclusions = {1: "failure", 2: run_conclusion}
    fake.replace_job(CELL, "cancelled")
    fake.replace_job(CELL, "cancelled", attempt=2)
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert f"{CELL}=cancelled" in output.err
    assert len(fake.called("gh", "run", "rerun")) == 1
    assert not fake.live_started
    assert PUBLISH not in output.out


@pytest.mark.parametrize("resume", [False, True])
def test_missing_matrix_job_refuses_a_green_run(fake, capsys, resume):
    if resume:
        assert fake.invoke("--ci-first") == 0
        capsys.readouterr()
    fake.jobs[1] = [item for item in fake.jobs[1] if item["name"] != CELL]
    assert fake.invoke("--resume" if resume else "--ci-first") == 1
    output = capsys.readouterr()
    assert f"{CELL}=missing" in output.err
    assert PUBLISH not in output.out
    assert fake.live_started is resume


@pytest.mark.parametrize(("attempt", "retry_requested"), [(2, False), (3, True)])
def test_resume_refuses_external_attempt_even_if_green(fake, capsys, attempt, retry_requested):
    assert fake.invoke("--ci-first") == 0
    capsys.readouterr()
    fake.attempt = attempt
    fake.conclusions[attempt] = "success"
    fake.jobs[attempt] = list(fake.jobs[1])
    fake.state_path.write_text(json.dumps(fake.state() | {"retry_requested": retry_requested}), encoding="utf-8")
    assert fake.invoke("--resume") == 1
    output = capsys.readouterr()
    assert f"attempt {attempt} not started by this flow" in output.err
    assert PUBLISH not in output.out


@pytest.mark.parametrize("latest", [{"run_attempt": 2}, {"status": "in_progress"}])
def test_retry_rechecks_attempt_and_completed_status_before_rerun(fake, capsys, latest):
    fake.conclusions[1] = "failure"
    fake.replace_job(CELL, "cancelled")
    fake.run_overrides[3] = latest
    assert fake.invoke("--ci-first") == 1
    assert "changed before retry" in capsys.readouterr().err
    assert not fake.rerun_requested
    assert not fake.state()["retry_requested"]


def test_external_attempt_started_after_green_ci_blocks_draft(fake, capsys):
    fake.run_overrides[3] = {"run_attempt": 2, "status": "in_progress"}
    assert fake.invoke("--ci-first") == 1
    assert "changed after verification" in capsys.readouterr().err
    assert not fake.create_calls()


def test_live_gate_nonzero_writes_log_and_no_draft(fake, capsys):
    fake.live_exit = 5
    assert fake.invoke() == 1
    assert "live gate exited 5" in capsys.readouterr().err
    assert fake.state()["live_status"] == "failed"
    assert not fake.create_calls()
    assert (fake.evidence / "release-flow-live.log").read_bytes() == b"Live gate output\n"


def test_live_gate_refuses_wrong_junit_sha(fake, capsys):
    fake.live_sha = OTHER_SHA
    assert fake.invoke() == 1
    assert "bound to a different candidate: source_revision" in capsys.readouterr().err
    assert not fake.create_calls()


def test_live_gate_does_not_accept_existing_json_without_an_update(fake, capsys):
    fake.evidence.mkdir(parents=True)
    (fake.evidence / JSON_NAME).write_bytes(b'{"providers": {}}\n')
    fake.write_json = False
    assert fake.invoke() == 1
    assert "live gate did not complete all three stages" in capsys.readouterr().err
    assert not fake.create_calls()


@pytest.mark.parametrize("existing_draft", [False, True])
def test_resume_reuses_verified_ci_and_evidence(fake, capsys, existing_draft):
    assert fake.invoke() == 0
    capsys.readouterr()
    fake.calls.clear()
    if not existing_draft:
        fake.release = None
        state = fake.state()
        del state["release_id"]  # Legacy state from a flow that stopped before draft creation.
        fake.state_path.write_text(json.dumps(state), encoding="utf-8")
    assert fake.invoke("--resume") == 0
    assert not fake.called("gh", "workflow", "run")
    assert not fake.called(sys.executable, "-m", "tools.live_gate")
    assert bool(fake.create_calls()) is not existing_draft
    assert PUBLISH in capsys.readouterr().out


@pytest.mark.parametrize("tag_location", ["tag_sha", "remote_tag_sha"], ids=["local", "remote"])
def test_resume_refuses_existing_tag_even_with_matching_draft(fake, capsys, tag_location):
    assert fake.invoke("--ci-first") == 0
    capsys.readouterr()
    fake.calls.clear()
    setattr(fake, tag_location, SHA)
    assert fake.invoke("--resume") == 1
    output = capsys.readouterr()
    assert f"tag {TAG} already exists" in output.err
    assert not fake.called("gh", "api")
    assert PUBLISH not in output.out


@pytest.mark.parametrize("name", NAMES)
def test_resume_refuses_tampered_evidence_and_names_file(fake, capsys, name):
    assert fake.invoke() == 0
    capsys.readouterr()
    (fake.evidence / name).write_bytes(b"modified")
    fake.calls.clear()
    assert fake.invoke("--resume") == 1
    output = capsys.readouterr()
    assert f"SHA-256 mismatch for {name}" in output.err
    assert not fake.create_calls()
    assert PUBLISH not in output.out


@pytest.mark.parametrize(("mismatch", "message"), [
    ("state", "state HEAD"),
    ("run", "CI run 42 head SHA"),
    ("draft", f"draft {TAG} target"),
])
def test_resume_refuses_sha_mismatches(fake, capsys, mismatch, message):
    assert fake.invoke() == 0
    capsys.readouterr()
    if mismatch == "state":
        fake.state_path.write_text(json.dumps(fake.state() | {"head": OTHER_SHA}), encoding="utf-8")
    elif mismatch == "run":
        fake.run_sha = OTHER_SHA
    else:
        fake.release = draft(OTHER_SHA)
    assert fake.invoke("--resume") == 1
    output = capsys.readouterr()
    assert message in output.err
    assert PUBLISH not in output.out


def test_a_draft_missing_from_the_first_reads_after_create_is_still_verified(fake, capsys):
    fake.hidden_id_reads = 2
    fake.omit_release_list = True
    fake.omit_release_graph = True
    assert fake.invoke("--ci-first") == 0
    assert PUBLISH in capsys.readouterr().out
    assert fake.sleeps.count(release_flow.DRAFT_READ_SECONDS) == 2


def test_a_draft_that_never_appears_fails_after_bounded_reads(fake, capsys):
    fake.hidden_id_reads = release_flow.DRAFT_READ_POLLS
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert "draft verification failed" in output.err and PUBLISH not in output.out
    assert fake.sleeps.count(release_flow.DRAFT_READ_SECONDS) == release_flow.DRAFT_READ_POLLS - 1
    assert fake.state()["release_id"] == RELEASE_ID
    assert not fake.uploaded_names()


@pytest.mark.parametrize("resume", [False, True])
def test_recorded_draft_blocks_another_create_while_unreadable(fake, capsys, resume):
    fake.omit_release_list = True
    fake.omit_release_graph = True
    fake.hidden_id_reads = release_flow.DRAFT_READ_POLLS
    assert fake.invoke("--ci-first") == 1
    assert fake.state()["release_id"] == RELEASE_ID
    fake.hidden_id_reads = release_flow.DRAFT_READ_POLLS
    capsys.readouterr()
    fake.calls.clear()

    assert fake.invoke(*(["--resume"] if resume else [])) == 1
    assert f"release ID {RELEASE_ID} for {TAG} is not readable" in capsys.readouterr().err
    assert not fake.create_calls()


@pytest.mark.parametrize("resume", [False, True])
def test_legacy_draft_hidden_from_rest_list_is_discovered(fake, capsys, resume):
    assert fake.invoke("--ci-first") == 0
    legacy_state = fake.state()
    del legacy_state["release_id"]
    del legacy_state["create_sent"]
    fake.state_path.write_text(json.dumps(legacy_state), encoding="utf-8")
    fake.calls.clear()
    capsys.readouterr()
    fake.omit_release_list = True

    assert fake.invoke(*(["--resume"] if resume else [])) == (0 if resume else 1)
    assert not fake.create_calls()
    output = capsys.readouterr()
    if resume:
        assert fake.state()["release_id"] == RELEASE_ID
        assert PUBLISH in output.out
    else:
        assert f"release {TAG} already exists" in output.err


@pytest.mark.parametrize("resume", [False, True])
def test_published_release_visible_only_by_tag_blocks_creation(fake, capsys, resume):
    fake.release = draft(is_draft=False)
    fake.omit_release_list = True
    fake.omit_release_graph = True

    assert fake.invoke(*(["--resume"] if resume else [])) == 1
    assert f"release {TAG} already exists" in capsys.readouterr().err
    assert not fake.create_calls()


@pytest.mark.parametrize("resume", [False, True])
def test_duplicate_draft_ids_are_reported_before_creation(fake, capsys, resume):
    fake.release = draft()
    fake.extra_releases = [draft(release_id=RELEASE_ID + 1)]
    fake.omit_release_list = True

    assert fake.invoke(*(["--resume"] if resume else [])) == 1
    assert f"multiple GitHub releases match {TAG}: {RELEASE_ID}, {RELEASE_ID + 1}" in capsys.readouterr().err
    assert not fake.create_calls()


@pytest.mark.parametrize("source", ["id", "list", "graphql", "tag"])
def test_release_discovery_checks_each_source(source):
    fake = Fake(Path("."))
    fake.release = draft(is_draft=source != "tag")
    fake.omit_release_list = source != "list"
    fake.omit_release_graph = source != "graphql"
    fake.hidden_id_reads = 2 if source == "id" else 0
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake.api, fake.sleeps.append)
    flow.repo, flow.head = REPO, SHA

    assert flow.release(RELEASE_ID if source == "id" else None) == fake.release
    assert fake.sleeps == ([release_flow.DRAFT_READ_SECONDS] * 2 if source == "id" else [])


def test_resume_does_not_repost_when_create_response_was_lost(monkeypatch):
    fake = Fake(Path("."))
    fake.omit_release_list = True
    fake.omit_release_graph = True
    persisted = {}
    state_at_post = []

    def runner(cmd, *, cwd, log=None, timeout=None):
        if cmd[0] == "git":
            return fake.git(cmd, cwd)
        if cmd[4:6] == ["--method", "POST"] and cmd[-1] == f"repos/{REPO}/releases":
            state_at_post.append(persisted.copy())
            fake.release = draft(names=())
            raise subprocess.TimeoutExpired(cmd, timeout)
        return fake.api(cmd, cwd)

    def checkout():
        flow = release_flow.ReleaseFlow(VERSION, fake.root, runner, fake.sleeps.append)
        flow.repo, flow.head = REPO, SHA
        monkeypatch.setattr(flow, "notes", NOTES.decode)
        monkeypatch.setattr(flow, "check_hashes", lambda state: list(NAMES))
        monkeypatch.setattr(flow, "save_state", lambda state: persisted.update(asdict(state)))
        return flow

    monkeypatch.setattr(Path, "write_bytes", lambda path, data: len(data))
    original = release_flow.State(SHA, RUN_ID)
    persisted.update(asdict(original))
    with pytest.raises(subprocess.TimeoutExpired):
        checkout().prepare_draft(original, False, 1)
    assert fake.release is not None

    resumed = checkout()
    recovery_message = fr"check .*releases.* for {TAG}"
    with pytest.raises(release_flow.FlowError, match=recovery_message):
        resumed.prepare_draft(release_flow.State(**persisted), True, 1)
    assert len(state_at_post) == 1
    assert state_at_post[0]["create_sent"] is True
    assert state_at_post[0]["release_id"] is None

    monkeypatch.setattr(release_flow, "source_version", lambda root: VERSION)
    monkeypatch.setattr(resumed, "state_path", SimpleNamespace(
        is_file=lambda: True, read_text=lambda **kwargs: json.dumps(persisted),
    ))
    for resume in (True, False):
        with pytest.raises(release_flow.FlowError, match=recovery_message):
            resumed.preflight(resume)

    fake.omit_release_list = False
    assert resumed.preflight(True) == fake.release
    monkeypatch.setattr(resumed, "repair_draft", lambda *args: None)
    resumed.prepare_draft(release_flow.State(**persisted), True, 1)
    assert persisted["release_id"] == RELEASE_ID
    assert persisted["create_sent"] is False
    assert len(state_at_post) == 1


def test_recorded_id_and_list_match_with_different_ids_are_ambiguous(monkeypatch):
    fake = Fake(Path("."))
    fake.release = draft()
    fake.omit_release_graph = True
    second_id = RELEASE_ID + 1
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake.api, fake.sleeps.append)
    flow.repo, flow.head = REPO, SHA
    read_release = flow.read_release

    def read_hidden_draft(endpoint):
        if endpoint == f"releases/{second_id}":
            return draft(release_id=second_id)
        return read_release(endpoint)

    monkeypatch.setattr(flow, "read_release", read_hidden_draft)
    with pytest.raises(release_flow.FlowError, match=fr"multiple GitHub releases match {TAG}: {RELEASE_ID}, {second_id}"):
        flow.release(second_id)


def test_duplicate_release_error_includes_recorded_id_when_discovery_finds_two():
    fake = Fake(Path("."))
    second_id = RELEASE_ID + 1
    recorded_id = second_id + 1
    fake.release = draft()
    fake.extra_releases = [draft(release_id=second_id)]
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake.api, fake.sleeps.append)
    flow.repo, flow.head = REPO, SHA
    with pytest.raises(release_flow.FlowError, match=fr"multiple GitHub releases match {TAG}: "
                      fr"{RELEASE_ID}, {second_id}, {recorded_id}$"):
        flow.release(recorded_id)
    assert not fake.sleeps


def test_only_http_404_is_treated_as_release_absence():
    def forbidden(cmd, *, cwd, log=None, timeout=None):
        return subprocess.CompletedProcess(cmd, 1, b"HTTP/2.0 403 Forbidden\n\r\n{}", b"gh: Forbidden (HTTP 403)")

    sleeps = []
    flow = release_flow.ReleaseFlow(VERSION, Path("."), forbidden, sleeps.append)
    flow.repo = REPO
    with pytest.raises(release_flow.FlowError, match="Forbidden"):
        flow.release_by_id(RELEASE_ID)
    assert not sleeps


@pytest.mark.parametrize("created", [draft(names=NAMES[:-1]), draft("main"), draft(is_draft=False), draft(tag="v9.9.9")])
def test_bad_draft_never_prints_publish_command(fake, capsys, created):
    fake.created_release = created
    assert fake.invoke() == 1
    output = capsys.readouterr()
    assert "draft verification failed" in output.err
    assert PUBLISH not in output.out


@pytest.mark.parametrize("resume", [False, True])
def test_wrong_remote_asset_size_blocks_fresh_publish_and_is_repaired_on_resume(fake, capsys, resume):
    name = NAMES[-1]
    if resume:
        assert fake.invoke("--ci-first") == 0
        capsys.readouterr()
        fake.calls.clear()
        fake.release["assets"][-1]["size"] += 1
    else:
        fake.created_release["assets"][-1]["size"] = 1
    assert fake.invoke("--resume" if resume else "--ci-first") == (0 if resume else 1)
    output = capsys.readouterr()
    if resume:
        assert PUBLISH in output.out
        assert fake.uploaded_names() == [name]
        assert len(fake.deleted_assets()) == 1
    else:
        assert f"{name} size mismatch" in output.err
        assert PUBLISH not in output.out
        assert not fake.deleted_assets()
        assert len(fake.called("git", "ls-remote")) == 2


@pytest.mark.parametrize(("field", "value", "message"), [
    ("state", "new", "has upload state 'new'"),
    ("digest", f"sha256:{'0' * 64}", "SHA-256 digest mismatch"),
])
@pytest.mark.parametrize("resume", [False, True])
def test_draft_verification_requires_uploaded_state_and_matching_digest(fake, capsys, field, value, message, resume):
    if resume:
        assert fake.invoke("--ci-first") == 0
        capsys.readouterr()
        fake.calls.clear()
        assets = fake.release["assets"]
    else:
        assets = fake.created_release["assets"]
    assets[-1][field] = value
    repairing = resume
    assert fake.invoke("--resume" if resume else "--ci-first") == (0 if repairing else 1)
    output = capsys.readouterr()
    if repairing:
        assert PUBLISH in output.out
        assert fake.uploaded_names() == [JSON_NAME]
        assert len(fake.deleted_assets()) == 1
    else:
        assert f"{JSON_NAME} {message}" in output.err
        assert PUBLISH not in output.out
        assert not fake.deleted_assets()


def test_missing_remote_digests_download_and_verify_each_asset(fake, capsys):
    fake.omit_digests.update(NAMES[:2])
    assert fake.invoke("--ci-first") == 0
    output = capsys.readouterr()
    downloads = [call[-1] for call in fake.called("gh", "api") if "/releases/assets/" in call[-1]]
    assert downloads == [f"repos/{REPO}/releases/assets/{asset['id']}" for asset in fake.release["assets"][:2]]
    assert not output.err
    assert PUBLISH in output.out


def test_downloaded_asset_with_wrong_bytes_and_matching_size_blocks_publish(fake, capsys):
    fake.omit_digests.add(JSON_NAME)
    fake.initial_upload_bytes[JSON_NAME] = b'{"providers": []}\n'
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    asset = fake.release["assets"][-1]
    assert asset["size"] == (fake.evidence / JSON_NAME).stat().st_size
    assert f"{JSON_NAME} downloaded SHA-256 mismatch" in output.err
    assert PUBLISH not in output.out


def test_resume_retries_partial_create_without_overwriting_verified_assets(fake, capsys):
    fake.fail_initial_upload = NAMES[2]
    fake.omit_release_list = True
    fake.omit_release_graph = True
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert "upload failed" in output.err
    assert PUBLISH not in output.out
    retained = fake.release["assets"][:]
    fake.calls.clear()

    assert fake.invoke("--resume") == 0
    assert fake.uploaded_names() == list(NAMES[2:])
    assert not fake.deleted_assets()
    assert fake.release["assets"][:2] == retained
    assert not fake.create_calls()
    assert not fake.called(sys.executable, "-m", "tools.live_gate")
    assert PUBLISH in capsys.readouterr().out


@pytest.mark.parametrize("repair_succeeds", [False, True])
def test_resume_replaces_only_mismatched_download_and_verifies_replacement(fake, capsys, repair_succeeds):
    fake.omit_digests.add(JSON_NAME)
    bad_data = b'{"providers": []}\n'
    fake.initial_upload_bytes[JSON_NAME] = bad_data
    assert fake.invoke("--ci-first") == 1
    capsys.readouterr()
    retained = fake.release["assets"][:-1]
    old_id = fake.release["assets"][-1]["id"]
    fake.calls.clear()
    if not repair_succeeds:
        fake.repair_upload_bytes[JSON_NAME] = bad_data

    assert fake.invoke("--resume") == (0 if repair_succeeds else 1)
    output = capsys.readouterr()
    assert fake.uploaded_names() == [JSON_NAME]
    assert fake.deleted_assets() == [old_id]
    assert fake.release["assets"][:-1] == retained
    new_id = fake.release["assets"][-1]["id"]
    downloads = [call[-1] for call in fake.called("gh", "api") if call[4:6] == ("-H", "Accept: application/octet-stream")]
    assert downloads == [f"repos/{REPO}/releases/assets/{asset_id}" for asset_id in (old_id, new_id)]
    assert (PUBLISH in output.out) is repair_succeeds
    if not repair_succeeds:
        assert f"{JSON_NAME} downloaded SHA-256 mismatch" in output.err


def test_resume_leaves_existing_asset_alone_if_download_errors(fake, capsys):
    fake.omit_digests.add(JSON_NAME)
    assert fake.invoke("--ci-first") == 0
    capsys.readouterr()
    fake.calls.clear()
    fake.asset_download_exit = 1
    assert fake.invoke("--resume") == 1
    output = capsys.readouterr()
    assert "asset unavailable" in output.err
    assert not fake.uploaded_names()
    assert PUBLISH not in output.out


@pytest.mark.parametrize("name", NAMES)
def test_rehashes_every_asset_after_preparing_notes_and_before_creating_draft(fake, capsys, monkeypatch, name):
    extract_notes = release_flow.ReleaseFlow.notes

    def change_evidence(flow):
        notes = extract_notes(flow)
        file = flow.evidence_dir / name
        if file.is_file():
            file.write_bytes(file.read_bytes() + b" ")
        return notes

    monkeypatch.setattr(release_flow.ReleaseFlow, "notes", change_evidence)
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert f"SHA-256 mismatch for {name}" in output.err
    assert PUBLISH not in output.out
    assert not fake.create_calls()


@pytest.mark.parametrize("owners", [b"54321\n", b"45678\n54321\n"])
def test_existing_lock_refuses_before_touching_evidence_and_explains_recovery(fake, capsys, monkeypatch, owners):
    fake.lock_path.parent.mkdir(parents=True)
    fake.lock_path.write_bytes(owners)
    monkeypatch.setattr(release_flow.psutil, "pid_exists", lambda pid: pid == 54321)
    assert fake.invoke() == 1
    output = capsys.readouterr()
    assert str(fake.lock_path) in output.err
    assert "PID 54321" in output.err
    assert "is running" in output.err
    assert fake.lock_path.read_bytes() == owners
    assert not fake.calls
    assert not fake.evidence.exists()


def test_dead_pid_lock_is_reported_and_reclaimed(fake, capsys, monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake, fake.sleeps.append)
    flow.lock_path.parent.mkdir(parents=True)
    flow.lock_path.write_text("54321\n", encoding="ascii")
    monkeypatch.setattr(release_flow.psutil, "pid_exists", lambda pid: pid == os.getpid())
    with flow.lock():
        assert "54321" in capsys.readouterr().err
        assert flow.lock_path.read_text(encoding="ascii").strip() == str(os.getpid())
        with pytest.raises(release_flow.FlowError, match="is running"), flow.lock():
            pytest.fail("second owner acquired the lock")
    assert not flow.lock_path.exists()


@pytest.mark.parametrize("content, gate_alive", [
    ("54321\n65432\n", False),  # a recorded gate PID: its descendants may outlive it
    ("garbage\n", False),       # unreadable owner
    ("", False),                # empty lock (create-then-write window of an older writer)
    ("54321\n", True),          # dead release PID, but a gate started before its PID was recorded
])
def test_lock_with_a_possible_live_gate_is_never_taken_over(fake, capsys, monkeypatch, content, gate_alive):
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake, fake.sleeps.append)
    flow.lock_path.parent.mkdir(parents=True)
    flow.lock_path.write_text(content, encoding="ascii")
    monkeypatch.setattr(release_flow.psutil, "pid_exists", lambda pid: False)
    monkeypatch.setattr(release_flow, "_live_gate_running", lambda: gate_alive)
    with pytest.raises(release_flow.FlowError, match="delete the lock"), flow.lock():
        pytest.fail("a possibly live gate's lock was taken over")
    assert flow.lock_path.read_text(encoding="ascii") == content
    assert "Taking over" not in capsys.readouterr().err


def test_live_gate_detector_sees_a_real_gate_process():
    gate = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "tools.live_gate"])
    try:
        assert release_flow._live_gate_running()
    finally:
        gate.kill()
        gate.wait()


def test_lock_records_current_pid_and_tolerates_a_missing_file_on_cleanup(fake):
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake, fake.sleeps.append)
    with flow.lock():
        assert flow.lock_path.read_text(encoding="ascii").strip() == str(os.getpid())
        flow.lock_path.unlink()
    assert not flow.lock_path.exists()


@pytest.mark.parametrize("resume", [False, True])
def test_remote_tag_appearing_after_fetch_blocks_manual_publish(fake, capsys, resume):
    if resume:
        assert fake.invoke("--ci-first") == 0
        capsys.readouterr()
        fake.calls.clear()
    fake.remote_tag_sha = SHA
    fake.remote_tag_on_read = fake.remote_tag_reads + 3
    assert fake.invoke("--resume" if resume else "--ci-first") == 1
    output = capsys.readouterr()
    assert f"remote tag {TAG} already exists" in output.err
    assert PUBLISH not in output.out
    assert len(fake.called("git", "ls-remote")) == 3
    assert fake.calls[-1] == ("git", "ls-remote", "--tags", "origin", f"refs/tags/{TAG}")
    assert not fake.lock_path.exists()


def test_main_moving_before_draft_creation_is_refused(fake, capsys):
    fake.move_on_fetch = 4
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert "origin/main" in output.err
    assert PUBLISH not in output.out
    assert not fake.create_calls()


class AbortValidation(BaseException):
    pass


@pytest.mark.parametrize("exception", [KeyboardInterrupt, AbortValidation])
@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
def test_parallel_interruption_stops_live_tree_saves_state_and_releases_lock(fake, capsys, monkeypatch, exception, windows):
    fake.hold_live = True
    fake.raise_while_polling = exception()
    fake.live_runner = release_flow.run
    signalled = []
    sigkill = getattr(release_flow.signal, "SIGKILL", 9)
    new_process_group = 0x200

    def popen(cmd, *, cwd, stdin, stdout, stderr, start_new_session, creationflags):
        assert cmd == [sys.executable, "-m", "tools.live_gate", "--yes", "--checkpoint", str(fake.checkpoint)]
        assert cwd == fake.root
        assert stdin == subprocess.DEVNULL
        assert stderr == subprocess.STDOUT
        assert start_new_session is not windows
        assert creationflags == (new_process_group if windows else 0)
        assert not stdout.closed
        fake.live_stream = stdout
        return FakeLive(fake)

    def killpg(pid, sig):
        assert fake.live_stream.closed
        signalled.append((pid, sig))
        fake.live_process.stop()

    monkeypatch.setattr(release_flow, "is_windows", lambda: windows)
    monkeypatch.setattr(release_flow.subprocess, "Popen", popen)
    monkeypatch.setattr(release_flow.subprocess, "CREATE_NEW_PROCESS_GROUP", new_process_group, raising=False)
    monkeypatch.setattr(release_flow.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(release_flow.signal, "SIGKILL", sigkill, raising=False)
    assert fake.invoke() == 1
    assert fake.live_process.terminated and fake.live_process.reaped
    assert fake.live_stream.closed
    assert fake.called("taskkill") == ([("taskkill", "/PID", str(FakeLive.pid), "/T", "/F")] if windows else [])
    assert signalled == ([] if windows else [(FakeLive.pid, sigkill)])
    assert fake.state()["live_status"] == "failed"
    assert fake.state()["evidence_sha256"] == {}
    assert not fake.lock_path.exists()
    output = capsys.readouterr()
    assert "interrupted" in output.err
    assert PUBLISH not in output.out
    assert not fake.create_calls()


def test_interrupt_during_timed_live_wait_after_green_ci_stops_the_tree(fake, capsys):
    fake.hold_live = True
    fake.wait_errors = [subprocess.TimeoutExpired("live_gate", release_flow.LIVE_WAIT_SECONDS), KeyboardInterrupt()]
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert "is green" in output.out
    assert "interrupted" in output.err
    assert PUBLISH not in output.out
    assert fake.wait_timeouts == [release_flow.LIVE_WAIT_SECONDS] * 3
    assert fake.live_process.terminated and fake.live_process.reaped
    assert fake.state()["live_status"] == "failed"
    assert not fake.lock_path.exists()


@pytest.mark.parametrize("child_exited", [True, False])
def test_windows_taskkill_128_is_tolerated_only_if_child_exited(fake, capsys, child_exited):
    fake.hold_live = True
    fake.raise_while_polling = KeyboardInterrupt()
    fake.taskkill_exit = 128
    fake.exit_during_taskkill = child_exited
    assert fake.invoke() == 1
    output = capsys.readouterr()
    assert ("interrupted" in output.err) is child_exited
    assert ("exited 128" in output.err) is not child_exited
    assert PUBLISH not in output.out
    assert fake.live_process.reaped
    assert fake.state()["live_status"] == "failed"
    # taskkill reporting an error leaves it unknown whether grandchildren of the gate are gone: the lock stays then.
    assert fake.lock_path.exists()  # tree termination unconfirmed (128 included): descendants may still run


@pytest.mark.parametrize("windows", [True, False], ids=["taskkill-fails", "signal-fails"])
def test_shutdown_deadline_retains_lock_when_live_gate_is_still_running(fake, capsys, monkeypatch, windows):
    fake.hold_live = True
    fake.raise_while_polling = KeyboardInterrupt()
    fake.live_never_exits = True
    fake.taskkill_exit = 128
    signals = []

    def killpg(pid, sig):
        signals.append(pid)
        raise PermissionError("signal rejected")

    monkeypatch.setattr(release_flow, "is_windows", lambda: windows)
    monkeypatch.setattr(release_flow.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(release_flow.signal, "SIGKILL", 9, raising=False)
    assert fake.invoke() == 1
    assert bool(fake.called("taskkill")) is windows
    assert signals == ([] if windows else [FakeLive.pid])
    assert fake.clock_seconds == release_flow.LIVE_STOP_SECONDS
    assert all(0 < timeout <= release_flow.LIVE_WAIT_SECONDS for timeout in fake.wait_timeouts)
    assert not fake.live_process.reaped
    assert fake.state()["live_status"] == "failed"
    assert fake.lock_path.is_file()
    output = capsys.readouterr()
    assert f"ERROR: Live gate PID {FakeLive.pid} is still running" in output.err
    assert "Provider quota may still be spent" in output.err
    assert str(fake.lock_path) in output.err
    assert PUBLISH not in output.out

    fake.calls.clear()
    assert fake.invoke("--resume") == 1
    assert "release lock already exists" in capsys.readouterr().err
    assert not fake.calls


@pytest.mark.parametrize("flags", [(), ("--resume",), ("--ci-first",)])
def test_dry_run_executes_nothing(fake, capsys, flags):
    assert fake.invoke("--dry-run", *flags) == 0
    assert not fake.calls
    assert not fake.evidence.exists()
    assert not fake.state_path.exists()
    assert not fake.lock_path.exists()
    output = capsys.readouterr().out
    for step in ("freeze", "squash", "prepare", "publish --stage-only", "publish --dispatch-dry-run", "flip"):
        assert step in output
    assert "Publishing is manual" not in output


def test_ci_first_waits_for_all_jobs_before_starting_live_gate(fake):
    assert fake.invoke("--ci-first") == 0
    jobs_call, = [call for call in fake.called("gh", "api") if call[-1].endswith("/jobs")]
    live_call, = fake.called(sys.executable, "-m", "tools.live_gate")
    assert fake.calls.index(jobs_call) < fake.calls.index(live_call)
    download, = fake.called("gh", "run", "download")
    assert fake.calls.index(jobs_call) < fake.calls.index(download) < fake.calls.index(live_call)


@pytest.mark.parametrize("status", ["queued", "completed"])
def test_adopts_exact_main_push_without_dispatch(fake, status):
    fake.event = "push"
    fake.listed_runs = [{"id": RUN_ID, "event": "push", "head_sha": SHA, "head_branch": "main",
                         "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}]
    fake.run_overrides[1] = {"status": status}
    fake.push_visible_after = 1
    assert fake.invoke("--ci-first") == 0
    assert not fake.dispatched
    assert fake.discovery_reads == 2
    assert fake.state()["ci_run_id"] == RUN_ID
    assert fake.called("gh", "run", "download")


def test_dispatches_full_matrix_for_non_candidate_push(fake):
    fake.previous_version = VERSION
    fake.listed_runs = [{"id": RUN_ID + 1, "event": "push", "head_sha": SHA, "head_branch": "main",
                         "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
                         "path": ".github/workflows/ci.yml", "run_attempt": 1, "status": "in_progress"}]
    flow = release_flow.ReleaseFlow(VERSION, fake.root, fake, fake.sleeps.append)
    with flow.lock():
        flow.preflight(resume=False)
        assert flow.select_ci(None).ci_run_id == RUN_ID
    assert fake.dispatched
    assert fake.discovery_reads == 0


def test_explicit_recovery_run_reuses_verified_rerun(fake):
    fake.attempt = 2
    assert fake.invoke("--ci-first", "--ci-run-id", str(RUN_ID)) == 0
    assert not fake.dispatched
    assert fake.state()["initial_ci_attempt"] == 2


@pytest.mark.parametrize("bad_report", [False, True])
def test_failed_live_resume_keeps_run_and_completed_stage(fake, capsys, bad_report):
    fake.live_exit = 1
    fake.live_completed = 1
    assert fake.invoke("--ci-first") == 1
    first = fake.evidence / release_flow.JUNIT_NAMES[0]
    digest = live_gate.file_digest(first)
    fake.live_exit = 0
    fake.live_completed = None
    fake.calls.clear()
    if bad_report:
        fake.bad_ci_report = matrix_junit_paths(Path("."))[-1].name
    assert fake.invoke("--resume") == int(bad_report)
    assert not fake.called("gh", "workflow", "run")
    assert live_gate.file_digest(first) == digest
    assert fake.live_stages_run == list(release_flow.JUNIT_NAMES[:1] if bad_report else release_flow.JUNIT_NAMES)
    output = capsys.readouterr()
    if bad_report:
        assert "missing" in output.err and fake.bad_ci_report in output.err
        assert not fake.called(sys.executable, "-m", "tools.live_gate")
        assert not fake.create_calls()
    else:
        assert fake.resuming_live
        assert PUBLISH in output.out


def test_invalid_version_is_usage_error(fake):
    with pytest.raises(SystemExit) as exc:
        release_flow.main(["run", "--version", "v1.2.3"], runner=fake, root=fake.root)
    assert exc.value.code == 2
    assert not fake.calls


def test_resume_and_ci_first_are_mutually_exclusive(fake, capsys):
    with pytest.raises(SystemExit) as exc:
        fake.invoke("--resume", "--ci-first")
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "--ci-first" in output.err and "--resume" in output.err and "not allowed" in output.err
    assert not fake.calls
    assert not fake.lock_path.exists()


def test_interrupt_during_launch_still_stops_the_gate_and_releases_the_lock(fake, capsys):
    fake.hold_live = True
    fake.interrupt_at_launch = True
    assert fake.invoke("--ci-first") == 1
    output = capsys.readouterr()
    assert "interrupted" in output.err
    assert fake.called("taskkill")  # the just-launched gate was registered and its tree stopped
    assert fake.live_process.terminated or fake.live_process.returncode is not None
    assert fake.state()["live_status"] == "failed"
    assert not fake.lock_path.exists()
    assert PUBLISH not in output.out

def test_tier_three_g3_can_start_before_full_review_finishes():
    proof = prepared_proof()
    release_flow.verify_preparation(proof, SHA, tier=3, g3=True)
    proof.pop("g3_opt_in")
    with pytest.raises(release_flow.FlowError, match="quota opt-in"):
        release_flow.verify_preparation(proof, SHA, tier=3, g3=True)


def prepared_proof(head=SHA):
    return {
        "head": head,
        "checks": {name: {"head": head, "sha256": "c" * 64, "outcome": "passed"}
                   for name in ("full-local-suite", "pyright", "cli-snapshot")},
        "g3_opt_in": True,
    }


def test_cli_capture_rejects_invalid_output():
    from tools import release_cli_capture

    capture = {name: "public help\n" for name in (*release_cli_capture.VARIANTS, "help")}
    assert release_cli_capture.capture_digest(capture)
    for output in ("", "Traceback (most recent call last):", "token=private-value"):
        with pytest.raises(ValueError):
            release_cli_capture.capture_digest(dict(capture, guide=output))
    capture.pop("guide")
    with pytest.raises(ValueError, match="variant"):
        release_cli_capture.capture_digest(capture)


def test_prepare_binds_cli_reviews_and_g3():
    proof = prepared_proof()
    release_flow.verify_preparation(proof, SHA, tier=3)
    snapshot = proof["checks"]["cli-snapshot"]
    for change in ({"head": OTHER_SHA}, {"outcome": "failed"}, {"sha256": ""}):
        checks = {**proof["checks"], "cli-snapshot": dict(snapshot, **change)}
        with pytest.raises(release_flow.FlowError, match="cli-snapshot"):
            release_flow.verify_preparation(dict(proof, checks=checks), SHA, tier=3)
    for name in proof["checks"]:
        checks = {key: value for key, value in proof["checks"].items() if key != name}
        with pytest.raises(release_flow.FlowError, match=name):
            release_flow.verify_preparation(dict(proof, checks=checks), SHA, tier=3)


@pytest.mark.parametrize(("flag", "stale"), [
    ("--g3-opt-in", False), ("--owner-ack-ag-exhausted", False), (None, False), (None, True),
])
def test_run_prepares_merged_head_from_ci(monkeypatch, capsys, flag, stale):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "sharded", lambda: True)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "preflight", lambda *args, **kwargs: None)
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    monkeypatch.setattr(flow, "main_sha", lambda: SHA)
    monkeypatch.setattr(flow, "first_parent", lambda: OTHER_SHA)
    for path in ("freeze_path", "live_checkpoint"):
        monkeypatch.setattr(flow, path, SimpleNamespace(is_file=lambda: False, unlink=lambda **kwargs: None))
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda root, head: None)
    monkeypatch.setattr(release_flow, "release_notes", lambda *_: "")
    monkeypatch.setattr(flow, "classify_head", lambda *args: {"tier": 3})
    monkeypatch.setattr(flow, "save_state", lambda _: None)
    monkeypatch.setattr(flow, "select_ci", lambda _: release_flow.State(SHA, RUN_ID))
    monkeypatch.setattr(flow, "validate", lambda *_: 1)
    drafts = []
    monkeypatch.setattr(flow, "prepare_draft", lambda *args: drafts.append(args))
    snapshot_calls = []
    monkeypatch.setattr(flow, "run", lambda cmd, **kwargs:
                        snapshot_calls.append(cmd[2:]) or subprocess.CompletedProcess(cmd, 0, b"snapshot", b""))
    records = {SHA: {
        "version": VERSION, "head": SHA, "path": "post_merge", "pr": 23,
        "proof": {"head": SHA, "g3_opt_in": True, "promotion_approval": "approved",
                  "ci": {"head": SHA, "run_id": RUN_ID, "attempt": 1}},
    }} if stale else {}
    monkeypatch.setattr(flow, "read_variable", lambda _: records.copy())
    monkeypatch.setattr(flow, "update_prepared", records.__setitem__)
    pr = {"number": 23, "merged": True, "merge_commit_sha": SHA, "labels": [],
          "head": {"repo": {"full_name": REPO}}, "base": {"ref": "main", "repo": {"full_name": REPO}}}
    attempt = 2 if stale else 1
    run = {"id": RUN_ID, "event": "push", "head_branch": "main", "head_sha": SHA, "run_attempt": attempt,
           "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
           "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}
    responses = {
        f"commits/{SHA}/pulls": [[dict(pr, merge_commit_sha=OTHER_SHA)], [pr]],
        "pulls/23": pr,
        candidate_runs_endpoint(SHA): [{"workflow_runs": [run]}],
        f"actions/runs/{RUN_ID}": run,
        f"actions/runs/{RUN_ID}/attempts/{attempt}/jobs": [
            {"jobs": [job(name.replace("candidate-merge", "windows-merge")) for name in REQUIRED_JOBS]},
        ],
    }
    if stale:
        responses[f"actions/runs/{RUN_ID}/attempts/1/jobs"] = [{"jobs": []}]
    monkeypatch.setattr(flow, "api", lambda endpoint, *flags: responses[endpoint])

    def construct(*args, owner_ack_ag_exhausted):
        assert owner_ack_ag_exhausted is (flag == "--owner-ack-ag-exhausted")
        return flow

    if stale:
        with pytest.raises(release_flow.StalePreparationCI,
                           match=f"Next: python -m tools.release_flow prepare --version {VERSION} --pr 23"):
            flow.prepared()
    monkeypatch.setattr(release_flow, "ReleaseFlow", construct)
    proceeds = flag is not None or stale
    assert release_flow.main(["run", "--version", VERSION, *([flag] if flag else [])]) == int(not proceeds)
    record = records[SHA]
    assert (record["pr"], record["path"]) == (23, "post_merge")
    assert record["proof"]["ci"] == {"head": SHA, "run_id": RUN_ID, "attempt": attempt}
    assert record["proof"].get("g3_opt_in", False) is proceeds
    if stale:
        assert record["proof"]["promotion_approval"] == "approved"
    assert snapshot_calls == [["tools.cli_snapshot", "--check"]]
    assert bool(drafts) is proceeds
    if not proceeds:
        assert capsys.readouterr().err.splitlines()[-2:] == [
            f"Next: python -m tools.release_flow run --version {VERSION}",
            "Add --g3-opt-in to spend live-gate quota.",
        ]


@pytest.mark.parametrize("command", ["freeze", "prepare"])
def test_release_next_command_keeps_g3_hint_separate(monkeypatch, capsys, command):
    flow = SimpleNamespace(lock=nullcontext, freeze=lambda: {"pr": 23}, prepare=lambda *a, **k: {"proof": {}})
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args, **kwargs: flow)
    assert release_flow.main([command, "--version", VERSION]) == 0
    output = capsys.readouterr()
    assert (output.err if command == "freeze" else output.out).splitlines() == [
        f"Next: python -m tools.release_flow "
        + (f"prepare --version {VERSION} --pr 23 --evidence evidence.json" if command == "freeze"
           else f"run --version {VERSION}"),
        "Add --g3-opt-in to spend live-gate quota.",
    ]


@pytest.mark.parametrize("matches", [0, 2])
def test_merged_pr_requires_one_match(monkeypatch, matches):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda root, head: None)
    rows = [{"number": n, "merge_commit_sha": SHA, "base": {"ref": "main"}} for n in range(1, matches + 1)]
    monkeypatch.setattr(flow, "api", lambda *args: [rows[:1], rows[1:]])
    with pytest.raises(release_flow.FlowError, match="expected one PR merged"):
        flow.merged_pr()


@pytest.mark.parametrize("changes", [
    {"conclusion": "cancelled"},
    {"status": "in_progress", "conclusion": None},
    {"head_branch": "wrong-branch"},
])
def test_preparation_ci_discovery_excludes_ineligible_runs(monkeypatch, changes):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    row = {"id": RUN_ID, "run_attempt": 1, "head_sha": SHA, "event": "push", "head_branch": "main",
           "status": "completed", "conclusion": "success",
           "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}
    monkeypatch.setattr(flow, "api", lambda *args: [{"workflow_runs": [dict(row, **changes)]}])
    monkeypatch.setattr(flow, "ci_run", lambda *args, **kwargs: pytest.fail("ineligible run reached verification"))
    with pytest.raises(release_flow.FlowError, match="need green full-suite"):
        flow.preparation_ci()


def test_premerge_preparation_still_requires_green_pr_ci(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(release_flow, "release_notes", lambda *_: "")
    monkeypatch.setattr(flow, "classify_head", lambda *args: {"tier": 3})
    monkeypatch.setattr(flow, "pr", lambda number: {"state": "open", "head": {"sha": SHA}, "labels": []})
    monkeypatch.setattr(flow, "preparation_ci", lambda: {"head": SHA, "run_id": RUN_ID, "attempt": 1})

    def api(endpoint, *flags):
        assert endpoint == candidate_runs_endpoint(SHA) + "&event=pull_request"
        return [{"workflow_runs": []}]

    monkeypatch.setattr(flow, "api", api)
    with pytest.raises(release_flow.FlowError, match="release PR is missing a green CI attempt"):
        flow.prepare(number=23)


@pytest.mark.parametrize("defect", ["wrong-head", "red", "skipped-inventory", "missing-shard", "rerun"])
def test_preparation_ci_rejects_invalid_evidence(monkeypatch, defect):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    row = {"run_attempt": 1, "status": "completed", "conclusion": "success"}
    if defect == "red":
        row["conclusion"] = "failure"
    jobs = dict.fromkeys(REQUIRED_JOBS, "success")
    if defect == "skipped-inventory":
        jobs["candidate-inventory"] = "skipped"
    if defect == "missing-shard":
        jobs.pop(CELL)
    rows = iter([row, dict(row, run_attempt=2)] if defect == "rerun" else [row, row])
    monkeypatch.setattr(flow, "ci_run", lambda *args, **kwargs: next(rows))
    monkeypatch.setattr(flow, "jobs", lambda *args: jobs)
    with pytest.raises(release_flow.FlowError, match="preparation CI head|need green full-suite|changed from attempt"):
        flow.preparation_ci(recorded={"head": OTHER_SHA if defect == "wrong-head" else SHA,
                                      "run_id": RUN_ID, "attempt": 1})


@pytest.mark.parametrize("stale_state", [True, False])
def test_stale_release_prints_fresh_command(monkeypatch, capsys, stale_state):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "check_main", lambda: None)
    monkeypatch.setattr(flow, "lock", nullcontext)
    monkeypatch.setattr(flow, "git", lambda *_: "")
    monkeypatch.setattr(flow, "release", lambda _: draft(OTHER_SHA))
    monkeypatch.setattr(flow, "state_path", SimpleNamespace(
        is_file=lambda: stale_state, read_text=lambda **kwargs: json.dumps({"head": OTHER_SHA}),
    ))
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args, **kwargs: flow)
    assert release_flow.main(["run", "--version", VERSION, "--resume", "--owner-ack-ag-exhausted"]) == 1
    err = capsys.readouterr().err
    assert ("archive" if stale_state else f"draft ID {RELEASE_ID}") in err
    assert f"Next: python -m tools.release_flow run --version {VERSION} --owner-ack-ag-exhausted\n" in err


def test_writer_family_fallback_review_needs_recorded_unavailable_families():
    # Keep the registry's test name until the former fallback requirement is retired.
    proof = dict(prepared_proof(), reviews=[{"fallback": True, "open_safety_findings": ["old finding"]}])
    release_flow.verify_preparation(proof, SHA, tier=3)
    release_flow.verify_preparation(proof, SHA, tier=3, g3=True)


def test_cli_capture_real_help_and_offline_views():
    from tools import release_cli_capture

    output = release_cli_capture.capture_checkout(release_flow.ROOT)
    assert "usage:" in output["help"]
    assert "usage:" in output["help monitor abandon"]
    assert json.loads(output["monitor-json"])
    assert output["monitor-compact"] != output["monitor-expanded"]
    assert output == release_cli_capture.capture_checkout(release_flow.ROOT)


def test_cli_capture_is_host_independent(monkeypatch, tmp_path):
    from tools import release_cli_capture, release_receipt

    first_root = tmp_path / "first"
    second_root = tmp_path / "long second root é" / "nested"
    for root in (first_root, second_root):
        root.mkdir(parents=True)
    host_config = second_root / ".peerhub" / "config" / "models.toml"
    host_config.parent.mkdir(parents=True)
    host_config.write_text('[dispatch]\nexclude_peers = ["cx"]\n', encoding="utf-8")
    temporary_directory = release_cli_capture.TemporaryDirectory
    run_child = subprocess.run

    def capture(temp_root, ram, busy, cores):
        facts = (
            "import os, psutil; from types import SimpleNamespace; "
            f"psutil.virtual_memory = lambda: SimpleNamespace(available={ram}); "
            f"psutil.cpu_percent = lambda **kwargs: {busy}; "
            f"psutil.cpu_count = os.cpu_count = lambda: {cores};\n"
        )

        def run_on_host(command, **kwargs):
            child = command.copy()
            child[child.index("-c") + 1] = facts + child[child.index("-c") + 1]
            return run_child(child, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(release_cli_capture, "TemporaryDirectory",
                          lambda **kwargs: temporary_directory(dir=temp_root, **kwargs))
            patch.setattr(release_cli_capture.subprocess, "run", run_on_host)
            for key in ("HOME", "USERPROFILE", "TMP", "TEMP", "PEERHUB_CONFIG_HOME", "CLAUDE_CONFIG_DIR"):
                patch.setenv(key, str(temp_root))
            patch.setenv("COLUMNS", str(cores * 10))
            patch.setenv("PEERHUB_MONITOR_VIEW", "plain" if cores == 2 else "rich")
            patch.setenv("TZ", "EST5" if cores == 2 else "JST-9")
            return release_cli_capture.capture_checkout(release_flow.ROOT)

    first = capture(first_root, 2**30, 91.0, 2)
    second = capture(second_root, 32 * 2**30, 7.0, 16)
    differing = sorted(name for name in first.keys() | second.keys() if first.get(name) != second.get(name))
    assert release_receipt.canonical_json(first) == release_receipt.canonical_json(second), differing
    plan = json.loads(first["diag-plan-json"])
    assert (plan["load"]["ram_free_gb"], plan["load"]["cpu_busy_pct"], plan["load"]["cpu_logical_cores"]) == (16, 12, 8)
    assert plan["store_selection"]["path"].startswith("<fixture>/")
    assert all(entry["path"].startswith("<fixture>/") for entry in plan["config_files"])
    assert json.loads(first["monitor-json"])["store_selection"]["path"].startswith("<fixture>/")


def test_prepare_rejects_unassigned_changelog_changes(tmp_path, monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, tmp_path, Fake(tmp_path), lambda _: None)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(f"## [Unreleased]\n\n### Fixes\n\n- Unassigned change.\n\n"
                         f"## [{VERSION}] - 2026-12-03\n\n- Release notes.\n", encoding="utf-8")
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "pr", lambda number: pytest.fail("unassigned change reached PR verification"))
    with pytest.raises(release_flow.FlowError, match="Unreleased"):
        flow.prepare({}, 1)


def released_changelog_root(root: Path) -> Path:
    """A root whose changelog has no Unreleased entries, independent of the live CHANGELOG.md."""
    (root / "CHANGELOG.md").write_text(f"## [Unreleased]\n\n## [{VERSION}] - 2026-12-03\n\n- Release notes.\n",
                                       encoding="utf-8")
    return root


def test_prepare_reruns_on_merged_sha(monkeypatch, tmp_path):
    proof = prepared_proof()
    with pytest.raises(release_flow.FlowError, match="head"):
        release_flow.verify_preparation(proof, OTHER_SHA, tier=3)
    merged = prepared_proof(OTHER_SHA)
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.root = released_changelog_root(tmp_path)
    flow.head = OTHER_SHA
    monkeypatch.setattr(release_flow, "release_notes", lambda *_: "")
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    monkeypatch.setattr(flow, "pr", lambda number: {"number": number, "merged": True, "merge_commit_sha": OTHER_SHA,
                                                  "labels": []})
    monkeypatch.setattr(flow, "check_pr", lambda *args, **kwargs: None)
    monkeypatch.setattr(flow, "classify_head", lambda *args: {
        "base": SHA, "tier": 3,
    })
    monkeypatch.setattr(flow, "first_parent", lambda: "d" * 40)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda root, head: None)
    records = {}
    monkeypatch.setattr(flow, "update_prepared", records.__setitem__)
    status = 1

    def snapshot(cmd, *, cwd):
        assert cmd == [sys.executable, "-m", "tools.cli_snapshot", "--check"]
        assert cwd == flow.root
        return subprocess.CompletedProcess(cmd, status, b"changed help" if status else b"", b"")

    monkeypatch.setattr(flow, "run", snapshot)
    with pytest.raises(release_flow.FlowError, match="changed help"):
        flow.prepare(merged, 12)
    assert not records
    status = 0
    with pytest.raises(release_flow.FlowError, match="head"):
        flow.prepare(proof, 12)
    assert not records
    record = flow.prepare(merged, 12)
    assert record["path"] == "post_merge"
    assert record["proof"]["checks"]["cli-snapshot"] == {
        "head": OTHER_SHA, "sha256": hashlib.sha256(b"").hexdigest(), "outcome": "passed",
    }
    assert set(records) == {OTHER_SHA}


def test_docs_only_cut_stops_before_bootstrap_tier_override(monkeypatch):
    flow = release_flow.ReleaseFlow(release_flow.release_ci.BOOTSTRAP_VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    monkeypatch.setattr(flow, "intake", lambda: {
        "base_tag": release_flow.release_ci.BOOTSTRAP_BASE_TAG, "base": OTHER_SHA,
    })
    monkeypatch.setattr(flow, "main_sha", lambda: SHA)
    monkeypatch.setattr(flow, "main_pushes", lambda _: [{"conclusion": "success"}])
    entry = release_flow.release_classify.DiffEntry(b"README.md", "100644", OTHER_SHA, "100644", SHA)
    monkeypatch.setattr(release_flow.release_classify, "read_diff", lambda *_: [entry])
    with pytest.raises(release_flow.FlowError, match="without a package release"):
        flow.classify_head([], None)


def test_freeze_replaces_pr_and_bounds_retries(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    actions = []
    monkeypatch.setattr(flow, "clear_freeze", lambda freeze: actions.append(("clear", freeze["number"])))
    monkeypatch.setattr(flow, "write_atomic", lambda *args: None)
    monkeypatch.setattr(flow, "gh", lambda *args: actions.append(args) or subprocess.CompletedProcess(args, 0, b""))
    record = {"number": 1, "integration_base": SHA, "pr": 23, "pr_run": 24, "candidate_run": 25, "base_moves": []}
    replacement = flow.invalidate_freeze(record, OTHER_SHA, "lost push race")
    assert replacement["branch"] == f"rel/{VERSION}-ff2"
    assert ("pr", "close", "23") in actions
    assert ("run", "cancel", "24") in actions and ("run", "cancel", "25") in actions
    assert flow.invalidate_freeze(replacement, SHA, "base moved")["path"] == "post_merge"
    assert flow.invalidate_freeze(record, OTHER_SHA, "UI merge")["path"] == "post_merge"
    assert actions.count(("clear", 1)) == 2
    frozen = dict(record, pr=23)
    monkeypatch.setattr(flow, "freeze_path", SimpleNamespace(read_bytes=lambda: json.dumps(frozen).encode()))
    monkeypatch.setattr(flow, "prepared", lambda: {"pr": 23, "path": "pre_merge"})
    bases = iter([SHA, OTHER_SHA])
    # Use distinct bases and candidate head to simulate a non-fast-forward rejection.
    flow.head = "e" * 40
    monkeypatch.setattr(flow, "fetch_main", lambda: None)
    monkeypatch.setattr(flow, "main_sha", lambda: next(bases))
    monkeypatch.setattr(flow, "on_main", lambda: False)
    monkeypatch.setattr(flow, "state_ci_run", lambda state: {"run_attempt": 1, "status": "completed", "conclusion": "success"})
    monkeypatch.setattr(release_flow.release_ci, "verify_frozen_candidate", lambda *args, **kwargs: None)
    def rejected_push(*args):
        assert args == ("push", "origin", f"{flow.head}:refs/heads/main")
        raise release_flow.FlowError("non-fast-forward")

    monkeypatch.setattr(flow, "git", rejected_push)
    state = release_flow.State(flow.head, RUN_ID, report_sha256={"result.xml": "f" * 64})
    with pytest.raises(release_flow.FlowError, match="fast-forward push failed"):
        flow.integrate(state)
    assert actions.count(("run", "cancel", "25")) == 3


def test_select_ci_dispatches_after_ordinary_sharded_push(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(flow, "_sharded", True)
    monkeypatch.setattr(release_flow, "version_changed", lambda *a, **k: False)
    push = {"id": RUN_ID, "run_attempt": 1, "status": "completed", "conclusion": "success"}
    dispatch = dict(push, id=RUN_ID + 1)
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(flow, "ci_run", lambda run_id, **kwargs: {RUN_ID: push, RUN_ID + 1: dispatch}[run_id])
    jobs = {name.replace("candidate-merge (", "windows-merge ("): "success" for name in REQUIRED_JOBS}
    monkeypatch.setattr(flow, "jobs", lambda *_a, **_kw: jobs)
    monkeypatch.setattr(flow, "dispatch", lambda: dispatch["id"])
    assert flow.select_ci(None).ci_run_id == dispatch["id"]


@pytest.mark.parametrize("recover", [True, False])
def test_select_ci_stops_at_reuse_without_dispatching(monkeypatch, recover):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    monkeypatch.setattr(release_flow, "version_changed", lambda *a, **k: True)
    push = {"id": RUN_ID, "run_attempt": 2, "status": "completed", "conclusion": "success"}
    source = dict(push, id=RUN_ID + 1, run_attempt=3, head_branch=f"rel/{VERSION}-ff1")
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(flow, "ci_run", lambda run_id, **kwargs: {RUN_ID: push, RUN_ID + 1: source}[run_id])
    monkeypatch.setattr(flow, "first_parent", lambda: OTHER_SHA)
    monkeypatch.setattr(release_flow.release_ci, "fetch_push_record",
                        lambda *args, **kwargs: reuse_push_record() if recover else None)
    monkeypatch.setattr(release_flow.release_ci, "verify_frozen_candidate", lambda *args, **kwargs: None)

    def jobs(run_id, attempt, *, attempts):
        attempts.update({"candidate-reuse": attempt, "ci-pass": attempt})
        return {"candidate-reuse": "success", "ci-pass": "success"}

    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "dispatch", lambda: pytest.fail("reuse must never dispatch"))
    if recover:
        assert flow.select_ci(None).ci_run_id == RUN_ID + 1
    else:
        with pytest.raises(release_flow.FlowError, match="reuse"):
            flow.select_ci(None)


@pytest.mark.parametrize("outcome", ["reuse", "ordinary", "failure", "cancelled", "foreign", "rerun", "timeout"])
def test_select_ci_waits_for_active_main_push(monkeypatch, capsys, outcome):
    elapsed = 0
    sleeps = []
    reads = []
    progress_times = []

    def sleep(seconds):
        nonlocal elapsed
        for line in capsys.readouterr().out.splitlines():
            assert f"main push CI run {RUN_ID} attempt 2" in line
            progress_times.append(elapsed)
        sleeps.append(seconds)
        elapsed += seconds

    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), sleep, clock=lambda: elapsed)
    flow.head, flow.repo = SHA, REPO
    repository = {"full_name": REPO}
    push = {"id": RUN_ID, "run_attempt": 2, "event": "push", "head_branch": "main", "head_sha": SHA,
            "path": ".github/workflows/ci.yml", "repository": repository, "head_repository": repository,
            "status": "in_progress", "conclusion": None}

    def api(endpoint, *flags):
        if endpoint == candidate_runs_endpoint(SHA):
            assert not reads, "selection should keep polling the identified run"
            return [{"workflow_runs": [push]}]
        if outcome == "ordinary" and endpoint == f"actions/runs/{RUN_ID + 1}":
            return dict(push, id=RUN_ID + 1, run_attempt=1, event="workflow_dispatch")
        assert endpoint == f"actions/runs/{RUN_ID}"
        reads.append(elapsed)
        if not elapsed:
            return dict(push, status="queued")
        if elapsed < 7 * 60 or outcome == "timeout":
            return push
        if outcome == "foreign":
            return dict(push, head_repository={"full_name": "fork/peerhub"})
        conclusion = outcome if outcome in {"failure", "cancelled"} else "success"
        return dict(push, status="completed", conclusion=conclusion,
                    run_attempt=3 if outcome == "rerun" else 2)

    def jobs(run_id, attempt, *, attempts):
        assert (run_id, attempt) == (RUN_ID, 2)
        assert outcome in {"ordinary", "reuse"}
        if outcome == "reuse":
            attempts.update({"candidate-reuse": attempt, "ci-pass": attempt})
            return {"candidate-reuse": "success", "ci-pass": "success"}
        return {
            name.replace("candidate-merge (", "windows-merge ("): "success"
            for name in REQUIRED_JOBS
        }

    def adopt_reuse(run, job_results, job_attempts):
        assert outcome == "reuse" and elapsed == 7 * 60
        assert run["id"] == RUN_ID and run["run_attempt"] == 2
        assert job_results["candidate-reuse"] == "success" and job_attempts["candidate-reuse"] == 2
        return release_flow.State(SHA, RUN_ID + 2, initial_ci_attempt=3)

    def dispatch():
        assert outcome == "ordinary" and elapsed == 7 * 60
        return RUN_ID + 1

    monkeypatch.setattr(flow, "_sharded", True)
    monkeypatch.setattr(release_flow, "version_changed", lambda *args, **kwargs: False)
    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "adopt_reuse", adopt_reuse)
    monkeypatch.setattr(flow, "dispatch", dispatch)

    if outcome in {"reuse", "ordinary"}:
        state = flow.select_ci(None)
        expected = (RUN_ID + 2, 3) if outcome == "reuse" else (RUN_ID + 1, 1)
        assert (state.ci_run_id, state.initial_ci_attempt) == expected
    else:
        messages = {"failure": "concluded failure", "cancelled": "concluded cancelled",
                    "foreign": "identity mismatch", "rerun": "changed attempt", "timeout": "timed out"}
        with pytest.raises(release_flow.FlowError, match=messages[outcome]):
            flow.select_ci(None)

    assert sleeps and set(sleeps) == {60}
    assert not capsys.readouterr().out
    assert progress_times == list(range(0, elapsed, 5 * 60))
    if outcome == "timeout":
        assert elapsed == 30 * 60
    else:
        assert reads == list(range(0, 7 * 60 + 1, 60))


@pytest.mark.parametrize("outcome", ["success", "failure", "wrong-job", "stale-attempt"])
def test_pr_gate_binds_to_the_pull_request_run(monkeypatch, outcome):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    pr = {"number": 23, "state": "open", "head": {"sha": SHA}}
    freeze = {"head": SHA, "pr": pr["number"]}
    monkeypatch.setattr(flow, "freeze_path", SimpleNamespace(
        is_file=lambda: True, read_bytes=lambda: json.dumps(freeze).encode(),
    ))
    repository = {"full_name": REPO}
    pr_run = {"id": RUN_ID, "run_attempt": 2, "event": "pull_request", "head_sha": SHA,
              "path": ".github/workflows/ci.yml", "pull_requests": [{"number": pr["number"]}],
              "repository": repository, "head_repository": repository,
              "status": "completed", "conclusion": "success"}
    dispatch = dict(pr_run, id=RUN_ID + 1, event="workflow_dispatch")
    unrelated_pr = dict(pr_run, id=RUN_ID + 2, pull_requests=[{"number": 24}])

    def api(endpoint, *flags):
        if endpoint.startswith("commits/"):
            check = {"name": "ci-pass", "app": {"slug": "github-actions"}, "conclusion": "success"}
            return [{"check_runs": [check] * (2 if outcome == "success" else 1)}]
        if endpoint == candidate_runs_endpoint(SHA) + "&event=pull_request":
            return [{"workflow_runs": [unrelated_pr, dispatch, pr_run]}]
        if endpoint == f"actions/runs/{RUN_ID}/attempts/2/jobs":
            result = job("ci-pass", "failure" if outcome == "failure" else "success")
            result["run_id"] = RUN_ID + 1 if outcome == "wrong-job" else RUN_ID
            return [{"jobs": [result]}]
        assert endpoint == f"actions/runs/{RUN_ID}"
        return dict(pr_run, run_attempt=3) if outcome == "stale-attempt" else pr_run

    monkeypatch.setattr(flow, "api", api)
    if outcome == "success":
        flow.check_pr(pr, merged=False)
    else:
        with pytest.raises(release_flow.FlowError, match="PR .*CI|PR .*ci-pass"):
            flow.check_pr(pr, merged=False)


@pytest.mark.parametrize("case", [
    "squash", "same-head-merge", "newer-unrelated", "explicit-association", "other-pr-run",
    "other-pr-binding", "explicit-other-pr", "no-record", "wrong-head", "wrong-bound-head",
    "fork", "wrong-attempt", "stale-attempt", "open-without-pulls",
])
def test_prepare_binds_merged_pr_ci_to_the_run_recorded_while_open(monkeypatch, tmp_path, case):
    from tools import release_receipt

    monkeypatch.setattr(release_flow, "release_notes", lambda *_: "")
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.root = released_changelog_root(tmp_path)
    flow.head, flow.repo = SHA, REPO
    pr = {"number": 23, "state": "open", "merged": False, "labels": [],
          "head": {"sha": SHA, "ref": "rel/0.30.5"}}
    repository = {"full_name": REPO}
    pr_run = {"id": RUN_ID, "run_attempt": 1, "event": "pull_request", "head_sha": SHA,
              "head_branch": pr["head"]["ref"],
              "path": ".github/workflows/ci.yml", "pull_requests": [{"number": 23}],
              "repository": repository, "head_repository": repository,
              "status": "completed", "conclusion": "success"}
    runs = [pr_run]
    rows = {}

    def api(endpoint, *flags):
        if endpoint == candidate_runs_endpoint(SHA) + "&event=pull_request":
            return [{"workflow_runs": runs}]
        if endpoint == f"actions/runs/{RUN_ID}/attempts/1/jobs":
            return [{"jobs": [job("ci-pass", "success")]}]
        assert endpoint == f"actions/runs/{RUN_ID}"
        if case == "stale-attempt" and pr["merged"]:
            return dict(pr_run, run_attempt=2)
        return pr_run

    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "check_checkout", lambda: None)
    monkeypatch.setattr(flow, "run", lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, b"", b""))
    monkeypatch.setattr(flow, "pr", lambda number: pr)
    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "freeze_path", SimpleNamespace(is_file=lambda: False))
    monkeypatch.setattr(flow, "prepared_lock", nullcontext)
    monkeypatch.setattr(flow, "read_variable", lambda name: dict(rows))
    monkeypatch.setattr(flow, "write_variable", lambda name, value: rows.update(value))
    monkeypatch.setattr(flow, "first_parent", lambda: OTHER_SHA)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda root, head: None)
    monkeypatch.setattr(release_flow.release_classify, "read_diff", lambda *args: [])
    monkeypatch.setattr(flow, "classify_head", lambda *args: {
        "base": OTHER_SHA, "tier": 3,
        "classification": release_receipt.classification_inputs(
            OTHER_SHA, flow.head, release_receipt.diff_digest([]), [],
        ),
    })

    def prepare_current_head():
        return flow.prepare(prepared_proof(flow.head), pr["number"])

    assert prepare_current_head()["path"] == "pre_merge"
    binding = {"pr": 23, "head": SHA, "run_id": RUN_ID, "attempt": 1}
    assert rows[SHA]["pr_ci"] == binding
    if case != "open-without-pulls":
        flow.head = SHA if case == "same-head-merge" else "c" * 40
        pr.update(state="closed", merged=True, merge_commit_sha=flow.head)
    if case != "explicit-association":
        pr_run["pull_requests"] = []

    if case == "other-pr-run":
        # PR #24 reused the same branch, SHA and repository, but ran against a different base.
        runs[:] = [dict(pr_run, id=RUN_ID + 1)]
    elif case == "other-pr-binding":
        rows[SHA] = dict(rows[SHA], pr=24, pr_ci=dict(binding, pr=24))
    elif case == "explicit-other-pr":
        pr_run["pull_requests"] = [{"number": 24}]
    elif case == "newer-unrelated":
        runs.insert(0, dict(pr_run, id=RUN_ID + 1, conclusion="failure"))
    elif case in {"no-record", "explicit-association"}:
        rows.clear()
    elif case == "wrong-head":
        pr_run["head_sha"] = OTHER_SHA
    elif case == "wrong-bound-head":
        rows[SHA]["pr_ci"] = dict(binding, head=OTHER_SHA)
    elif case == "fork":
        pr_run["head_repository"] = {"full_name": "fork/peerhub"}
    elif case == "wrong-attempt":
        pr_run["run_attempt"] = 2

    if case in {"squash", "same-head-merge", "newer-unrelated", "explicit-association"}:
        record = prepare_current_head()
        assert record["path"] == "post_merge"
        assert flow.prepared() == record
    else:
        message = {"stale-attempt": "changed while verifying ci-pass",
                   "open-without-pulls": "missing a green CI attempt"}.get(case, "run prepare while the PR is open")
        with pytest.raises(release_flow.FlowError, match=message):
            prepare_current_head()


def reuse_push_record():
    return {"repository": REPO, "ref": "refs/heads/main", "before": OTHER_SHA, "after": SHA,
            "run_id": RUN_ID, "attempt": 2, "reuse_run_id": RUN_ID + 1, "reuse_run_attempt": 3}


@pytest.mark.parametrize("problem", [None, "missing-source", "wrong-push", "rerun", "earlier-job"])
def test_adoption_uses_the_verified_reuse_source(monkeypatch, problem):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    push = {"id": RUN_ID, "run_attempt": 2, "event": "push", "status": "completed", "conclusion": "success"}
    record = reuse_push_record()
    if problem == "missing-source":
        record.pop("reuse_run_id")
    elif problem == "wrong-push":
        record["attempt"] = 1
    branch = f"rel/{VERSION}-ff1"
    repository = {"full_name": REPO}
    source = {"id": RUN_ID + 1, "run_attempt": 4 if problem == "rerun" else 3,
              "head_sha": SHA, "head_branch": branch, "event": "workflow_dispatch",
              "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
              "repository": repository, "head_repository": repository}
    monkeypatch.setattr(flow, "first_parent", lambda: OTHER_SHA)
    monkeypatch.setattr(flow, "main_pushes", lambda: [push])
    monkeypatch.setattr(release_flow, "version_changed", lambda *args, **kwargs: True)
    monkeypatch.setattr(release_flow.release_ci, "verify_frozen_candidate", lambda *args, **kwargs: None)

    def fetch_push_record(repo, run_id, attempt, *, commit):
        assert (repo, run_id, attempt, commit) == (REPO, RUN_ID, 2, SHA)
        return record

    def api(endpoint, *flags):
        if endpoint == f"actions/runs/{RUN_ID}":
            return dict(push, head_sha=SHA, head_branch="main", path=".github/workflows/ci.yml",
                        repository=repository, head_repository=repository)
        assert endpoint == f"actions/runs/{RUN_ID + 1}"
        return source

    def jobs(run_id, attempt, *, attempts=None):
        assert (run_id, attempt) == (RUN_ID, 2)
        if attempts is not None:
            attempts.update({"candidate-reuse": 1 if problem == "earlier-job" else 2, "ci-pass": 2})
        return {"candidate-reuse": "success", "ci-pass": "success"}

    monkeypatch.setattr(release_flow.release_ci, "fetch_push_record", fetch_push_record)
    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "dispatch", lambda: pytest.fail("reuse must never dispatch"))
    monkeypatch.setattr(release_flow.release_ci, "find_reusable_candidate",
                        lambda *args, **kwargs: pytest.fail("adoption must use the verified source"))
    if problem:
        with pytest.raises(release_flow.FlowError, match="reuse"):
            flow.select_ci(None)
    else:
        state = flow.select_ci(None)
        assert (state.ci_run_id, state.initial_ci_attempt, state.candidate_branch) == (RUN_ID + 1, 3, branch)


@pytest.mark.parametrize("branch", [f"rel/{VERSION}-ff2", "rel/9.9.9-ff2"])
def test_ci_run_checks_frozen_branch_version(monkeypatch, branch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    repository = {"full_name": REPO}
    row = {"id": RUN_ID, "head_branch": branch, "head_sha": SHA, "event": "workflow_dispatch",
           "path": ".github/workflows/ci.yml", "repository": repository, "head_repository": repository}
    monkeypatch.setattr(flow, "api", lambda endpoint: row)
    if branch == f"rel/{VERSION}-ff2":
        assert flow.ci_run(RUN_ID, branch=branch) == row
    else:
        with pytest.raises(release_flow.FlowError, match="identity mismatch"):
            flow.ci_run(RUN_ID, branch=branch)


def test_r17_holds_when_dispatch_races_main(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    main = iter([SHA, OTHER_SHA])
    monkeypatch.setattr(flow, "fetch_main", lambda: None)
    monkeypatch.setattr(flow, "git", lambda *a: next(main))
    monkeypatch.setattr(flow, "gh", lambda *a: subprocess.CompletedProcess(a, 0, RUN_URL.encode()))
    with pytest.raises(release_flow.FlowError, match="re-cut"):
        flow.dispatch()


def test_prepared_map_survives_interruption_and_later_cuts(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    rows = {}
    interruption = True

    def put(name, value):
        nonlocal interruption
        assert name == "PEERHUB_RELEASE_PREPARED"
        rows.clear()
        rows.update(value)
        if interruption:
            interruption = False
            raise KeyboardInterrupt

    monkeypatch.setattr(flow, "read_variable", lambda name: dict(rows))
    monkeypatch.setattr(flow, "write_variable", put)
    from threading import Lock
    local_lock = Lock()
    monkeypatch.setattr(flow, "prepared_lock", lambda: local_lock)
    with pytest.raises(KeyboardInterrupt):
        flow.update_prepared(SHA, {"version": VERSION})
    heads = [digit * 40 for digit in "bcd"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda head: flow.update_prepared(head, {"version": VERSION}), heads))
    assert rows[SHA] == {"version": VERSION}
    assert set(rows) == {SHA, *heads}
    flow.update_prepared(heads[-1], {"version": VERSION}, closed={heads[0]})
    assert set(rows) == {SHA, *heads[1:]}
    monkeypatch.setattr(flow, "write_variable", lambda name, value: None)
    with pytest.raises(release_flow.FlowError, match="read back"):
        flow.update_prepared("e" * 40, {"version": VERSION})


@pytest.mark.parametrize("delayed", [False, True])
def test_publish_stage_only_then_flip_once(monkeypatch, delayed):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    state = release_flow.State(SHA, RUN_ID, release_id=RELEASE_ID)
    release = draft(names=())
    events = []
    raw = b"canonical receipt"
    monkeypatch.setattr(flow, "release_by_id", lambda rid: release)
    monkeypatch.setattr(flow, "publication_receipt", lambda state: raw)
    monkeypatch.setattr(flow, "persist_receipt", lambda data: events.append("persist"))

    def upload(rid, name):
        events.append("upload")
        release["assets"].append({"name": name, "id": 99, "state": "uploaded"})

    def api_bytes(endpoint, *flags):
        assert endpoint == "releases/assets/99"
        return raw

    def flip(endpoint, *flags):
        assert endpoint == f"repos/{REPO}/releases/{RELEASE_ID}"
        events.append("flip")
        if not delayed:
            release["draft"] = False
        raise subprocess.TimeoutExpired("patch", 10)

    monkeypatch.setattr(flow, "upload_asset", upload)
    monkeypatch.setattr(flow, "api_bytes", api_bytes)
    monkeypatch.setattr(flow, "api_request", flip)
    monkeypatch.setattr(flow, "save_state", lambda state: None)
    monkeypatch.setattr(flow, "check_publish_ancestry", lambda: None)
    monkeypatch.setattr(flow, "check_remote_tag", lambda: None)
    monkeypatch.setattr(flow, "verify_dry_run", lambda run, state: events.append("dry-run"))
    monkeypatch.setattr(flow, "check_verified_draft", lambda latest, snapshot: None)
    monkeypatch.setattr(flow, "main_pushes", lambda: [{"status": "in_progress", "conclusion": None}])
    flow.publish(state, stage_only=True)
    assert events == ["persist", "upload"]
    release["assets"].append(dict(release["assets"][0], id=100))
    with pytest.raises(release_flow.FlowError, match="exactly one"):
        flow.publish(state, stage_only=True)
    release["assets"].pop()
    monkeypatch.setattr(flow, "publication_receipt", lambda state: b"changed receipt")
    with pytest.raises(release_flow.FlowError, match="bytes differ"):
        flow.publish(state, stage_only=True)
    monkeypatch.setattr(flow, "publication_receipt", lambda state: raw)
    for push in ({"status": "in_progress"}, {"status": "completed", "conclusion": "failure"}):
        monkeypatch.setattr(flow, "main_pushes", lambda: [push])
        with pytest.raises(release_flow.FlowError, match="main push"):
            flow.publish(state, dry_run_id=51)
    monkeypatch.setattr(flow, "main_pushes", lambda: [{"status": "completed", "conclusion": "success"}])
    if delayed:
        with pytest.raises(subprocess.TimeoutExpired):
            flow.publish(state, dry_run_id=51)
        with pytest.raises(release_flow.FlowError, match="uncertain flip"):
            flow.publish(state, dry_run_id=51)
        release["draft"] = False
    else:
        flow.publish(state, dry_run_id=51)
    flow.publish(state, dry_run_id=51)
    assert events.count("upload") == events.count("flip") == 1


@pytest.mark.parametrize("change", ["g3", "g3-digest", "metadata", "carried-over", "none"])
def test_publish_rejects_changed_verified_draft(monkeypatch, change):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    state = release_flow.State(SHA, RUN_ID, release_id=RELEASE_ID, staged_asset_id=99, dry_run_id=51)
    release = draft()
    release.update(updated_at="2026-12-03T00:00:00Z", name="Release")
    for index, asset in enumerate(release["assets"], start=1):
        asset["id"] = index
    release["assets"].append({"name": "release-receipt.json", "id": 99})
    for asset in release["assets"]:
        asset.update(state="uploaded", size=5, digest=f"sha256:{hashlib.sha256(b'bytes').hexdigest()}")
    verified = dict(release, assets=[dict(asset) for asset in release["assets"]])
    run = dict(id=51, head_sha=SHA, event="workflow_dispatch", path=".github/workflows/publish.yml",
               status="completed", conclusion="success", run_attempt=2, repository={"full_name": REPO},
               head_repository={"full_name": REPO})

    def api(endpoint, *flags):
        if endpoint == "actions/runs/51":
            return run
        if change == "g3":
            next(a for a in release["assets"] if a["name"] == "g3.xml")["id"] = 100
        elif change == "g3-digest":
            next(a for a in release["assets"] if a["name"] == "g3.xml")["digest"] = "sha256:" + "a" * 64
        elif change == "metadata":
            release["name"] = "Changed draft"
        return [{"jobs": [dict(name=name, head_sha=SHA, run_id=51, status="completed", conclusion="success",
                               run_attempt=1 if change == "carried-over" and name == "live-validation" else 2)
                          for name in ("verify", "draft-release", "candidate-ci", "live-validation",
                                       "build", "release-evidence")]}]

    monkeypatch.setattr(flow, "api", api)
    monkeypatch.setattr(flow, "read_verified_draft", lambda *a: release_flow.release_ci.DraftReleaseSnapshot(
        verified, dict.fromkeys(release_flow.release_ci.REQUIRED_RELEASE_ASSETS, b"bytes")))
    monkeypatch.setattr(flow, "release_by_id", lambda rid: release)
    monkeypatch.setattr(flow, "receipt_asset", lambda *a: 99)
    monkeypatch.setattr(flow, "publication_receipt", lambda s: b"receipt")
    for method in ("check_publish_ancestry", "check_main_health_for_publish", "check_remote_tag",
                   "persist_receipt", "save_state"):
        monkeypatch.setattr(flow, method, lambda *a: None)
    def patch(*args):
        assert change == "none", "changed draft reached PATCH"
        assert args[0] == f"repos/{REPO}/releases/{RELEASE_ID}"
        release["draft"] = False
        return subprocess.CompletedProcess(args, 0, b"")

    monkeypatch.setattr(flow, "api_request", patch)
    if change == "none":
        flow.publish(state)
        assert release["draft"] is False
    else:
        with pytest.raises(release_flow.FlowError, match="verified draft|current.*live-validation"):
            flow.publish(state)


def test_publish_dispatch_binds_draft_id_and_tag(monkeypatch):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head, flow.repo = SHA, REPO
    state = release_flow.State(SHA, RUN_ID, release_id=RELEASE_ID, staged_asset_id=99)
    monkeypatch.setattr(flow, "check_publish_ancestry", lambda: None)
    monkeypatch.setattr(flow, "release_by_id", lambda rid: draft())
    monkeypatch.setattr(flow, "publication_receipt", lambda state: b"receipt")
    monkeypatch.setattr(flow, "persist_receipt", lambda raw: None)
    monkeypatch.setattr(flow, "receipt_asset", lambda release, raw: 99)
    monkeypatch.setattr(flow, "check_draft", lambda release: None)
    monkeypatch.setattr(flow, "main_sha", lambda: SHA)
    monkeypatch.setattr(flow, "save_state", lambda state: None)

    def dispatch(workflow, ref, *inputs):
        assert workflow == "publish.yml"
        assert ref == "main"
        assert inputs == (f"release_id={RELEASE_ID}", f"release_tag={TAG}")
        return 51

    monkeypatch.setattr(flow, "dispatch_workflow", dispatch)
    flow.publish(state, dispatch_dry_run=True)
    assert state.dry_run_id == 51


def test_candidate_report_binds_effective_merge_attempt(tmp_path):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    flow.head = SHA
    report = tmp_path / "g2-rc-matrix-windows-latest-py3.14.xml"
    suite = ET.fromstring(f"""<testsuite><properties>
        <property name="shard.commit" value="{SHA}" />
        <property name="shard.run_id" value="{RUN_ID}" />
        <property name="shard.attempt" value="1" />
        <property name="shard.cell" value="windows-latest-py3.14" />
        </properties></testsuite>""")
    add_required_release_cases(suite)
    ET.ElementTree(suite).write(report, encoding="utf-8")
    lane = "candidate-merge (windows-latest, 3.14)"
    flow.check_report_provenance([report], RUN_ID, {lane: 1})
    with pytest.raises(release_flow.FlowError, match="effective run, attempt or cell"):
        flow.check_report_provenance([report], RUN_ID, {lane: 2})


@pytest.mark.parametrize("status", [403, 422, None])
def test_definitive_draft_rejection_allows_resume(monkeypatch, status):
    flow = release_flow.ReleaseFlow(VERSION, Path("."), Fake(Path(".")), lambda _: None)
    state = release_flow.State(SHA, RUN_ID)
    persisted = []
    monkeypatch.setattr(flow, "save_state", lambda row: persisted.append(row.create_sent))

    def request(path, *flags):
        if status is None:
            raise subprocess.TimeoutExpired("create", 10)
        return subprocess.CompletedProcess(("gh", "api"), 1, f"HTTP/2.0 {status} Rejected\r\n".encode(), b"denied")

    flow.repo = REPO
    flow.head = SHA
    monkeypatch.setattr(flow, "api_request", request)
    with pytest.raises((release_flow.FlowError, subprocess.TimeoutExpired)):
        flow.create_draft(state, Path("notes.md"))
    assert persisted == ([True] if status is None else [True, False])


def test_timing_keeps_retries_and_wall_time():
    events = [
        {"stage": "candidate", "attempt": 1, "queued": 10, "started": 12, "finished": 20, "outcome": "cancelled"},
        {"stage": "candidate", "attempt": 2, "queued": 20, "started": 24, "finished": 30, "outcome": "success"},
        {"stage": "g3", "attempt": 1, "queued": 13, "started": 13, "finished": 26, "outcome": "success"},
    ]
    timing = release_flow.timing_report(events, classified=0, frozen=10, pypi=35)
    assert [row["queue_seconds"] for row in timing["attempts"]] == [2, 4, 0]
    assert [row["execution_seconds"] for row in timing["attempts"]] == [8, 6, 13]
    assert timing["verify_wall_seconds"] == 20
    assert timing["frozen_to_pypi_seconds"] == 25
    assert timing["classify_to_pypi_seconds"] == 35



def test_carried_over_job_keeps_its_own_attempt_locally(monkeypatch):
    fake = Fake(Path("."))
    flow = release_flow.ReleaseFlow(VERSION, Path("."), fake, lambda _: None)
    flow.repo = REPO
    flow.head = SHA
    carried = dict(fake.jobs[1][0], run_attempt=1)
    later = [dict(item, run_attempt=2) for item in fake.jobs[1][1:]]
    monkeypatch.setattr(flow, "api", lambda path, *flags: [{"jobs": [carried, *later]}])
    attempts: dict[str, int] = {}
    flow.jobs(RUN_ID, 2, attempts=attempts)
    assert attempts[carried["name"]] == 1
    assert all(attempts[item["name"]] == 2 for item in later)
