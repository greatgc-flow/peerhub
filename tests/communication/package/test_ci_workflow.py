"""CI fast-path/full-matrix contracts and Windows inventory guard."""
from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.communication.diag import test_diag_monitor_read_model, test_monitor_activity
from tests.conftest import pytest_collection_modifyitems
from tools import ci_platform, release_ci

pytestmark = [pytest.mark.package, pytest.mark.ci]
ROOT = Path(__file__).resolve().parents[3]
SERIAL_TIMING_REPORT = "junit/monitor-timing.xml"
SERIAL_TIMING_RUN = (
    f"python -u -m pytest -c pyproject.toml -q -m serial_timing --junitxml={SERIAL_TIMING_REPORT} "
    "-o junit_suite_name=monitor-timing "
    "tests/communication/diag/test_diag_monitor_read_model.py tests/communication/diag/test_monitor_activity.py"
)


def test_ci_has_fast_gates_smoke_and_weekly_candidate_matrix():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert set(jobs) == {
        "plan", "windows-platform", "compatibility-smoke", "pytest-oracle-compat",
        "candidate-reuse", "candidate-shard", "candidate-serial", "candidate-inventory",
        "candidate-merge", "full-matrix", "ci-pass",
    }
    triggers = wf.get("on", wf.get(True, {}))
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    matrix = jobs["full-matrix"]["strategy"]["matrix"]
    assert matrix == {"os": ["windows-latest"],
                      "python-version": ["3.14", "3.15"]}
    plan = jobs["plan"]
    route = next(step for step in plan["steps"] if step.get("id") == "route")
    assert route["env"]["DISPATCH_MATRIX"] == "${{ inputs.full_matrix || false }}"
    assert plan["outputs"]["full_matrix"] == "${{ steps.route.outputs.full_matrix }}"
    assert plan["outputs"]["windows_suite"] == "${{ steps.route.outputs.windows_suite }}"
    for job in ("windows-platform", "compatibility-smoke"):
        assert jobs[job]["needs"] == "plan"
        assert "needs.plan.outputs.full_matrix == 'false'" in jobs[job]["if"]
    assert jobs["full-matrix"]["needs"] == "plan"
    assert "needs.plan.outputs.legacy_matrix == 'true'" in jobs["full-matrix"]["if"]
    smoke = jobs["compatibility-smoke"]
    assert smoke["runs-on"] == "windows-latest"
    assert any(step.get("with", {}).get("python-version") == "3.15" for step in smoke["steps"])
    oracle = jobs["pytest-oracle-compat"]
    assert oracle["if"] == "needs.plan.outputs.reuse != 'true'" and oracle["runs-on"] == "windows-latest"
    assert oracle["strategy"]["matrix"] == {"pytest-version": ["8.4.2", "9.1.1"]}
    oracle_setup = next(step for step in oracle["steps"]
                        if step.get("uses", "").startswith("actions/setup-python@"))
    assert oracle_setup["with"]["python-version"] == "3.14"
    oracle_runs = "\n".join(step.get("run", "") for step in oracle["steps"])
    assert "pytest==" in oracle_runs and "test_rel005_oracle.py" in oracle_runs
    windows_run = "\n".join(step.get("run", "") for step in jobs["windows-platform"]["steps"])
    assert "-m platform_sensitive" in windows_run and "verify-junit" in windows_run
    windows_steps = jobs["windows-platform"]["steps"]
    targeted = next(step for step in windows_steps if "-m platform_sensitive" in step.get("run", ""))
    assert "-n" not in targeted["run"].split()
    assert targeted.get("env", {}).get("PEERHUB_CI_SERIAL_TIMING") is None
    for step in windows_steps:
        if step.get("uses", "").startswith("actions/setup-python@") or step.get("name") == "Install dependencies":
            assert "if" not in step
    reverse_check = next(i for i, step in enumerate(windows_steps)
                         if "verify-marker-inventory" in step.get("run", ""))
    full_suite = next(i for i, step in enumerate(windows_steps)
                      if "pytest -c pyproject.toml -q" in step.get("run", ""))
    assert reverse_check < full_suite
    assert "refs/heads/main" in jobs["windows-platform"]["if"]
    assert "always()" in jobs["ci-pass"]["if"]
    assert set(jobs["ci-pass"]["needs"]) == {
        "plan", "windows-platform", "compatibility-smoke", "pytest-oracle-compat",
        "candidate-reuse", "candidate-shard", "candidate-serial", "candidate-merge",
        "candidate-inventory", "full-matrix",
    }
    aggregate_run = "\n".join(step.get("run", "") for step in jobs["ci-pass"]["steps"])
    aggregate_env = next(step["env"] for step in jobs["ci-pass"]["steps"] if step.get("name") == "Verify required CI lanes")
    assert "pytest-oracle-compat" in aggregate_run and "PYTEST_ORACLE_RESULT" in aggregate_env
    assert 'test "$PLAN_RESULT" = success' in aggregate_run and aggregate_env["PLAN_RESULT"] == "${{ needs.plan.result }}"
    assert "github.run_id" in wf["concurrency"]["group"]
    assert wf["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    for job_name in ("windows-platform", "full-matrix"):
        steps = jobs[job_name]["steps"]
        checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
        assert checkout["with"].get("fetch-depth") == 0
        parallel = next(step for step in steps if "-q -n auto" in step.get("run", ""))
        serial = next(step for step in steps if step.get("run") == SERIAL_TIMING_RUN)
        assert parallel["env"]["PEERHUB_CI_SERIAL_TIMING"] == "1"
        assert serial.get("if") == (f"matrix.python-version == '{matrix['python-version'][0]}'"
                                     if job_name == "full-matrix" else parallel.get("if"))
        assert "PEERHUB_CI_SERIAL_TIMING" not in serial.get("env", {})
        assert not serial.get("continue-on-error")
        assert steps.index(serial) == steps.index(parallel) + 1
        uploads = [step for step in steps
                   if step.get("uses", "").startswith("actions/upload-artifact@") and step.get("if") == "failure()"]
        assert len(uploads) == 1
        assert uploads[0]["with"]["retention-days"] == 7
        assert uploads[0]["with"]["overwrite"] is True
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8").lower()
    assert "-m live" not in text and "tools.live_gate" not in text


def test_windows_suite_routes_prose_to_doc_tests_and_code_to_full_suite(monkeypatch):
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="README.md\0docs/design/monitor.md\0"))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "docs"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="peerhub/extensions/adapters/cli_runtime.py\0"))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="tests/communication/fault/test_flt_storage.py\0"))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="docs/m1_impl/catalog.json\0"))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="peerhub/README.md\0"))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="docs/m1_spec/contract.md\0"))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"
    for changed in ("tools/ci_platform.py", "tests/conftest.py", "ci/platform_sensitive_tests.txt", "docs/requirements.md"):
        monkeypatch.setattr(
            ci_platform.subprocess, "run",
            lambda *a, changed=changed, **k: SimpleNamespace(stdout=changed + "\0"),
        )
        assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("git unavailable")))
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"


