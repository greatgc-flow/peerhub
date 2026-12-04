"""Cutover gate item 6: candidate-matched verification. Evidence must be a current PASS bound to the exact candidate
(source revision, package digests); freshness comes ONLY from the policy file.
Synthetic JUnit + a fake dist directory keep this fast; oracles are literal expectations, not the tool's own functions."""
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

import pytest
import yaml

from tests.communication.harness.pkg_env import REPO
from tests.communication.package.test_rel_007_evidence_bundle import M23_CATALOG, all_ids, junit
from tools import release_evidence as ev

pytestmark = [pytest.mark.package, pytest.mark.evidence]

SHA = "a" * 40
NOW = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)
POLICY = REPO / ev.POLICY_REL
RELEASE_POLICY = REPO / "docs/m1_impl/release-policy.json"
TTL = json.loads(RELEASE_POLICY.read_text(encoding="utf-8"))["policy_ttl_seconds"]


@pytest.mark.parametrize("problem", [None, "missing", "mismatched", "stale"])
def test_candidate_ci_preflight_requires_every_current_exact_sha_report(monkeypatch, capsys, problem):
    paths = ev.matrix_junit_paths(Path("ci-junit"))
    changed = paths[-1]
    monkeypatch.setattr(Path, "is_file", lambda self: self != changed or problem != "missing")
    monkeypatch.setattr(ev, "_now", lambda: NOW)

    def properties(path):
        sha = "b" * 40 if path == changed and problem == "mismatched" else SHA
        time = NOW - timedelta(seconds=TTL + 1) if path == changed and problem == "stale" else NOW
        return {"gate": "G2", "source_revision": sha, "stamped_at": time.isoformat(),
                "id": ev.candidate_id({"source_revision": sha})}

    monkeypatch.setattr(ev, "_bound_props", properties)
    args = ["--verify-ci-junit", "ci-junit", "--commit", SHA, "--release-policy", str(RELEASE_POLICY)]
    assert ev.main(args) == (0 if problem is None else 1)
    if problem:
        err = capsys.readouterr().err
        assert changed.name in err and problem in err


def make_dist(path, payload=b"wheel-bytes"):
    version = ev.source_version(REPO)
    path.mkdir(exist_ok=True)
    (path / f"peerhub-{version}-py3-none-any.whl").write_bytes(payload)
    (path / f"peerhub-{version}.tar.gz").write_bytes(payload + b"-sdist")
    return path


