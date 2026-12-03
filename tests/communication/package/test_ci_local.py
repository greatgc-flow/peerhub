import os
from pathlib import Path

import pytest
import yaml

@pytest.fixture
def ci_local():
    from tools import ci_local

    return ci_local


@pytest.mark.parametrize(("paths", "expected"), [
    (["docs/feedback-loop.md"], "docs"),
    (["docs/feedback-loop.md", "peerhub/cli/main.py"], "full"),
    (["docs/requirements.md"], "full"),
    (["docs/model-profiles/README.md"], "full"),
    (["docs/m1_spec/example.md"], "full"),
    (["docs/design/release-path-0.30.5.md"], "full"),
    (["README.md"], "full"),
    ([], "full"),
])
def test_local_prose_classification_fails_closed(ci_local, monkeypatch, paths, expected):
    def git(root, *args):
        if args[0] == "rev-parse":
            return "a" * 40 + "\n"
        return "\0".join(paths) if args[0] == "ls-files" else ""

    monkeypatch.setattr(ci_local, "git_output", git)
    assert ci_local.local_suite(Path.cwd(), "HEAD") == expected


def test_temp_launch_uses_fresh_root_for_pytest_and_children(ci_local, monkeypatch, tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    seen = []

    def run(command, *, cwd, env, check):
        seen.append((command, cwd, env))
        return type("Result", (), {"returncode": 7})()

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    for _ in range(2):
        assert ci_local.run_tests(checkout, ["-q"]) == 7
    roots = [Path(env["TEMP"]) for _, _, env in seen]
    assert roots[0] != roots[1]
    for (command, cwd, env), root in zip(seen, roots, strict=True):
        assert cwd == checkout and root.parent == tmp_path
        assert root.name.startswith("ph-")
        assert env["TEMP"] == env["TMP"] == env["TMPDIR"]
        assert command[-3:] == ["--basetemp", os.fspath(root / "p"), "-q"]
        assert ci_local.temp_finished(root, checkout)
    monkeypatch.setenv("RUNNER_TEMP", str(checkout))
    with pytest.raises(ValueError, match="outside"):
        ci_local.run_tests(checkout, ["-q"])


def test_hosted_pytest_uses_runner_owned_temp_launcher():
    for name in ("ci.yml", "publish.yml"):
        workflow = yaml.safe_load(Path(".github/workflows", name).read_text(encoding="utf-8"))
        lines = [line for job in workflow["jobs"].values() for step in job.get("steps", [])
                 for line in step.get("run", "").splitlines() if "-m pytest -c pyproject.toml" in line]
        assert lines
        assert all("tools.ci_local test -- python -u -m pytest" in line for line in lines)


def test_short_temp_preflights_nested_rel005(ci_local, tmp_path_factory):
    case = (
        "tests/communication/package/test_rel_ci_dag.py"
        "::test_rel_005_live_and_soak_tests_are_deselected_by_the_default_command"
    )
    assert ci_local.main([
        "test", "--temp-parent", str(tmp_path_factory.getbasetemp()),
        "--", "python", "-u", "-m", "pytest", "-c", "pyproject.toml",
        "-q", "-p", "no:cacheprovider", case,
    ]) == 0


def test_inventory_reports_only_safe_session_candidates(ci_local, monkeypatch):
    root = Path.cwd()
    clean, dirty, locked, detached = [root.parent / name for name in ("clean", "dirty", "locked", "detached")]
    sha = "a" * 40

    def git(workspace, *args):
        if args[:2] == ("worktree", "list"):
            return "".join(f"worktree {path}\0HEAD {sha}\0{detail}\0\0" for path, detail in [
                (root, "branch refs/heads/main"), (clean, "branch refs/heads/lane/clean"),
                (dirty, "branch refs/heads/lane/dirty"), (locked, "locked owner"),
                (detached, "detached"),
            ])
        if args[:2] == ("--no-optional-locks", "status"):
            return "?? untracked\0" if workspace == dirty else ""
        if args[0] == "for-each-ref":
            return "refs/heads/lane/delivered\nrefs/heads/lane/clean\n"
        raise AssertionError(args)

    monkeypatch.setattr(ci_local, "git_output", git)
    monkeypatch.setattr(ci_local, "is_merged", lambda *_: True)
    monkeypatch.setattr(ci_local, "worker_state", lambda pids: "stopped" if pids else "unknown")
    monkeypatch.setattr(ci_local, "temp_finished", lambda path, repo: path.name == "done")
    branches = ["lane/delivered", "lane/clean", "main"]
    paths = [clean, dirty, locked, detached]
    temps = [root.parent / "done", root.parent / "busy"]
    rows = ci_local.inventory(root, paths, branches, temps, [123], "refs/remotes/origin/main")
    assert [row["cleanup_candidate"] for row in rows] == [True, False, False, True, True, False, False, True, False]
    assert rows[1]["dirty"] is True
    assert rows[2]["locked"] is True
    assert rows[4]["merged"] is True and rows[4]["liveness"] == "stopped"
    assert not ci_local.inventory(root, [clean], [], [], [], "HEAD")[0]["cleanup_candidate"]


def test_release_run_retires_ci_first_option(capsys):
    from tools.release_flow import main

    with pytest.raises(SystemExit) as exc:
        main(["run", "--version", "0.30.5", "--ci-first", "--dry-run"])
    assert exc.value.code == 2
    assert "unrecognized arguments: --ci-first" in capsys.readouterr().err