@pytest.mark.parametrize("paths", [
    "docs/model-profiles/README.md\0",
    "docs/model-profiles/live-check-2026-12-02.md\0",
    "docs/lessons.md\0",
    "docs/model-profiles/README.md\0docs/lessons.md\0",
])
def test_windows_suite_runs_full_suite_for_checked_docs(monkeypatch, paths):
    monkeypatch.setattr(ci_platform, "git_output", lambda *args: paths)
    assert ci_platform.windows_suite("pull_request", "base", "head", repo=ROOT) == "full"


def test_docs_lane_runs_discovered_tests_after_installing_dependencies():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["windows-platform"]["steps"]
    docs = next(step for step in steps if "tools.ci_platform doc-tests" in step.get("run", ""))
    assert docs["if"] == "needs.plan.outputs.windows_suite == 'docs'"
    assert "python -u -m pytest" in docs["run"] and '"@junit/doc-tests.args"' in docs["run"]
    install = next(step for step in steps if step.get("name") == "Install dependencies")
    assert steps.index(install) < steps.index(docs)
    assert "pip install" in install["run"] and "if" not in install
    assert not docs.get("continue-on-error")


def test_doc_tests_command_lists_repository_doc_checks(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    assert ci_platform.main(["doc-tests"]) == 0
    paths = capsys.readouterr().out.splitlines()
    assert paths == sorted(set(paths))
    package = "tests/communication/package/"
    assert {package + name for name in (
        "test_co_change.py", "test_now_file.py", "test_requirements_registry.py", "test_role_files.py",
    )} <= set(paths)
    assert package + "test_cli_option_probe.py" not in paths


def test_doc_tests_discover_markdown_and_split_docs_paths(monkeypatch):
    sources = {
        ROOT / "tests/test_markdown.py": 'source = root / "NOTES.MD"',
        ROOT / "tests/fixture_test.py": 'source = root / "docs" / "fixture.json"',
        ROOT / "tests/test_unrelated.py": 'source = root / "data" / "fixture.json"',
        ROOT / "tests/test_external.py": 'url = "https://example.invalid/docs/reference"',
        ROOT / "tests/helper.py": 'source = root / "README.md"',
    }
    monkeypatch.setattr(Path, "rglob", lambda *args: iter(sources))
    monkeypatch.setattr(Path, "read_text", lambda path, **kwargs: sources[path])
    assert ci_platform.doc_tests(ROOT) == ["tests/fixture_test.py", "tests/test_markdown.py"]


def test_windows_suite_escalates_main_and_scheduled_runs(monkeypatch):
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="README.md\0"))
    assert ci_platform.windows_suite("push", "base", "head", ref="refs/heads/main", repo=ROOT) == "full"
    assert ci_platform.windows_suite("schedule", "base", "head", repo=ROOT) == "full"
    assert ci_platform.windows_suite("pull_request", "", "head", repo=ROOT) == "full"


@pytest.mark.parametrize(("event", "dispatch", "bump", "candidate", "matrix", "suite"), [
    ("push", False, True, "true", "true", "skip"),
    ("push", False, False, "false", "false", "full"),
    ("pull_request", False, True, "false", "false", "full"),
    ("workflow_dispatch", True, False, "true", "true", "skip"),
    ("workflow_dispatch", False, False, "false", "false", "full"),
    ("schedule", False, False, "false", "true", "skip"),
])
def test_plan_routes_only_version_bumps_and_explicit_dispatches_to_candidate_ci(
    monkeypatch, event, dispatch, bump, candidate, matrix, suite,
):
    def git(_, *args):
        if args[0] == "diff":
            return "peerhub/_version.py\0"
        version = "1.2.4" if bump and args[-1].startswith("head:") else "1.2.3"
        return f'# {args[-1]}\n__version__ = "{version}"\n'

    monkeypatch.setattr(ci_platform, "git_output", git)
    ref = "refs/heads/main" if event != "pull_request" else "refs/pull/1/merge"
    res = ci_platform.plan(event, ref, "base", "head", dispatch, repo=ROOT)
    assert {k: res[k] for k in ("candidate", "full_matrix", "windows_suite")} == {
        "candidate": candidate, "full_matrix": matrix, "windows_suite": suite,
    }


def test_plan_uses_candidate_matrix_when_main_push_base_is_unavailable(monkeypatch):
    def git(_, *args):
        if args[-1].startswith("expired:"):
            raise subprocess.CalledProcessError(128, "git show")
        return '__version__ = "1.2.3"\n'

    monkeypatch.setattr(ci_platform, "git_output", git)
    res = ci_platform.plan("push", "refs/heads/main", "expired", "head", False, repo=ROOT)
    assert {k: res[k] for k in ("candidate", "full_matrix", "windows_suite")} == {
        "candidate": "true", "full_matrix": "true", "windows_suite": "skip",
    }


def test_platform_marker_inventory_is_exact_and_fails_closed(monkeypatch, tmp_path):
    inventory = tmp_path / "inventory.txt"
    inventory.write_text("tests.communication.test_one\ntests.communication.test_two\n", encoding="utf-8")
    listing = "tests/communication/test_one.py::test_a\ntests/communication/test_two.py::test_b\n2 tests collected\n"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=listing, returncode=0))
    assert ci_platform.verify_marker_inventory(inventory, repo=tmp_path) == 2
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=listing + "tests/communication/test_new.py::test_c\n", returncode=0))
    with pytest.raises(ValueError, match="inventory mismatch"):
        ci_platform.verify_marker_inventory(inventory, repo=tmp_path)
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=2, stderr="collection failed"))
    with pytest.raises(ValueError, match="collection failed"):
        ci_platform.verify_marker_inventory(inventory, repo=tmp_path)