def test_synthetic_dist_uses_the_checkout_version_at_build_time(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    package = checkout / "peerhub"
    package.mkdir(parents=True)
    monkeypatch.setattr(sys.modules[__name__], "REPO", checkout)
    for version in ("1.2.3", "1.2.4"):
        (package / "_version.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
        dist = make_dist(tmp_path / version)
        assert {p.name for p in dist.iterdir()} == {f"peerhub-{version}-py3-none-any.whl", f"peerhub-{version}.tar.gz"}


def policy_with(tmp_path, name, **over):
    p = json.loads(POLICY.read_text(encoding="utf-8"))
    p.update(over)
    f = tmp_path / name
    f.write_text(json.dumps(p, indent=2), encoding="utf-8")
    return f


def release_policy(tmp_path, name, ttl="keep", **over):
    p = json.loads(RELEASE_POLICY.read_text(encoding="utf-8"))
    if ttl is None:
        p.pop("policy_ttl_seconds", None)
    elif ttl != "keep":
        p["policy_ttl_seconds"] = ttl
    p.update(over)
    f = tmp_path / name
    f.write_text(json.dumps(p, indent=2), encoding="utf-8")
    return f


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.dist = make_dist(tmp_path / "dist")
        self.policy = POLICY
        self.n = 0

    def evidence(self, outcomes=None, *, age=0, commit=SHA, dist="same", repo=REPO, stamp=True, policy=None, gate="G4", stamp_gate=None):
        self.n += 1
        j = junit(self.tmp / f"{gate.lower()}-{self.n}.xml", outcomes or {i: "passed" for i in all_ids(live=True)})  # the name says which gate
        if stamp:
            ev.stamp_junit(j, commit=commit, gate=stamp_gate or gate, repo_root=repo, dist_dir=self.dist if dist == "same" else dist,
                           policy_path=policy or self.policy, at=NOW - timedelta(seconds=age))
        return j

    def manifest(self, junits, **kw):
        kw.setdefault("commit", SHA)
        return ev.build_manifest(repo_root=REPO, junit_paths=junits, dist_dir=self.dist, candidate=True, policy_path=kw.pop("policy", self.policy),
                                 release_policy=kw.pop("release", RELEASE_POLICY), now=NOW, **kw)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def _matrix_case_file(env, name, outcome, reason="", classname="tests.package.matrix"):
    """Independent XML case oracle; retain candidate stamp but replace REL-010 cases."""
    path = env.evidence()
    tree = ET.parse(path)
    suite = next(tree.getroot().iter("testsuite"))
    for case in list(suite.findall("testcase")):
        if case.get("name", "").startswith("test_rel_010_"):
            suite.remove(case)
    case = ET.SubElement(suite, "testcase", classname=classname, name=name)
    if outcome != "passed":
        ET.SubElement(case, outcome, message=reason)
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return path


@pytest.mark.parametrize("reason", [
    "CI-ONLY[python=3.12;os=ubuntu-latest]: VERIFIED-CI (archive)",
    "CI-ONLY[python=3.12;os=ubuntu-latest]: VERIFIED-LOCAL (archive)",
    "CI-ONLY[python=3.12;os=ubuntu-latest]: UNVERIFIED current candidate",
])
def test_rel_007_candidate_matrix_skip_never_borrows_another_case_pass(env, reason):
    skipped = _matrix_case_file(env, "test_rel_010_matrix[py3.12-ubuntu-latest]", "skipped", reason)
    unrelated = _matrix_case_file(env, "test_rel_010_archive_metadata_is_valid", "passed")
    manifest = env.manifest([skipped, unrelated])
    assert not manifest["release_ready"]
    assert manifest["unverified_blocking_tests"]["REL-010"] == "not_verified"


def test_rel_007_candidate_matrix_exact_identity_pass_cannot_hide_skip(env):
    name = "test_rel_010_matrix[py3.12-ubuntu-latest]"
    skipped = _matrix_case_file(env, name, "skipped", "CI-ONLY[python=3.12;os=ubuntu-latest]: UNVERIFIED current candidate")
    executed = _matrix_case_file(env, name, "passed")
    assert not env.manifest([skipped, executed])["release_ready"]


@pytest.mark.parametrize("change", ["classname", "param", "archive", "ordinary_skip", "live_skip", "failure", "error"])
def test_rel_007_candidate_matrix_identity_and_real_failures_remain_blocking(env, change):
    name = "test_rel_010_matrix[py3.12-ubuntu-latest]"
    reason = "CI-ONLY[python=3.12;os=ubuntu-latest]: UNVERIFIED current candidate"
    outcome = "skipped"
    if change == "archive":
        reason = "CI-ONLY[python=3.12;os=ubuntu-latest]: VERIFIED-CI (archive)"
    elif change == "ordinary_skip":
        reason = "unexplained skip"
    elif change == "live_skip":
        reason = "LIVE-OPT-IN[env=PEERHUB_LIVE]: disabled"
    elif change in {"failure", "error"}:
        outcome = change
    first = _matrix_case_file(env, name, outcome, reason)
    second = _matrix_case_file(env, name + "-different" if change == "param" else name,
                               "passed", classname="other.module" if change == "classname" else "tests.package.matrix")
    manifest = env.manifest([first, second])
    assert not manifest["release_ready"]
    if change in {"failure", "error"}:
        assert manifest["unverified_blocking_tests"]["REL-010"] == ("failed" if change == "failure" else "error")


def test_rel_007_candidate_failure_child_cannot_be_hidden_behind_skip(env):
    name = "test_rel_010_matrix[py3.12-ubuntu-latest]"
    first = _matrix_case_file(env, name, "skipped", "CI-ONLY[python=3.12;os=ubuntu-latest]: UNVERIFIED")
    tree = ET.parse(first)
    case = next(case for case in tree.getroot().iter("testcase") if case.get("name") == name)
    ET.SubElement(case, "failure", message="failed after skip metadata")
    tree.write(first, encoding="utf-8", xml_declaration=True)
    second = _matrix_case_file(env, name, "passed")
    assert env.manifest([first, second])["unverified_blocking_tests"]["REL-010"] == "failed"


def holds(m):
    return "\n".join(m["hold_reasons"])


def test_cut_010_positive_control_current_bound_all_green_is_release_ready(env):
    m = env.manifest([env.evidence(age=60)])
    assert m["blockers"] == [] and m["hold_reasons"] == [] and m["release_ready"] is True
    assert re.fullmatch(r"[0-9a-f]{64}", m["candidate"]["candidate_id"])
    assert m["candidate"]["source_revision"] == SHA and len(m["candidate"]["package_sha256"]) == 2
    assert [b["status"] for b in m["evidence_bindings"]] == ["accepted"]


def test_cut_011_stale_evidence_holds_with_an_explicit_reason(env):
    ttl = TTL
    m = env.manifest([env.evidence(age=ttl + 1)])
    assert m["release_ready"] is False and "is stale" in holds(m) and "g4-1.xml" in holds(m) and str(ttl) in holds(m)
    assert m["evidence_bindings"][0]["status"] == "stale"
    assert env.manifest([env.evidence(age=ttl - 5)])["release_ready"] is True  # just inside the window


@pytest.mark.parametrize("what,field", [("sha", "source_revision"), ("wheel", "package_sha256")])
def test_cut_012_evidence_for_another_candidate_is_rejected(env, tmp_path, what, field):
    if what == "sha":
        j = env.evidence(commit="b" * 40)
    elif what == "wheel":
        j = env.evidence(dist=make_dist(tmp_path / "otherdist", b"another-wheel"))
    else:
        j = env.evidence(policy=policy_with(tmp_path, "other-policy.json", on_timeout="ESCALATE"))
    m = env.manifest([j])
    assert m["release_ready"] is False and "different candidate" in holds(m) and field in holds(m), m["blockers"][:3]
    assert m["evidence_bindings"][0]["status"] == "mismatched"
    assert any("blocking test" in b for b in m["blockers"])  # a rejected file contributes no PASS at all


def test_cut_013_missing_blocking_gate_evidence_holds_naming_the_gate(env):
    gate_of = {e["test_id"]: e["primary_gate"] for e in json.loads(
        (REPO / "docs/m1_spec/06_GUIDES/TEST_SET/TEST_RELEASE_GATE_MAP.json").read_text(encoding="utf-8"))["entries"]}
    gate_of.update({t["id"]: "G2" for t in M23_CATALOG})
    outcomes = {i: "passed" for i in all_ids(live=True) if gate_of[i] != "G1"}
    m = env.manifest([env.evidence(outcomes, age=1)])
    assert m["release_ready"] is False and "HOLD: blocking gate G1 has no complete current PASS evidence" in holds(m)
    assert "gate G0 " not in holds(m)


@pytest.mark.parametrize("kind", ["skipped", "failed", "unbound"])
def test_cut_014_skipped_failed_and_unbound_evidence_is_never_a_pass(env, kind):
    ids = all_ids(live=True)
    if kind == "unbound":
        m = env.manifest([env.evidence(stamp=False)])
        assert "is unbound" in holds(m) and m["evidence_bindings"][0]["status"] == "unbound"
    else:
        outcomes = {i: "passed" for i in ids}
        outcomes[ids[0]] = kind
        m = env.manifest([env.evidence(outcomes, age=1)])
        assert any(f"blocking test {ids[0]}" in b for b in m["blockers"])
    assert m["release_ready"] is False


def test_cut_015_threshold_is_release_policy_driven_same_evidence_flips(env, tmp_path):
    j = env.evidence(age=7200)  # one piece of evidence, two release policies
    short = release_policy(tmp_path, "short.json", ttl=3600)
    long = release_policy(tmp_path, "long.json", ttl=86400)
    assert env.manifest([j], release=short)["release_ready"] is False
    assert "is stale" in holds(env.manifest([j], release=short))
    assert env.manifest([j], release=long)["release_ready"] is True


@pytest.mark.parametrize("ttl", [None, 0, -5, "3600", True])
def test_cut_016_missing_or_invalid_release_policy_threshold_is_refused(env, tmp_path, ttl):
    bad = release_policy(tmp_path, "bad.json", ttl=ttl)
    with pytest.raises(ValueError, match="policy_ttl_seconds"):
        env.manifest([env.evidence(age=1)], release=bad)
    with pytest.raises(ValueError, match="--release-policy"):
        env.manifest([env.evidence(age=1)], release=None)


def test_cut_017_candidate_id_is_deterministic_and_sensitive_to_every_field(env):
    base = dict(commit=SHA, package_sha256=["1" * 64, "2" * 64])
    f = ev.candidate_fields(**base)
    cid = ev.candidate_id(f)
    assert cid == ev.candidate_id(ev.candidate_fields(**{**base, "package_sha256": ["2" * 64, "1" * 64]}))  # order-independent, deterministic
    for k, v in (("commit", "c" * 40), ("package_sha256", ["1" * 64, "3" * 64])):
        assert ev.candidate_id(ev.candidate_fields(**{**base, k: v})) != cid, k
    assert f == {"source_revision": SHA, "package_sha256": ["1" * 64, "2" * 64]}


def test_cut_candidate_policy_changes_preserve_binding(env, tmp_path):
    j = env.evidence(age=1)
    original = env.manifest([j])
    changed = env.manifest([j], policy=policy_with(tmp_path, "changed.json", on_timeout="ESCALATE", schema_version=2))
    assert changed["candidate"] == original["candidate"]
    assert changed["evidence_bindings"][0]["status"] == "accepted"
    assert changed["release_ready"]


def test_cut_018_manifest_without_candidate_mode_is_unchanged(env):
    m = ev.build_manifest(repo_root=REPO, junit_paths=[junit(env.tmp / "p.xml", {i: "passed" for i in all_ids(live=True)})], dist_dir=env.dist,
                          commit=SHA)
    assert "candidate" not in m and "hold_reasons" not in m and m["release_ready"] is True


def test_cut_019_cli_flow_stamp_then_candidate_with_policy_file(env, tmp_path):
    j = junit(tmp_path / "g4.xml", {i: "passed" for i in all_ids(live=True)})
    rp = ["--release-policy", str(RELEASE_POLICY)]
    run = lambda *a: subprocess.run([sys.executable, "-m", "tools.release_evidence", *a], cwd=REPO, capture_output=True, text=True)
    assert run("--stamp-junit", str(j), "--gate", "G4", "--commit", SHA, "--dist", str(env.dist)).returncode == 0
    ok = run("--junit", str(j), "--dist", str(env.dist), "--out", str(tmp_path / "o1"), "--commit", SHA, "--candidate", "--policy-file", str(POLICY), *rp)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert json.loads((tmp_path / "o1/evidence.json").read_text(encoding="utf-8"))["candidate"]["source_revision"] == SHA
    other = run("--junit", str(j), "--dist", str(env.dist), "--out", str(tmp_path / "o2"), "--commit", "d" * 40, "--candidate", *rp)
    assert other.returncode == 1 and "different candidate" in other.stdout
    assert run("--ttl-seconds", "5").returncode == 2  # no time threshold on the command line
    no_rp = run("--junit", str(j), "--dist", str(env.dist), "--out", str(tmp_path / "o3"), "--commit", SHA, "--candidate")
    assert no_rp.returncode == 2 and "--release-policy" in no_rp.stderr  # no threshold default in code
    missing = run("--stamp-junit", str(tmp_path / "nope.xml"), "--gate", "G4", "--commit", SHA)
    assert missing.returncode == 0 and "was not produced" in missing.stderr  # a gate that wrote no junit must not crash the stamp step


def test_cut_020_no_hard_coded_time_threshold_in_the_tool():
    src = (REPO / "tools/release_evidence.py").read_text(encoding="utf-8")
    ttl = TTL
    assert str(ttl) not in src and "--ttl" not in src and not re.search(r"timedelta\(|\b(3600|86400|604800)\b", src)


GATE_JOBS = (("build", "G4", ["g4"]),)
G3_FILES = ("g3", "g3-slow", "g3-e2e")  # produced and stamped locally by `python -m tools.live_gate`, fetched from the Release assets


def workflow_problems(wf):
    """Structural contract of publish.yml for candidate evidence; returns human-readable problems (empty = ok)."""
    bad = []
    verify = wf["jobs"].get("verify")
    if (verify is None or verify.get("needs") or verify.get("continue-on-error")
            or [st["run"] for st in verify["steps"] if "run" in st] != ["python -m tools.traceability"]):
        bad.append("verify must run the standalone traceability scan and fail closed")
    ev_run = next((st["run"] for st in wf["jobs"]["release-evidence"]["steps"] if "release_evidence" in st.get("run", "")), "")
    for need in ("--candidate", f"--policy-file {ev.POLICY_REL}", "--release-policy docs/m1_impl/release-policy.json"):
        if need not in ev_run:
            bad.append(f"evidence step lacks {need}")
    if "--ttl" in ev_run:
        bad.append("evidence step passes a ttl")
    for job, gate, names in GATE_JOBS:
        steps = wf["jobs"].get(job, {}).get("steps", [])
        idx_stamp = [i for i, st in enumerate(steps) if "--stamp-junit" in st.get("run", "") and any(f"--stamp-junit junit/{n}.xml" in st["run"] for n in names)]
        if len(idx_stamp) != 1:
            bad.append(f"{job}: needs exactly one stamp step")
            continue
        st = steps[idx_stamp[0]]
        if st.get("if") != "always()":
            bad.append(f"{job}: stamp step must run if: always()")
        if f"--gate {gate} " not in st["run"]:
            bad.append(f"{job}: stamp step must pass --gate {gate}")
        for n in names:
            writers = [x for x in steps[:idx_stamp[0]] if f"--junitxml=junit/{n}.xml" in x.get("run", "")]
            if n.startswith("g3-") and (len(writers) != 1 or writers[0].get("if") != "always()" or writers[0]["run"].count("pytest") != 1):
                bad.append(f"{job}: junit/{n}.xml must come from its own step with if: always()")
            if f"--stamp-junit junit/{n}.xml" not in st["run"]:
                bad.append(f"{job}: junit/{n}.xml is not stamped")
            if not any(f"--junitxml=junit/{n}.xml" in x.get("run", "") for x in steps[:idx_stamp[0]]):
                bad.append(f"{job}: no test step before the stamp writes junit/{n}.xml")
            if f"junit/{n}.xml" not in ev_run:
                bad.append(f"evidence step does not read junit/{n}.xml")
        up = [i for i, x in enumerate(steps) if "upload-artifact" in x.get("uses", "") and str(x.get("with", {}).get("name", "")) in {f"junit-{n}" for n in names}]
        if not up or min(up) < idx_stamp[0]:
            bad.append(f"{job}: junit must be uploaded after the stamp step")
        if job == "build":
            build = [i for i, x in enumerate(steps) if "python -m build" in x.get("run", "")]
            if not build or idx_stamp[0] < build[0] or "--dist dist" not in st["run"]:
                bad.append("build: G4 must be stamped after the build with --dist dist")
    live = wf["jobs"]["live-validation"]
    if live.get("runs-on") != "ubuntu-latest":
        bad.append("live-validation must not depend on a provider machine (provider logins exist only locally)")
    if live.get("continue-on-error"):
        bad.append("live-validation must fail closed")
    lsteps = live["steps"]
    fetch = [i for i, st in enumerate(lsteps) if "--verify-draft-id" in st.get("run", "")]
    if len(fetch) != 1:
        bad.append("live-validation: needs exactly one pinned Release-asset verify/fetch step")
    else:
        run = lsteps[fetch[0]]["run"]
        for need in ("git worktree add --detach", "PYTHONPATH=", "--verify-classification", "--draft-out"):
            if need not in run:
                bad.append(f"live-validation: missing {need}")
        if "evidence_tag" in run or "gh release download" in run:
            bad.append("live-validation: must not use evidence_tag or gh release download fallback")
        up = [i for i, x in enumerate(lsteps) if "upload-artifact" in x.get("uses", "") and str(x.get("with", {}).get("name")) == "junit-g3"]
        if not up or min(up) < fetch[0]:
            bad.append("live-validation: junit-g3 must be uploaded after the fetch")
    for n in G3_FILES:
        if f"junit/{n}.xml" not in ev_run:
            bad.append(f"evidence step does not read junit/{n}.xml")
    mx = wf["jobs"].get("matrix")
    if mx is None:
        bad.append("publish.yml needs a `matrix` job that proves every declared Python x OS cell for this candidate")
    else:
        ci = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]["candidate-merge"]["strategy"]["matrix"]
        declared = {"os": sorted(ci["os"]), "python-version": sorted(ci["python-version"])}
        got = mx.get("strategy", {}).get("matrix", {})
        if {"os": sorted(got.get("os", [])), "python-version": sorted(got.get("python-version", []))} != declared:
            bad.append("matrix job cells differ from the declared support matrix in ci.yml")
        if "build" not in mx.get("needs", []):
            bad.append("matrix job must need build (it is bound to the exact built wheels)")
        tests = [st for st in mx.get("steps", []) if "pytest" in st.get("run", "")]
        if len(tests) != 1 or tests[0].get("env", {}).get("PEERHUB_DIST_DIR") != "${{ github.workspace }}/dist":
            bad.append("matrix tests must consume the downloaded dist via PEERHUB_DIST_DIR")
        mstamp = [st for st in mx.get("steps", []) if "--stamp-junit" in st.get("run", "")]
        if len(mstamp) != 1 or mstamp[0].get("if") != "always()" or "--gate G4 " not in mstamp[0]["run"] or "--dist dist" not in mstamp[0]["run"]:
            bad.append("matrix job must stamp its JUnit with --gate G4 --dist dist (package scope) under if: always()")
        if mx.get("continue-on-error"):
            bad.append("matrix job must fail closed")
        if "matrix" not in wf["jobs"]["release-evidence"]["needs"] or "--g4-matrix-dir junit" not in ev_run:
            bad.append("release-evidence must need the matrix job and read its per-cell JUnit files")
    ci = wf["jobs"].get("candidate-ci", {})
    ci_steps = [st for st in ci.get("steps", []) if st.get("id") == "candidate-ci"
                or st.get("with", {}).get("pattern") == "junit-g2-rc-matrix-*"
                or "--verify-ci-junit" in st.get("run", "")]
    if (len(ci_steps) != 3 or any(st.get("if") or st.get("continue-on-error") for st in ci_steps)
            or ci_steps[1].get("with", {}).get("run-id") != "${{ steps.candidate-ci.outputs.run-id }}"
            or '--verify-ci-junit "$GITHUB_WORKSPACE/ci-junit" --verify-source-catalog' not in ci_steps[2].get("run", "")
            or any("candidate-ci" not in wf["jobs"][name]["needs"] for name in ("live-validation", "build", "release-evidence"))):
        bad.append("live validation, build and evidence must wait for the candidate CI reports and source catalog")
    evj = wf["jobs"]["release-evidence"]
    ci_download = [st for st in evj["steps"] if st.get("with", {}).get("name") == "candidate-ci-junit"]
    if (len(ci_download) != 1 or any(st.get("if") or st.get("continue-on-error") for st in ci_download)
            or '--ci-junit-dir ci-junit --ci-run-url "$CI_RUN_URL"' not in ev_run):
        bad.append("release evidence must require every G2 report from the validated CI run")
    pub = wf["jobs"]["publish"]
    cond = str(pub.get("if", ""))
    if "github.event_name == 'release'" not in cond:
        bad.append("publish must require a release event")
    if any(f in cond for f in ("always()", "failure()", "cancelled()", "!cancelled()")):
        bad.append("publish must not override the implicit success() of its needs")
    if ("release-evidence" not in pub["needs"]
            or not set(j for j, _, _ in GATE_JOBS) | {"verify"} <= set(pub["needs"])):
        bad.append("publish must need every gate job and release-evidence")
    if evj.get("continue-on-error"):
        bad.append("release-evidence must fail when the manifest is not ready")
    if any(st.get("continue-on-error") for st in evj["steps"] if "release_evidence" in st.get("run", "")):
        bad.append("the evidence step must not continue-on-error")
    return bad


def test_cut_021_publish_workflow_binds_and_checks_the_candidate():
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    assert workflow_problems(wf) == []  # positive control


def _mutate(kind):
    import copy
    wf = copy.deepcopy(yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8")))
    ev_step = next(st for st in wf["jobs"]["release-evidence"]["steps"] if "release_evidence" in st.get("run", ""))
    live = wf["jobs"]["live-validation"]["steps"]
    build = wf["jobs"]["build"]["steps"]
    if kind == "no-release-policy":
        ev_step["run"] = ev_step["run"].replace("--release-policy docs/m1_impl/release-policy.json", "")
    elif kind == "g3-self-hosted":
        wf["jobs"]["live-validation"]["runs-on"] = ["self-hosted", "Windows", "X64", "peerhub-live"]
    elif kind == "g3-no-presence-check":
        st = next(st for st in live if "--verify-draft-id" in st.get("run", ""))
        st["run"] = st["run"].replace("--verify-classification", "")
    elif kind == "g3-fetch-missing-file":
        st = next(st for st in live if "--verify-draft-id" in st.get("run", ""))
        st["run"] = st["run"].replace("--draft-out", "--out")
    elif kind == "g3-upload-before-fetch":
        i = next(i for i, st in enumerate(live) if st.get("with", {}).get("name") == "junit-g3")
        live.insert(0, live.pop(i))
    elif kind == "g3-continue-on-error":
        wf["jobs"]["live-validation"]["continue-on-error"] = True
    elif kind == "stamp-not-always":
        next(st for st in build if "--stamp-junit" in st.get("run", "")).pop("if")
    elif kind == "g4-stamp-before-build":
        i = next(i for i, st in enumerate(build) if "--stamp-junit" in st.get("run", ""))
        build.insert(0, build.pop(i))
    elif kind == "g4-upload-before-stamp":
        i = next(i for i, st in enumerate(build) if "upload-artifact" in st.get("uses", "") and "junit" in str(st["with"]["name"]))
        j = next(i for i, st in enumerate(build) if "--stamp-junit" in st.get("run", ""))
        build.insert(j, build.pop(i))
    elif kind == "g4-no-dist":
        next(st for st in build if "--stamp-junit" in st.get("run", ""))["run"] = "python -m tools.release_evidence --stamp-junit junit/g4.xml --commit X"
    elif kind == "no-gate-arg":
        st = next(st for st in build if "--stamp-junit" in st.get("run", ""))
        st["run"] = st["run"].replace("--gate G4 ", "")
    elif kind == "publish-always":
        wf["jobs"]["publish"]["if"] = "always() && " + wf["jobs"]["publish"]["if"]
    elif kind == "publish-no-release-event":
        wf["jobs"]["publish"].pop("if")
    elif kind == "publish-drops-evidence-need":
        wf["jobs"]["publish"]["needs"].remove("release-evidence")
    elif kind == "evidence-continue-on-error":
        wf["jobs"]["release-evidence"]["continue-on-error"] = True
    elif kind == "matrix-dropped-from-needs":
        wf["jobs"]["release-evidence"]["needs"].remove("matrix")
    elif kind == "matrix-cell-dropped":
        wf["jobs"]["matrix"]["strategy"]["matrix"]["python-version"].remove("3.14")
    elif kind == "matrix-not-package-scoped":
        st = next(st for st in wf["jobs"]["matrix"]["steps"] if "--stamp-junit" in st.get("run", ""))
        st["run"] = st["run"].replace("--dist dist", "")
    elif kind == "matrix-rebuilds-dist":
        next(st for st in wf["jobs"]["matrix"]["steps"] if "pytest" in st.get("run", "")).pop("env")
    elif kind == "verify-needs-build":
        wf["jobs"]["verify"]["needs"] = ["build"]
    elif kind == "verify-missing":
        del wf["jobs"]["verify"]
    elif kind == "matrix-continue-on-error":
        wf["jobs"]["matrix"]["continue-on-error"] = True
    elif kind == "evidence-ignores-matrix":
        ev_step["run"] = ev_step["run"].replace("--g4-matrix-dir junit", "")
    elif kind == "evidence-skips-g3-slow":
        ev_step["run"] = ev_step["run"].replace("--junit junit/g3-slow.xml", "")
    elif kind == "evidence-skips-ci-reports":
        ev_step["run"] = ev_step["run"].replace('--ci-junit-dir ci-junit --ci-run-url "$CI_RUN_URL"', "")
    elif kind in {"ci-fetch-wrong-run", "ci-fetch-continue-on-error"}:
        st = next(st for st in wf["jobs"]["candidate-ci"]["steps"] if "run-id" in st.get("with", {}))
        if kind == "ci-fetch-wrong-run":
            st["with"]["run-id"] = "${{ github.run_id }}"
        else:
            st["continue-on-error"] = True
    elif kind == "live-skips-ci-preflight":
        wf["jobs"]["live-validation"]["needs"].remove("candidate-ci")
    elif kind == "build-skips-ci-preflight":
        wf["jobs"]["build"]["needs"].remove("candidate-ci")
    elif kind == "ci-skips-source-catalog":
        st = next(st for st in wf["jobs"]["candidate-ci"]["steps"] if "--verify-ci-junit" in st.get("run", ""))
        st["run"] = st["run"].replace("--verify-source-catalog", "")
    elif kind == "verify-skips-traceability":
        next(st for st in wf["jobs"]["verify"]["steps"] if "run" in st)["run"] = "true"
    return wf


@pytest.mark.parametrize("kind", ["no-release-policy", "g3-self-hosted", "g3-no-presence-check", "g3-fetch-missing-file", "g3-upload-before-fetch",
                                  "evidence-skips-ci-reports", "ci-fetch-wrong-run", "ci-fetch-continue-on-error", "live-skips-ci-preflight",
                                  "build-skips-ci-preflight", "ci-skips-source-catalog", "verify-skips-traceability",
                                  "g3-continue-on-error", "stamp-not-always", "g4-stamp-before-build",
                                  "g4-upload-before-stamp", "g4-no-dist", "evidence-skips-g3-slow", "no-gate-arg",
                                  "publish-always", "publish-no-release-event",
                                  "publish-drops-evidence-need", "evidence-continue-on-error", "matrix-dropped-from-needs",
                                  "verify-missing", "verify-needs-build", "matrix-rebuilds-dist", "matrix-cell-dropped", "matrix-not-package-scoped", "matrix-continue-on-error", "evidence-ignores-matrix"])
def test_cut_022_mutated_workflows_are_caught(kind):
    assert workflow_problems(_mutate(kind)), kind


def edit_props(path, fn):
    import xml.etree.ElementTree as ET
    t = ET.parse(path)
    fn(t.getroot().find(".//properties"))
    t.write(path, encoding="utf-8", xml_declaration=True)


def test_cut_023_stripped_package_property_does_not_let_g4_evidence_pass_for_other_wheels(env, tmp_path):
    j = env.evidence(age=5)
    other = make_dist(tmp_path / "otherdist", b"other-wheels")
    kw = dict(repo_root=REPO, junit_paths=[j], dist_dir=other, commit=SHA, candidate=True, release_policy=RELEASE_POLICY, now=NOW)
    assert ev.build_manifest(**kw)["release_ready"] is False  # control: the untouched file is bound to env.dist only
    edit_props(j, lambda h: [h.remove(e) for e in list(h) if e.get("name") == "candidate.package_sha256"])
    m = ev.build_manifest(**kw)
    assert m["release_ready"] is False and m["evidence_bindings"][0]["status"] == "mismatched" and "id" in holds(m)
    assert env.manifest([j])["release_ready"] is False  # not even for its own dist: the id covers the packages


def test_cut_024_forged_id_or_edited_property_is_rejected(env):
    j = env.evidence(age=5)
    assert env.manifest([j])["release_ready"] is True
    edit_props(j, lambda h: [e.set("value", "0" * 64) for e in h if e.get("name") == "candidate.id"])
    m = env.manifest([j])
    assert m["release_ready"] is False and m["evidence_bindings"][0]["status"] == "mismatched" and "id" in holds(m)
    j2 = env.evidence(age=5)
    edit_props(j2, lambda h: [e.set("value", "f" * 64) for e in h if e.get("name") == "candidate.package_sha256"])  # id kept, digest edited
    assert env.manifest([j2])["release_ready"] is False


def test_cut_025_wheel_swapped_after_stamping_and_g4_reused_across_candidates(env):
    j = env.evidence(age=5)
    assert env.manifest([j])["release_ready"] is True
    wheel = next(env.dist.glob("*.whl"))
    wheel.write_bytes(b"swapped-after-stamping")
    m = env.manifest([j])
    assert m["release_ready"] is False and "package_sha256" in holds(m)
    wheel.write_bytes(b"wheel-bytes")
    assert env.manifest([j], commit="e" * 40)["release_ready"] is False  # same file, other source revision


def test_cut_026_source_scoped_evidence_alone_cannot_satisfy_the_package_gate(env):
    src = env.evidence(age=5, dist=None, gate="G0")  # stamped without package digests (like G0-G3)
    props = ev._bound_props(src)
    assert "package_sha256" not in props and re.fullmatch(r"[0-9a-f]{64}", props["id"])
    m = env.manifest([src])
    assert m["evidence_bindings"][0]["status"] == "accepted" and m["evidence_bindings"][0]["scope"] == "source"
    assert m["release_ready"] is False and "package digests of the dist being released" in holds(m)
    assert any("blocking test" in b and "(gate G4)" in b for b in m["blockers"])  # G4 tests need package-scoped files
    both = [env.evidence(age=5, dist=None, gate="G0"), env.evidence(age=5)]
    assert env.manifest(both)["release_ready"] is True  # positive control: a package-scoped file is also present


def test_cut_027_missing_junit_file_is_a_hold_not_a_crash(env, tmp_path):
    m = env.manifest([env.evidence(age=5), tmp_path / "g3.xml"])
    assert [b["status"] for b in m["evidence_bindings"]] == ["accepted", "missing"] and "g3.xml is missing" in holds(m)
    assert m["release_ready"] is False


@pytest.mark.parametrize("expected", ["accepted", "missing", "stale", "mismatched"])
def test_ci_reports_are_individually_checked_and_the_ci_run_is_recorded(monkeypatch, expected):
    local = Path("junit/g2.xml")
    ci_dir = Path("ci-junit")
    report_name = "g2-rc-matrix-windows-latest-py3.15"
    cell = ci_dir / f"junit-{report_name}" / f"{report_name}.xml"
    head = "b" * 40 if expected == "mismatched" else SHA
    at = NOW - timedelta(seconds=TTL + 1) if expected == "stale" else NOW
    props = {"id": ev.candidate_id({"source_revision": head}), "source_revision": head,
             "gate": "G2", "stamped_at": at.isoformat()}
    suite = ET.Element("testsuite")
    holder = ET.SubElement(suite, "properties")
    for name, value in props.items():
        ET.SubElement(holder, "property", name=f"candidate.{name}", value=value)
    monkeypatch.setattr(Path, "is_file", lambda path: path == cell and expected != "missing")
    monkeypatch.setattr(ev.ET, "parse", lambda path: ET.ElementTree(suite))
    monkeypatch.setattr(ev, "_sha", lambda path: "0" * 64)
    monkeypatch.setattr(ev, "_now", lambda: NOW)
    captured = {}

    def capture(out, manifest, paths, dist):
        captured.update(manifest=manifest, paths=paths)

    monkeypatch.setattr(ev, "write_bundle", capture)
    url = "https://github.com/greatgc-flow/peerhub/actions/runs/42"
    assert ev.main(["--junit", str(local), "--dist", "dist", "--out", "evidence", "--commit", SHA,
                    "--candidate", "--release-policy", str(RELEASE_POLICY),
                    "--ci-junit-dir", str(ci_dir), "--ci-run-url", url]) == 1  # other reports are missing
    manifest = captured["manifest"]
    assert manifest["ci_run_url"] == url
    assert captured["paths"] == [local, *ev.matrix_junit_paths(ci_dir)]
    verdict = next(b for b in manifest["evidence_bindings"] if b["file"] == cell.name)
    assert verdict["status"] == expected
    assert any(cell.name in reason for reason in manifest["hold_reasons"]) == (expected != "accepted")


GATE_OF = {e["test_id"]: e["primary_gate"] for e in json.loads(
    (REPO / "docs/m1_spec/06_GUIDES/TEST_SET/TEST_RELEASE_GATE_MAP.json").read_text(encoding="utf-8"))["entries"]}
GATE_OF.update({t["id"]: "G2" for t in M23_CATALOG})


@pytest.mark.parametrize("problem", [None, "G0", "G1", "G2", "source-skip", "source-missing", "source-wrong-sha",
                                     "source-empty", "source-failed", "live-borrow", "matrix-missing", "matrix-empty",
                                     "matrix-incomplete", "matrix-wrong-cell", "matrix-wrong-sha", "matrix-source-only",
                                     "dist-changed"])
def test_publish_evidence_uses_candidate_source_live_assets_and_exact_g4_dist(monkeypatch, capsys, problem):
    root = Path(gettempdir()).resolve() / f"peerhub-candidate-evidence-{uuid4().hex}"
    root.mkdir()
    try:
        dist = make_dist(root / "dist")
        ci_dir = root / "ci-junit"
        source_report = "g2-rc-matrix-windows-latest-py3.14.xml"
        source = {i: "passed" for i, gate in GATE_OF.items() if gate in ("G0", "G1", "G2", "G7") and gate != problem}
        monkeypatch.setattr(ev, "_now", lambda: NOW)
        for path in ev.matrix_junit_paths(ci_dir):
            path.parent.mkdir(parents=True)
            changed = path.name == source_report
            if changed and problem == "source-missing":
                continue
            cases = {} if changed and problem == "source-empty" else source.copy()
            if changed:
                if problem == "source-skip":
                    cases["SCH-003"] = "skipped"
                if problem == "source-failed":
                    cases["OTHER-001"] = "failed"
            if problem == "live-borrow":
                cases["LIVE-007"] = "passed"
            commit = "b" * 40 if changed and problem == "source-wrong-sha" else SHA
            ev.stamp_junit(junit(path, cases), commit=commit, gate="G2", at=NOW)

        source_errors = {"source-skip": "SCH-003", "source-missing": source_report, "source-wrong-sha": "source_revision",
                         "source-empty": "expected a nonempty successful CI report", "source-failed": "expected a nonempty successful CI report"}
        for gate in ("G0", "G1", "G2"):
            source_errors[gate] = f"(gate {gate}) is missing"

        ci_args = ["--commit", SHA, "--release-policy", str(RELEASE_POLICY)]
        assert ev.main(["--verify-ci-junit", str(ci_dir), "--verify-source-catalog", *ci_args]) == int(problem in source_errors)
        if problem in source_errors:
            assert source_errors[problem] in capsys.readouterr().err

        junit_args = []
        for name in ev.G3_NODES:
            path = root / name
            suite = ET.Element("testsuite")
            if name == "g3-slow.xml" and problem == "live-borrow":
                ET.SubElement(suite, "testcase", name="test_other_001")
            else:
                for node in sorted(ev.g3_case_nodes(name, set(), selected=True)):
                    module, case = node.split("::")
                    ET.SubElement(suite, "testcase", classname=module.removesuffix(".py").replace("/", "."), name=case)
            ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)
            ev.stamp_junit(path, commit=SHA, gate="G3", at=NOW)
            junit_args.extend(["--junit", str(path)])
        matrix_cases = {"REL-010": "passed", "REL-011": "passed"}
        package = {i: "passed" for i, gate in GATE_OF.items() if gate == "G4" and i not in matrix_cases}
        g4 = junit(root / "g4.xml", package)
        ev.stamp_junit(g4, commit=SHA, gate="G4", dist_dir=dist, at=NOW)
        junit_args.extend(["--junit", str(g4)])
        matrix_dir = root / "g4-matrix"
        matrix_dir.mkdir()
        changed_cell = "g4-matrix-windows-latest-py3.14.xml"
        for os_name, version in (("windows-latest", "3.14"), ("windows-latest", "3.15")):
            cell = matrix_dir / f"g4-matrix-{os_name}-py{version}.xml"
            if problem == "matrix-empty" or (cell.name == changed_cell and problem == "matrix-missing"):
                continue
            suite = ET.Element("testsuite")
            reported_version = "3.15" if cell.name == changed_cell and problem == "matrix-wrong-cell" else version
            for test in ("test_rel_010_python_matrix_cell", "test_rel_011_os_matrix_cell_path_and_newline_smoke"):
                ET.SubElement(suite, "testcase", classname="tests.communication.package.test_rel_matrix",
                              name=f"{test}[py{reported_version}-{os_name}]")
            if cell.name == changed_cell and problem == "matrix-incomplete":
                suite.remove(suite[-1])
            ET.ElementTree(suite).write(cell, encoding="utf-8", xml_declaration=True)
            commit = "b" * 40 if cell.name == changed_cell and problem == "matrix-wrong-sha" else SHA
            cell_dist = None if cell.name == changed_cell and problem == "matrix-source-only" else dist
            ev.stamp_junit(cell, commit=commit, gate="G4", dist_dir=cell_dist, at=NOW)
        if problem == "dist-changed":
            next(dist.glob("*.whl")).write_bytes(b"changed")

        code = ev.main([*junit_args, *ci_args, "--candidate", "--dist", str(dist), "--out", str(root / "bundle"),
                        "--ci-junit-dir", str(ci_dir), "--ci-run-url", "https://github.com/owner/repo/actions/runs/42",
                        "--g4-matrix-dir", str(matrix_dir)])
        assert code == int(problem is not None)
        result = json.loads(capsys.readouterr().out)
        if problem:
            message = {**source_errors, "source-missing": f"{source_report} is missing", "live-borrow": "live canary LIVE-007 is missing",
                       "matrix-missing": f"{changed_cell} is missing", "matrix-empty": f"{changed_cell} is missing",
                       "matrix-incomplete": f"{changed_cell} must contain both passing G4 matrix smoke tests",
                       "matrix-wrong-cell": f"{changed_cell} must contain both passing G4 matrix smoke tests",
                       "matrix-wrong-sha": f"{changed_cell} is mismatched",
                       "matrix-source-only": f"{changed_cell} must be stamped at package scope",
                       "dist-changed": "package_sha256"}[problem]
            assert any(message in blocker for blocker in result["blockers"])
        else:
            assert result == {"release_ready": True, "blockers": []}
    finally:
        if root.resolve() == root:
            shutil.rmtree(root)


def test_cut_028_future_timestamps_are_rejected_beyond_the_policy_skew_tolerance(env, tmp_path):
    skew = json.loads(RELEASE_POLICY.read_text(encoding="utf-8"))["max_clock_skew_seconds"]
    assert skew > 0
    assert env.manifest([env.evidence(age=-3600)])["evidence_bindings"][0]["status"] == "future"  # one hour ahead
    m = env.manifest([env.evidence(age=-(skew + 1))])
    assert m["release_ready"] is False and "in the future" in holds(m) and str(skew) in holds(m)
    assert env.manifest([env.evidence(age=-(skew - 1))])["release_ready"] is True  # inside the tolerance
    j = env.evidence(age=-600)  # the tolerance comes from the policy file only
    assert env.manifest([j], release=release_policy(tmp_path, "skew0.json", max_clock_skew_seconds=0))["release_ready"] is False
    assert env.manifest([j], release=release_policy(tmp_path, "skew1h.json", max_clock_skew_seconds=3600))["release_ready"] is True


@pytest.mark.parametrize("bad", [None, -1, "300", True])
def test_cut_029_invalid_skew_tolerance_is_refused(env, tmp_path, bad):
    p = json.loads(RELEASE_POLICY.read_text(encoding="utf-8"))
    if bad is None:
        p.pop("max_clock_skew_seconds")
    else:
        p["max_clock_skew_seconds"] = bad
    f = tmp_path / "rp.json"
    f.write_text(json.dumps(p), encoding="utf-8")
    with pytest.raises(ValueError, match="max_clock_skew_seconds"):
        env.manifest([env.evidence(age=1)], release=f)


def test_cut_030_evidence_is_bound_to_its_gate(env, tmp_path):
    ids = all_ids(live=True)
    g0 = env.evidence({i: "passed" for i in ids}, gate="G0", dist=None, age=5)
    assert env.manifest([g0, env.evidence(age=5)])["release_ready"] is True  # control: G0 file under its own name
    renamed = tmp_path / "g1-renamed.xml"
    shutil.copy2(g0, renamed)  # a G0-stamped file presented as G1 evidence
    m = env.manifest([renamed, env.evidence(age=5)])
    assert m["evidence_bindings"][0]["status"] == "mismatched" and "gate G0" in holds(m) and "gate G1" in holds(m)
    wrong = env.evidence({i: "passed" for i in ids}, gate="G1", stamp_gate="G2", dist=None, age=5)  # stamped with the wrong --gate
    assert env.manifest([wrong])["evidence_bindings"][0]["status"] == "mismatched"
    nogate = env.evidence(gate="G0", dist=None, age=5)
    edit_props(nogate, lambda h: [h.remove(e) for e in list(h) if e.get("name") == "candidate.gate"])
    m = env.manifest([nogate])
    assert m["evidence_bindings"][0]["status"] == "unbound" and "gate" in m["evidence_bindings"][0]["reason"]
    anon = tmp_path / "evidence.xml"  # a name that does not say which gate it is
    shutil.copy2(g0, anon)
    assert env.manifest([anon])["evidence_bindings"][0]["status"] == "mismatched"
    with pytest.raises(ValueError, match="gate"):
        ev.stamp_junit(g0, commit=SHA, gate="nonsense")
    # package digests count only from a G4 file
    g3 = env.evidence({i: "passed" for i in ids}, gate="G3", age=5)  # stamped with --dist but evaluated as G3
    m = env.manifest([g3])
    assert m["evidence_bindings"][0]["scope"] == "package" and "package digests of the dist being released" in holds(m)


def test_cut_031_a_gate_needs_every_one_of_its_tests_to_pass(env):
    g1 = [i for i in all_ids(live=True) if GATE_OF[i] == "G1"]
    assert len(g1) >= 2
    for kind in ("failed", "missing"):
        outcomes = {i: "passed" for i in all_ids(live=True)}
        if kind == "failed":
            outcomes[g1[0]] = "failed"
        else:
            del outcomes[g1[0]]
        m = env.manifest([env.evidence(outcomes, age=5)])
        assert m["release_ready"] is False
        assert "HOLD: blocking gate G1 has no complete current PASS evidence" in holds(m), kind  # other G1 tests still pass


def test_cut_032_requirement_without_linked_tests_is_uncovered_not_a_crash(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(REPO / "docs/m1_spec/06_GUIDES/TEST_SET", root / "docs/m1_spec/06_GUIDES/TEST_SET")
    for milestone in ("m2", "m3"):
        (root / "docs" / milestone).mkdir()
        shutil.copy2(REPO / f"docs/{milestone}/test-catalog.{milestone}.json", root / f"docs/{milestone}/test-catalog.{milestone}.json")
    (root / "peerhub").mkdir()
    shutil.copy2(REPO / "peerhub/_version.py", root / "peerhub/_version.py")
    rp = root / "docs/m1_spec/06_GUIDES/TEST_SET/requirements.json"
    data = json.loads(rp.read_text(encoding="utf-8"))
    victim = data["requirements"][0]["id"]
    del data["requirements"][0]["tests"]
    rp.write_text(json.dumps(data), encoding="utf-8")
    dist = make_dist(tmp_path / "dist")
    j = junit(tmp_path / "junit.xml", {i: "passed" for i in all_ids(live=True)})
    m = ev.build_manifest(repo_root=root, junit_paths=[j], dist_dir=dist, commit=SHA)
    assert victim in m["requirement_coverage"]["uncovered"] and m["release_ready"] is False
    data["requirements"][0]["tests"] = []
    rp.write_text(json.dumps(data), encoding="utf-8")
    assert victim in ev.build_manifest(repo_root=root, junit_paths=[j], dist_dir=dist, commit=SHA)["requirement_coverage"]["uncovered"]


@pytest.mark.parametrize("tid,filename", [("LIVE-007", "test_quota_canary.py"), ("LIVE-008", "test_cli_canary.py")])
@pytest.mark.parametrize("provider", ["cx", "cc", "ag"])
@pytest.mark.parametrize("bad", ["failure", "error", "skipped"])
def test_cut_live_stage_provider_case_must_pass(env, tid, filename, provider, bad):
    import ast

    module = ast.parse((REPO / "tests/communication/live" / filename).read_text(encoding="utf-8"))
    name = next(node.name for node in module.body if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"))
    base = env.evidence({i: "passed" for i in all_ids(live=True) if i != tid})
    stage = env.evidence({tid: "passed"}, gate="G3", dist=None)
    tree = ET.parse(stage)
    suite = next(tree.getroot().iter("testsuite"))
    for case in list(suite.findall("testcase")):
        suite.remove(case)
    for kind in ("cx", "cc", "ag"):
        case = ET.SubElement(suite, "testcase", classname=filename, name=f"{name}[{kind}]")
        if kind == provider:
            ET.SubElement(case, bad, message="provider probe did not pass")
    tree.write(stage, encoding="utf-8", xml_declaration=True)
    manifest = env.manifest([base, stage])
    assert not manifest["release_ready"]
    assert manifest["live_canaries"][tid] == {"failure": "failed", "error": "error", "skipped": "skipped"}[bad]


def test_cut_matrix_union_of_eight_executed_cell_files_passes(env):
    paths = []
    for py in ("3.11", "3.12", "3.13", "3.14"):
        for os_name in ("ubuntu-latest", "windows-latest"):
            path = env.evidence({i: "passed" for i in all_ids(live=True) if i not in {"REL-010", "REL-011"}})
            tree = ET.parse(path)
            suite = next(tree.getroot().iter("testsuite"))
            for name in ("test_rel_010_python_matrix_cell", "test_rel_011_os_matrix_cell_path_and_newline_smoke"):
                ET.SubElement(suite, "testcase", classname="tests.communication.package.test_rel_matrix",
                              name=f"{name}[py{py}-{os_name}]")
            tree.write(path, encoding="utf-8", xml_declaration=True)
            paths.append(path)
    assert len(paths) == 8
    assert env.manifest(paths)["release_ready"]
    tree = ET.parse(paths[-1])
    ET.SubElement(next(tree.getroot().iter("testcase")), "failure", message="cell failed")
    tree.write(paths[-1], encoding="utf-8", xml_declaration=True)
    assert not env.manifest(paths)["release_ready"]


def test_cut_stamp_needs_only_source_and_package_identity(env, tmp_path):
    root = tmp_path / "different-gates"
    gates = root / ev.GATES_REL
    gates.parent.mkdir(parents=True)
    gates.write_text('{"gates": []}', encoding="utf-8")
    j = env.evidence(repo=root, policy=policy_with(tmp_path, "different-policy.json", schema_version=2))
    props = {e.get("name") for e in ET.parse(j).getroot().iter("property")}
    assert props == {"candidate.gate", "candidate.source_revision", "candidate.stamped_at", "candidate.package_sha256", "candidate.id"}
    assert env.manifest([j])["release_ready"]


def _matches_any(rel_path: str, patterns: list[str]) -> bool:
    from pathlib import PurePosixPath
    p = PurePosixPath(rel_path)
    return any(p.full_match(pat) for pat in patterns)


def test_alternative_pytest_config_is_protected():
    manifest = json.loads((REPO / "ci/release-protected-paths.json").read_text(encoding="utf-8"))
    protected = manifest["protected"]
    for cfg in ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg"):
        assert _matches_any(cfg, protected), f"{cfg} must be protected"
        nested = f"tests/communication/package/{cfg}"
        assert _matches_any(nested, protected), f"{nested} must be protected"


def test_protected_paths_ignore_case():
    from tools import release_ci
    patterns = json.loads((REPO / "ci/release-protected-paths.json").read_text(encoding="utf-8"))["protected"]
    for path in ("Pytest.ini", "tests/communication/package/PYTEST.TOML", "tests/Conftest.py", "PyProject.toml"):
        assert release_ci._is_protected(path, patterns), path


def test_protected_paths_cover_control_reads(tmp_path):
    manifest_path = REPO / "ci/release-protected-paths.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    protected = manifest["protected"]
    payload = manifest["payload"]
    assert _matches_any("ci/release-protected-paths.json", protected)
    assert _matches_any("tests/conftest.py", protected)
    assert _matches_any("peerhub/_version.py", payload)
    assert not _matches_any("peerhub/_version.py", protected)

    # Audit open events during hermetic plan and verify runs.
    ci_dir = tmp_path / "ci-junit"
    for path in ev.matrix_junit_paths(ci_dir):
        path.parent.mkdir(parents=True, exist_ok=True)
        cases = {i: "passed" for i, gate in GATE_OF.items() if gate in ("G0", "G1", "G2", "G7")}
        ev.stamp_junit(junit(path, cases), commit=SHA, gate="G2", at=ev._now())

    audit_script = tmp_path / "audit_runner.py"
    audit_log = tmp_path / "opened.json"
    audit_script.write_text(
        "import json, os, runpy, sys\n"
        "from pathlib import Path\n"
        "opened = []\n"
        "repo = Path(sys.argv[1]).resolve()\n"
        "def hook(event, args):\n"
        "    if event == 'open' and args and isinstance(args[0], (str, os.PathLike)):\n"
        "        try:\n"
        "            p = Path(args[0]).resolve()\n"
        "            rel = p.relative_to(repo).as_posix()\n"
        "            opened.append(rel)\n"
        "        except Exception:\n"
        "            pass\n"
        "sys.addaudithook(hook)\n"
        "mod = sys.argv[2]\n"
        "sys.argv = [mod, *sys.argv[3:]]\n"
        "try:\n"
        "    runpy.run_module(mod, run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        f"Path({str(audit_log)!r}).write_text(json.dumps(sorted(set(opened))), encoding='utf-8')\n",
        encoding="utf-8",
    )

    opened_paths: set[str] = set()
    commands = [
        ["tools.ci_platform", "plan", "--event", "pull_request", "--ref", "refs/pull/1/merge", "--base", "HEAD", "--head", "HEAD"],
        ["tools.release_evidence", "--verify-ci-junit", str(ci_dir), "--verify-source-catalog", "--commit", SHA, "--release-policy", str(RELEASE_POLICY)],
    ]
    import os
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    for cmd in commands:
        subprocess.run([sys.executable, str(audit_script), str(REPO), *cmd], cwd=REPO, env=env, check=True, capture_output=True, text=True)
        opened_paths.update(json.loads(audit_log.read_text(encoding="utf-8")))

    assert opened_paths, "audit hook captured no repo open events"
    for rel in sorted(opened_paths):
        if rel.startswith("__pycache__") or "/__pycache__/" in rel or rel.endswith(".pyc"):
            continue
        assert _matches_any(rel, protected) or _matches_any(rel, payload), f"undeclared opened path: {rel}"
        if not _matches_any(rel, payload):
            assert _matches_any(rel, protected), f"control read not protected: {rel}"

    # Statically parse workflow run: steps for control paths.
    path_re = re.compile(r"(?<![A-Za-z0-9_./-])((?:ci|tools|docs|\.github)/[A-Za-z0-9_./-]+|pyproject\.toml)")
    for wf_name in ("ci.yml", "publish.yml"):
        wf = yaml.safe_load((REPO / ".github/workflows" / wf_name).read_text(encoding="utf-8"))
        for job in wf["jobs"].values():
            for step in job.get("steps", []):
                run_text = step.get("run", "")
                for match in path_re.findall(run_text):
                    if "*" in match or match.endswith("/"):
                        continue
                    assert _matches_any(match, protected), f"{wf_name} run: path not protected: {match}"
                for mod in re.findall(r"python(?:\s+-[A-Za-z0-9_]+)*\s+-m\s+(tools\.[a-zA-Z0-9_]+)", run_text):
                    mod_path = mod.replace(".", "/") + ".py"
                    assert _matches_any(mod_path, protected), f"{wf_name} module not protected: {mod_path}"


def test_hosted_revision_skew(tmp_path):
    from tools import release_ci

    wf_text = (REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    wf = yaml.safe_load(wf_text)
    cand_steps = wf["jobs"]["candidate-ci"]["steps"]
    checkout = next(s for s in cand_steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    assert "git fetch" in wf_text
    assert "git worktree add --detach" in wf_text
    assert "PYTHONPATH=" in wf_text

    # Test Tier 3 bootstrap (0.30.5 from v0.30.4) vs fail-closed after 0.30.5.
    repo = tmp_path / "skew-repo"
    repo.mkdir()
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgSign=false", *args],
            cwd=repo, check=True, capture_output=True, text=True, timeout=30,
        ).stdout.strip()

    git("init", "-b", "main")
    (repo / "peerhub").mkdir()
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.4"\n', encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v0.30.4")
    git("tag", "v0.30.4")

    # 0.30.5 bootstrap: base v0.30.4 has no release_classify.py -> floor is Tier 3.
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v0.30.5")
    head_0305 = git("rev-parse", "HEAD")
    assert release_ci.verify_classification_floor(repo, base_tag="v0.30.4", head=head_0305, candidate_version="0.30.5", tier=3, labels=[]) == 3
    with pytest.raises(ValueError, match="Tier 3|tier"):
        release_ci.verify_classification_floor(repo, base_tag="v0.30.4", head=head_0305, candidate_version="0.30.5", tier=1, labels=[])

    # After 0.30.5: missing base classifier fails closed.
    git("tag", "v0.30.5")
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.6"\n', encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v0.30.6")
    head_0306 = git("rev-parse", "HEAD")
    with pytest.raises(ValueError, match="classifier|release_classify"):
        release_ci.verify_classification_floor(repo, base_tag="v0.30.5", head=head_0306, candidate_version="0.30.6", tier=1, labels=[])

    # When base tag has a classifier in its own detached worktree, it is invoked from that worktree.
    (repo / "tools").mkdir()
    (repo / "tools/release_classify.py").write_text(
        "from dataclasses import dataclass\n"
        "def read_diff(root, base, head): return ()\n"
        "def floor_tier(diff, labels): return 2 if 'raise' in labels else 1\n",
        encoding="utf-8",
    )
    git("add", "tools/release_classify.py")
    git("commit", "-m", "v0.30.6 with classifier")
    git("tag", "v0.30.6")
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.7"\n', encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v0.30.7")
    head_0307 = git("rev-parse", "HEAD")
    assert release_ci.verify_classification_floor(repo, base_tag="v0.30.6", head=head_0307, candidate_version="0.30.7", tier=1, labels=[]) == 1
    with pytest.raises(ValueError, match="floor|tier"):
        release_ci.verify_classification_floor(repo, base_tag="v0.30.6", head=head_0307, candidate_version="0.30.7", tier=1, labels=["raise"])
