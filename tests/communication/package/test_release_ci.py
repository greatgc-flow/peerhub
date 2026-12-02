"""Offline fixtures for the release workflow's Actions API handoff."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tools import release_ci

pytestmark = [pytest.mark.package, pytest.mark.ci]
REPO = "greatgc-flow/peerhub"
SHA = "a" * 40
ROOT = Path(__file__).resolve().parents[3]
RUNS = f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}"
JOBS = f"repos/{REPO}/actions/runs/42/attempts"
CELLS = [("windows-latest", "3.14"), ("windows-latest", "3.15")]


def run(**fields):
    return {"id": 42, "run_attempt": 1, "status": "completed", "conclusion": "success",
            "head_sha": SHA, "event": "workflow_dispatch", "head_branch": "main",
            "head_repository": {"full_name": REPO}, "repository": {"full_name": REPO}, **fields}


def job(name: str, **fields):
    return {"name": name, "run_id": 42, "head_sha": SHA, "status": "completed", "conclusion": "success", **fields}


@pytest.fixture
def actions_api(monkeypatch):
    results = {RUNS: [run()], f"{JOBS}/1/jobs": [job("ci-pass"), *[job(f"full-matrix ({os_name}, {py})") for os_name, py in CELLS]]}

    def rows(endpoint: str, key: str):
        assert key == ("workflow_runs" if endpoint == RUNS else "jobs")
        return results[endpoint]

    monkeypatch.setattr(release_ci, "github_rows", rows)
    return results


def test_successful_candidate_dispatch_and_exact_reports(actions_api):
    assert release_ci.find_candidate_run(REPO, SHA) == 42
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    matrix = ci["jobs"]["full-matrix"]["strategy"]["matrix"]
    cells = [(os_name, py) for os_name in matrix["os"] for py in matrix["python-version"]]
    assert cells == CELLS
    assert release_ci.matrix_junit_paths(Path("ci-junit")) == [
        Path("ci-junit") / f"junit-g2-rc-matrix-{os_name}-py{py}" / f"g2-rc-matrix-{os_name}-py{py}.xml"
        for os_name, py in cells
    ]


def test_successful_main_push_can_supply_candidate_reports(actions_api):
    actions_api[RUNS] = [run(event="push", head_branch="main")]
    assert release_ci.find_candidate_run(REPO, SHA) == 42


def test_non_main_dispatch_cannot_supply_candidate_reports(actions_api):
    actions_api[RUNS] = [run(head_branch="other")]
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA)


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


def test_require_on_main_cli_checks_before_selecting_ci(monkeypatch, capsys):
    def reject(root: Path, head: str) -> None:
        assert root == Path.cwd()
        assert head == SHA
        raise ValueError("Candidate is outside first-parent main")

    def unexpected_selection(*args):
        pytest.fail("Candidate CI selection ran before the ancestry check")

    monkeypatch.setattr(sys, "argv", ["release_ci", "--repo", REPO, "--commit", SHA, "--require-on-main"])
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
    assert checkout["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 0}
    assert steps.index(checkout) < steps.index(select)
    assert not candidate.get("continue-on-error")
    assert not select.get("if") and not select.get("continue-on-error")
    assert 'python -m tools.release_ci --repo "$GITHUB_REPOSITORY" --commit "$candidate_sha" --require-on-main >> "$GITHUB_OUTPUT"' in select["run"].splitlines()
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


def test_ordinary_dispatch_with_green_ci_pass_has_no_candidate_matrix(actions_api):
    actions_api[f"{JOBS}/1/jobs"] = [job("ci-pass"), job("full-matrix", conclusion="skipped")]
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA)


def test_failed_only_rerun_uses_latest_result_per_job(actions_api):
    actions_api[RUNS] = [run(run_attempt=2)]
    first_attempt = actions_api[f"{JOBS}/1/jobs"]
    cell = first_attempt[-1]["name"]
    first_attempt[-1]["conclusion"] = "failure"
    first_attempt[0]["conclusion"] = "failure"
    actions_api[f"{JOBS}/2/jobs"] = [job(cell), job("ci-pass")]
    assert release_ci.find_candidate_run(REPO, SHA) == 42

    first_attempt[-1]["conclusion"] = "success"
    actions_api[f"{JOBS}/2/jobs"][0]["conclusion"] = "skipped"
    with pytest.raises(ValueError, match="No successful ci.yml candidate run"):
        release_ci.find_candidate_run(REPO, SHA)


def test_actions_api_paginates_and_propagates_failure(monkeypatch):
    def fetch(args, **kwargs):
        assert args == ["gh", "api", "--paginate", "--slurp", RUNS]
        assert kwargs["check"] is True
        return subprocess.CompletedProcess(args, 0, '[{"workflow_runs": [{"id": 1}]}, {"workflow_runs": [{"id": 2}]}]')

    monkeypatch.setattr(release_ci.subprocess, "run", fetch)
    assert release_ci.github_rows(RUNS, "workflow_runs") == [{"id": 1}, {"id": 2}]

    def failed_fetch(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "gh api")

    monkeypatch.setattr(release_ci.subprocess, "run", failed_fetch)
    with pytest.raises(subprocess.CalledProcessError):
        release_ci.find_candidate_run(REPO, SHA)