def test_aggregate_ci_result_requires_expected_lanes_and_only_skips_for_full_matrix():
    quick = {"windows-platform": "success",
             "compatibility-smoke": "success", "pytest-oracle-compat": "success", "full-matrix": "skipped"}
    ci_platform.verify_ci_results("pull_request", False, "full", quick)
    ci_platform.verify_ci_results("pull_request", False, "docs", quick)
    for event in ("pull_request", "push"):
        with pytest.raises(ValueError, match="unexpected Windows skip"):
            ci_platform.verify_ci_results(event, False, "skip", quick)
    with pytest.raises(ValueError, match="unexpected Windows docs"):
        ci_platform.verify_ci_results("push", False, "docs", quick)
    for status in ("failure", "cancelled", "skipped", None):
        with pytest.raises(ValueError):
            ci_platform.verify_ci_results("pull_request", False, "full",
                                          {**quick, "windows-platform": status})
        with pytest.raises(ValueError):
            ci_platform.verify_ci_results("pull_request", False, "full",
                                          {**quick, "pytest-oracle-compat": status})
    ci_platform.verify_ci_results("schedule", False, "skip",
                                  {**quick, "full-matrix": "success"})
    with pytest.raises(ValueError, match="full-matrix"):
        ci_platform.verify_ci_results("workflow_dispatch", True, "skip", quick)
    with pytest.raises(ValueError, match="pytest-oracle-compat"):
        ci_platform.verify_ci_results("schedule", False, "skip",
                                      {**quick, "full-matrix": "success", "pytest-oracle-compat": "failure"})


def test_windows_inventory_guard_rejects_skips_and_missing_modules(tmp_path):
    manifest = tmp_path / "inventory.txt"
    manifest.write_text("tests.module_a\ntests.module_b\n", encoding="utf-8")
    junit = tmp_path / "tests.xml"
    junit.write_text(
        '<testsuite><testcase classname="tests.module_a" name="a"/><testcase classname="tests.module_b" name="b"/></testsuite>',
        encoding="utf-8")
    ci_platform.verify_junit(junit, manifest)
    junit.write_text('<testsuite><testcase classname="tests.module_a" name="a"><skipped/></testcase></testsuite>',
                    encoding="utf-8")
    with pytest.raises(ValueError, match="skipped"):
        ci_platform.verify_junit(junit, manifest)


def test_windows_inventory_rejects_even_allowlisted_skips(tmp_path):
    manifest = tmp_path / "inventory.txt"
    manifest.write_text("tests.communication.unit.test_lead_sessions\n", encoding="utf-8")
    junit = tmp_path / "tests.xml"
    junit.write_text(
        '<testsuite><testcase classname="tests.communication.unit.test_lead_sessions" '
        'name="test_a_fifo_named_like_a_session_file_is_not_opened">'
        '<skipped message="FIFOs are POSIX only"/></testcase></testsuite>',
        encoding="utf-8")
    with pytest.raises(ValueError, match="skipped"):
        ci_platform.verify_junit(junit, manifest)


def test_every_workflow_pytest_run_pins_pyproject_config():
    for name in ("ci.yml", "publish.yml"):
        wf = yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))
        for job_name, job in wf["jobs"].items():
            for step in job.get("steps", []):
                for line in step.get("run", "").splitlines():
                    if "-m pytest" in line:
                        assert "-m pytest -c pyproject.toml" in line, (name, job_name, line)


