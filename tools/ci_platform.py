"""Small helpers for CI suite selection, JUnit reports, sharding, and lane results."""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Mapping, Sequence, Set
from pathlib import Path
from typing import Any

from tools import release_ci
from tools.lint_changelog import is_fragment_path
from tools.release_ci import git_output as git_output
from tools.release_receipt import is_commit_sha

MAIN_REF = "refs/heads/main"
SHARD_LANES = ("candidate-shard", "candidate-serial", "candidate-merge", "candidate-inventory")
CHECK_LANES = (
    "compatibility-smoke",
    "windows-docs",
    "pytest-oracle-compat",
    "candidate-reuse",
    *SHARD_LANES,
)
DOC_REFERENCE = re.compile(r"""\.md\b|(?<![\w/\\])docs[/\\]|["']docs["']""", re.IGNORECASE)
DEFAULT_SHARD_PLAN = Path(release_ci.SHARD_PLAN_REL)
REQUIRED_RELEASE_CASES = Path(__file__).resolve().parents[1] / release_ci.REQUIRED_CASES_REL
ALLOWED_SKIPS: dict[str, str] = {
    "tests/communication/adapters/test_ag_grant_link_effects.py::test_granted_searches_never_read_through_a_link": (
        "requires ripgrep on PATH"
    ),
    "tests/communication/adapters/test_ag_grant_link_effects.py::test_link_escape_commands_are_outside_the_grant": (
        "requires ripgrep on PATH"
    ),
    "tests/communication/adapters/test_exclusive_root_codex.py::test_the_measured_table_holds_for_the_installed_codex": (
        "#1301 test 7 is Windows only and needs an installed codex"
    ),
    "tests/communication/adapters/test_recorded_error_classes.py::test_a_cc_launch_failure_in_the_oem_code_page_reads_as_text": (
        "needs a Korean OEM code page host"
    ),
    "tests/communication/e2e/test_cli_monitor.py::test_monitor_reset_countdown_posix_pty_plain_parity": (
        "POSIX PTY parity; simulated TTY parity runs on Windows"
    ),
    "tests/communication/e2e/test_cli_monitor.py::test_posix_pty_snapshot_obeys_physical_viewport": (
        "POSIX PTY smoke; Windows TTY behavior is covered by ConPTY/manual tests"
    ),
    "tests/communication/package/test_provider_branch_ratchet.py::test_freeze_shrinks_the_allowlist": (
        "set PEERHUB_RATCHET_FREEZE=1 to shrink the allowlist"
    ),
    "tests/communication/unit/test_lead_sessions.py::test_a_fifo_named_like_a_session_file_is_not_opened": (
        "FIFOs are POSIX only"
    ),
    "tests/communication/test_adapters_process_posix.py::test_supervised_process_only_execs_after_approval[False]": (
        "POSIX launch gate"
    ),
    "tests/communication/test_adapters_process_posix.py::test_supervised_process_only_execs_after_approval[True]": (
        "POSIX launch gate"
    ),
}


