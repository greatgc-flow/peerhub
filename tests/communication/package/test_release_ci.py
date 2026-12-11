"""Offline fixtures for the release workflow's Actions API handoff."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from contextlib import nullcontext
from pathlib import Path

import pytest
import yaml

from tools import ci_platform, release_ci

pytestmark = [pytest.mark.package, pytest.mark.ci]
REPO = "greatgc-flow/peerhub"
SHA = "a" * 40
ROOT = Path(__file__).resolve().parents[3]
RUNS = f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}"
JOBS = f"repos/{REPO}/actions/runs/42/attempts"
PLAN = json.loads((ROOT / release_ci.SHARD_PLAN_REL).read_text(encoding="utf-8"))
CELLS = [(cell["os"], cell["python"]) for cell in PLAN["cells"]]


def run(**fields):
    return {"id": 42, "run_attempt": 1, "status": "completed", "conclusion": "success",
            "head_sha": SHA, "event": "workflow_dispatch", "head_branch": "main",
            "head_repository": {"full_name": REPO}, "repository": {"full_name": REPO}, **fields}


def job(name: str, **fields):
    return {"name": name, "run_id": 42, "head_sha": SHA, "status": "completed", "conclusion": "success", **fields}


@pytest.mark.parametrize(("problem", "error"), [
    ("carried-over", ""),
    ("retained-success", ""),
    ("unobserved", r"shard-1\.xml shard\.attempt '1' has no matching successful job"),
    ("failed", r"shard-1\.xml shard\.attempt '1' has no matching successful job"),
    ("api", "could not read CI shard history"),
    ("future", r"shard\.attempt '3'"),
    ("run", r"shard\.run_id '43'"),
    ("sha", r"shard\.commit"),
    ("cell", r"shard\.cell"),
])
def test_release_candidate_checks_producing_shard_attempt(monkeypatch, problem, error):
    os_name, py = "windows-latest", "3.14"
    cell = f"{os_name}-py{py}"
    topology = release_ci.CandidateTopology(
        {"schema_version": 2, "shard_count": 2, "cells": [PLAN["cells"][0]]},
        {cell: PLAN["cells"][0]["merge"]},
    )
    merge_job = topology.merge_cells[cell]
    first_shard = release_ci.shard_job_name(os_name, py, 1)
    previous = [job(release_ci.shard_job_name(os_name, py, 2), id=2),
                job(f"candidate-serial ({os_name}, {py})", id=3), job(merge_job, id=4, conclusion="failure")]
    current = [job(merge_job, id=5)]
    if problem != "unobserved":
        previous.append(job(first_shard, id=1, conclusion="failure" if problem == "failed" else "success"))
    if problem in {"unobserved", "failed", "retained-success"}:
        current.append(job(first_shard, id=6))
    else:
        current.append(job(first_shard, id=1, run_attempt=1))
    rows = {f"{JOBS}/1/jobs": previous, f"{JOBS}/2/jobs": current}

    def github_rows(endpoint, _key):
        if problem == "api":
            raise subprocess.CalledProcessError(1, ["gh", "api", endpoint])
        return rows[endpoint]

    monkeypatch.setattr(release_ci, "github_rows", github_rows)

    report = ET.Element("testsuites")
    # The suite order is immaterial. For two equal-weight test cases, test_a is shard 1.
    for name, case in [("pytest", "test_b"), ("monitor-timing", "test_serial"), ("pytest", "test_a")]:
        suite = ET.SubElement(report, "testsuite", name=name)
        props = {"shard.commit": SHA, "shard.run_id": "42", "shard.attempt": "1", "shard.cell": cell}
        if case == "test_a":
            props.update({"future": {"shard.attempt": "3"}, "run": {"shard.run_id": "43"},
                          "sha": {"shard.commit": "b" * 40}, "cell": {"shard.cell": "windows-latest-py3.15"}}
                         .get(problem, {}))
        holder = ET.SubElement(suite, "properties")
        for key, value in props.items():
            ET.SubElement(holder, "property", name=key, value=value)
        ET.SubElement(suite, "testcase", classname="tests.mod", name=case)

    path = Path(f"g2-rc-matrix-{cell}.xml")
    manifest = Path("required-cases.txt")
    raw = ET.tostring(report)
    monkeypatch.setattr(Path, "is_file", lambda self: self in {path, manifest})
    monkeypatch.setattr(Path, "read_bytes", lambda self: {path: raw}[self])
    monkeypatch.setattr(Path, "read_text", lambda self, **_kw: {manifest: "tests/mod.py::test_a\n"}[self])
    history = release_ci.candidate_shard_history(REPO, 42, SHA, topology.plan)
    with pytest.raises(release_ci.CandidateVerificationError, match=error) if error else nullcontext():
        assert release_ci.verify_candidate_reports(
            [path], tested=SHA, run_id=42, job_attempts={merge_job: 2}, required_cases=manifest,
            merge_cells=topology.merge_cells, shard_plan=topology.plan, shard_history=history,
        ) == {path.name: hashlib.sha256(raw).hexdigest()}


@pytest.mark.parametrize(("job_attempt_field", "rerun_suite_stamp"), [
    ("omitted", "2"),
    ("null", "2"),
    ("listing", "1"),
])
def test_release_candidate_accepts_merge_only_rerun(monkeypatch, job_attempt_field, rerun_suite_stamp):
    # Run 48675594002 on PR CI. The listings give carried-over jobs new IDs
    # and repeat their timestamps. Use representative times for both listings.
    run_id = 48675594002
    tested = "b" * 40
    topology = release_ci.resolve_candidate_topology(candidate_root=ROOT)
    merge_cells = {
        cell: name.replace("candidate-merge", "windows-merge") for cell, name in topology.merge_cells.items()
    }
    rerun_merge = merge_cells["windows-latest-py3.15"]
    reran = {rerun_merge, "ci-pass"}
    required = release_ci.pr_tree_jobs(topology.plan)
    example_shard = release_ci.shard_job_name("windows-latest", "3.14", 1)
    previous = [
        job(name, run_id=run_id, id=149612725477 if name == example_shard else 100 + index,
            started_at="2026-12-10T11:00:00Z", completed_at="2026-12-10T11:03:00Z",
            conclusion="failure" if name in reran else "success")
        for index, name in enumerate(sorted(required))
    ]
    current = [
        dict(row, id=149623791062 if row["name"] == example_shard else 200 + index)
        for index, row in enumerate(previous)
    ]
    for row in current:
        if row["name"] in reran:
            row.update(started_at="2026-12-10T11:20:00Z", completed_at="2026-12-10T11:23:00Z",
                       conclusion="success")
    if job_attempt_field != "omitted":
        for attempt, listing in enumerate((previous, current), 1):
            for row in listing:
                row["run_attempt"] = None if job_attempt_field == "null" else attempt
    prefix = f"repos/{REPO}/actions/runs/{run_id}/attempts"
    rows = {f"{prefix}/1/jobs": previous, f"{prefix}/2/jobs": current}
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: rows[endpoint])
    monkeypatch.setattr(release_ci, "github_object", lambda _endpoint: {
        "sha": tested, "parents": [{"sha": "c" * 40}, {"sha": SHA}],
    })

    resolved = release_ci._effective_run_job_attempts(
        REPO, run(id=run_id, run_attempt=2, event="pull_request"), SHA, required, tested=tested,
    )
    assert resolved is not None
    _, job_attempts = resolved
    assert job_attempts == {name: 2 if name in reran else 1 for name in required}
    history = release_ci.candidate_shard_history(REPO, run_id, tested, topology.plan, pr_tree=True)
    reports = {}
    for cell in merge_cells:
        report = ET.Element("testsuites")
        names = ci_platform.candidate_shard_filenames(topology.plan, cell)
        assert history(cell, 2) == dict.fromkeys(names, frozenset({"1"}))
        stamp = rerun_suite_stamp if merge_cells[cell] == rerun_merge else "1"
        for index, name in enumerate(names, 1):
            suite = ET.SubElement(report, "testsuite", name="monitor-timing" if name == "monitor-timing.xml" else "pytest")
            props = ET.SubElement(suite, "properties")
            for key, value in ci_platform._shard_bindings(tested, str(run_id), stamp, cell).items():
                ET.SubElement(props, "property", name=key, value=value)
            ET.SubElement(suite, "testcase", classname="tests.mod", name=f"test_{index}")
        reports[Path(f"g2-rc-matrix-{cell}.xml")] = ET.tostring(report)

    manifest = Path("required-cases.txt")
    monkeypatch.setattr(Path, "is_file", lambda self: self == manifest or self in reports)
    monkeypatch.setattr(Path, "read_bytes", lambda self: reports[self])
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: "tests/mod.py::test_1\n")
    assert release_ci.verify_candidate_reports(
        list(reports), tested=tested, run_id=run_id, job_attempts=job_attempts, required_cases=manifest,
        merge_cells=merge_cells, shard_plan=topology.plan, shard_history=history,
    ) == {path.name: hashlib.sha256(raw).hexdigest() for path, raw in reports.items()}


@pytest.mark.parametrize("problem", [
    None, "tree", "lanes", "controls", "fork", "wrong-pr", "rerun", "wrong-checkout",
])
def test_main_tree_evidence_binds_the_synthetic_pr_checkout(monkeypatch, problem):
    before, tested, target, tree = (value * 40 for value in "bcde")
    repository = {"full_name": REPO}
    source = run()
    source.update(event="pull_request", head_branch="feature", path=".github/workflows/ci.yml",
                  pull_requests=[{"number": 9, "base": {"ref": "main"}}])
    if problem == "fork":
        source["head_repository"] = {"full_name": "fork/peerhub"}
    if problem == "wrong-pr":
        source["pull_requests"][0]["number"] = 8
    pr = {"number": 9, "merge_commit_sha": target, "merged_at": "2026-12-05",
          "base": {"repo": repository, "ref": "main"},
          "head": {"repo": repository, "ref": "feature", "sha": SHA}}
    lanes = {name.replace("candidate-merge (", "windows-merge (") for name in release_ci.REQUIRED_JOBS}
    lanes |= release_ci.ORACLE_JOBS | {"compatibility-smoke", "plan"}
    receipt = {"schema_version": 1, "repository": REPO, "pr": 9, "run_id": 42, "attempt": 1,
               "head": SHA, "base": before, "tested": tested, "tree": tree, "lanes": sorted(lanes)}
    if problem == "lanes":
        receipt["lanes"].remove("candidate-inventory")
    if problem == "tree":
        receipt["tree"] = "f" * 40
    artifact = {"id": 7, "digest": "sha256:" + "a" * 64}
    def git_output(root, *args):
        if args[0] == "show":
            assert args == ("show", "--end-of-options", f"{target}^{{commit}}:{release_ci.SHARD_PLAN_REL}")
            return (root / release_ci.SHARD_PLAN_REL).read_text(encoding="utf-8")
        return before if args[-1].endswith("^1") else tree

    monkeypatch.setattr(release_ci, "git_output", git_output)
    monkeypatch.setattr(release_ci, "protected_equal", lambda *args: problem != "controls")
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, key: {
        "": [pr], "workflow_runs": [source], "jobs": [job(name) for name in lanes],
    }[key])
    monkeypatch.setattr(release_ci, "fetch_workflow_run",
                        lambda *args: dict(source, run_attempt=2 if problem == "rerun" else 1))
    monkeypatch.setattr(release_ci, "fetch_tree_receipt", lambda *args: (receipt, artifact))
    monkeypatch.setattr(release_ci, "github_object", lambda *args: {
        "sha": tested, "tree": {"sha": tree},
        "parents": [{"sha": before}, {"sha": target if problem == "wrong-checkout" else SHA}],
    })

    binding = release_ci.find_pr_tree_binding(REPO, before, target, root=ROOT)
    if problem is None:
        assert binding == {"source": receipt, "artifact": artifact, "target": target, "before": before,
                           "job_attempts": dict.fromkeys(lanes, 1)}
    else:
        assert binding is None


def test_tree_candidate_revalidates_original_artifact_and_attempt(monkeypatch):
    source = {"tested": SHA, "push_run_id": 41, "push_attempt": 1, "artifacts": {"r.xml": 7},
              "artifact_digests": {"r.xml": "f" * 64}}
    binding = {"source": {"run_id": 42, "attempt": 2}, "job_attempts": {"windows-merge (cell)": 1}}
    monkeypatch.setattr(release_ci, "select_tree_candidate", lambda *args, **kwargs: (source, binding))
    assert release_ci.revalidate_tree_candidate(REPO, SHA, source, 42, 2, root=ROOT) == {"candidate-merge (cell)": 1}
    for claimed, attempt in ((source, 1), ({**source, "artifacts": {"r.xml": 8}}, 2)):
        with pytest.raises(ValueError, match="source or artifacts changed"):
            release_ci.revalidate_tree_candidate(REPO, SHA, claimed, 42, attempt, root=ROOT)


@pytest.fixture
def actions_api(monkeypatch):
    required = ["ci-pass", *sorted(release_ci.REQUIRED_JOBS - {"ci-pass"})]
    results = {RUNS: [run()], f"{JOBS}/1/jobs": [job(name) for name in required]}

    def rows(endpoint: str, key: str):
        assert key == ("workflow_runs" if endpoint == RUNS else "jobs")
        return results[endpoint]

    monkeypatch.setattr(release_ci, "github_rows", rows)
    return results


def test_successful_candidate_dispatch_and_exact_reports(actions_api):
    assert release_ci.find_candidate_run(REPO, SHA, main_push=True) == 42
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    matrix = ci["jobs"]["candidate-shard"]["strategy"]["matrix"]
    cells = [(os_name, py) for os_name in matrix["os"] for py in matrix["python-version"]]
    assert cells == CELLS
    assert release_ci.matrix_junit_paths(Path("ci-junit")) == [
        Path("ci-junit") / f"junit-g2-rc-matrix-{os_name}-py{py}" / f"g2-rc-matrix-{os_name}-py{py}.xml"
        for os_name, py in cells
    ]


def test_successful_main_push_can_supply_candidate_reports(actions_api):
    actions_api[RUNS] = [run(event="push", head_branch="main")]
    assert release_ci.find_candidate_run(REPO, SHA) == 42


@pytest.mark.parametrize("branch", ["other", f"rel/ci-{'b' * 40}"])
def test_non_main_dispatch_cannot_supply_candidate_reports(actions_api, branch):
    actions_api[RUNS] = [run(head_branch=branch)]
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA, main_push=True)


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Release Test", "-c", "user.email=release-test",
         "-c", "commit.gpgSign=false", *args],
        cwd=root, check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()


@pytest.fixture
def release_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "commit", "--allow-empty", "-m", "Initial main commit")
    return tmp_path


def test_require_on_main_accepts_an_older_first_parent(release_repo: Path):
    candidate = git(release_repo, "rev-parse", "HEAD")
    git(release_repo, "commit", "--allow-empty", "-m", "Advance main")
    git(release_repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    release_ci.require_on_main(release_repo, candidate)


@pytest.mark.parametrize("merged", [True, False], ids=["merged-side-parent", "unmerged"])
def test_require_on_main_rejects_off_main_commit(release_repo: Path, merged: bool):
    git(release_repo, "switch", "-c", "side")
    git(release_repo, "commit", "--allow-empty", "-m", "Side commit")
    candidate = git(release_repo, "rev-parse", "HEAD")
    git(release_repo, "switch", "main")
    if merged:
        git(release_repo, "merge", "--no-ff", "-m", "Merge side", "side")
        git(release_repo, "merge-base", "--is-ancestor", candidate, "main")
    git(release_repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    with pytest.raises(ValueError, match="first-parent"):
        release_ci.require_on_main(release_repo, candidate)


def test_require_on_main_rejects_a_shallow_clone(release_repo: Path):
    git(release_repo, "commit", "--allow-empty", "-m", "Advance main")
    git(release_repo, "clone", "--depth=1", "--no-local", ".", "shallow")
    shallow = release_repo / "shallow"
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    candidate = git(shallow, "rev-parse", "origin/main")
    with pytest.raises(ValueError, match="fetch full history"):
        release_ci.require_on_main(shallow, candidate)


def test_require_on_main_rejects_missing_origin_main(release_repo: Path):
    candidate = git(release_repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="fetch full history"):
        release_ci.require_on_main(release_repo, candidate)


@pytest.mark.parametrize("release_options", [[], ["--release-id", "42"]])
def test_candidate_selection_cli_requires_explicit_shard_plan(monkeypatch, capsys, release_options):
    def unexpected_selection(*args, **kwargs):
        pytest.fail("Candidate selection ran without an explicit shard plan")

    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.setattr(sys, "argv", ["release_ci", "--repo", REPO, "--commit", SHA, *release_options])
    monkeypatch.setattr(release_ci, "find_candidate_run", unexpected_selection)
    monkeypatch.setattr(release_ci, "select_receipt_candidate", unexpected_selection)
    with pytest.raises(SystemExit, match="^1$"):
        release_ci.main()
    assert "requires --shard-plan or --candidate-root" in capsys.readouterr().err


def test_require_on_main_cli_checks_before_selecting_ci(monkeypatch, capsys):
    def reject(root: Path, head: str) -> None:
        assert root == Path.cwd()
        assert head == SHA
        raise ValueError("Candidate is outside first-parent main")

    def unexpected_selection(*args, **kwargs):
        pytest.fail("Candidate CI selection ran before the ancestry check")

    monkeypatch.setattr(sys, "argv", [
        "release_ci", "--repo", REPO, "--commit", SHA, "--require-on-main", "--candidate-root", str(ROOT),
    ])
    monkeypatch.setattr(release_ci, "require_on_main", reject, raising=False)
    monkeypatch.setattr(release_ci, "find_candidate_run", unexpected_selection)
    with pytest.raises(SystemExit) as exc:
        release_ci.main()
    assert exc.value.code == 1
    result = capsys.readouterr()
    assert "outside first-parent main" in result.err
    assert result.out == ""


def test_publish_workflow_requires_first_parent_main():
    jobs = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
    candidate = jobs["candidate-ci"]
    steps = candidate["steps"]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    select = next(step for step in steps if step.get("id") == "candidate-ci")
    assert checkout["with"] == {"ref": "${{ env.CANDIDATE_SHA }}", "fetch-depth": 0}
    assert steps.index(checkout) < steps.index(select)
    assert not candidate.get("continue-on-error")
    assert not select.get("if") and not select.get("continue-on-error")
    assert 'python -m tools.release_ci --repo "$GITHUB_REPOSITORY" --commit "$candidate_sha" --require-on-main --candidate-root "$GITHUB_WORKSPACE" --version "$candidate_version" --release-id "$RELEASE_ID" --candidate-out "$RUNNER_TEMP/candidate-state.json" "${draft_args[@]}" >> "$GITHUB_OUTPUT"' in select["run"].splitlines()
    assert "candidate-ci" in jobs["publish"]["needs"]


@pytest.mark.parametrize("fields", [
    {"head_sha": "b" * 40}, {"event": "push", "head_branch": "other"}, {"event": "schedule"}, {"status": "in_progress"},
    {"conclusion": "failure"}, {"head_repository": {"full_name": "fork/peerhub"}},
    {"repository": {"full_name": "fork/peerhub"}},
])
def test_candidate_run_identity_is_required(actions_api, fields):
    actions_api[RUNS] = [run(**fields)]
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA)


@pytest.mark.parametrize("status", ["failure", "skipped", "cancelled"])
@pytest.mark.parametrize("index", [0, -1], ids=["ci-pass", "matrix-cell"])
def test_candidate_jobs_must_pass(actions_api, status, index):
    actions_api[f"{JOBS}/1/jobs"][index]["conclusion"] = status
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA)


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_ordinary_sharded_run_cannot_supply_candidate_reports(actions_api, event):
    actions_api[RUNS] = [run(event=event)]
    for row in actions_api[f"{JOBS}/1/jobs"]:
        row["name"] = row["name"].replace("candidate-merge (", "windows-merge (")
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA)


def test_failed_only_rerun_uses_latest_result_per_job(actions_api):
    actions_api[RUNS] = [run(run_attempt=2)]
    first_attempt = actions_api[f"{JOBS}/1/jobs"]
    merge_job = next(row for row in first_attempt if row["name"].startswith("candidate-merge ("))
    merge_job["conclusion"] = "failure"
    first_attempt[0]["conclusion"] = "failure"
    rerun = [job(merge_job["name"]), job("ci-pass")]
    actions_api[f"{JOBS}/2/jobs"] = rerun
    assert release_ci.find_candidate_run(REPO, SHA, main_push=True) == 42

    merge_job["conclusion"] = "success"
    rerun[0]["conclusion"] = "skipped"
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA, main_push=True)

    first_attempt.remove(merge_job)
    rerun.pop(0)
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA, main_push=True)


def test_carried_over_job_keeps_its_own_attempt(actions_api):
    actions_api[RUNS] = [run(run_attempt=2)]
    first_attempt = actions_api[f"{JOBS}/1/jobs"]
    cell = first_attempt[-1]["name"]
    first_attempt[-1]["conclusion"] = "failure"
    actions_api[f"{JOBS}/2/jobs"] = [job(cell), job("ci-pass", run_attempt=1)]
    required = {item["name"] for item in first_attempt}
    resolved = release_ci._effective_run_job_attempts(REPO, actions_api[RUNS][0], SHA, required)
    assert resolved is not None
    assert resolved[1]["ci-pass"] == 1 and resolved[1][cell] == 2


def test_actions_api_paginates_and_propagates_failure(monkeypatch):
    def fetch(args, **kwargs):
        assert args[:4] == ["gh", "api", "--paginate", "--slurp"]
        assert kwargs["check"] is False
        assert kwargs["encoding"] == "utf-8" and kwargs["timeout"] == 30
        if args[-1] == RUNS:
            assert kwargs["stderr"] == subprocess.PIPE
            pages = [{"workflow_runs": [{"id": 1}]}, {"workflow_runs": [{"id": 2}]}]
        else:
            assert args[-1] == f"repos/{REPO}/releases"
            assert kwargs["stderr"] == subprocess.PIPE
            pages = [[{"id": 1}], [{"id": 2}]]
        return subprocess.CompletedProcess(args, 0, json.dumps(pages))

    monkeypatch.setattr(release_ci.subprocess, "run", fetch)
    assert release_ci.github_rows(RUNS, "workflow_runs") == [{"id": 1}, {"id": 2}]
    assert release_ci.fetch_releases(REPO) == [{"id": 1}, {"id": 2}]

    def failed_fetch(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "gh api")

    monkeypatch.setattr(release_ci.subprocess, "run", failed_fetch)
    with pytest.raises(subprocess.CalledProcessError):
        release_ci.find_candidate_run(REPO, SHA)
    with pytest.raises(subprocess.CalledProcessError):
        release_ci.fetch_releases(REPO)



def test_actions_api_retries_transient_5xx_but_not_4xx(monkeypatch, capsys):
    calls, sleeps = [], []
    monkeypatch.setattr(release_ci.time, "sleep", sleeps.append)

    def flaky(args, **kwargs):
        assert kwargs["stderr"] == subprocess.PIPE
        calls.append(args)
        if len(calls) < 3:
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502: Bad Gateway (https://api.github.com/x)")
        return subprocess.CompletedProcess(args, 0, json.dumps([{"jobs": [{"id": 1}]}]), "gh: notice\n")

    monkeypatch.setattr(release_ci.subprocess, "run", flaky)
    # Default github_rows (capture_stderr=False) still sees gh's stderr and echoes it.
    assert release_ci.github_rows(f"repos/{REPO}/actions/runs/1/attempts/1/jobs", "jobs") == [{"id": 1}]
    assert len(calls) == 3 and sleeps == list(release_ci.GH_RETRY_DELAYS[:2])
    assert capsys.readouterr().err == "gh: notice\n"

    def not_found(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, "", "gh: Not Found (HTTP 404)")

    calls.clear(), sleeps.clear()
    monkeypatch.setattr(release_ci.subprocess, "run", not_found)
    with pytest.raises(subprocess.CalledProcessError):
        release_ci.fetch_releases(REPO)
    assert len(calls) == 1 and not sleeps

    def outage(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, b"", b"gh: Service Unavailable (HTTP 503)")

    calls.clear()
    monkeypatch.setattr(release_ci.subprocess, "run", outage)
    with pytest.raises(subprocess.CalledProcessError):
        release_ci.download_release_asset(REPO, 7)
    assert len(calls) == len(release_ci.GH_RETRY_DELAYS) + 1 and len(sleeps) == len(release_ci.GH_RETRY_DELAYS)



@pytest.mark.parametrize(("path", "flags", "read"), [
    ("repos/o/r/releases", ("--paginate", "--slurp"), True),
    ("repos/o/r/releases/assets/1", ("-H", "Accept: application/octet-stream"), True),
    ("repos/o/r/actions/variables/X", ("--include",), True),
    ("graphql", ("--paginate", "-f", "query= query { viewer { login } }", "-f", "owner=o"), True),
    ("graphql", ("-f", "query=\n  mutation { addStar }"), False),
    ("graphql", ("--raw-field", "query=mutation{x}"), False),
    ("repos/o/r/releases", ("--method", "POST"), False),
    ("repos/o/r/releases", ("--method=POST",), False),
    ("repos/o/r/releases", ("-XPOST",), False),
    ("repos/o/r/releases", ("--input", "body.json"), False),
    ("repos/o/r/pulls", ("--field", "head=x"), False),
    ("repos/o/r/pulls", ("-f", "head=x"), False),
    ("repos/o/r/releases", ("-H",), False),
])
def test_gh_retry_allows_only_read_flags(path, flags, read):
    assert release_ci.is_read_only_gh_api(path, flags) is read


def _init_protected_repo(root: Path) -> str:
    manifest = {
        "schema_version": 1,
        "protected": [
            "ci/release-protected-paths.json",
            "ci/**",
            ".github/workflows/**",
            "tools/ci_*",
            "tools/release_*",
            "pyproject.toml",
            "**/conftest.py",
        ],
        "payload": ["peerhub/**", "tests/**"],
    }
    (root / "ci").mkdir(exist_ok=True)
    (root / "ci/release-protected-paths.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (root / "ci/release-shard-plan.json").write_text('{"cells": []}', encoding="utf-8")
    (root / "peerhub").mkdir(exist_ok=True)
    (root / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-m", "Seed protected controls")
    base = git(root, "rev-parse", "HEAD")
    git(root, "update-ref", "refs/remotes/origin/main", base)
    return base


def test_hosted_rejects_wrong_ancestry_or_controls(release_repo: Path):
    base = _init_protected_repo(release_repo)

    # Positive control: payload-only fast-forward commit on top of integration_base.
    git(release_repo, "switch", "-c", "ff")
    (release_repo / "peerhub/_version.py").write_text('__version__ = "0.30.6"\n', encoding="utf-8")
    git(release_repo, "add", "peerhub/_version.py")
    git(release_repo, "commit", "-m", "Bump version")
    good_head = git(release_repo, "rev-parse", "HEAD")
    assert release_ci.protected_equal(release_repo, base, good_head) is True
    ref = {"head": good_head, "run_id": 10, "attempt": 1, "path": "pre_merge", "reports": {}}
    release_ci.verify_frozen_candidate(release_repo, ref, integration_base=base)

    # Reject wrong integration base.
    initial = git(release_repo, "rev-list", "--max-parents=0", "HEAD")
    with pytest.raises(ValueError, match="parent|integration_base"):
        release_ci.verify_frozen_candidate(release_repo, ref, integration_base=initial)

    # Reject side parents (merge commit candidate).
    git(release_repo, "switch", "-c", "side", base)
    (release_repo / "peerhub/extra.py").write_text("x = 1\n", encoding="utf-8")
    git(release_repo, "add", "peerhub/extra.py")
    git(release_repo, "commit", "-m", "Side work")
    side = git(release_repo, "rev-parse", "HEAD")
    git(release_repo, "switch", "ff")
    git(release_repo, "merge", "--no-ff", "-m", "Merge side", side)
    merge_head = git(release_repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="parent|merge"):
        release_ci.verify_frozen_candidate(release_repo, {**ref, "head": merge_head}, integration_base=base)

    # Reject changed mode on a protected file.
    git(release_repo, "switch", "-c", "mode-change", base)
    git(release_repo, "update-index", "--chmod=+x", "ci/release-shard-plan.json")
    git(release_repo, "commit", "-m", "Chmod protected file")
    mode_head = git(release_repo, "rev-parse", "HEAD")
    assert release_ci.protected_equal(release_repo, base, mode_head) is False
    with pytest.raises(ValueError, match="(?i)protected"):
        release_ci.verify_frozen_candidate(release_repo, {**ref, "head": mode_head}, integration_base=base)

    # Reject protected rename (both rename-out and rename-in).
    git(release_repo, "switch", "-c", "rename-out", base)
    git(release_repo, "mv", "ci/release-shard-plan.json", "peerhub/moved-plan.json")
    git(release_repo, "commit", "-m", "Rename protected out")
    rename_head = git(release_repo, "rev-parse", "HEAD")
    assert release_ci.protected_equal(release_repo, base, rename_head) is False

    # Reject missing blob in object database.
    git(release_repo, "switch", "-c", "blob-test", base)
    (release_repo / "ci/extra.json").write_text("{}\n", encoding="utf-8")
    git(release_repo, "add", "ci/extra.json")
    git(release_repo, "commit", "-m", "Add protected blob")
    blob_head = git(release_repo, "rev-parse", "HEAD")
    oid = git(release_repo, "rev-parse", f"{blob_head}:ci/extra.json")
    obj_path = release_repo / ".git/objects" / oid[:2] / oid[2:]
    if obj_path.exists():
        obj_path.chmod(0o644)
        obj_path.unlink()
        assert release_ci.protected_equal(release_repo, base, blob_head) is False

    # Reject shallow clone.
    (release_repo / ".git/shallow").write_text(f"{good_head}\n", encoding="utf-8")
    assert git(release_repo, "rev-parse", "--is-shallow-repository") == "true"
    assert release_ci.protected_equal(release_repo, base, good_head) is False


@pytest.mark.parametrize("plan", [PLAN, ROOT / release_ci.SHARD_PLAN_REL], ids=["dict", "path"])
def test_selection_accepts_protected_plan(actions_api, plan):
    selected = release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, plan=plan, main_push=True)
    assert selected is not None and selected["run_id"] == 42
    assert release_ci.find_candidate_run(REPO, SHA, plan=plan, main_push=True) == 42


def test_find_candidate_run_uses_candidate_root(actions_api, monkeypatch):
    monkeypatch.chdir(ROOT / "tools")
    topology = release_ci.resolve_candidate_topology(candidate_root=ROOT)
    assert release_ci.find_candidate_run(REPO, SHA, root=ROOT, topology=topology, main_push=True) == 42


def test_selection_rejects_unbound_plan(actions_api):
    with pytest.raises(release_ci.CandidateVerificationError, match="candidate_topology_mismatch"):
        release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, plan={**PLAN, "schema_version": 1})


def test_selection_rejects_unbound_plan_path(actions_api, monkeypatch):
    path = ROOT / release_ci.SHARD_PLAN_REL
    resolve = release_ci.resolve_candidate_topology
    unbound = release_ci.CandidateTopology(PLAN, {})

    def resolve_topology(*, candidate_root, plan=None):
        assert candidate_root == ROOT
        if plan == path:
            return unbound
        return resolve(candidate_root=candidate_root, plan=plan)

    monkeypatch.setattr(release_ci, "resolve_candidate_topology", resolve_topology)
    with pytest.raises(release_ci.CandidateVerificationError, match="candidate_topology_mismatch"):
        release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, plan=path)


def test_selection_rejects_invalid_plan_type(actions_api):
    with pytest.raises(TypeError, match="plan"):
        release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, plan=str(ROOT / release_ci.SHARD_PLAN_REL))


@pytest.mark.parametrize("problem", ["missing-plan", "wrong-merge-cells"])
def test_selection_rejects_unbound_topology(actions_api, problem):
    topology = release_ci.resolve_candidate_topology(candidate_root=ROOT)
    root = ROOT
    if problem == "wrong-merge-cells":
        topology = release_ci.CandidateTopology(topology.plan, {})
        reason = "candidate_topology_mismatch"
    else:
        root = ROOT / "tools"
        reason = "candidate_topology_required"
    with pytest.raises(release_ci.CandidateVerificationError, match=reason):
        release_ci.find_reusable_candidate(REPO, SHA, root=root, topology=topology)


def test_selection_requires_effective_jobs(actions_api):
    topology = release_ci.resolve_candidate_topology(candidate_root=ROOT)
    required = release_ci.required_jobs(topology.plan)
    shard = release_ci.shard_job_name("windows-latest", "3.14", 1)
    assert "candidate-inventory" in required
    assert shard in required

    # Candidate-reuse run must never be selected as a candidate, even if ci-pass succeeded.
    reuse_run = run(id=99, event="push", head_branch="main")
    actions_api[RUNS] = [reuse_run]
    actions_api[f"repos/{REPO}/actions/runs/99/attempts/1/jobs"] = [
        job("plan", run_id=99),
        job("candidate-reuse", run_id=99),
        job("ci-pass", run_id=99),
    ]
    assert release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, topology=topology, version="0.30.5") is None

    # Stale attempt: attempt 1 succeeded, attempt 2 failed a required shard -> rejected.
    cand_run = run(id=100, run_attempt=2, event="push", head_branch="main")
    actions_api[RUNS] = [reuse_run, cand_run]
    actions_api[f"repos/{REPO}/actions/runs/100/attempts/1/jobs"] = [
        job(name, run_id=100) for name in sorted(required)
    ]
    actions_api[f"repos/{REPO}/actions/runs/100/attempts/2/jobs"] = [
        job(shard, run_id=100, conclusion="failure"),
        job("ci-pass", run_id=100, conclusion="failure"),
    ]
    assert release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, topology=topology, version="0.30.5") is None

    # Effective attempt 2 succeeds -> selected!
    actions_api[f"repos/{REPO}/actions/runs/100/attempts/2/jobs"] = [
        job(shard, run_id=100, conclusion="success"),
        job("ci-pass", run_id=100, conclusion="success"),
    ]
    selected = release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, topology=topology, version="0.30.5")
    assert selected is not None
    assert selected["run_id"] == 100
    assert selected["attempt"] == 2
    assert selected["path"] == "post_merge"


@pytest.mark.parametrize("branch", ["main", f"rel/ci-{SHA}"])
def test_r17_dispatch_needs_matching_push_record(actions_api, monkeypatch, branch):
    parent = "b" * 40
    dispatch_run = run(id=50, event="workflow_dispatch", head_branch=branch)
    push_run = run(id=51, run_attempt=1, event="push", head_branch="main")
    actions_api[RUNS] = [dispatch_run, push_run]
    actions_api[f"repos/{REPO}/actions/runs/50/attempts/1/jobs"] = [
        job(name, run_id=50) for name in sorted(release_ci.REQUIRED_JOBS)
    ]
    actions_api[f"repos/{REPO}/actions/runs/51/attempts/1/jobs"] = [
        job("plan", run_id=51),
        job("candidate-reuse", run_id=51),
        job("ci-pass", run_id=51),
    ]
    # Push run only ran reuse/light or failed, or succeeded; either way dispatch needs push_run's push record.
    push_record = {
        "repository": REPO,
        "ref": "refs/heads/main",
        "before": parent,
        "after": SHA,
        "run_id": 51,
        "attempt": 1,
    }

    # Matching push record -> accepted.
    monkeypatch.setattr(release_ci, "fetch_push_record", lambda repo, run_id, attempt, **_kw: push_record if run_id == 51 else None)
    selected = release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, expected_before=parent)
    assert selected is not None and (selected["run_id"], selected["path"]) == (50, "post_merge")

    # Wrong `before` -> holds.
    bad_before = {**push_record, "before": "c" * 40}
    monkeypatch.setattr(release_ci, "fetch_push_record", lambda repo, run_id, attempt, **_kw: bad_before)
    with pytest.raises(ValueError, match="push record|before|No successful"):
        release_ci.find_candidate_run(REPO, SHA, expected_before=parent)

    # Record from another run -> holds.
    wrong_run = {**push_record, "run_id": 999}
    monkeypatch.setattr(release_ci, "fetch_push_record", lambda repo, run_id, attempt, **_kw: wrong_run)
    with pytest.raises(ValueError, match="push record|run_id|No successful"):
        release_ci.find_candidate_run(REPO, SHA, expected_before=parent)

    # Missing push record -> holds.
    monkeypatch.setattr(release_ci, "fetch_push_record", lambda repo, run_id, attempt, **_kw: None)
    with pytest.raises(ValueError, match="push record|No successful"):
        release_ci.find_candidate_run(REPO, SHA, expected_before=parent)


def test_expected_before_none_is_main_push_only(actions_api, monkeypatch):
    monkeypatch.setattr(release_ci, "fetch_push_record", lambda *args, **kwargs: pytest.fail("unexpected push record lookup"))

    with pytest.raises(ValueError, match="No successful"):
        release_ci.find_candidate_run(REPO, SHA, root=ROOT, expected_before=None)

    selected = ci_platform._find_reusable_candidate(REPO, SHA, root=ROOT, version="0.30.6")
    assert selected is not None and selected["run_id"] == 42


def test_selection_accepts_frozen_branch_dispatch_only(actions_api):
    # Frozen branch workflow_dispatch at exact head for the released version -> accepted as pre_merge.
    actions_api[RUNS] = [run(event="workflow_dispatch", head_branch="rel/0.30.6-ff1")]
    selected = release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, version="0.30.6", main_push=True)
    assert selected is not None
    assert selected["run_id"] == 42
    assert selected["path"] == "pre_merge"

    # Rejects another version's frozen branch, non-matching SHA, arbitrary branch, and push on frozen branch.
    for bad_run in (
        run(event="workflow_dispatch", head_branch="rel/0.30.5-ff1"),
        run(event="workflow_dispatch", head_branch="rel/0.30.6-ff1", head_sha="b" * 40),
        run(event="workflow_dispatch", head_branch="feature/other"),
        run(event="workflow_dispatch", head_branch="rel/0.30.6-ff0"),
        run(event="push", head_branch="rel/0.30.6-ff1"),
    ):
        actions_api[RUNS] = [bad_run]
        assert release_ci.find_reusable_candidate(REPO, SHA, root=ROOT, version="0.30.6", main_push=True) is None


def test_skipped_reuse_job_does_not_disqualify_candidate(actions_api):
    actions_api[RUNS] = [run(event="push", head_branch="main")]
    actions_api[f"{JOBS}/1/jobs"] = [
        job("plan"),
        job("candidate-reuse", conclusion="skipped"),
        *(job(name) for name in sorted(release_ci.REQUIRED_JOBS)),
    ]
    selected = release_ci.find_reusable_candidate(REPO, SHA, root=ROOT)
    assert selected is not None
    assert selected["run_id"] == 42
    assert selected["path"] == "post_merge"

    # A non-skipped candidate-reuse job (reuse run) stays non-selectable as a candidate.
    actions_api[f"{JOBS}/1/jobs"][1] = job("candidate-reuse", conclusion="success")
    assert release_ci.find_reusable_candidate(REPO, SHA, root=ROOT) is None


def test_push_record_artifact_name_matches_workflow(monkeypatch):
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    upload = next(
        s for s in wf["jobs"]["plan"]["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@") and "push-record" in s.get("with", {}).get("name", "")
    )
    assert upload["with"]["name"] == release_ci.push_record_artifact_name(
        "${{ github.sha }}", "${{ github.run_id }}", "${{ github.run_attempt }}",
    )

    seen_names: list[str] = []

    def fake_run(cmd, **kwargs):
        if "--name" in cmd:
            seen_names.append(cmd[cmd.index("--name") + 1])
            out_dir = Path(cmd[cmd.index("--dir") + 1])
            (out_dir / release_ci.PUSH_RECORD_FILE).write_text('{"ok": true}', encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(release_ci.subprocess, "run", fake_run)
    record = release_ci.fetch_push_record(REPO, 42, 1, commit=SHA)
    assert record == {"ok": True}
    assert seen_names == [release_ci.push_record_artifact_name(SHA, 42, 1)]