def test_release_workflow_requires_exact_candidate_ci_before_live_validation():
    release_text = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    wf = yaml.safe_load(release_text)
    jobs = wf["jobs"]
    assert "release-matrix" not in jobs
    assert "release-evidence" in jobs["publish"]["needs"]
    assert "matrix" in jobs["release-evidence"]["needs"]
    assert "candidate-ci" in jobs["live-validation"]["needs"]
    assert "candidate-ci" in jobs["build"]["needs"] and "verify" in jobs["build"]["needs"]
    assert "candidate-ci" in jobs["release-evidence"]["needs"]
    assert [step["run"] for step in jobs["verify"]["steps"] if "run" in step] == ["python -m tools.traceability"]
    for job_name in ("verify", "build", "matrix", "release-evidence", "candidate-ci"):
        checkout_refs = [step.get("with", {}).get("ref") for step in jobs[job_name]["steps"]
                         if step.get("uses", "").startswith("actions/checkout@")]
        if checkout_refs:
            assert all(ref == "${{ github.sha }}" for ref in checkout_refs)
    candidate = jobs["candidate-ci"]
    assert candidate["permissions"] == {"contents": "read", "actions": "read"}
    checkout = candidate["steps"][0]
    assert checkout["with"]["fetch-depth"] == 0
    select = next(step for step in candidate["steps"] if step.get("id") == "candidate-ci")
    assert 'git rev-parse HEAD' in select["run"]
    assert 'git rev-parse "refs/tags/$RELEASE_TAG^{commit}"' in select["run"]
    assert '"$GITHUB_SHA"' in select["run"]
    assert 'tools.release_ci --repo "$GITHUB_REPOSITORY" --commit "$candidate_sha"' in select["run"]
    assert select["env"]["RELEASE_TAG"] == "${{ github.event.release.tag_name }}"
    download = next(step for step in candidate["steps"] if "run-id" in step.get("with", {}))
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"] == {
        "github-token": "${{ github.token }}",
        "run-id": "${{ steps.candidate-ci.outputs.run-id }}",
        "pattern": "junit-g2-rc-matrix-*",
        "path": "ci-junit/",
    }
    verify = next(step for step in candidate["steps"] if "--verify-ci-junit \"$GITHUB_WORKSPACE/ci-junit\"" in step.get("run", ""))
    assert '--commit "$GITHUB_SHA"' in verify["run"] and "--verify-source-catalog" in verify["run"]
    upload = next(step for step in candidate["steps"] if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload["with"]["name"] == "candidate-ci-junit" and upload["with"]["path"] == "ci-junit/"
    assert candidate["steps"].index(select) < candidate["steps"].index(download) < candidate["steps"].index(verify) < candidate["steps"].index(upload)
    assert all(not step.get("if") and not step.get("continue-on-error") for step in (select, download, verify, upload))
    assert candidate["outputs"]["run-url"] == "${{ steps.candidate-ci.outputs.run-url }}"
    evidence = jobs["release-evidence"]
    archived = next(step for step in evidence["steps"] if step.get("with", {}).get("name") == "candidate-ci-junit")
    assert archived["with"]["path"] == "ci-junit/"
    generate = next(step for step in evidence["steps"] if "tools.release_evidence" in step.get("run", ""))
    assert '--ci-junit-dir ci-junit --ci-run-url "$CI_RUN_URL"' in generate["run"]
    assert "--g4-matrix-dir junit" in generate["run"]
    assert all(f"junit/g{gate}.xml" not in generate["run"] for gate in range(3))
    package = next(step for step in jobs["build"]["steps"] if "--junitxml=junit/g4.xml" in step.get("run", ""))
    assert "--ignore=tests/communication/package/test_rel_matrix.py" in package["run"]
    assert generate["env"]["CI_RUN_URL"] == "${{ needs.candidate-ci.outputs.run-url }}"
    assert evidence["steps"].index(archived) < evidence["steps"].index(generate)


def test_release_verify_and_source_version_work_without_packages_or_git(monkeypatch):
    jobs = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
    verify = jobs["verify"]["steps"]
    checkout = next(step for step in verify if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"].get("fetch-depth", 1) == 1
    assert [step["run"] for step in verify if "run" in step] == ["python -m tools.traceability"]
    build_commands = [step["run"] for step in jobs["build"]["steps"] if "run" in step]
    version_step = next(i for i, run in enumerate(build_commands) if "source_version()" in run)
    assert version_step < next(i for i, run in enumerate(build_commands) if "pip install" in run)

    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("GIT_DIR", str(ROOT / "peerhub/_version.py"))
    for args in (["-m", "tools.traceability"], ["-c", "from tools.release_evidence import source_version; print(source_version())"]):
        result = subprocess.run([sys.executable, "-E", "-S", *args], cwd=ROOT, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and result.stdout.strip(), result.stderr


def test_release_matrix_runs_the_whole_excluded_file_against_the_built_dist():
    jobs = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
    matrix = jobs["matrix"]
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    assert matrix["strategy"]["matrix"] == ci["full-matrix"]["strategy"]["matrix"]
    test_file = "tests/communication/package/test_rel_matrix.py"
    run = next(step for step in matrix["steps"] if "-m pytest" in step.get("run", ""))
    report = '"junit/g4-matrix-${{ matrix.os }}-py${{ matrix.python-version }}.xml"'
    assert run["run"] == f"python -u -m pytest -c pyproject.toml -q --durations=25 --junitxml={report} {test_file}"
    assert run["env"]["PEERHUB_DIST_DIR"] == "${{ github.workspace }}/dist"
    assert not run.get("if") and not run.get("continue-on-error")
    stamp = next(step for step in matrix["steps"] if "--stamp-junit" in step.get("run", ""))
    assert stamp["run"] == f'python -m tools.release_evidence --stamp-junit {report} --gate G4 --commit "$(git rev-parse HEAD)" --dist dist'
    download = next(step for step in matrix["steps"] if step.get("with", {}).get("name") == "dist")
    assert download["uses"].startswith("actions/download-artifact@") and download["with"]["path"] == "dist/"
    assert matrix["needs"] == ["build"]
    assert matrix["steps"].index(download) < matrix["steps"].index(run) < matrix["steps"].index(stamp)


def test_ci_dispatch_stamps_and_uploads_source_reports_for_every_candidate_cell():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    matrix = wf["jobs"]["full-matrix"]
    assert matrix["name"] == "full-matrix (${{ matrix.os }}, ${{ matrix.python-version }})"
    steps = matrix["steps"]
    name = "g2-rc-matrix-${{ matrix.os }}-py${{ matrix.python-version }}"
    report = f"junit/{name}.xml"
    suite = next(step for step in steps if "pytest -c pyproject.toml -q" in step.get("run", ""))
    assert "--durations=25" in suite["run"].split()
    assert f'--junitxml="{report}"' in suite["run"]
    stamp = next(step for step in steps if "--stamp-junit" in step.get("run", ""))
    candidate = "needs.plan.outputs.candidate == 'true'"
    assert stamp["if"] == candidate
    assert f'--stamp-junit "{report}" --gate G2 --commit "$(git rev-parse HEAD)"' in stamp["run"]
    upload = next(step for step in steps if step.get("with", {}).get("name") == f"junit-legacy-{name}")
    assert upload["if"] == candidate
    assert upload["with"]["path"] == report
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["overwrite"] is True
    timing = next(step for step in steps if step.get("run") == SERIAL_TIMING_RUN)
    weekly = next(step for step in steps if step.get("with", {}).get("name", "").startswith("junit-monitor-timing-"))
    assert weekly["if"] == "github.event_name == 'schedule' && steps.monitor-timing.outcome == 'success'"
    assert weekly["with"]["path"] == report
    assert steps.index(suite) < steps.index(timing) < steps.index(stamp) < steps.index(upload)


@pytest.mark.parametrize("workflow, job, report", [
    ("ci.yml", "windows-platform", "junit/windows-full.xml"),
    ("ci.yml", "full-matrix", '"junit/g2-rc-matrix-${{ matrix.os }}-py${{ matrix.python-version }}.xml"'),
])
def test_monitor_timing_junit_is_merged_before_stamping_or_upload_on_failure(workflow, job, report):
    wf = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = wf["jobs"][job]["steps"]
    parallel = next(i for i, step in enumerate(steps) if f"--junitxml={report}" in step.get("run", ""))
    serial = steps[parallel + 1]
    assert serial["id"] == "monitor-timing"
    assert serial["run"] == SERIAL_TIMING_RUN
    assert not serial.get("continue-on-error")
    merge = steps[parallel + 2]
    assert merge["run"] == f"python -m tools.ci_platform merge-junit {report} {SERIAL_TIMING_REPORT}"
    assert merge["if"] == (
        "${{ !cancelled() && (steps.monitor-timing.outcome == 'success' || steps.monitor-timing.outcome == 'failure') }}"
    )
    evidence_steps = [
        i for i, step in enumerate(steps)
        if f"--stamp-junit {report}" in step.get("run", "")
        or step.get("with", {}).get("path") in (report.strip('"'), "junit/windows-*.xml")
    ]
    assert evidence_steps and min(evidence_steps) > parallel + 2


def test_merge_junit_preserves_serial_failure_and_suite_counts():
    parallel = ET.fromstring(
        '<testsuites><testsuite name="pytest" tests="1" failures="0">'
        '<testcase classname="monitor" name="test_work_bound"/></testsuite></testsuites>'
    )
    serial = ET.fromstring(
        '<testsuites><testsuite name="monitor-timing" tests="2" failures="1">'
        '<testcase classname="monitor" name="test_p95"><failure>260 ms</failure></testcase>'
        '<testcase classname="monitor" name="test_activity_wall_clock"/></testsuite></testsuites>'
    )
    ci_platform.merge_junit(parallel, serial)
    structural, timing = parallel.findall("testsuite")
    assert structural.get("tests") == "1" and structural.get("failures") == "0"
    assert timing.get("tests") == "2" and timing.get("failures") == "1"
    assert timing.findtext("testcase[@name='test_p95']/failure") == "260 ms"
    with pytest.raises(ValueError, match="already reported"):
        ci_platform.merge_junit(parallel, serial)


@pytest.mark.parametrize("worker, ci", [(True, True), (False, True), (True, False)])
def test_monitor_timing_cases_deferred_only_in_ci_workers(monkeypatch, worker, ci):
    monkeypatch.delenv("PEERHUB_SHARD_INDEX", raising=False)
    monkeypatch.delenv("PEERHUB_CI_EXCLUDE_SERIAL_TIMING", raising=False)
    if ci:
        monkeypatch.setenv("PEERHUB_CI_SERIAL_TIMING", "1")
    else:
        monkeypatch.delenv("PEERHUB_CI_SERIAL_TIMING", raising=False)
    deselected = []
    collected = SimpleNamespace(config=SimpleNamespace(
        hook=SimpleNamespace(pytest_deselected=lambda *, items: deselected.extend(items)),
    ))
    if worker:
        collected.config.workerinput = {}

    class Case:
        def __init__(self, test):
            self.markers = {marker.name: marker for marker in getattr(test, "pytestmark", ())}

        def get_closest_marker(self, name):
            return self.markers.get(name)

    structural = [
        Case(test_diag_monitor_read_model.test_monitor_frame_scale_smoke_v1_bounded_queries_indexes),
        Case(test_monitor_activity.test_scale_one_scope_with_a_long_delivery_history),
    ]
    timing = [
        Case(test_diag_monitor_read_model.test_monitor_frame_scale_p95),
        Case(test_monitor_activity.test_activity_long_delivery_history_wall_clock),
    ]
    items = structural + timing
    pytest_collection_modifyitems(collected, items)
    assert items == (structural if worker and ci else structural + timing)
    assert deselected == (timing if worker and ci else [])

    if ci and not worker:
        monkeypatch.setenv("PEERHUB_SHARD_INDEX", "1")
        sharded_deselected = []
        sharded_session = SimpleNamespace(config=SimpleNamespace(
            hook=SimpleNamespace(pytest_deselected=lambda *, items: sharded_deselected.extend(items)),
        ))
        sharded_items = structural + timing
        pytest_collection_modifyitems(sharded_session, sharded_items)
        assert sharded_items == structural
        assert sharded_deselected == timing


def test_light_pr_checks_freeze_and_exact_head(monkeypatch):
    import json

    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    plan_job = wf["jobs"]["plan"]
    route = next(step for step in plan_job["steps"] if step.get("id") == "route")
    assert route["env"]["EVENT_HEAD"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert "PEERHUB_RELEASE_FREEZE" in route["env"]
    assert plan_job["outputs"]["release_pr_light"] == "${{ steps.route.outputs.release_pr_light }}"

    for job_name in ("compatibility-smoke", "pytest-oracle-compat", "ci-pass"):
        checkout = next(s for s in wf["jobs"][job_name]["steps"] if s.get("uses", "").startswith("actions/checkout@"))
        ref_expr = checkout["with"]["ref"]
        assert "needs.plan.outputs.release_pr_light == 'true'" in ref_expr
        assert "github.event.pull_request.head.sha" in ref_expr
        assert "github.sha" in ref_expr

    base_sha = "1" * 40
    head_sha = "2" * 40
    freeze = json.dumps({
        "head": head_sha,
        "integration_base": base_sha,
        "version": "0.30.5",
        "written_at": "2026-12-03T00:00:00Z",
    })
    monkeypatch.setattr(
        ci_platform,
        "git_output",
        lambda _r, *args: '__version__ = "0.30.5"\n' if args[-1].startswith(head_sha) else '__version__ = "0.30.4"\n',
    )
    # Match of head, base, and version alone grants nothing when protected_equal is False.
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: False)
    res_ineligible = ci_platform.plan(
        "pull_request", "refs/pull/1/merge", base_sha, head_sha, False,
        repo=ROOT, base_ref="main", freeze_raw=freeze,
    )
    assert res_ineligible["release_pr_light"] == "false"
    assert res_ineligible["windows_suite"] == "full"

    # When protected_equal is True and freeze matches, light PR route is selected.
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: True)
    res_light = ci_platform.plan(
        "pull_request", "refs/pull/1/merge", base_sha, head_sha, False,
        repo=ROOT, base_ref="main", freeze_raw=freeze,
    )
    assert res_light["release_pr_light"] == "true"
    assert res_light["windows_suite"] == "skip"
    assert res_light["full_matrix"] == "false"

    # Stale freeze (mismatched head) keeps ordinary routing.
    stale_freeze = json.dumps({
        "head": "3" * 40,
        "integration_base": base_sha,
        "version": "0.30.5",
        "written_at": "2026-12-03T00:00:00Z",
    })
    res_stale = ci_platform.plan(
        "pull_request", "refs/pull/1/merge", base_sha, head_sha, False,
        repo=ROOT, base_ref="main", freeze_raw=stale_freeze,
    )
    assert res_stale["release_pr_light"] == "false"


def test_push_reuse_checks_sha_and_outcome(monkeypatch):
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    plan_job = wf["jobs"]["plan"]
    assert plan_job["permissions"]["actions"] == "read"
    assert plan_job["timeout-minutes"] == 5
    assert plan_job["outputs"]["reuse"] == "${{ steps.route.outputs.reuse }}"
    assert plan_job["outputs"]["reuse_run_id"] == "${{ steps.route.outputs.reuse_run_id }}"
    assert plan_job["outputs"]["reuse_run_attempt"] == "${{ steps.route.outputs.reuse_run_attempt }}"

    reuse_job = wf["jobs"]["candidate-reuse"]
    assert "needs.plan.outputs.reuse == 'true'" in reuse_job["if"]
    dl = next(s for s in reuse_job["steps"] if s.get("uses", "").startswith("actions/download-artifact@"))
    assert dl["with"]["run-id"] == "${{ needs.plan.outputs.reuse_run_id }}"
    verify_step = next(s for s in reuse_job["steps"] if "verify-reuse" in s.get("run", ""))
    assert "reuse_run_id" in verify_step["run"] and "reuse_run_attempt" in verify_step["run"]

    base_sha = "1" * 40
    head_sha = "2" * 40
    monkeypatch.setattr(
        ci_platform,
        "git_output",
        lambda _r, *args: '__version__ = "0.30.5"\n' if args[-1].startswith(head_sha) else '__version__ = "0.30.4"\n',
    )
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: True)
    monkeypatch.setattr(
        ci_platform,
        "_find_reusable_candidate",
        lambda _repo_slug, h, root: {"head": h, "run_id": 777, "attempt": 2, "path": "pre_merge", "reports": {}},
    )
    res = ci_platform.plan("push", "refs/heads/main", base_sha, head_sha, False, repo=ROOT, repo_slug="o/r")
    assert res["reuse"] == "true"
    assert res["reuse_run_id"] == "777"
    assert res["reuse_run_attempt"] == "2"
    assert res["windows_suite"] == "skip"
    assert res["full_matrix"] == "false"

    # Wrong SHA from candidate lookup falls back to candidate matrix.
    monkeypatch.setattr(
        ci_platform,
        "_find_reusable_candidate",
        lambda _repo_slug, _h, root: {"head": "9" * 40, "run_id": 777, "attempt": 1, "path": "pre_merge", "reports": {}},
    )
    res_wrong = ci_platform.plan("push", "refs/heads/main", base_sha, head_sha, False, repo=ROOT, repo_slug="o/r")
    assert res_wrong["reuse"] == "false"
    assert res_wrong["candidate"] == "true"

    # Only a successful candidate-reuse verification may turn ci-pass green.
    ci_platform.verify_ci_results("push", False, "skip", {"candidate-reuse": "success"}, reuse=True)
    with pytest.raises(ValueError, match="candidate-reuse"):
        ci_platform.verify_ci_results("push", False, "skip", {"candidate-reuse": "failure"}, reuse=True)


def test_push_record_is_run_bound(tmp_path):
    import json

    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    plan_steps = wf["jobs"]["plan"]["steps"]
    rec_step = next(s for s in plan_steps if "write-push-record" in s.get("run", ""))
    assert "github.event_name == 'push'" in rec_step["if"]
    assert "refs/heads/main" in rec_step["if"]
    upload = next(
        s for s in plan_steps
        if s.get("uses", "").startswith("actions/upload-artifact@") and "push-record" in s.get("with", {}).get("name", "")
    )
    assert upload["if"] == rec_step["if"]
    assert "github.run_id" in upload["with"]["name"]
    assert "github.run_attempt" in upload["with"]["name"]

    out = tmp_path / "push-record.json"
    ci_platform.write_push_record(
        out,
        repository="greatgc-flow/peerhub",
        ref="refs/heads/main",
        before="1" * 40,
        after="2" * 40,
        run_id="12345",
        attempt="2",
    )
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data == {
        "repository": "greatgc-flow/peerhub",
        "ref": "refs/heads/main",
        "before": "1" * 40,
        "after": "2" * 40,
        "run_id": 12345,
        "attempt": 2,
    }


def test_push_record_names_the_reused_source(tmp_path):
    """release_flow adopts exactly the run and attempt the main push verified (R-ci-candidate-reuse)."""
    import json

    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    rec_step = next(s for s in wf["jobs"]["plan"]["steps"] if "write-push-record" in s.get("run", ""))
    assert rec_step["env"]["REUSE_RUN_ID"] == "${{ steps.route.outputs.reuse_run_id }}"
    assert rec_step["env"]["REUSE_RUN_ATTEMPT"] == "${{ steps.route.outputs.reuse_run_attempt }}"
    assert '--reuse-run-id "$REUSE_RUN_ID" --reuse-run-attempt "$REUSE_RUN_ATTEMPT"' in rec_step["run"]
    out = tmp_path / "push-record.json"
    common = dict(repository="o/r", ref="refs/heads/main", before="1" * 40, after="2" * 40, run_id="9", attempt="1")
    ci_platform.write_push_record(out, **common, reuse_run_id="77", reuse_run_attempt="3")
    data = json.loads(out.read_text(encoding="utf-8"))
    assert (data["reuse_run_id"], data["reuse_run_attempt"]) == (77, 3)
    ci_platform.write_push_record(out, **common)
    assert "reuse_run_id" not in json.loads(out.read_text(encoding="utf-8"))
    with pytest.raises(ValueError):
        ci_platform.write_push_record(out, **common, reuse_run_id="77", reuse_run_attempt="")


def test_candidate_keeps_inventory_and_legacy_cut():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    # uv install used in sharded candidate jobs and inventory job
    inv = jobs["candidate-inventory"]
    assert any("uv" in s.get("run", "") or "setup-uv" in s.get("uses", "") for s in inv["steps"])
    inv_runs = "\n".join(s.get("run", "") for s in inv["steps"])
    assert "pyright" in inv_runs
    assert "verify-marker-inventory" in inv_runs
    assert "-m platform_sensitive" in inv_runs
    assert "verify-junit" in inv_runs

    # Legacy full-matrix gated on 0.30.5 and uses distinct artifact name.
    legacy = jobs["full-matrix"]
    assert "legacy_matrix" in legacy["if"]
    legacy_upload = next(
        s for s in legacy["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@") and "legacy" in s.get("with", {}).get("name", "")
    )
    assert legacy_upload["with"]["name"] == "junit-legacy-g2-rc-matrix-${{ matrix.os }}-py${{ matrix.python-version }}"

    # Only candidate-merge publishes junit-g2-rc-matrix-*.
    merge = jobs["candidate-merge"]
    merge_upload = next(
        s for s in merge["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert merge_upload["with"]["name"] == "junit-g2-rc-matrix-${{ matrix.os }}-py${{ matrix.python-version }}"

    # Verify artifact names across all jobs are unique.
    artifact_names = [
        s["with"]["name"]
        for job in jobs.values()
        for s in job.get("steps", [])
        if s.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert len(artifact_names) == len(set(artifact_names))

    # Missing legacy cell fails ci-pass verification when legacy_matrix is true.
    with pytest.raises(ValueError, match="full-matrix"):
        ci_platform.verify_ci_results(
            "push",
            True,
            "skip",
            {
                "candidate-shard": "success",
                "candidate-serial": "success",
                "candidate-merge": "success",
                "candidate-inventory": "success",
                "pytest-oracle-compat": "success",
                "full-matrix": "skipped",
            },
            sharded=True,
            legacy_matrix=True,
        )


def test_doc_tests_includes_helper_reader(monkeypatch):
    sources = {
        ROOT / "tests/test_via_helper.py": "from tests.helper_pkg import doc_reader\n",
        ROOT / "tests/helper_pkg/doc_reader.py": 'path = root / "docs" / "guide.md"\n',
        ROOT / "tests/test_unrelated.py": "import os\n",
        ROOT / "tests/test_unresolved.py": "from tests import missing_helper\n",
    }
    monkeypatch.setattr(Path, "rglob", lambda *args: iter(sources))
    monkeypatch.setattr(Path, "read_text", lambda path, **kwargs: sources[path])
    selected = ci_platform.doc_tests(ROOT)
    assert "tests/test_via_helper.py" in selected
    assert "tests/test_unresolved.py" in selected
    assert "tests/test_unrelated.py" not in selected


def test_docs_step_uses_pytest_args_file():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = wf["jobs"]["windows-platform"]["steps"]
    docs = next(s for s in steps if "tools.ci_platform doc-tests" in s.get("run", ""))
    assert "--out" in docs["run"]
    assert "@docTests" not in docs["run"]
    assert '"@' in docs["run"] or "'@" in docs["run"]


def test_reuse_selection_uses_shard_plan_jobs(monkeypatch):
    import json

    base_sha = "1" * 40
    head_sha = "2" * 40
    repo_slug = "greatgc-flow/peerhub"
    plan_data = json.loads((ROOT / "ci/release-shard-plan.json").read_text(encoding="utf-8"))
    shard_jobs = [str(plan_data["inventory"]), str(plan_data["aggregate"])]
    for cell in plan_data["cells"]:
        shard_jobs.extend(str(j) for j in cell.get("shards", []))
        shard_jobs.extend(str(j) for j in cell.get("serial", []))
        if cell.get("merge"):
            shard_jobs.append(str(cell["merge"]))

    monkeypatch.setattr(
        ci_platform,
        "git_output",
        lambda _r, *args: '__version__ = "0.30.6"\n' if args[-1].startswith(head_sha) else '__version__ = "0.30.5"\n',
    )
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: True)

    runs_endpoint = f"repos/{repo_slug}/actions/workflows/ci.yml/runs?head_sha={head_sha}"
    jobs_endpoint = f"repos/{repo_slug}/actions/runs/888/attempts/1/jobs"
    api_rows = {
        runs_endpoint: [{
            "id": 888,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
            "head_sha": head_sha,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "repository": {"full_name": repo_slug},
            "head_repository": {"full_name": repo_slug},
        }],
        jobs_endpoint: [
            {"name": name, "run_id": 888, "head_sha": head_sha, "status": "completed", "conclusion": "success"}
            for name in shard_jobs
        ],
    }
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: api_rows[endpoint])

    # A candidate run with all shard jobs (and no legacy full-matrix job) is selectable.
    res = ci_platform.plan("push", "refs/heads/main", base_sha, head_sha, False, repo=ROOT, repo_slug=repo_slug)
    assert res["reuse"] == "true"
    assert res["reuse_run_id"] == "888"
    assert res["reuse_run_attempt"] == "1"

    # A run missing one shard is not selectable.
    api_rows[jobs_endpoint] = [
        job for job in api_rows[jobs_endpoint] if job["name"] != "candidate-shard (windows-latest, 3.15, 8)"
    ]
    res_missing = ci_platform.plan("push", "refs/heads/main", base_sha, head_sha, False, repo=ROOT, repo_slug=repo_slug)
    assert res_missing["reuse"] == "false"
    assert res_missing["reuse_run_id"] == ""
    assert res_missing["candidate"] == "true"


def test_plan_runs_from_base_on_pull_request():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    route = next(s for s in wf["jobs"]["plan"]["steps"] if s.get("id") == "route")
    run_script = route["run"]
    assert "pull_request" in run_script
    assert "git worktree add --detach" in run_script
    assert "$BASE_SHA" in run_script
    assert "PYTHONPATH=" in run_script


def test_api_jobs_have_token():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    route = next(s for s in wf["jobs"]["plan"]["steps"] if s.get("id") == "route")
    assert route["env"]["GH_TOKEN"] == "${{ github.token }}"
    verify_reuse = next(s for s in wf["jobs"]["candidate-reuse"]["steps"] if "verify-reuse" in s.get("run", ""))
    assert verify_reuse["env"]["GH_TOKEN"] == "${{ github.token }}"

    publish_wf = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    dl_uses = {
        step["uses"]
        for workflow in (wf, publish_wf)
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/download-artifact@")
    }
    assert dl_uses == {"actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"}


def test_reuse_rejects_unstamped_partial_or_failing_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from tools import release_evidence

    commit = "2" * 40
    base = "1" * 40
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: True)
    monkeypatch.setattr(
        ci_platform,
        "_find_reusable_candidate",
        lambda _repo, _h, root: {"head": commit, "run_id": 777, "attempt": 2, "path": "pre_merge", "reports": {}},
    )
    monkeypatch.setattr(ci_platform, "_verify_frozen_candidate", lambda _r, _c, integration_base: None)
    monkeypatch.setattr(
        ci_platform,
        "_effective_merge_attempts",
        lambda *_a, **_k: {"windows-latest-py3.14": "2", "windows-latest-py3.15": "2"},
    )
    monkeypatch.setattr(release_evidence, "candidate_ci_errors", lambda *_a, **_k: [])

    def write_report(cell: str, *, include_candidate_rev: bool = True, run_id: str = "777",
                     attempt: str = "2", shard_cell: str | None = None, failed: bool = False) -> None:
        name = f"g2-rc-matrix-{cell}"
        path = tmp_path / f"junit-{name}" / f"{name}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", {"name": "pytest", "tests": "1", "failures": "1" if failed else "0"})
        props = ET.SubElement(suite, "properties")
        pairs = [
            ("shard.commit", commit),
            ("shard.run_id", run_id),
            ("shard.attempt", attempt),
            ("shard.cell", shard_cell or cell),
        ]
        if include_candidate_rev:
            pairs.append(("candidate.source_revision", commit))
        for k, v in pairs:
            ET.SubElement(props, "property", {"name": k, "value": v})
        tc = ET.SubElement(suite, "testcase", {"classname": "tests.mod", "name": "test_ok"})
        if failed:
            ET.SubElement(tc, "failure", {"message": "boom"})
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    # Partial (only 3.14, missing 3.15).
    write_report("windows-latest-py3.14")
    with pytest.raises(ValueError):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Unstamped candidate.source_revision.
    write_report("windows-latest-py3.15", include_candidate_rev=False)
    with pytest.raises(ValueError, match="source_revision"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Wrong attempt.
    write_report("windows-latest-py3.15", attempt="1")
    with pytest.raises(ValueError, match="attempt"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Failing test.
    write_report("windows-latest-py3.15", failed=True)
    with pytest.raises(ValueError, match="fail|error"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Valid both cells, but candidate_ci_errors reports an error.
    write_report("windows-latest-py3.15")
    monkeypatch.setattr(release_evidence, "candidate_ci_errors", lambda *_a, **_k: ["blocking source test X is missing"])
    with pytest.raises(ValueError, match="blocking source test X"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Valid both cells and no candidate_ci_errors passes.
    monkeypatch.setattr(release_evidence, "candidate_ci_errors", lambda *_a, **_k: [])
    ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)


def test_plan_supports_a_bootstrap_base_planner():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    route = next(s for s in wf["jobs"]["plan"]["steps"] if s.get("id") == "route")
    run_script = route["run"]
    assert "tools/ci_shard_plugin.py" in run_script
    assert "release_pr_light=false" in run_script
    assert "reuse=false" in run_script
    assert "reuse_run_id=" in run_script
    assert "reuse_run_attempt=" in run_script


def test_candidate_pytest_invocations_pin_pyproject_config(monkeypatch: pytest.MonkeyPatch):
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    for job_name in ("candidate-shard", "candidate-serial", "candidate-inventory"):
        pytest_steps = [s for s in wf["jobs"][job_name]["steps"] if "pytest" in s.get("run", "")]
        assert pytest_steps, job_name
        for step in pytest_steps:
            assert "-c pyproject.toml" in step["run"], (job_name, step["run"])

    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="tests/communication/test_a.py::test_ok\n", stderr="")

    monkeypatch.setattr(ci_platform.subprocess, "run", fake_run)
    ci_platform.collect_node_ids(ROOT)
    assert seen_cmds[-1][:5] == [sys.executable, "-m", "pytest", "-c", "pyproject.toml"]

    inv = ROOT / "ci/platform_sensitive_tests.txt"
    monkeypatch.setattr(
        ci_platform.subprocess,
        "run",
        lambda cmd, **_kwargs: (seen_cmds.append(list(cmd)) or SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                line.strip().replace(".", "/") + ".py::test_x"
                for line in inv.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ) + "\n",
            stderr="",
        )),
    )
    ci_platform.verify_marker_inventory(inv, repo=ROOT)
    assert seen_cmds[-1][:5] == [sys.executable, "-m", "pytest", "-c", "pyproject.toml"]