def _protected_equal(repo: Path, base: str, head: str) -> bool:
    try:
        return release_ci.protected_equal(repo, base, head)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def _find_reusable_candidate(
    repo_slug: str,
    head: str,
    root: Path,
    *,
    plan_path: Path | None = None,
    version: str | None = None,
) -> Any | None:
    try:
        plan_file = plan_path or (root / DEFAULT_SHARD_PLAN)
        ver = version if version is not None else _head_version(head, repo=root)
        topology = release_ci.resolve_candidate_topology(candidate_root=root, plan=plan_file)
        # Main-push reuse selects its source before the push record is available.
        return release_ci.find_reusable_candidate(
            repo_slug, head, root=root, topology=topology, version=ver, main_push=True,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _verify_frozen_candidate(root: Path, ref: Any, *, integration_base: str) -> None:
    release_ci.verify_frozen_candidate(root, ref, integration_base=integration_base)


def _head_version(head: str, *, repo: Path) -> str:
    from tools.release_evidence import VERSION_FILE, parse_source_version
    return parse_source_version(git_output(repo, *release_ci.git_show_args(head, VERSION_FILE)))


def version_changed(base: str, head: str, *, repo: Path) -> bool:
    if not base or set(base) == {"0"}:
        return True
    current = _head_version(head, repo=repo)
    try:
        previous = _head_version(base, repo=repo)
    except (ValueError, subprocess.CalledProcessError):
        return True  # a new or rewritten branch can lack the previous version
    return previous != current


def prose_suite(paths: set[str]) -> str:
    def prose_doc(path: str) -> bool:
        lowered = path.lower()
        if lowered in {"docs/requirements.md", "docs/lessons.md"} or lowered.startswith("docs/model-profiles/"):
            return False
        if lowered in {"readme.md", "contributing.md", "changelog.md", "now.md"} or is_fragment_path(path):
            return True
        return lowered.startswith("docs/") and lowered.endswith(".md") and not any(
            part in {"m1_spec", "m1_impl", "schemas", "generated"}
            for part in lowered.split("/")
        )
    return "docs" if paths and all(prose_doc(path) for path in paths) else "full"


def _green_main_push(repo: str, commit: str) -> bool:
    if not repo or not is_commit_sha(commit):
        return False
    try:
        endpoint = release_ci.candidate_runs_endpoint(commit)
        runs = release_ci.github_rows(f"repos/{repo}/{endpoint}&event=push&branch=main", "workflow_runs")
        run = max((row for row in runs if row.get("event") == "push"
                   and release_ci.is_candidate_run(row, repo, commit)
                   and row.get("path", "").partition("@")[0] == f".github/workflows/{release_ci.WORKFLOW}"),
                  key=lambda row: row["id"], default=None)
        if run is None or (run.get("status"), run.get("conclusion")) != ("completed", "success"):
            return False
        run_id, attempt = run["id"], run["run_attempt"]
        if any(type(value) is not int or value < 1 for value in (run_id, attempt)):
            return False
        jobs = release_ci.github_rows(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
        checks = [job for job in jobs if job.get("name") == "ci-pass"]
        if len(checks) != 1:
            return False
        job = checks[0]
        if (job.get("head_sha"), job.get("run_id"), job.get("run_attempt", attempt),
            job.get("status"), job.get("conclusion")) != (commit, run_id, attempt, "completed", "success"):
            return False
        latest = release_ci.fetch_workflow_run(repo, run_id)
        fields = ("id", "event", "head_sha", "head_branch", "run_attempt", "status", "conclusion")
        return all(latest.get(field) == run[field] for field in fields)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _windows_route(
    event: str, base: str, head: str, force_full: bool, *, ref: str, repo: Path, repo_slug: str,
) -> tuple[str, bool]:
    """Return the suite and whether an unverified prose base requires fresh full CI."""
    integrated = event == "push" and ref == MAIN_REF
    if force_full or not (event == "pull_request" or integrated) or not base or set(base) == {"0"}:
        return "full", False
    try:
        suite = prose_suite(changed_paths(repo, base, head))
    except (OSError, subprocess.SubprocessError, ValueError):
        return "full", False
    if integrated and suite == "docs" and not _green_main_push(repo_slug, base):
        return "full", True
    return suite, False


def windows_suite(
    event: str, base: str, head: str, force_full: bool = False, *, ref: str = "",
    repo: Path | None = None, repo_slug: str = "",
) -> str:
    return _windows_route(event, base, head, force_full, ref=ref, repo=repo or Path.cwd(),
                          repo_slug=repo_slug)[0]


def changed_paths(root: Path, base: str, head: str) -> set[str]:
    return set(git_output(root, "diff", "--no-renames", "--name-only", "-z", base, head, "--").split("\0")) - {""}


def _module_name_for(path: Path, repo: Path) -> str:
    rel = path.relative_to(repo).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_import_from(path: Path, repo: Path, level: int, module: str | None) -> str | None:
    if level == 0:
        return module
    rel_parts = list(path.relative_to(repo).parent.parts)
    if level > 1:
        if level - 1 > len(rel_parts):
            return None
        rel_parts = rel_parts[: len(rel_parts) - (level - 1)]
    pkg = ".".join(rel_parts)
    if module:
        return f"{pkg}.{module}" if pkg else module
    return pkg or None


def doc_tests(repo: Path) -> list[str]:
    """Select pytest modules that mention Markdown/docs directly or via test helper modules."""
    all_py = sorted((repo / "tests").rglob("*.py"))
    sources = {path: path.read_text(encoding="utf-8") for path in all_py}
    module_to_path = {_module_name_for(path, repo): path for path in all_py}

    def uses_docs(path: Path, seen: set[Path]) -> bool:
        if path in seen:
            return False
        seen = seen | {path}
        text = sources[path]
        if DOC_REFERENCE.search(text):
            return True
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return True
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "tests" or alias.name.startswith("tests."):
                        target = module_to_path.get(alias.name)
                        if target is None or uses_docs(target, seen):
                            return True
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_import_from(path, repo, node.level, node.module)
                is_tests_import = node.level > 0 or (
                    resolved is not None and (resolved == "tests" or resolved.startswith("tests."))
                )
                if not is_tests_import:
                    continue
                if resolved is None:
                    return True
                sub_targets = [
                    module_to_path.get(f"{resolved}.{alias.name}")
                    for alias in node.names
                    if alias.name != "*"
                ]
                if sub_targets and all(t is not None for t in sub_targets):
                    if any(t is not None and uses_docs(t, seen) for t in sub_targets):
                        return True
                    continue
                target = module_to_path.get(resolved)
                if target is None or uses_docs(target, seen):
                    return True
        return False

    paths = [
        path.relative_to(repo).as_posix()
        for path in all_py
        if (path.name.startswith("test_") or path.name.endswith("_test.py"))
        and uses_docs(path, set())
    ]
    if not paths:
        raise ValueError("no repository documentation tests found")
    return sorted(paths)


def _freeze_is_eligible(
    freeze_raw: str,
    *,
    event: str,
    base_ref: str,
    base: str,
    head: str,
    repo: Path,
) -> bool:
    if event != "pull_request" or base_ref != "main":
        return False
    if not is_commit_sha(base) or not is_commit_sha(head):
        return False
    if not freeze_raw.strip():
        return False
    try:
        freeze = json.loads(freeze_raw)
    except json.JSONDecodeError:
        return False
    if not isinstance(freeze, dict):
        return False
    if freeze.get("head") != head or freeze.get("integration_base") != base:
        return False
    if not isinstance(freeze.get("written_at"), str) or not freeze["written_at"].strip():
        return False
    try:
        if not version_changed(base, head, repo=repo):
            return False
        if freeze.get("version") != _head_version(head, repo=repo):
            return False
    except (ValueError, subprocess.SubprocessError):
        return False
    return _protected_equal(repo, base, head)


def _ref_field(ref: Any, name: str) -> Any:
    return ref.get(name) if isinstance(ref, Mapping) else getattr(ref, name, None)


def plan(
    event: str,
    ref: str,
    base: str,
    head: str,
    dispatch_matrix: bool,
    *,
    repo: Path,
    base_ref: str = "",
    freeze_raw: str | None = None,
    repo_slug: str = "",
    shard_plan_path: Path | None = None,
    tree_binding_out: Path | None = None,
) -> dict[str, str]:
    freeze_text = os.environ.get("PEERHUB_RELEASE_FREEZE", "") if freeze_raw is None else freeze_raw
    release_pr_light = _freeze_is_eligible(
        freeze_text, event=event, base_ref=base_ref, base=base, head=head, repo=repo,
    )

    reuse = False
    reuse_run_id = ""
    reuse_run_attempt = ""
    main_push = event == "push" and ref == MAIN_REF
    push_suite, unverified_docs_base = (
        _windows_route(event, base, head, False, ref=ref, repo=repo, repo_slug=repo_slug)
        if main_push else (None, False)
    )
    if main_push and not unverified_docs_base and push_suite != "docs" and is_commit_sha(head):
        cand = (
            _find_reusable_candidate(repo_slug, head, root=repo, plan_path=shard_plan_path)
            if shard_plan_path is not None
            else _find_reusable_candidate(repo_slug, head, root=repo)
        )
        if cand is not None and _ref_field(cand, "head") == head:
            run_id = _ref_field(cand, "run_id")
            attempt = _ref_field(cand, "attempt")
            if run_id and attempt and _protected_equal(repo, base, head):
                reuse = True
                reuse_run_id = str(run_id)
                reuse_run_attempt = str(attempt)

    tree_reuse = False
    if reuse or release_pr_light:
        candidate = False
        full_matrix = False
        suite = "skip"
    else:
        candidate = (event == "workflow_dispatch" and dispatch_matrix) or (
            main_push and not unverified_docs_base and push_suite != "docs" and version_changed(base, head, repo=repo)
        )
        full_matrix = event == "schedule" or candidate
        suite = "skip" if full_matrix else (push_suite or windows_suite(event, base, head, ref=ref, repo=repo))
        if tree_binding_out is not None and main_push and not unverified_docs_base and (suite == "full" or candidate):
            try:
                binding = release_ci.find_pr_tree_binding(repo_slug, base, head, root=repo)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
                print(f"Using full CI because the PR tree could not be verified: {exc}", file=sys.stderr)
                binding = None
            if binding is not None:
                tree_binding_out.write_bytes(release_ci.canonical_json(binding))
                tree_reuse = True
                candidate = full_matrix = False
                suite = "skip"

    return {
        "candidate": str(candidate).lower(),
        "full_matrix": str(full_matrix).lower(),
        "windows_suite": suite,
        "release_pr_light": str(release_pr_light).lower(),
        "reuse": str(reuse).lower(),
        "reuse_run_id": reuse_run_id,
        "reuse_run_attempt": reuse_run_attempt,
        "tree_reuse": str(tree_reuse).lower(),
    }


def write_pr_tree_receipt(
    out: Path, *, root: Path, repository: str, pr: int, run_id: int, attempt: int, head: str, base: str,
) -> None:
    tested, parent, pr_head, tree = git_output(root, "rev-parse", "HEAD", "HEAD^1", "HEAD^2", "HEAD^{tree}").splitlines()
    # The event's base.sha can predate the merge ref (for example after a reopen while main advanced);
    # record the parent that was actually tested. Consumers re-check [base, head] against the commit.
    del base
    if pr_head != head or pr < 1 or run_id < 1 or attempt < 1:
        raise ValueError("checked-out PR merge commit does not match the workflow event")
    record = {"schema_version": 1, "repository": repository, "pr": pr, "run_id": run_id,
              "attempt": attempt, "head": head, "base": parent, "tested": tested, "tree": tree,
              "lanes": sorted(release_ci.pr_tree_jobs(root / release_ci.SHARD_PLAN_REL))}
    out.write_bytes(release_ci.canonical_json(record))


def write_push_record(
    out: Path,
    *,
    repository: str,
    ref: str,
    before: str,
    after: str,
    run_id: str,
    attempt: str,
    reuse_run_id: str = "",
    reuse_run_attempt: str = "",
) -> dict[str, Any]:
    """Record the main push and, when plan routed it to reuse, the candidate run and attempt it reuses."""
    record = {
        "repository": repository,
        "ref": ref,
        "before": before,
        "after": after,
        "run_id": int(run_id) if run_id.isdigit() else run_id,
        "attempt": int(attempt) if attempt.isdigit() else attempt,
    }
    if reuse_run_id or reuse_run_attempt:
        if not (reuse_run_id.isdigit() and reuse_run_attempt.isdigit()):
            raise ValueError("reuse source run and attempt must both be positive integers")
        record["reuse_run_id"] = int(reuse_run_id)
        record["reuse_run_attempt"] = int(reuse_run_attempt)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    return record


def _effective_merge_attempts(
    repo: str,
    *,
    run_id: int,
    attempt: int,
    commit: str,
    root: Path,
) -> dict[str, str]:
    plan_file = root / DEFAULT_SHARD_PLAN
    plan_data = load_shard_plan(plan_file)
    required = release_ci.required_jobs(plan_data)
    resolved = release_ci._effective_run_job_attempts(repo, {"id": run_id, "run_attempt": attempt}, commit, required)
    if resolved is None:
        raise ValueError(f"candidate run {run_id} is missing effective green required jobs")
    _, job_attempts = resolved
    out: dict[str, str] = {}
    for cell in plan_data.get("cells", []):
        merge_job = cell.get("merge")
        if merge_job:
            cell_name = f"{cell['os']}-py{cell['python']}"
            eff = job_attempts.get(str(merge_job))
            if eff is None:
                raise ValueError(f"missing effective attempt for {merge_job!r} in run {run_id}")
            out[cell_name] = str(eff)
    return out


def verify_reuse(
    *,
    repo: str,
    commit: str,
    base: str,
    run_id: int,
    attempt: int,
    junit_dir: Path,
    root: Path,
) -> None:
    from tools import release_evidence

    if not _protected_equal(root, base, commit):
        raise ValueError("protected inputs changed or could not be verified")
    cand = _find_reusable_candidate(repo, commit, root=root)
    if cand is None or _ref_field(cand, "head") != commit:
        raise ValueError(f"no reusable candidate matches {commit}")
    if int(_ref_field(cand, "run_id")) != run_id or int(_ref_field(cand, "attempt")) != attempt:
        raise ValueError("candidate run_id or attempt mismatch")
    _verify_frozen_candidate(root, cand, integration_base=base)
    merge_attempts = _effective_merge_attempts(repo, run_id=run_id, attempt=attempt, commit=commit, root=root)
    plan_path = root / DEFAULT_SHARD_PLAN
    plan = load_shard_plan(plan_path) if plan_path.is_file() else None
    expected_paths = list(zip(release_ci.CELLS, release_ci.matrix_junit_paths(junit_dir), strict=True))
    for (os_name, version), xml_path in expected_paths:
        if not xml_path.is_file():
            raise ValueError(f"missing candidate JUnit artifact for {os_name}-py{version}: {xml_path}")
        xml_root = ET.parse(xml_path).getroot()
        props = _suite_properties(xml_root, ignore={"shard.attempt"})
        if props.get("candidate.source_revision") != commit:
            raise ValueError(f"{xml_path}: candidate source_revision mismatch")
        expected_cell = f"{os_name}-py{version}"
        expected_attempt = merge_attempts.get(expected_cell)
        cases = list(xml_root.iter("testcase"))
        if not cases:
            raise ValueError(f"{xml_path}: JUnit report contains no test cases")
        for case in cases:
            if case.find("failure") is not None or case.find("error") is not None:
                raise ValueError(f"{xml_path}: testcase {_testcase_node_id(case)} failed or errored")
        verify_candidate_report(
            xml_root, xml_path, tested=commit, run_id=run_id, attempt=expected_attempt,
            cell=expected_cell, required_cases=root / release_ci.REQUIRED_CASES_REL, shard_plan=plan,
            shard_history=lambda limit: candidate_shard_attempts(
                repo, run_id=run_id, attempt=limit, tested=commit, cell=expected_cell, plan=plan or {},
            ),
        )
    policy_path = root / release_evidence.RELEASE_POLICY_REL
    errors = release_evidence.candidate_ci_errors(junit_dir, commit, policy_path, repo_root=root)
    if errors:
        raise ValueError("; ".join(errors))


def load_shard_plan(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") not in (1, 2):
        raise ValueError(f"{path}: expected schema_version 1 or 2")
    try:
        release_ci.shard_indices(data)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return data


def collect_node_ids(repo: Path, *, serial_timing: bool = False) -> list[str]:
    env = dict(os.environ)
    env["PEERHUB_CI_SERIAL_TIMING"] = "1" if serial_timing else "0"
    if serial_timing:
        env["PEERHUB_CI_EXCLUDE_SERIAL_TIMING"] = "1"
    else:
        env.pop("PEERHUB_CI_EXCLUDE_SERIAL_TIMING", None)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", "pyproject.toml", "--collect-only", "-q"],
        cwd=repo,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if proc.returncode:
        raise ValueError(f"pytest collection failed: {proc.stderr.strip() or proc.stdout.strip()}")
    nodes: list[str] = []
    for line in proc.stdout.splitlines():
        item = line.strip()
        if "::" in item:
            file_part, sep, rest = item.partition("::")
            nodes.append(file_part.replace("\\", "/") + sep + rest)
    if not nodes:
        raise ValueError("pytest collection returned no test node IDs")
    return sorted(set(nodes))


def pack_shards(
    node_ids: Sequence[str],
    *,
    weights: Mapping[str, float],
    default_weight: float,
    shard_count: int,
) -> list[list[str]]:
    if shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if len(node_ids) != len(set(node_ids)):
        raise ValueError("duplicate node IDs in collection")
    ordered = sorted(node_ids, key=lambda nid: (-float(weights.get(nid, default_weight)), nid))
    loads = [0.0] * shard_count
    shards: list[list[str]] = [[] for _ in range(shard_count)]
    for nid in ordered:
        idx = min(range(shard_count), key=lambda i: (loads[i], i))
        shards[idx].append(nid)
        loads[idx] += float(weights.get(nid, default_weight))
    return [sorted(shard) for shard in shards]


def select_shard(
    plan_path: Path,
    shard_index: int,
    out_path: Path,
    *,
    repo: Path,
    serial_timing: bool = True,
) -> list[str]:
    plan_data = load_shard_plan(plan_path)
    shard_count = int(plan_data["shard_count"])
    if not 1 <= shard_index <= shard_count:
        raise ValueError(f"shard_index {shard_index} out of range 1..{shard_count}")
    node_ids = collect_node_ids(repo, serial_timing=serial_timing)
    shards = pack_shards(
        node_ids,
        weights=plan_data.get("weights", {}),
        default_weight=float(plan_data.get("default_weight", 0.5)),
        shard_count=shard_count,
    )
    chosen = shards[shard_index - 1]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(chosen) + ("\n" if chosen else ""), encoding="utf-8")
    return chosen


def _resolve_junit_node_id(classname: str, name: str, *, repo: Path) -> str | None:
    parts = [part for part in classname.split(".") if part]
    if not parts:
        return None
    for cut in range(len(parts), 0, -1):
        mod = Path(*parts[:cut]).with_suffix(".py")
        if (repo / mod).is_file():
            return "::".join([mod.as_posix(), *parts[cut:], name])
    return None


def update_shard_weights(
    plan_path: Path,
    report_paths: Sequence[Path],
    *,
    repo: Path,
    threshold: float = 3.0,
    source: str = "",
) -> tuple[int, int]:
    """Update shard plan weights, default_weight, and weights_source from JUnit durations."""
    if not report_paths:
        raise ValueError("no JUnit reports provided")
    plan_data = load_shard_plan(plan_path)
    times: dict[str, float] = {}
    missing = 0
    for xml_path in report_paths:
        for case in ET.parse(xml_path).getroot().iter("testcase"):
            nid = _resolve_junit_node_id(case.get("classname", ""), case.get("name", ""), repo=repo)
            if nid is None:
                missing += 1
                continue
            elapsed = float(case.get("time", "0") or 0)
            times[nid] = max(times.get(nid, 0.0), elapsed)
    if not times:
        raise ValueError("no resolvable test cases in JUnit reports")
    heavy = {k: round(v, 1) for k, v in sorted(times.items()) if v >= threshold}
    light = [v for v in times.values() if v < threshold]
    default_weight = round(sum(light) / len(light), 3) if light else 0.5
    plan_data["weights"] = heavy
    plan_data["default_weight"] = default_weight
    plan_data["weights_source"] = source or (
        f"max across {len(report_paths)} JUnit report(s); cases under {threshold:g} s use default_weight"
    )
    plan_path.write_text(json.dumps(plan_data, indent=2, sort_keys=False) + "\n", encoding="utf-8", newline="\n")
    return len(times), missing


def stamp_shard_junit(
    junit_path: Path,
    *,
    commit: str,
    run_id: str,
    attempt: str,
    cell: str,
) -> None:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        raise ValueError(f"{junit_path}: no testsuite element")
    bindings = _shard_bindings(commit, run_id, attempt, cell)
    for suite in suites:
        holder = suite.find("properties")
        if holder is None:
            holder = ET.Element("properties")
            suite.insert(0, holder)
        for key, value in bindings.items():
            for old in [e for e in holder.findall("property") if e.get("name") == key]:
                holder.remove(old)
            ET.SubElement(holder, "property", {"name": key, "value": value})
    tree.write(junit_path, encoding="utf-8", xml_declaration=True)


def _shard_bindings(commit: str, run_id: str, attempt: str, cell: str) -> dict[str, str]:
    return {
        "shard.commit": commit,
        "shard.run_id": run_id,
        "shard.attempt": attempt,
        "shard.cell": cell,
    }


def _suite_properties(root: ET.Element, *, ignore: Set[str] = frozenset()) -> dict[str, str]:
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        raise ValueError("JUnit contains no testsuite element")
    properties = [
        {e.get("name", ""): e.get("value", "") for e in suite.findall("properties/property")
         if e.get("name", "") not in ignore}
        for suite in suites
    ]
    if any(props != properties[0] for props in properties[1:]):
        raise ValueError("provenance properties disagree across testsuites")
    return properties[0]


def _testcase_node_id(case: ET.Element) -> str:
    for prop in case.findall("properties/property"):
        if prop.get("name") == "node_id" and prop.get("value"):
            return prop.get("value", "")
    classname = case.get("classname", "")
    name = case.get("name", "")
    parts = classname.split(".")
    if parts and parts[-1][:1].isupper() and len(parts) > 1:
        mod = "/".join(parts[:-1]) + ".py"
        return f"{mod}::{parts[-1]}::{name}"
    mod = "/".join(parts) + ".py" if parts else ""
    return f"{mod}::{name}" if mod else name


def _is_allowed_skip(case: ET.Element, allowed_skips: Mapping[str, str]) -> bool:
    skip_el = case.find("skipped")
    if skip_el is None:
        return True
    if skip_el.get("type") == "pytest.xfail":
        return False
    reason = (skip_el.get("message") or skip_el.text or "").strip()
    return bool(reason) and allowed_skips.get(_testcase_node_id(case)) == reason


def _set_suite_property(suite: ET.Element, key: str, value: str) -> None:
    holder = suite.find("properties")
    if holder is None:
        holder = ET.Element("properties")
        suite.insert(0, holder)
    for old in [e for e in holder.findall("property") if e.get("name") == key]:
        holder.remove(old)
    ET.SubElement(holder, "property", {"name": key, "value": value})


def _successful_shard_attempts(
    repo: str,
    *,
    run_id: str,
    max_attempt: int,
    commit: str,
    cell: str,
    report_paths: Sequence[Path],
    job_head: str = "",
) -> dict[str, frozenset[str]]:
    os_name, _, py_ver = cell.rpartition("-py")
    job_shas = {commit, job_head} if job_head else {commit}
    report_jobs: dict[str, str] = {}
    for path in report_paths:
        if path.name == "monitor-timing.xml":
            job_name = f"candidate-serial ({os_name}, {py_ver})"
        elif m := re.fullmatch(r"shard-(\d+)\.xml", path.name):
            job_name = release_ci.shard_job_name(os_name, py_ver, m.group(1))
        else:
            raise ValueError(f"unrecognized shard report filename {path.name}")
        report_jobs[path.name] = job_name

    required_jobs = set(report_jobs.values())
    jobs_by_attempt: dict[str, dict[int, dict[str, Any]]] = {name: {} for name in required_jobs}
    first_attempt_by_id: dict[int, int] = {}
    first_attempt_by_execution: dict[tuple[str, ...], int] = {}
    for att in range(1, max_attempt + 1):
        jobs = release_ci.github_rows(f"repos/{repo}/actions/runs/{run_id}/attempts/{att}/jobs", "jobs")
        for job in jobs:
            name = str(job.get("name", ""))
            if name not in required_jobs:
                continue
            reported = job.get("run_attempt")
            producing_attempt = att if reported is None else int(str(reported))
            if not 1 <= producing_attempt <= att:
                raise ValueError(f"job {name!r} has invalid producing attempt {producing_attempt} in attempt {att}")
            job_id = job.get("id")
            execution = release_ci.job_execution_key(job)
            if execution is not None:
                producing_attempt = first_attempt_by_execution.setdefault(execution, producing_attempt)
            if isinstance(job_id, int):
                # Some listings also repeat the same ID for a carried-over job.
                producing_attempt = first_attempt_by_id.setdefault(job_id, producing_attempt)
            elif reported is None:
                raise ValueError(f"job {name!r} is missing its ID and producing attempt")
            jobs_by_attempt[name].setdefault(producing_attempt, job)

    attempts: dict[str, frozenset[str]] = {}
    for filename, job_name in report_jobs.items():
        history = jobs_by_attempt[job_name]
        if not history:
            raise ValueError(f"missing effective job {job_name!r} in run {run_id}")
        failed = {
            att for att, job in history.items()
            if job.get("head_sha") in job_shas
            and str(job.get("run_id")) == run_id
            and job.get("status") == "completed"
            and job.get("conclusion") != "success"
        }
        successful = {
            str(att) for att, job in history.items()
            if job.get("head_sha") in job_shas
            and str(job.get("run_id")) == run_id
            and job.get("status") == "completed"
            and job.get("conclusion") == "success"
        }
        successful = frozenset(a for a in successful if int(a) > max(failed, default=0))
        att = max(history)
        if str(att) not in successful:
            raise ValueError(f"job {job_name!r} in attempt {att} is not a successful completed job for {commit}")
        # A retained artifact can still come from an earlier successful job.
        attempts[filename] = successful
    return attempts


def verify_required_cases(report: ET.Element, manifest: Path = REQUIRED_RELEASE_CASES) -> None:
    required = {line.strip() for line in manifest.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")}
    if not required:
        raise ValueError(f"{manifest}: no required release cases")
    passed = {
        _testcase_node_id(case) for case in report.iter("testcase")
        if all(case.find(tag) is None for tag in ("failure", "error", "skipped"))
    }
    if missing := sorted(required - passed):
        raise ValueError(f"missing passing required release cases: {missing}")


def candidate_shard_attempts(
    repo: str, *, run_id: int, attempt: int, tested: str, cell: str, plan: dict[str, Any], job_head: str = "",
) -> dict[str, frozenset[str]]:
    return _successful_shard_attempts(
        repo, run_id=str(run_id), max_attempt=attempt, commit=tested, cell=cell,
        report_paths=[Path(name) for name in candidate_shard_filenames(plan, cell)], job_head=job_head,
    )


def candidate_shard_filenames(plan: dict[str, Any], cell: str) -> list[str]:
    names = [f"shard-{index}.xml" for index in release_ci.shard_indices(plan)]
    if any(entry.get("serial") for entry in plan["cells"] if f"{entry['os']}-py{entry['python']}" == cell):
        names.append("monitor-timing.xml")
    return names


def _candidate_suite_sources(
    suites: list[ET.Element], plan: dict[str, Any], cell: str, path: Path,
) -> list[str]:
    # Suites carrying producer stamps have no shard index. Recreate the protected
    # partition from their union to identify each suite's producing job.
    case_groups = [[_testcase_node_id(case) for case in suite.findall("testcase")] for suite in suites]
    serial = [suite.get("name") == "monitor-timing" for suite in suites]
    node_ids = [node for ids, is_serial in zip(case_groups, serial, strict=True) if not is_serial for node in ids]
    indices = release_ci.shard_indices(plan)
    partitions = pack_shards(
        node_ids, weights=plan.get("weights", {}), default_weight=float(plan.get("default_weight", 0.5)),
        shard_count=len(indices),
    )
    filenames = {frozenset(nodes): f"shard-{index}.xml" for index, nodes in enumerate(partitions, 1)}
    sources = ["monitor-timing.xml" if is_serial else filenames.get(frozenset(ids), "")
               for ids, is_serial in zip(case_groups, serial, strict=True)]
    expected = set(candidate_shard_filenames(plan, cell))
    if len(sources) != len(expected) or set(sources) != expected:
        raise ValueError(f"{path.name}: JUnit suites do not match the protected shard partition for {cell}")
    return sources


def verify_candidate_report(
    report: ET.Element,
    path: Path,
    *,
    tested: str,
    run_id: int | str,
    attempt: int | str | None,
    cell: str,
    required_cases: Path,
    shard_plan: dict[str, Any] | None = None,
    shard_history: Callable[[int], Mapping[str, frozenset[str]]] | None = None,
) -> None:
    """Check every suite against the expected merge and require the pinned release cases."""
    if attempt is None:
        raise ValueError(f"{path.name}: missing effective candidate merge for {cell}")
    suites = list(report.iter("testsuite"))
    if not suites:
        raise ValueError(f"{path.name}: JUnit contains no testsuite element")
    expected = _shard_bindings(tested, str(run_id), str(attempt), cell)
    can_verify_shards = shard_history is not None and shard_plan is not None and shard_plan.get("schema_version") == 2
    attempts: list[str] = []
    for suite in suites:
        props = {prop.get("name", ""): prop.get("value", "") for prop in suite.findall("properties/property")}
        for key, value in expected.items():
            if props.get(key) == value:
                continue
            if key == "shard.attempt" and can_verify_shards:
                producing = props.get(key, "")
                if re.fullmatch(r"[1-9][0-9]*", producing) and int(producing) < int(attempt):
                    continue
            raise ValueError(f"{path.name} report differs from its effective run, attempt or cell: "
                             f"{key} {props.get(key)!r} != {value!r}")
        attempts.append(props["shard.attempt"])
    if shard_history is not None and shard_plan and any(value != str(attempt) for value in attempts):
        sources = _candidate_suite_sources(suites, shard_plan, cell, path)
        history = shard_history(int(attempt))
        for source, producing in zip(sources, attempts, strict=True):
            if producing not in history.get(source, frozenset()):
                raise ValueError(f"{path.name}: {source} shard.attempt {producing!r} has no matching successful job")
    try:
        verify_required_cases(report, required_cases)
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc


def verify_and_merge_shards(
    report_paths: Sequence[Path],
    expected_ids: Sequence[str],
    *,
    commit: str,
    run_id: str,
    attempt: str,
    cell: str,
    out_path: Path | None = None,
    effective_attempts: Mapping[str, str | frozenset[str]] | None = None,
    required_cases: Path | None = None,
) -> ET.ElementTree:
    if not report_paths:
        raise ValueError("no shard or serial JUnit reports provided")
    merged = ET.Element("testsuites")
    seen_ids: set[str] = set()
    expected_set = set(expected_ids)
    for path in report_paths:
        if effective_attempts is not None and path.name not in effective_attempts:
            raise ValueError(f"{path}: missing effective attempt for {path.name}")
        allowed = effective_attempts[path.name] if effective_attempts is not None else attempt
        allowed_attempts = frozenset({allowed}) if isinstance(allowed, str) else allowed
        root = ET.parse(path).getroot()
        props = _suite_properties(root)
        producing_attempt = props.get("shard.attempt", "")
        if producing_attempt not in allowed_attempts:
            raise ValueError(f"{path}: provenance mismatch for shard.attempt: "
                             f"{producing_attempt!r} not in {sorted(allowed_attempts)}")
        if not 1 <= int(producing_attempt) <= int(attempt):
            raise ValueError(f"{path}: invalid producing attempt {producing_attempt} for merge attempt {attempt}")
        expected_props = _shard_bindings(commit, run_id, producing_attempt, cell)
        for key, val in expected_props.items():
            if props.get(key) != val:
                raise ValueError(f"{path}: provenance mismatch for {key}: {props.get(key)!r} != {val!r}")
        suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
        for suite in suites:
            for case in suite.findall("testcase"):
                if case.find("failure") is not None or case.find("error") is not None:
                    raise ValueError(f"{path}: testcase {_testcase_node_id(case)} failed or errored")
                if not _is_allowed_skip(case, ALLOWED_SKIPS):
                    raise ValueError(f"{path}: testcase {_testcase_node_id(case)} was skipped")
                nid = _testcase_node_id(case)
                if nid in seen_ids:
                    raise ValueError(f"{path}: duplicate testcase node ID {nid}")
                seen_ids.add(nid)
            # The merged artifact carries the merge attempt. Producer stamps were checked above.
            _set_suite_property(suite, "shard.attempt", attempt)
            merged.append(suite)
    missing = sorted(expected_set - seen_ids)
    unexpected = sorted(seen_ids - expected_set)
    if missing or unexpected:
        raise ValueError(f"shard union mismatch: missing={missing}, unexpected={unexpected}")
    if required_cases is not None:
        verify_required_cases(merged, required_cases)
    tree = ET.ElementTree(merged)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        pending = out_path.with_suffix(".xml.tmp")
        tree.write(pending, encoding="utf-8", xml_declaration=True)
        pending.replace(out_path)
    return tree


def verify_marker_inventory(inventory: Path, *, repo: Path | None = None) -> int:
    root = repo or Path.cwd()
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", "pyproject.toml", "--collect-only", "-q", "-m", "platform_sensitive", "-o", "addopts="],
        cwd=root, env=env, check=False, capture_output=True, text=True, timeout=120,
    )
    if proc.returncode:
        raise ValueError(f"pytest collection failed: {proc.stderr.strip() or proc.stdout.strip()}")
    expected = {line.strip() for line in inventory.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")}
    observed: set[str] = set()
    for line in proc.stdout.splitlines():
        node = line.strip().split("::", 1)[0].replace("\\", "/").removeprefix("./")
        if node.endswith(".py"):
            observed.add(node[:-3].replace("/", "."))
    if observed != expected:
        raise ValueError(f"platform-sensitive inventory mismatch: missing={sorted(observed - expected)}, stale={sorted(expected - observed)}")
    return len(observed)


def verify_ci_results(
    event: str,
    full_matrix: bool,
    windows_suite: str,
    results: dict[str, str],
    *,
    release_pr_light: bool = False,
    reuse: bool = False,
    tree_reuse: bool = False,
) -> None:
    if tree_reuse:
        if event != "push" or full_matrix or windows_suite != "skip" or reuse or release_pr_light:
            raise ValueError("tree reuse is only valid on a main push with skipped Windows suite")
        expected = {"compatibility-smoke", "pytest-oracle-compat"}
    elif reuse:
        expected = {"candidate-reuse"}
        if event != "push" or full_matrix or windows_suite != "skip":
            raise ValueError("reuse is only valid on a main push with skipped Windows suite")
    elif release_pr_light:
        expected = {"compatibility-smoke", "pytest-oracle-compat"}
        if event != "pull_request" or full_matrix or windows_suite != "skip":
            raise ValueError("release_pr_light is only valid on a non-matrix pull request")
    elif full_matrix:
        if windows_suite != "skip":
            raise ValueError("matrix route requires the separate Windows suite to be skipped")
        expected = {"pytest-oracle-compat", *SHARD_LANES}
    else:
        if windows_suite == "docs" and event in {"pull_request", "push"}:
            suite_lanes = ("windows-docs",)
        elif windows_suite == "full" and event != "schedule":
            suite_lanes = SHARD_LANES
        else:
            raise ValueError(f"unexpected Windows {windows_suite} selection on {event}")
        expected = {"compatibility-smoke", "pytest-oracle-compat", *suite_lanes}

    missing = sorted(expected - results.keys())
    bad = {name: results.get(name, "missing") for name in expected if results.get(name) != "success"}
    if missing or bad:
        raise ValueError(f"CI results incomplete or unsuccessful: missing={missing}, results={bad}")


def verify_junit(path: Path, inventory: Path) -> None:
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    if not cases:
        raise ValueError("platform-sensitive JUnit contains no test cases")
    skipped = [case for case in cases if case.find("skipped") is not None]
    if skipped:
        raise ValueError(f"platform-sensitive JUnit contains {len(skipped)} skipped/xfail tests")
    expected = {line.strip() for line in inventory.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")}
    observed = {case.get("classname", "") for case in cases}
    missing = sorted(module for module in expected if not any(name.endswith(module) for name in observed))
    if missing:
        raise ValueError(f"platform-sensitive test inventory was not collected: {missing}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    detect = sub.add_parser("detect-windows-suite")
    detect.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    detect.add_argument("--base", default="")
    detect.add_argument("--head", default="HEAD")
    detect.add_argument("--force-full", action="store_true")
    detect.add_argument("--ref", default="")
    detect.add_argument("--repo-slug", default=os.environ.get("GITHUB_REPOSITORY", ""))

    route = sub.add_parser("plan")
    route.add_argument("--event", required=True)
    route.add_argument("--ref", required=True)
    route.add_argument("--base-ref", default="")
    route.add_argument("--base", default="")
    route.add_argument("--head", required=True)
    route.add_argument("--dispatch-matrix", choices=("true", "false"), default="false")
    route.add_argument("--repo-slug", default=os.environ.get("GITHUB_REPOSITORY", ""))
    route.add_argument("--tree-binding-out", type=Path)

    tree_record = sub.add_parser("write-pr-tree-receipt")
    tree_record.add_argument("--out", type=Path, required=True)
    tree_record.add_argument("--repository", required=True)
    tree_record.add_argument("--pr", type=int, required=True)
    tree_record.add_argument("--run-id", type=int, required=True)
    tree_record.add_argument("--attempt", type=int, required=True)
    tree_record.add_argument("--head", required=True)
    tree_record.add_argument("--base", required=True)

    doc_cmd = sub.add_parser("doc-tests", help="list pytest files that reference repository documentation")
    doc_cmd.add_argument("--out", type=Path, default=None)

    push_rec = sub.add_parser("write-push-record")
    push_rec.add_argument("--out", type=Path, required=True)
    push_rec.add_argument("--repository", required=True)
    push_rec.add_argument("--ref", required=True)
    push_rec.add_argument("--before", required=True)
    push_rec.add_argument("--after", required=True)
    push_rec.add_argument("--run-id", required=True)
    push_rec.add_argument("--reuse-run-id", default="")
    push_rec.add_argument("--reuse-run-attempt", default="")
    push_rec.add_argument("--attempt", required=True)

    reuse_cmd = sub.add_parser("verify-reuse")
    reuse_cmd.add_argument("--repo", required=True)
    reuse_cmd.add_argument("--commit", required=True)
    reuse_cmd.add_argument("--base", required=True)
    reuse_cmd.add_argument("--run-id", type=int, required=True)
    reuse_cmd.add_argument("--attempt", type=int, required=True)
    reuse_cmd.add_argument("--junit-dir", type=Path, required=True)

    sel_shard = sub.add_parser("select-shard")
    sel_shard.add_argument("--plan", type=Path, default=DEFAULT_SHARD_PLAN)
    sel_shard.add_argument("--shard", type=int, required=True)
    sel_shard.add_argument("--out", type=Path, required=True)
    sel_shard.add_argument("--serial-timing", choices=("true", "false"), default="true")

    shard_weights = sub.add_parser("shard-weights")
    shard_weights.add_argument("plan", type=Path)
    shard_weights.add_argument("reports", nargs="+", type=Path)
    shard_weights.add_argument("--threshold", type=float, default=3.0)
    shard_weights.add_argument("--source", default="")

    stamp_shard = sub.add_parser("stamp-shard-junit")
    stamp_shard.add_argument("junit", type=Path)
    stamp_shard.add_argument("--commit", required=True)
    stamp_shard.add_argument("--run-id", required=True)
    stamp_shard.add_argument("--attempt", required=True)
    stamp_shard.add_argument("--cell", required=True)

    merge_shards = sub.add_parser("verify-and-merge-shards")
    merge_shards.add_argument("reports", nargs="+", type=Path)
    merge_shards.add_argument("--commit", required=True)
    merge_shards.add_argument("--run-id", required=True)
    merge_shards.add_argument("--attempt", required=True)
    merge_shards.add_argument("--cell", required=True)
    merge_shards.add_argument("--repo", default="")
    merge_shards.add_argument("--job-head", default="", help="PR head SHA that Actions may report for merge-ref jobs")
    merge_shards.add_argument("--serial-timing", choices=("true", "false"), default="false")
    merge_shards.add_argument("--out", type=Path, required=True)

    required = sub.add_parser("verify-required-cases")
    required.add_argument("junit", type=Path)
    verify = sub.add_parser("verify-junit")
    verify.add_argument("junit", type=Path)
    verify.add_argument("--inventory", type=Path, default=Path("ci/platform_sensitive_tests.txt"))
    marker = sub.add_parser("verify-marker-inventory")
    marker.add_argument("--inventory", type=Path, default=Path("ci/platform_sensitive_tests.txt"))
    aggregate = sub.add_parser("verify-ci-results")
    aggregate.add_argument("--event", required=True)
    aggregate.add_argument("--matrix", choices=("true", "false"), default="false")
    aggregate.add_argument("--windows-suite", required=True)
    aggregate.add_argument("--release-pr-light", choices=("true", "false"), default="false")
    aggregate.add_argument("--reuse", choices=("true", "false"), default="false")
    aggregate.add_argument("--tree-reuse", choices=("true", "false"), default="false")
    for lane in CHECK_LANES:
        aggregate.add_argument(f"--{lane}-result", default="")

    args = parser.parse_args(argv)
    if args.command == "detect-windows-suite":
        suite = windows_suite(args.event, args.base, args.head, args.force_full, ref=args.ref, repo_slug=args.repo_slug)
        print(f"windows_suite={suite}")
        return 0
    try:
        if args.command == "plan":
            for name, value in plan(
                args.event, args.ref, args.base, args.head,
                args.dispatch_matrix == "true",
                repo=Path.cwd(), base_ref=args.base_ref, repo_slug=args.repo_slug,
                tree_binding_out=args.tree_binding_out,
            ).items():
                print(f"{name}={value}")
        elif args.command == "write-pr-tree-receipt":
            write_pr_tree_receipt(args.out, root=Path.cwd(), repository=args.repository, pr=args.pr,
                                  run_id=args.run_id, attempt=args.attempt, head=args.head, base=args.base)
        elif args.command == "doc-tests":
            selected = doc_tests(Path.cwd())
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text("\n".join(selected) + "\n", encoding="utf-8")
            else:
                print(*selected, sep="\n")
        elif args.command == "write-push-record":
            write_push_record(
                args.out, repository=args.repository, ref=args.ref,
                before=args.before, after=args.after, run_id=args.run_id, attempt=args.attempt,
                reuse_run_id=args.reuse_run_id, reuse_run_attempt=args.reuse_run_attempt,
            )
        elif args.command == "verify-reuse":
            verify_reuse(
                repo=args.repo, commit=args.commit, base=args.base,
                run_id=args.run_id, attempt=args.attempt, junit_dir=args.junit_dir, root=Path.cwd(),
            )
        elif args.command == "select-shard":
            select_shard(
                args.plan, args.shard, args.out, repo=Path.cwd(),
                serial_timing=args.serial_timing == "true",
            )
        elif args.command == "shard-weights":
            resolved, missing = update_shard_weights(
                args.plan,
                args.reports,
                repo=Path.cwd(),
                threshold=args.threshold,
                source=args.source,
            )
            print(f"resolved={resolved} missing={missing}")
        elif args.command == "stamp-shard-junit":
            stamp_shard_junit(
                args.junit, commit=args.commit, run_id=args.run_id, attempt=args.attempt, cell=args.cell,
            )
        elif args.command == "verify-and-merge-shards":
            expected = collect_node_ids(Path.cwd(), serial_timing=args.serial_timing == "true")
            eff = (
                _successful_shard_attempts(
                    args.repo,
                    run_id=args.run_id,
                    max_attempt=int(args.attempt),
                    commit=args.commit,
                    cell=args.cell,
                    report_paths=args.reports,
                    job_head=args.job_head,
                )
                if args.repo
                else None
            )
            verify_and_merge_shards(
                args.reports, expected, commit=args.commit, run_id=args.run_id,
                attempt=args.attempt, cell=args.cell, out_path=args.out,
                effective_attempts=eff, required_cases=REQUIRED_RELEASE_CASES,
            )
        elif args.command == "verify-required-cases":
            verify_required_cases(ET.parse(args.junit).getroot(), REQUIRED_RELEASE_CASES)
        elif args.command == "verify-junit":
            verify_junit(args.junit, args.inventory)
        elif args.command == "verify-marker-inventory":
            verify_marker_inventory(args.inventory)
        else:
            results = {lane: getattr(args, lane.replace("-", "_") + "_result") for lane in CHECK_LANES}
            verify_ci_results(
                args.event, args.matrix == "true", args.windows_suite,
                {name: value for name, value in results.items() if value},
                release_pr_light=args.release_pr_light == "true",
                reuse=args.reuse == "true",
                tree_reuse=args.tree_reuse == "true",
            )
    except (OSError, subprocess.SubprocessError, ET.ParseError, ValueError) as exc:
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
