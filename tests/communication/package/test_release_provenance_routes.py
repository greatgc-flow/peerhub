"""B13 release provenance through the direct and local entry points."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pytest

from tests.communication.package.test_release_publish import _report_receipt, _write_matrix_reports
from tools import ci_platform, release_ci, release_flow
from tools.release_receipt import TreeSource

pytestmark = [pytest.mark.package, pytest.mark.release, pytest.mark.ci]

HEAD = "a" * 40
TESTED = "b" * 40
RUN = 42
VERSION = "0.30.5"
PLAN = ci_platform.REQUIRED_RELEASE_CASES.with_name(Path(release_ci.SHARD_PLAN_REL).name)


@pytest.fixture
def candidate(monkeypatch):
    with TemporaryDirectory(prefix="peerhub-b13-") as directory:
        root = Path(directory)
        plan_path = root / release_ci.SHARD_PLAN_REL
        plan_path.parent.mkdir()
        shutil.copyfile(PLAN, plan_path)
        manifest = root / release_ci.REQUIRED_CASES_REL
        shutil.copyfile(ci_platform.REQUIRED_RELEASE_CASES, manifest)
        version_file = root / release_flow.VERSION_FILE
        version_file.parent.mkdir()
        version_file.write_text(f'__version__ = "{VERSION}"\n', encoding="utf-8")
        protected = {
            (HEAD, path.relative_to(root).as_posix()): release_flow.sha256(path.read_bytes())
            for path in (plan_path, manifest)
        }
        monkeypatch.setattr(release_ci, "_protected_candidate_digest", lambda root, sha, path: protected[sha, path])
        plan = json.loads(plan_path.read_bytes())
        attempts = {cell["merge"]: number for number, cell in enumerate(plan["cells"], start=1)}
        yield root, manifest, attempts


def _direct(monkeypatch, root, manifest, attempts, reports, *, topology=(), source=None):
    state = root / "selected.json"
    state.write_text(json.dumps({
        "receipt": _report_receipt(head=HEAD, run_id=RUN, reports=reports, source=source),
        "job_attempts": attempts,
    }), encoding="utf-8")
    monkeypatch.setattr("sys.argv", [
        "release_ci", "--verify-ci-reports", str(root / "reports"), "--commit", HEAD,
        "--candidate-state", str(state), "--required-cases", str(manifest), *topology,
    ])
    try:
        release_ci.main()
    except SystemExit as exc:
        return exc.code
    return 0


def _local(monkeypatch, root, merge_attempts, *, source: TreeSource | None = None, archives=None, reports=None):
    flow = release_flow.ReleaseFlow(VERSION, root, release_flow.run, lambda _: None)
    flow.head, flow.repo = HEAD, "owner/repo"
    initial_attempt = 2 if (root / release_ci.SHARD_PLAN_REL).is_file() else 1
    state = release_flow.State(HEAD, RUN, initial_ci_attempt=initial_attempt, tree_source=source,
                               report_sha256=reports or {})
    flow.state_path.parent.mkdir(parents=True)
    flow.state_path.write_text(json.dumps(asdict(state)), encoding="utf-8")
    publish_calls = []
    monkeypatch.setattr(release_flow, "ReleaseFlow", lambda *args: flow)
    monkeypatch.setattr(release_ci, "require_on_main", lambda *args: None)
    monkeypatch.setattr(flow, "checkout", lambda: None)
    monkeypatch.setattr(flow, "release", lambda *_: None)
    monkeypatch.setattr(flow, "prepared", lambda **_: {})
    monkeypatch.setattr(flow, "state_ci_run", lambda _: {
        "event": "workflow_dispatch", "run_attempt": initial_attempt, "status": "completed", "conclusion": "success",
    })
    monkeypatch.setattr(flow, "record_ci_timing", lambda *_: None)
    monkeypatch.setattr(flow, "prepare_draft", lambda *_: None)
    monkeypatch.setattr(flow, "publish", lambda *args, **kwargs: publish_calls.append(True))

    def jobs(*_, attempts: dict[str, int]):
        attempts.update(merge_attempts)
        return dict.fromkeys(release_ci.REQUIRED_JOBS, "success")

    def download(*args):
        shutil.copytree(root / "reports", args[-1], dirs_exist_ok=True)
        return subprocess.CompletedProcess(args, 0, b"")

    monkeypatch.setattr(flow, "jobs", jobs)
    monkeypatch.setattr(flow, "gh", download)
    monkeypatch.setattr(release_flow, "candidate_ci_errors", lambda *args, **kwargs: [])
    if source is not None:
        monkeypatch.setattr(release_ci, "revalidate_tree_candidate", lambda *args, **kwargs: merge_attempts)
        monkeypatch.setattr(flow, "api_bytes", lambda url: archives[int(url.split("/")[-2])])
    rc = release_flow.main(["run", "--version", VERSION, "--publish"], root=root)
    return rc, len(publish_calls)


def test_direct_without_plan(candidate, monkeypatch, capsys):
    root, manifest, attempts = candidate
    reports = _write_matrix_reports(root / "reports", head=HEAD, run_id=RUN, attempts=attempts)
    assert _direct(monkeypatch, root, manifest, attempts, reports) == 1
    assert "candidate_topology_required" in capsys.readouterr().err


def test_unsharded_local(candidate, monkeypatch, capsys):
    root, _, attempts = candidate
    (root / release_ci.SHARD_PLAN_REL).unlink()
    _write_matrix_reports(root / "reports", head=HEAD, run_id=RUN, attempts=attempts)
    assert _local(monkeypatch, root, attempts) == (1, 0)
    assert "candidate_topology_required" in capsys.readouterr().err


@pytest.mark.parametrize("route", ["direct", "local"])
def test_reuse_second_suite(candidate, monkeypatch, capsys, route):
    root, manifest, attempts = candidate
    reports = _write_matrix_reports(root / "reports", head=TESTED, run_id=RUN, attempts=attempts)
    paths = release_ci.matrix_junit_paths(root / "reports")
    target = paths[-1]
    suite = ET.parse(target).getroot()
    second = ET.fromstring(ET.tostring(suite))
    second.find("properties/property[@name='shard.run_id']").set("value", "43")
    document = ET.Element("testsuites")
    document.extend([suite, second])
    ET.ElementTree(document).write(target, encoding="utf-8")
    reports[target.name] = release_flow.sha256(target.read_bytes())

    source: TreeSource = {"tested": TESTED, "push_run_id": 99, "push_attempt": 1,
                          "artifacts": {}, "artifact_digests": {}}
    archives = {}
    for artifact_id, path in enumerate(paths, start=1):
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr(path.name, path.read_bytes())
        archives[artifact_id] = buffer.getvalue()
        source["artifacts"][path.name] = artifact_id
        source["artifact_digests"][path.name] = release_flow.sha256(archives[artifact_id])
    if route == "direct":
        assert _direct(monkeypatch, root, manifest, attempts, reports,
                       topology=("--candidate-root", str(root)), source=source) == 1
    else:
        assert _local(monkeypatch, root, attempts, source=source, archives=archives, reports=reports) == (1, 0)
    assert "report_provenance_mismatch" in (error := capsys.readouterr().err)
    assert "shard.run_id '43' != '42'" in error


@pytest.mark.parametrize("route", ["direct", "local"])
def test_missing_required_case(candidate, monkeypatch, capsys, route):
    root, manifest, attempts = candidate
    reports = _write_matrix_reports(root / "reports", head=HEAD, run_id=RUN, attempts=attempts, omit_case="xfail")
    if route == "direct":
        assert _direct(monkeypatch, root, manifest, attempts, reports, topology=("--candidate-root", str(root))) == 1
    else:
        assert _local(monkeypatch, root, attempts) == (1, 0)
    assert "required_case_missing" in capsys.readouterr().err


def test_hosted_explicit_wrong_plan(candidate, monkeypatch, capsys):
    root, manifest, attempts = candidate
    protected = root / release_ci.SHARD_PLAN_REL
    plan = root / "alternate.json"
    plan.write_bytes(protected.read_bytes() + b"\n")
    reports = _write_matrix_reports(root / "reports", head=HEAD, run_id=RUN, attempts=attempts)

    def verify(*args, **kwargs):
        pytest.fail("report verification started before checking the protected plan digest")

    monkeypatch.setattr(release_ci, "verify_candidate_reports", verify)
    assert _direct(monkeypatch, root, manifest, attempts, reports, topology=("--shard-plan", str(plan))) == 1
    assert "candidate_topology_mismatch" in capsys.readouterr().err


def test_unsupported_local_topology(candidate, monkeypatch, capsys):
    root, _, attempts = candidate
    plan_path = root / release_ci.SHARD_PLAN_REL
    plan = json.loads(plan_path.read_bytes())
    plan["schema_version"] = 1
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    assert _local(monkeypatch, root, attempts) == (1, 0)
    assert "candidate_topology_mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("defect", ["wrong-digest", "missing-digests"])
def test_report_digest_checked_before_parsing(candidate, monkeypatch, capsys, defect):
    root, manifest, attempts = candidate
    ci_dir = root / "reports"
    reports = _write_matrix_reports(ci_dir, head=HEAD, run_id=RUN, attempts=attempts)
    release_ci.matrix_junit_paths(ci_dir)[0].write_bytes(b"malformed report")
    assert _direct(monkeypatch, root, manifest, attempts, reports if defect == "wrong-digest" else None,
                   topology=("--candidate-root", str(root))) == 1
    assert "report_digest_mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("route", ["direct-root", "direct-plan", "local"])
def test_bound_all_cells(candidate, monkeypatch, capsys, route):
    root, manifest, attempts = candidate
    reports = _write_matrix_reports(root / "reports", head=HEAD, run_id=RUN, attempts=attempts)
    if route == "direct-root":
        assert _direct(monkeypatch, root, manifest, attempts, reports, topology=("--candidate-root", str(root))) == 0
    elif route == "direct-plan":
        assert _direct(monkeypatch, root, manifest, attempts, reports,
                       topology=("--shard-plan", str(root / release_ci.SHARD_PLAN_REL))) == 0
    else:
        assert _local(monkeypatch, root, attempts) == (0, 1)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("defect", ["no-cells", "no-reports", "partial", "duplicate", "wrong-filename"])
def test_report_set_must_match_topology(candidate, defect):
    root, manifest, attempts = candidate
    ci_dir = root / "reports"
    _write_matrix_reports(ci_dir, head=HEAD, run_id=RUN, attempts=attempts)
    topology = release_ci.resolve_candidate_topology(candidate_root=root)
    paths = release_ci.matrix_junit_paths(ci_dir)
    merge_cells = topology.merge_cells
    if defect == "no-cells":
        merge_cells, paths = {}, []
    elif defect == "no-reports":
        paths = []
    elif defect == "partial":
        paths = paths[:1]
    elif defect == "duplicate":
        paths = paths[:1] * 2
    else:
        paths[0] = paths[0].rename(paths[0].with_suffix(".junit"))
    with pytest.raises(release_ci.CandidateVerificationError, match="report_provenance_mismatch"):
        release_ci.verify_candidate_reports(
            paths, tested=HEAD, run_id=RUN, job_attempts=attempts, required_cases=manifest,
            merge_cells=merge_cells,
        )


def test_required_jobs_reject_missing_topology(candidate):
    root, _, _ = candidate
    (root / release_ci.SHARD_PLAN_REL).unlink()
    flow = release_flow.ReleaseFlow(VERSION, root, release_flow.run, lambda _: None)
    with pytest.raises(release_flow.FlowError, match="candidate_topology_required"):
        flow.required_jobs()


@pytest.mark.parametrize("defect", ["null-state", "missing-receipt", "wrong-head", "null-tree", "empty-tree", "bad-jobs"])
def test_malformed_selection_is_rejected(candidate, monkeypatch, capsys, defect):
    root, manifest, attempts = candidate
    digests = _write_matrix_reports(root / "reports", head=HEAD, run_id=RUN, attempts=attempts)
    state = {"receipt": _report_receipt(head=HEAD, run_id=RUN, reports=digests),
             "job_attempts": attempts}
    receipt = state["receipt"]
    if defect == "null-state":
        state = None
    elif defect == "missing-receipt":
        del state["receipt"]
    elif defect == "wrong-head":
        receipt["head"] = TESTED
        topology = release_ci.resolve_candidate_topology(candidate_root=root)
        with pytest.raises(release_ci.CandidateVerificationError, match="report_provenance_mismatch"):
            release_ci.verify_ci_reports(root / "reports", head=HEAD, receipt=receipt, job_attempts=attempts,
                                         required_cases=manifest, topology=topology)
    elif defect == "bad-jobs":
        state["job_attempts"] = None
    else:
        receipt["candidate"]["tree_source"] = None if defect == "null-tree" else {}
    state_path = root / "selected.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr("sys.argv", [
        "release_ci", "--verify-ci-reports", str(root / "reports"), "--commit", HEAD,
        "--candidate-state", str(state_path), "--required-cases", str(manifest), "--candidate-root", str(root),
    ])
    with pytest.raises(SystemExit, match="^1$"):
        release_ci.main()
    assert "report_provenance_mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("wrong_binding", ["checkout", "expected"])
def test_topology_checks_both_digests(candidate, wrong_binding):
    root, _, _ = candidate
    protected = root / release_ci.SHARD_PLAN_REL
    explicit = root / "explicit.json"
    explicit.write_bytes(protected.read_bytes())
    if wrong_binding == "checkout":
        protected.write_bytes(protected.read_bytes() + b"\n")
    expected = "0" * 64 if wrong_binding == "expected" else release_flow.sha256(explicit.read_bytes())
    with pytest.raises(release_ci.CandidateVerificationError, match="candidate_topology_mismatch"):
        release_ci.resolve_candidate_topology(candidate_root=root, plan=explicit, plan_sha256=expected)


def test_protected_digest_hashes_raw_git_bytes(monkeypatch):
    raw = b"first\r\nsecond\r\n"

    def git_show(cmd, **kwargs):
        assert cmd == ["git", *release_ci.git_show_args(HEAD, release_ci.SHARD_PLAN_REL)]
        stdout = raw.decode("utf-8").replace("\r\n", "\n") if "encoding" in kwargs else raw
        return subprocess.CompletedProcess(cmd, 0, stdout)

    monkeypatch.setattr(subprocess, "run", git_show)
    assert release_ci._protected_candidate_digest(Path.cwd(), HEAD, release_ci.SHARD_PLAN_REL) == release_flow.sha256(raw)


def test_receipt_selection_rejects_topology_before_reading_release(candidate, monkeypatch):
    root, _, _ = candidate
    plan = root / release_ci.SHARD_PLAN_REL
    alternate = root / "alternate.json"
    alternate.write_bytes(plan.read_bytes() + b"\n")

    def fetch_release(*args):
        pytest.fail("read the release before verifying the topology")

    monkeypatch.setattr(release_ci, "fetch_release_by_id", fetch_release)
    with pytest.raises(release_ci.CandidateVerificationError, match="candidate_topology_mismatch"):
        release_ci.select_receipt_candidate(repo="owner/repo", release_id=42, head=HEAD, root=root, plan=alternate)
