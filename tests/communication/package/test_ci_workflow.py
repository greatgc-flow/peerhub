"""CI routing and sharding contracts and Windows inventory guard."""
from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.communication.diag import test_diag_monitor_read_model, test_monitor_activity
from tests.communication.harness.pkg_env import add_required_release_cases
from tests.conftest import pytest_collection_modifyitems
from tools import ci_platform, release_ci, release_flow, release_receipt
from tools.release_evidence import VERSION_FILE

pytestmark = [pytest.mark.package, pytest.mark.ci]
ROOT = Path(__file__).resolve().parents[3]
SERIAL_TIMING_REPORT = "junit/monitor-timing.xml"
SERIAL_TIMING_RUN = (
    f"python -u -m tools.ci_local test -- python -u -m pytest -c pyproject.toml -q -m serial_timing --junitxml={SERIAL_TIMING_REPORT} "
    "-o junit_suite_name=monitor-timing"
)


def test_candidate_shard_matrix_matches_plan_cells():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    matrix = jobs["candidate-shard"]["strategy"]["matrix"]
    plan = ci_platform.load_shard_plan(ROOT / release_ci.SHARD_PLAN_REL)
    assert [(cell["os"], cell["python"]) for cell in plan["cells"]] == [
        (os_name, version) for os_name in matrix["os"] for version in matrix["python-version"]
    ]


def test_workflow_shard_topology_rejects_over_limit_plan(monkeypatch, capsys):
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    step = next(step for step in jobs["plan"]["steps"] if step.get("id") == "shards")
    _, script = step["run"].split("\n", 1)
    path = Path(step["env"]["SHARD_PLAN"])
    plan = ci_platform.load_shard_plan(ROOT / path)
    plan["shard_count"] = release_ci.GITHUB_MATRIX_JOB_LIMIT // len(plan["cells"]) + 1
    monkeypatch.setattr(Path, "read_text", lambda *_args, **_kwargs: json.dumps(plan))
    monkeypatch.setattr(sys, "argv", ["-", str(path)])
    monkeypatch.setattr(sys, "path", sys.path.copy())

    with pytest.raises(ValueError, match="exceeds GitHub's 256-job matrix limit"):
        exec(script.removesuffix("PY\n"), {})
    assert capsys.readouterr().out == ""