def test_reuse_accepts_reports_from_effective_merge_attempts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import json
    from tools import release_evidence

    commit = "2" * 40
    base = "1" * 40
    repo_slug = "greatgc-flow/peerhub"
    plan_data = json.loads((ROOT / "ci/release-shard-plan.json").read_text(encoding="utf-8"))
    all_jobs: list[str] = [str(plan_data["inventory"]), str(plan_data["aggregate"])]
    for cell in plan_data["cells"]:
        all_jobs.extend(str(j) for j in cell.get("shards", []))
        all_jobs.extend(str(j) for j in cell.get("serial", []))
        if cell.get("merge"):
            all_jobs.append(str(cell["merge"]))

    attempt1_jobs = [
        {
            "name": name,
            "run_id": 777,
            "head_sha": commit,
            "status": "completed",
            "conclusion": "failure" if name == "candidate-merge (windows-latest, 3.15)" else "success",
        }
        for name in all_jobs
    ]
    attempt2_jobs = [
        {"name": "candidate-merge (windows-latest, 3.15)", "run_id": 777, "head_sha": commit, "status": "completed", "conclusion": "success"},
    ]
    api_rows = {
        f"repos/{repo_slug}/actions/runs/777/attempts/1/jobs": attempt1_jobs,
        f"repos/{repo_slug}/actions/runs/777/attempts/2/jobs": attempt2_jobs,
    }
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: api_rows[endpoint])
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: True)
    monkeypatch.setattr(
        ci_platform,
        "_find_reusable_candidate",
        lambda _repo, _h, root: {"head": commit, "run_id": 777, "attempt": 2, "path": "pre_merge", "reports": {}},
    )
    monkeypatch.setattr(ci_platform, "_verify_frozen_candidate", lambda _r, _c, integration_base: None)
    monkeypatch.setattr(ci_platform, "_head_version", lambda _h, repo: "0.30.6")
    monkeypatch.setattr(release_evidence, "candidate_ci_errors", lambda *_a, **_k: [])

    for cell, eff_attempt in (("windows-latest-py3.14", "1"), ("windows-latest-py3.15", "2")):
        name = f"g2-rc-matrix-{cell}"
        path = tmp_path / f"junit-{name}" / f"{name}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", {"name": "pytest", "tests": "1", "failures": "0"})
        props = ET.SubElement(suite, "properties")
        for k, v in (
            ("candidate.source_revision", commit),
            ("shard.commit", commit),
            ("shard.run_id", "777"),
            ("shard.attempt", eff_attempt),
            ("shard.cell", cell),
        ):
            ET.SubElement(props, "property", {"name": k, "value": v})
        ET.SubElement(suite, "testcase", {"classname": "tests.mod", "name": "test_ok"})
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    ci_platform.verify_reuse(repo=repo_slug, commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