def test_full_pr_requires_shard_union_and_retires_superseded_jobs():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    assert {"full-matrix", "windows-platform"}.isdisjoint(jobs)
    for job in ("candidate-shard", "candidate-serial", "candidate-inventory", "candidate-merge"):
        assert "needs.plan.outputs.windows_suite == 'full'" in jobs[job]["if"]
        assert job in jobs["ci-pass"]["needs"]
    assert jobs["candidate-merge"]["name"] == (
        "${{ (needs.plan.outputs.candidate == 'true' || github.event_name == 'push') && 'candidate-merge' || 'windows-merge' }} "
        "(${{ matrix.os }}, ${{ matrix.python-version }})"
    )
    verify = next(step for step in jobs["candidate-merge"]["steps"] if step.get("name") == "Verify shard union and merge JUnit")
    assert "if" not in verify
    assert "verify-and-merge-shards" in verify["run"]
    assert verify["env"]["EVENT_HEAD"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert '--job-head "$EVENT_HEAD"' in verify["run"]
    assert jobs["candidate-shard"]["steps"][0]["with"]["ref"] == "${{ github.sha }}"
    assert jobs["candidate-merge"]["steps"][0]["with"]["ref"] == "${{ github.sha }}"


def test_pr_tree_receipt_checkout_has_merge_parents():
    """write-pr-tree-receipt reads HEAD^1 and HEAD^2, which a depth-1 checkout lacks."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    for job in jobs.values():
        steps = job.get("steps", [])
        if any("write-pr-tree-receipt" in str(step.get("run", "")) for step in steps):
            checkout = next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@"))
            depth = checkout.get("with", {}).get("fetch-depth", 1)
            assert depth == 0 or depth >= 2


@pytest.mark.parametrize(("nodes", "error"), [
    (["test_a"], "missing="),
    (["test_a", "test_a", "test_b"], "duplicate testcase node ID"),
])
def test_pr_shard_union_rejects_missing_and_duplicate_nodes(monkeypatch, capsys, nodes, error):
    merge_sha, pr_head = "a" * 40, "b" * 40
    os_name, py = release_ci.CELLS[0]
    cell, run_id = f"{os_name}-py{py}", "42"
    suite = ET.Element("testsuite")
    properties = ET.SubElement(suite, "properties")
    for key, value in {"commit": merge_sha, "cell": cell, "run_id": run_id, "attempt": "1"}.items():
        ET.SubElement(properties, "property", name=f"shard.{key}", value=value)
    for name in nodes:
        case = ET.SubElement(suite, "testcase", name=name)
        ET.SubElement(ET.SubElement(case, "properties"), "property", name="node_id", value=f"tests/a.py::{name}")
    monkeypatch.setattr(ci_platform.ET, "parse", lambda _path: ET.ElementTree(suite))
    monkeypatch.setattr(ci_platform, "collect_node_ids", lambda *_a, **_kw: ["tests/a.py::test_a", "tests/a.py::test_b"])
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: [] if "/attempts/2/" in endpoint else [{
        "name": release_ci.shard_job_name(os_name, py, 1), "head_sha": pr_head,
        "run_id": int(run_id), "run_attempt": 1, "status": "completed", "conclusion": "success",
    }])
    assert ci_platform.main([
        "verify-and-merge-shards", "shard-1.xml", "--repo", "o/r", "--commit", merge_sha,
        "--job-head", pr_head, "--run-id", run_id, "--attempt", "2", "--cell", cell, "--out", "unused.xml",
    ]) == 1
    assert error in capsys.readouterr().err


def test_ci_has_fast_gates_smoke_and_weekly_candidate_matrix():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert set(jobs) == {
        "plan", "windows-docs", "compatibility-smoke", "pytest-oracle-compat",
        "candidate-reuse", "candidate-shard", "candidate-serial", "candidate-inventory",
        "candidate-merge", "ci-pass",
    }
    triggers = wf.get("on", wf.get(True, {}))
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    plan = jobs["plan"]
    route = next(step for step in plan["steps"] if step.get("id") == "route")
    assert route["env"]["DISPATCH_MATRIX"] == "${{ inputs.full_matrix || false }}"
    assert plan["outputs"]["full_matrix"] == "${{ steps.route.outputs.full_matrix }}"
    assert plan["outputs"]["windows_suite"] == "${{ steps.route.outputs.windows_suite }}"
    smoke = jobs["compatibility-smoke"]
    assert smoke["runs-on"] == "windows-latest"
    assert any(step.get("with", {}).get("python-version") == "3.15" for step in smoke["steps"])
    oracle = jobs["pytest-oracle-compat"]
    assert oracle["if"] == "needs.plan.outputs.reuse != 'true'" and oracle["runs-on"] == "windows-latest"
    assert oracle["strategy"]["matrix"] == {"pytest-version": ["8.4.2", "9.2.0"]}
    oracle_setup = next(step for step in oracle["steps"]
                        if step.get("uses", "").startswith("actions/setup-python@"))
    assert oracle_setup["with"]["python-version"] == "3.14"
    oracle_runs = "\n".join(step.get("run", "") for step in oracle["steps"])
    assert "pytest==" in oracle_runs and "test_rel005_oracle.py" in oracle_runs
    assert "always()" in jobs["ci-pass"]["if"]
    assert set(jobs["ci-pass"]["needs"]) == {
        "plan", "windows-docs", "compatibility-smoke", "pytest-oracle-compat",
        "candidate-reuse", "candidate-shard", "candidate-serial", "candidate-merge",
        "candidate-inventory",
    }
    aggregate_run = "\n".join(step.get("run", "") for step in jobs["ci-pass"]["steps"])
    aggregate_env = next(step["env"] for step in jobs["ci-pass"]["steps"] if step.get("name") == "Verify required CI lanes")
    assert "pytest-oracle-compat" in aggregate_run and "PYTEST_ORACLE_RESULT" in aggregate_env
    assert 'test "$PLAN_RESULT" = success' in aggregate_run and aggregate_env["PLAN_RESULT"] == "${{ needs.plan.result }}"
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8").lower()
    assert "-m live" not in text and "tools.live_gate" not in text


def test_ci_concurrency_isolates_release_heads_from_main_cancellation():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    version_guard = f"!contains(github.event.head_commit.modified, '{release_receipt.VERSION_FILE}')"
    prep_guard = f"!startsWith(github.event.head_commit.message, '{release_flow.PREPARE_TITLE_PREFIX}')"
    pr_branch = "github.event_name == 'pull_request' && format('pr-{0}', github.event.pull_request.number)"
    main_branch = (
        f"(github.event_name == 'push' && github.ref == 'refs/heads/main'"
        f" && {version_guard} && {prep_guard} && 'main-push')"
    )
    assert wf["concurrency"] == {
        "group": f"ci-${{{{ github.workflow }}}}-${{{{ {pr_branch} || {main_branch} || github.run_id }}}}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' || github.event_name == 'push' }}",
    }


def test_windows_suite_routes_prose_to_doc_tests_and_code_to_full_suite(monkeypatch):
    prose_paths = "README.md\0docs/design/monitor.md\0changelog.d/monitor.md\0"
    monkeypatch.setattr(ci_platform.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=prose_paths))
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
    job = workflow["jobs"]["windows-docs"]
    assert job["if"] == "needs.plan.outputs.windows_suite == 'docs'"
    steps = job["steps"]
    docs = next(step for step in steps if "tools.ci_platform doc-tests" in step.get("run", ""))
    assert "if" not in docs
    assert "python -u -m pytest" in docs["run"] and '"@junit/doc-tests.args"' in docs["run"]
    install = next(step for step in steps if step.get("name") == "Install dependencies")
    assert steps.index(install) < steps.index(docs)
    assert "pip install" in install["run"] and "if" not in install
    assert not docs.get("continue-on-error")


def test_docs_link_check_reports_broken_links_to_changed_anchors(monkeypatch, capsys):
    from tools import check_doc_links

    target = check_doc_links.ROOT / "docs" / "commands.md"
    source = check_doc_links.ROOT / "README.md"
    monkeypatch.setattr(check_doc_links, "content", lambda path: (
        "[broken](docs/commands.md#missing)\n[unrelated](missing.md)\n" if path == source else ""
    ))
    assert check_doc_links.main(changed={target}) == 1
    assert capsys.readouterr().out.splitlines() == [
        "README.md:1: docs/commands.md#missing", "1 broken relative links",
    ]
    monkeypatch.undo()
    assert "ask" in check_doc_links.anchors(target)  # the patched text must not stay cached for later tests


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


@pytest.mark.parametrize(("paths", "expected"), [
    ("CHANGELOG.md\0docs/design/cycle.md\0", "docs"),
    ("docs/design/renamed.md\0docs/lessons.md\0", "full"),
    ("docs/model-profiles/removed.md\0", "full"),
    ("docs/design/cycle.md\0peerhub/_version.py\0", "full"),
    ("", "full"),
])
def test_windows_suite_routes_main_pushes_by_the_integration_diff(monkeypatch, paths, expected):
    monkeypatch.setattr(ci_platform, "_green_main_push", lambda repo, commit: True)

    def diff(root, *args):
        assert args == ("diff", "--no-renames", "--name-only", "-z", "before", "after", "--")
        return paths

    monkeypatch.setattr(ci_platform, "git_output", diff)
    assert ci_platform.windows_suite("push", "before", "after", ref="refs/heads/main", repo=ROOT) == expected
    assert ci_platform.windows_suite("push", "before", "after", ref="refs/heads/feature", repo=ROOT) == "full"
    assert ci_platform.windows_suite("push", "0" * 40, "after", ref="refs/heads/main", repo=ROOT) == "full"
    assert ci_platform.windows_suite("schedule", "base", "head", repo=ROOT) == "full"
    assert ci_platform.windows_suite("pull_request", "", "head", repo=ROOT) == "full"


@pytest.mark.parametrize(("prior", "expected"), [
    ("green", "docs"),
    ("failed", "full"),
    ("pending", "full"),
    ("missing-run", "full"),
    ("missing-check", "full"),
    ("failed-check", "full"),
    ("wrong-job-sha", "full"),
    ("wrong-event", "full"),
    ("superseded", "full"),
    ("unavailable", "full"),
])
def test_prose_main_push_requires_green_ci_pass_for_before(monkeypatch, prior, expected):
    repo, before, after = "o/r", "a" * 40, "b" * 40
    run = dict(id=17, run_attempt=2, event="push", head_branch="main", head_sha=before,
               path=".github/workflows/ci.yml", status="completed", conclusion="success",
               repository={"full_name": repo}, head_repository={"full_name": repo})
    job = dict(name="ci-pass", run_id=17, run_attempt=2, head_sha=before,
               status="completed", conclusion="success")
    if prior == "failed":
        run["conclusion"] = "failure"
    if prior == "pending":
        run.update(status="in_progress", conclusion=None)
    if prior == "failed-check":
        job["conclusion"] = "failure"
    if prior == "wrong-job-sha":
        job["head_sha"] = after
    if prior == "wrong-event":
        run["event"] = "pull_request"

    def rows(endpoint, key):
        if key == "workflow_runs":
            assert f"head_sha={before}" in endpoint
            if prior == "unavailable":
                raise subprocess.CalledProcessError(1, "gh")
            if prior == "pending":
                return [dict(run, id=16, status="completed", conclusion="success"), run]
            return [] if prior == "missing-run" else [run]
        assert endpoint == "repos/o/r/actions/runs/17/attempts/2/jobs"
        return [] if prior == "missing-check" else [job]

    def no_reuse(*args, **kwargs):
        pytest.fail("prose push must use docs or run fresh full CI")

    monkeypatch.setattr(ci_platform, "changed_paths", lambda *args: {"CHANGELOG.md"})
    monkeypatch.setattr(ci_platform, "version_changed", lambda *args, **kwargs: False)
    monkeypatch.setattr(ci_platform, "_find_reusable_candidate", no_reuse)
    monkeypatch.setattr(release_ci, "find_pr_tree_binding", no_reuse)
    monkeypatch.setattr(release_ci, "github_rows", rows)
    monkeypatch.setattr(release_ci, "fetch_workflow_run",
                        lambda *args: dict(run, run_attempt=3) if prior == "superseded" else run)
    route = ci_platform.plan("push", ci_platform.MAIN_REF, before, after, False, repo=ROOT, repo_slug=repo,
                             tree_binding_out=SimpleNamespace())
    assert route["windows_suite"] == expected


@pytest.mark.parametrize("matched", [False, True])
def test_main_push_reuses_only_a_verified_integration_tree(monkeypatch, matched):
    before, head = "a" * 40, "b" * 40
    binding = {"before": before, "target": head} if matched else None
    saved = []
    monkeypatch.setattr(ci_platform, "_find_reusable_candidate", lambda *args, **kwargs: None)
    monkeypatch.setattr(ci_platform, "version_changed", lambda *args, **kwargs: False)
    monkeypatch.setattr(ci_platform, "changed_paths", lambda *args: {"peerhub/_version.py"})
    monkeypatch.setattr(ci_platform.release_ci, "find_pr_tree_binding", lambda *args, **kwargs: binding)
    route = ci_platform.plan("push", "refs/heads/main", before, head, False, repo=ROOT, repo_slug="o/r",
                             tree_binding_out=SimpleNamespace(write_bytes=saved.append))
    assert route["tree_reuse"] == str(matched).lower()
    assert route["windows_suite"] == ("skip" if matched else "full")
    if matched:
        assert json.loads(saved[0]) == binding
        quick = {"compatibility-smoke": "success", "pytest-oracle-compat": "success"}
        ci_platform.verify_ci_results("push", False, "skip", quick, tree_reuse=True)
        with pytest.raises(ValueError, match="pytest-oracle-compat"):
            ci_platform.verify_ci_results("push", False, "skip", {"compatibility-smoke": "success"}, tree_reuse=True)
    else:
        assert saved == []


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
    def git(root, *args):
        assert root == ROOT
        if args[0] == "diff":
            return "peerhub/_version.py\0"
        assert args[:2] == ("show", "--end-of-options")
        assert args[-1] in {f"head^{{commit}}:{VERSION_FILE}", f"base^{{commit}}:{VERSION_FILE}"}
        version = "1.2.4" if bump and args[-1].startswith("head^") else "1.2.3"
        return f'# {args[-1]}\n__version__ = "{version}"\n'

    monkeypatch.setattr(ci_platform, "git_output", git)
    ref = "refs/heads/main" if event != "pull_request" else "refs/pull/1/merge"
    res = ci_platform.plan(event, ref, "base", "head", dispatch, repo=ROOT)
    assert {k: res[k] for k in ("candidate", "full_matrix", "windows_suite")} == {
        "candidate": candidate, "full_matrix": matrix, "windows_suite": suite,
    }


def test_plan_uses_candidate_matrix_when_main_push_base_is_unavailable(monkeypatch):
    def git(_, *args):
        if args[-1].startswith("expired^"):
            raise subprocess.CalledProcessError(128, "git show")
        return '__version__ = "1.2.3"\n'

    monkeypatch.setattr(ci_platform, "git_output", git)
    res = ci_platform.plan("push", "refs/heads/main", "expired", "head", False, repo=ROOT)
    assert {k: res[k] for k in ("candidate", "full_matrix", "windows_suite")} == {
        "candidate": "true", "full_matrix": "true", "windows_suite": "skip",
    }


def test_version_lookup_requires_a_commit():
    assert not ci_platform.version_changed("HEAD", "HEAD", repo=ROOT)
    with pytest.raises(subprocess.CalledProcessError):
        ci_platform.version_changed("HEAD", "HEAD^{tree}", repo=ROOT)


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


def test_platform_marker_inventory_ignores_pytest_addopts(monkeypatch, tmp_path):
    inventory = tmp_path / "inventory.txt"
    inventory.write_text("test_example\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\nmarkers = ["platform_sensitive: platform marker"]\n', encoding="utf-8",
    )
    (tmp_path / "test_example.py").write_text(
        "import pytest\n\n@pytest.mark.platform_sensitive\ndef test_marked():\n    pass\n", encoding="utf-8",
    )
    monkeypatch.setenv("PYTEST_ADDOPTS", "-q")

    assert ci_platform.verify_marker_inventory(inventory, repo=tmp_path) == 1


def test_aggregate_ci_result_requires_expected_lanes_and_only_skips_for_full_matrix():
    shards = dict.fromkeys(("candidate-shard", "candidate-serial", "candidate-merge", "candidate-inventory"), "success")
    quick = {"compatibility-smoke": "success", "pytest-oracle-compat": "success"}
    ci_platform.verify_ci_results("pull_request", False, "full", quick | shards)
    ci_platform.verify_ci_results("push", False, "full", quick | shards)
    ci_platform.verify_ci_results("pull_request", False, "docs", quick | {"windows-docs": "success"})
    ci_platform.verify_ci_results("pull_request", False, "skip", quick, release_pr_light=True)
    for event in ("pull_request", "push"):
        with pytest.raises(ValueError, match="unexpected Windows skip"):
            ci_platform.verify_ci_results(event, False, "skip", quick)
    ci_platform.verify_ci_results("push", False, "docs", quick | {"windows-docs": "success"})
    with pytest.raises(ValueError, match="windows-docs"):
        ci_platform.verify_ci_results("push", False, "docs", quick | {"windows-docs": "failure"})
    for lane in quick | shards:
        for status in ("failure", "cancelled", "skipped"):
            with pytest.raises(ValueError, match=lane):
                ci_platform.verify_ci_results("pull_request", False, "full", quick | shards | {lane: status})
    with pytest.raises(ValueError, match="candidate-merge"):
        ci_platform.verify_ci_results("pull_request", False, "full", quick)
    matrix = shards | {"pytest-oracle-compat": "success"}
    ci_platform.verify_ci_results("schedule", True, "skip", matrix)
    ci_platform.verify_ci_results("workflow_dispatch", True, "skip", matrix)
    with pytest.raises(ValueError, match="pytest-oracle-compat"):
        ci_platform.verify_ci_results("schedule", True, "skip", matrix | {"pytest-oracle-compat": "failure"})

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


def test_oracle_compat_verifies_required_cases_from_its_report():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    runs = [step["run"] for step in wf["jobs"]["pytest-oracle-compat"]["steps"] if "run" in step]
    assert runs[-2].endswith("--junitxml=junit/rel005-oracle.xml")
    assert runs[-1] == "python -m tools.ci_platform verify-required-cases junit/rel005-oracle.xml"


def test_soak_pins_pyproject_config():
    wf = yaml.safe_load((ROOT / ".github/workflows/soak.yml").read_text(encoding="utf-8"))
    runs = [step.get("run", "") for job in wf["jobs"].values() for step in job["steps"]]
    pytest_runs = [run for run in runs if "-m pytest" in run]
    assert pytest_runs and all("-m pytest -c pyproject.toml" in run for run in pytest_runs)


def test_oracle_job_names_match_release_selection():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    job_id = "pytest-oracle-compat"
    oracle = jobs[job_id]
    assert set(oracle["strategy"]["matrix"]) == {"pytest-version"}
    versions = oracle["strategy"]["matrix"]["pytest-version"]
    assert "name" not in oracle  # Actions uses the job ID and matrix values for the API names.
    assert {f"{job_id} ({version})" for version in versions} == release_ci.ORACLE_JOBS


def test_release_workflow_requires_exact_candidate_ci_before_live_validation():
    release_text = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    wf = yaml.safe_load(release_text)
    jobs = wf["jobs"]
    assert "release-matrix" not in jobs
    assert "release-evidence" in jobs["publish"]["needs"]
    assert "matrix" in jobs["release-evidence"]["needs"]
    assert "candidate-ci" in jobs["staged-verification"]["needs"]
    assert "candidate-ci" in jobs["build"]["needs"] and "verify" in jobs["build"]["needs"]
    assert "candidate-ci" in jobs["release-evidence"]["needs"]
    assert [step["run"] for step in jobs["verify"]["steps"] if "run" in step] == ["python -m tools.traceability"]
    for job_name in ("verify", "build", "matrix", "release-evidence", "candidate-ci"):
        checkout_refs = [step.get("with", {}).get("ref") for step in jobs[job_name]["steps"]
                         if step.get("uses", "").startswith("actions/checkout@")]
        if checkout_refs:
            assert all(ref == "${{ env.CANDIDATE_SHA }}" for ref in checkout_refs)
    candidate = jobs["candidate-ci"]
    assert candidate["permissions"] == {"contents": "read", "actions": "read", "pull-requests": "read"}
    checkout = candidate["steps"][0]
    assert checkout["with"]["fetch-depth"] == 0
    select = next(step for step in candidate["steps"] if step.get("id") == "candidate-ci")
    assert 'git rev-parse HEAD' in select["run"]
    assert 'git rev-parse "refs/tags/$RELEASE_TAG^{commit}"' in select["run"]
    assert '"$CANDIDATE_SHA"' in select["run"]
    assert 'tools.release_ci --repo "$GITHUB_REPOSITORY" --commit "$candidate_sha"' in select["run"]
    assert select["env"]["RELEASE_TAG"] == "${{ github.event.release.tag_name }}"
    download = next(step for step in candidate["steps"] if "run-id" in step.get("with", {}))
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"] == {
        "github-token": "${{ github.token }}",
        "run-id": "${{ steps.candidate-ci.outputs.run-id }}",
        "artifact-ids": "${{ steps.candidate-ci.outputs.report-artifact-ids }}",
        "pattern": "${{ !steps.candidate-ci.outputs.report-artifact-ids && 'junit-g2-rc-matrix-*' || '' }}",
        "path": "ci-junit/",
    }
    verify = next(step for step in candidate["steps"] if "--verify-ci-junit \"$GITHUB_WORKSPACE/ci-junit\"" in step.get("run", ""))
    assert '--commit "$CANDIDATE_SHA"' in verify["run"]
    assert '--verify-source-catalog --commit "$TESTED_SHA"' in verify["run"]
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
    assert matrix["strategy"]["matrix"] == ci["candidate-merge"]["strategy"]["matrix"]
    test_file = "tests/communication/package/test_rel_matrix.py"
    run = next(step for step in matrix["steps"] if "-m pytest" in step.get("run", ""))
    report = '"junit/g4-matrix-${{ matrix.os }}-py${{ matrix.python-version }}.xml"'
    assert run["run"] == f"python -u -m tools.ci_local test -- python -u -m pytest -c pyproject.toml -q --durations=25 --junitxml={report} {test_file}"
    assert run["env"]["PEERHUB_DIST_DIR"] == "${{ github.workspace }}/dist"
    assert not run.get("if") and not run.get("continue-on-error")
    stamp = next(step for step in matrix["steps"] if "--stamp-junit" in step.get("run", ""))
    assert stamp["run"] == f'python -m tools.release_evidence --stamp-junit {report} --gate G4 --commit "$(git rev-parse HEAD)" --dist dist'
    download = next(step for step in matrix["steps"] if step.get("with", {}).get("name") == "dist")
    assert download["uses"].startswith("actions/download-artifact@") and download["with"]["path"] == "dist/"
    assert matrix["needs"] == ["build"]
    assert matrix["steps"].index(download) < matrix["steps"].index(run) < matrix["steps"].index(stamp)


def test_ci_dispatch_stamps_and_uploads_source_reports_for_every_candidate_cell():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    steps = jobs["candidate-merge"]["steps"]
    name = "g2-rc-matrix-${{ matrix.os }}-py${{ matrix.python-version }}"
    report = f"junit/{name}.xml"
    verify = next(step for step in steps if "verify-and-merge-shards" in step.get("run", ""))
    assert f'--out "{report}"' in verify["run"]
    stamp = next(step for step in steps if "--stamp-junit" in step.get("run", ""))
    candidate = "needs.plan.outputs.candidate == 'true'"
    assert candidate in stamp["if"] and "github.event_name == 'push'" in stamp["if"]
    assert "github.event.pull_request.head.repo.full_name == github.repository" in stamp["if"]
    assert f'--stamp-junit "{report}" --gate G2 --commit "$(git rev-parse HEAD)"' in stamp["run"]
    upload = next(step for step in steps if step.get("with", {}).get("name") == f"junit-{name}")
    assert upload["if"] == stamp["if"]
    assert upload["with"]["path"] == report
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["overwrite"] is True
    assert steps.index(verify) < steps.index(stamp) < steps.index(upload)
    uploads = [
        step["with"]["name"]
        for job in jobs.values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
        and step["with"]["name"].startswith("junit-g2-rc-matrix-")
    ]
    assert uploads == [f"junit-{name}"]
    artifact_names = [
        step["with"]["name"]
        for job in jobs.values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert len(artifact_names) == len(set(artifact_names))


def test_sharded_ci_keeps_platform_inventory():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    steps = jobs["candidate-inventory"]["steps"]
    runs = [step["run"] for step in steps if "run" in step]
    assert any("uv pip install" in run for run in runs)
    assert any("pyright" in run for run in runs)
    collect = next(run for run in runs if "verify-marker-inventory" in run)
    test = next(run for run in runs if "-m platform_sensitive" in run)
    verify = next(run for run in runs if "verify-junit" in run)
    assert "-n" not in test.split()
    assert runs.index(collect) < runs.index(test) < runs.index(verify)


def test_monitor_timing_junit_is_verified_with_shards():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    shard = next(step for step in jobs["candidate-shard"]["steps"] if step.get("name") == "Run shard tests")
    assert shard["env"]["PEERHUB_CI_SERIAL_TIMING"] == "${{ matrix.python-version == '3.14' && '1' || '0' }}"
    steps = jobs["candidate-serial"]["steps"]
    run = next(step for step in steps if step.get("id") == "monitor-timing")
    report = SERIAL_TIMING_REPORT
    assert run["run"].strip() == SERIAL_TIMING_RUN
    assert "PEERHUB_CI_SERIAL_TIMING" not in run.get("env", {})
    assert not run.get("continue-on-error")
    upload = next(step for step in steps if step.get("with", {}).get("path") == report)
    merge = jobs["candidate-merge"]
    assert "candidate-serial" in merge["needs"]
    assert "needs.candidate-serial.result == 'success'" in merge["if"]
    download = next(step for step in merge["steps"] if step.get("with", {}).get("name") == upload["with"]["name"])
    assert download["if"] == "matrix.python-version == '3.14'"
    assert download["with"]["path"] == "shard-junit/serial/"


def test_monitor_timing_junit_is_verified_before_candidate_evidence():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    serial = jobs["candidate-serial"]["steps"]
    run = next(i for i, step in enumerate(serial) if step.get("id") == "monitor-timing")
    stamp = next(i for i, step in enumerate(serial) if "stamp-shard-junit" in step.get("run", ""))
    upload = next(i for i, step in enumerate(serial) if step.get("with", {}).get("path") == SERIAL_TIMING_REPORT)
    assert run < stamp < upload
    assert SERIAL_TIMING_REPORT in serial[stamp]["run"]
    assert all("if" not in serial[i] and not serial[i].get("continue-on-error") for i in (run, stamp, upload))

    merge = jobs["candidate-merge"]["steps"]
    verify = next(i for i, step in enumerate(merge) if "verify-and-merge-shards" in step.get("run", ""))
    stamp = next(i for i, step in enumerate(merge) if "--stamp-junit" in step.get("run", ""))
    upload = next(i for i, step in enumerate(merge) if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert verify < stamp < upload
    assert "if" not in merge[verify] and not merge[verify].get("continue-on-error")


def test_shard_merge_preserves_serial_suite_counts_and_rejects_failures(monkeypatch):
    commit, run_id, attempt, cell = "a" * 40, "42", "1", "windows-latest-py3.14"
    shard_path = Path("shard-1.xml")
    serial_path = Path(SERIAL_TIMING_REPORT)
    suites = {
        shard_path: ET.fromstring(
            '<testsuite name="pytest" tests="1" failures="0">'
            '<testcase classname="monitor" name="test_work_bound"/></testsuite>'
        ),
        serial_path: ET.fromstring(
            '<testsuite name="monitor-timing" tests="2" failures="0">'
            '<testcase classname="monitor" name="test_p95"/>'
            '<testcase classname="monitor" name="test_activity_wall_clock"/></testsuite>'
        ),
    }
    ids = []
    for suite in suites.values():
        props = ET.SubElement(suite, "properties")
        for key, value in (("commit", commit), ("run_id", run_id), ("attempt", attempt), ("cell", cell)):
            ET.SubElement(props, "property", name=f"shard.{key}", value=value)
        for case in suite.findall("testcase"):
            node_id = f"tests/monitor.py::{case.get('name')}"
            ids.append(node_id)
            ET.SubElement(ET.SubElement(case, "properties"), "property", name="node_id", value=node_id)

    monkeypatch.setattr(ci_platform.ET, "parse", lambda path: ET.ElementTree(suites[path]))
    evidence = {"commit": commit, "run_id": run_id, "attempt": attempt, "cell": cell}
    merged = ci_platform.verify_and_merge_shards(list(suites), ids, **evidence)
    assert [(s.get("name"), s.get("tests"), s.get("failures")) for s in merged.findall("testsuite")] == [
        ("pytest", "1", "0"), ("monitor-timing", "2", "0"),
    ]
    with pytest.raises(ValueError, match="duplicate testcase node ID"):
        ci_platform.verify_and_merge_shards([shard_path, serial_path, serial_path], ids, **evidence)

    timing = suites[serial_path]
    timing.set("failures", "1")
    case = next(case for case in timing.findall("testcase") if case.get("name") == "test_p95")
    ET.SubElement(case, "failure").text = "260 ms"
    with pytest.raises(ValueError, match="test_p95 failed"):
        ci_platform.verify_and_merge_shards(list(suites), ids, **evidence)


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

    oracle_steps = wf["jobs"]["pytest-oracle-compat"]["steps"]
    guard = next(step for step in oracle_steps
                 if "tests/tools/test_release_version_guard.py" in step.get("run", ""))
    assert guard["if"] == "needs.plan.outputs.release_pr_light == 'true'"
    assert guard.get("continue-on-error", False) is False
    assert "tools.ci_local test -- python -u -m pytest" in guard["run"]
    oracle = next(step for step in oracle_steps if "test_rel005_oracle.py" in step.get("run", ""))
    assert oracle_steps.index(guard) < oracle_steps.index(oracle)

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
    steps = wf["jobs"]["windows-docs"]["steps"]
    docs = next(s for s in steps if "tools.ci_platform doc-tests" in s.get("run", ""))
    assert "--out" in docs["run"]
    assert "@docTests" not in docs["run"]
    assert '"@' in docs["run"] or "'@" in docs["run"]


def test_reuse_selection_uses_shard_plan_jobs(monkeypatch):
    base_sha = "1" * 40
    head_sha = "2" * 40
    repo_slug = "greatgc-flow/peerhub"
    shard_jobs = release_ci.required_jobs(ROOT / release_ci.SHARD_PLAN_REL)
    last_shard = sorted(name for name in shard_jobs if name.startswith("candidate-shard ("))[-1]

    monkeypatch.setattr(
        ci_platform,
        "git_output",
        lambda _r, *args: '__version__ = "0.30.6"\n' if args[-1].startswith(head_sha) else '__version__ = "0.30.5"\n',
    )
    monkeypatch.setattr(ci_platform, "_protected_equal", lambda _r, _b, _h: True)

    runs_endpoint = f"repos/{repo_slug}/actions/workflows/ci.yml/runs?head_sha={head_sha}"
    jobs_root = f"repos/{repo_slug}/actions/runs/888/attempts"
    rerun_endpoint = f"{jobs_root}/2/jobs"
    api_rows = {
        runs_endpoint: [{
            "id": 888,
            "run_attempt": 2,
            "status": "completed",
            "conclusion": "success",
            "head_sha": head_sha,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "repository": {"full_name": repo_slug},
            "head_repository": {"full_name": repo_slug},
        }],
        f"{jobs_root}/1/jobs": [
            {"name": name, "run_id": 888, "head_sha": head_sha, "status": "completed", "conclusion": "success"}
            for name in sorted(shard_jobs - {last_shard})
        ],
        rerun_endpoint: [
            {"name": last_shard, "run_id": 888, "head_sha": head_sha, "status": "completed", "conclusion": "success"}
        ],
    }
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: api_rows[endpoint])

    # A candidate run with all required shard jobs is selectable.
    res = ci_platform.plan("push", "refs/heads/main", base_sha, head_sha, False, repo=ROOT, repo_slug=repo_slug)
    assert res["reuse"] == "true"
    assert res["reuse_run_id"] == "888"
    assert res["reuse_run_attempt"] == "2"

    # A run missing one shard is not selectable.
    api_rows[rerun_endpoint] = []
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
    cells = [f"{os_name}-py{py}" for os_name, py in release_ci.CELLS]
    last_cell = cells[-1]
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
        lambda *_a, **_k: dict.fromkeys(cells, "2"),
    )
    monkeypatch.setattr(release_evidence, "candidate_ci_errors", lambda *_a, **_k: [])

    def write_report(cell: str, *, include_candidate_rev: bool = True, run_id: str = "777",
                     attempt: str = "2", shard_cell: str | None = None, failed: bool = False,
                     second_suite: bool = False) -> None:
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
        add_required_release_cases(suite)
        if second_suite:
            extra = ET.SubElement(root, "testsuite")
            extra_props = ET.fromstring(ET.tostring(props))
            extra.append(extra_props)
            ET.SubElement(extra_props, "property", {"name": "other", "value": "different"})
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    for cell in cells[:-1]:
        write_report(cell)
    with pytest.raises(ValueError, match="missing candidate JUnit artifact"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Unstamped candidate.source_revision.
    write_report(last_cell, include_candidate_rev=False)
    with pytest.raises(ValueError, match="source_revision"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # An earlier stamp requires a suite from the protected shard partition.
    write_report(last_cell, attempt="1")
    with pytest.raises(ValueError, match="protected shard partition"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # A suite cannot come from a future attempt.
    write_report(last_cell, attempt="3")
    with pytest.raises(ValueError, match="attempt"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    write_report(last_cell, shard_cell=cells[0])
    with pytest.raises(ValueError, match=r"shard\.cell"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    write_report(last_cell, second_suite=True)
    with pytest.raises(ValueError, match="properties disagree across testsuites"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # Failing test.
    write_report(last_cell, failed=True)
    with pytest.raises(ValueError, match="fail|error"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # All cells are valid, but candidate_ci_errors reports an error.
    write_report(last_cell)
    monkeypatch.setattr(release_evidence, "candidate_ci_errors", lambda *_a, **_k: ["blocking source test X is missing"])
    with pytest.raises(ValueError, match="blocking source test X"):
        ci_platform.verify_reuse(repo="o/r", commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)

    # All cells are valid and candidate_ci_errors reports no errors.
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
    from tools import release_evidence

    commit = "2" * 40
    base = "1" * 40
    repo_slug = "greatgc-flow/peerhub"
    plan = ci_platform.load_shard_plan(ROOT / release_ci.SHARD_PLAN_REL)
    all_jobs = release_ci.required_jobs(plan)
    rerun_job = plan["cells"][-1]["merge"]

    attempt1_jobs = [
        {
            "name": name,
            "run_id": 777,
            "head_sha": commit,
            "status": "completed",
            "conclusion": "failure" if name == rerun_job else "success",
        }
        for name in all_jobs
    ]
    attempt2_jobs = [
        {"name": rerun_job, "run_id": 777, "head_sha": commit, "status": "completed", "conclusion": "success"},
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

    for entry in plan["cells"]:
        cell = f"{entry['os']}-py{entry['python']}"
        eff_attempt = "2" if entry["merge"] == rerun_job else "1"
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
        add_required_release_cases(suite)
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    ci_platform.verify_reuse(repo=repo_slug, commit=commit, base=base, run_id=777, attempt=2, junit_dir=tmp_path, root=ROOT)



def test_publish_verifies_release_artifacts_before_upload():
    """The automated artifact check replaces the human shipped-tag review, so publish must depend on it."""
    workflow = yaml.safe_load((Path(__file__).resolve().parents[3] / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    runs = [str(step.get("run", "")) for step in jobs["prepare-upload"]["steps"]]
    assert any("python -m tools.verify_release_artifacts" in run and "--tag" in run for run in runs)
    assert "prepare-upload" in jobs["publish"]["needs"]


def test_pr_tree_receipt_records_the_tested_parent_when_the_event_base_is_stale(tmp_path):
    """A reopened PR's event base.sha can predate the merge ref; record the tested parent instead of failing."""
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.email", "ci@example.invalid")
    git("config", "user.name", "ci")
    plan = tmp_path / release_ci.SHARD_PLAN_REL
    plan.parent.mkdir(parents=True)
    plan.write_bytes((ROOT / release_ci.SHARD_PLAN_REL).read_bytes())
    git("add", "-A")
    git("commit", "-qm", "base")
    stale_base = git("rev-parse", "HEAD")
    git("switch", "-qc", "pr")
    (tmp_path / "pr.txt").write_text("pr", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "pr")
    head = git("rev-parse", "HEAD")
    git("switch", "-q", "main")
    (tmp_path / "main.txt").write_text("main", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "advance")
    parent = git("rev-parse", "HEAD")
    git("merge", "-q", "--no-ff", "-m", "merge", head)
    out = tmp_path / "receipt.json"
    ci_platform.write_pr_tree_receipt(out, root=tmp_path, repository="o/r", pr=1, run_id=2, attempt=1,
                                      head=head, base=stale_base)
    record = json.loads(out.read_text(encoding="utf-8"))
    assert (record["base"], record["head"]) == (parent, head)
    with pytest.raises(ValueError, match="does not match"):
        ci_platform.write_pr_tree_receipt(out, root=tmp_path, repository="o/r", pr=1, run_id=2, attempt=1,
                                          head=stale_base, base=stale_base)
