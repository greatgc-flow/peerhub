"""Pins for the writer's local pre-PR command."""

from pathlib import Path
from subprocess import CompletedProcess

import pytest

from tools import ci_check_tracked_text, ci_local, command_inventory

FOCUSED = "tests/tools/test_pre_pr.py"


def use_paths(monkeypatch: pytest.MonkeyPatch, *paths: str) -> None:
    def git_output(_root: Path, *args: str) -> str:
        if args[0] == "rev-parse":
            return "a" * 40 + "\n"
        if args[0] == "ls-files":
            return "\0".join(paths) + "\0"
        return ""

    monkeypatch.setattr(ci_local, "git_output", git_output)


@pytest.mark.parametrize("changed_path", ["docs/example.md", "peerhub/cli/app.py"])
def test_pre_pr_rejects_tracked_crlf(
    changed_path: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    use_paths(monkeypatch, changed_path)

    def git(_cmd: list[str], *, timeout: int) -> bytes:
        assert timeout > 0
        return b"i/lf w/crlf attr/text=auto eol=lf\tREADME.md\0"

    def run(_root: Path, check: ci_local.PrePRCheck) -> int:
        assert check.args == ("-m", "tools.ci_check_tracked_text")
        return ci_check_tracked_text.main([])

    monkeypatch.setattr(ci_check_tracked_text.subprocess, "check_output", git)
    monkeypatch.setattr(ci_local, "run_pre_pr_check", run)
    assert ci_local.main(["pre-pr", "--base", "origin/main"]) == 1
    output = capsys.readouterr().out
    assert "Tracked text must use LF (worktree): README.md" in output
    assert "FAIL tracked-text-lf (exit 1)" in output


def test_pre_pr_regenerates_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    paths_by_scope = {
        ("diff", "--no-renames", "--name-only", "-z", "a" * 40, "HEAD", "--"): "peerhub/cli/app.py",
        ("diff", "--no-renames", "--name-only", "-z", "--cached", "HEAD", "--"): "docs/m1_spec/START_HERE.md",
        ("diff", "--no-renames", "--name-only", "-z", "--"): "peerhub/cli/lessons.py",
        ("ls-files", "--others", "--exclude-standard", "-z"): FOCUSED,
    }

    def git_output(_root: Path, *args: str) -> str:
        return "a" * 40 + "\n" if args[0] == "rev-parse" else paths_by_scope[args] + "\0"

    inventory = tmp_path / "docs/implementation/command_inventory.json"
    inventory.parent.mkdir(parents=True)
    inventory.write_bytes(b"{}\n")
    seal = tmp_path / "docs/m1_spec/MANIFEST.json"
    seal.parent.mkdir(parents=True)
    monkeypatch.setattr(ci_local, "git_output", git_output)
    monkeypatch.setattr(command_inventory, "INVENTORY", inventory)
    monkeypatch.setattr(ci_local, "ROOT", tmp_path)
    commands: list[list[str]] = []

    def run(args: list[str], *, cwd: Path, check: bool, timeout: int) -> CompletedProcess[str]:
        assert cwd == tmp_path and not check and timeout > 0
        commands.append(args[1:])
        status = 0
        if args[1:3] == ["-m", "tools.command_inventory"]:
            status = command_inventory.main(args[3:])
        if args[1] == "docs/m1_spec/tools/seal_package.py":
            seal.write_bytes(b"sealed\n")
        return CompletedProcess(args, status)

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    args = ["pre-pr", "--base", "origin/main", "--test", FOCUSED]
    assert ci_local.main(args) == 0
    first = capsys.readouterr().out
    assert "committed: peerhub/cli/app.py" in first
    assert "staged: docs/m1_spec/START_HERE.md" in first
    assert "unstaged: peerhub/cli/lessons.py" in first
    assert f"untracked: {FOCUSED}" in first
    assert "Regenerated docs/implementation/command_inventory.json" in first
    assert "Regenerated docs/m1_spec/MANIFEST.json" in first
    assert ["-m", "tools.ci_platform", "verify-marker-inventory", "--inventory",
            "ci/platform_sensitive_tests.txt"] in commands
    assert ["-m", "tools.cli_snapshot", "--update"] in commands
    assert ["-m", "tools.cli_snapshot", "--check"] in commands
    assert ["-m", "tests.communication.fixtures.monitor.regenerate_plain_sections", "--all"] in commands
    assert ["-m", "pyright"] in commands
    assert commands[-1][-2:] == ["--", FOCUSED]
    before = inventory.read_bytes(), seal.read_bytes()
    assert before[0] == command_inventory.render(command_inventory.derive()).encode()

    assert ci_local.main(args) == 0
    assert "Regenerated " not in capsys.readouterr().out
    assert (inventory.read_bytes(), seal.read_bytes()) == before


@pytest.mark.parametrize(("failure", "node"), [
    ("recovery-registry", "test_inventory_driven_ask_path_outcomes_cover_entire_registry"),
    ("extension-registration", "test_the_gate_module_lists_name_only_real_extension_modules_and_never_the_m1_modules"),
])
def test_pre_pr_rejects_unregistered_recovery_and_extension(
    failure: str, node: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    use_paths(monkeypatch, "peerhub/extensions/new_module.py")
    seen: list[ci_local.PrePRCheck] = []

    def run(_root: Path, check: ci_local.PrePRCheck) -> int:
        seen.append(check)
        return int(any(arg.endswith(f"::{node}") for arg in check.args))

    monkeypatch.setattr(ci_local, "run_pre_pr_check", run)
    assert ci_local.main(["pre-pr", "--base", "origin/main"]) == 1
    assert seen[-1].name == failure
    assert all(not check.outputs for check in seen)
    output = capsys.readouterr().out
    assert f"FAIL {failure} (exit 1)" in output
    assert "NOT RUN provider-branch-ratchet: pending after failure" in output


@pytest.mark.parametrize("failure", ["pyright", "integration-manifest"])
def test_pre_pr_reports_pyright_and_manifest_failure(
    failure: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    use_paths(monkeypatch, "tools/ci_local.py", FOCUSED)

    def run(_root: Path, check: ci_local.PrePRCheck) -> int:
        if check.name == "pyright":
            assert check.args == ("-m", "pyright", "peerhub", FOCUSED, "tools/ci_local.py")
        if check.name == "integration-manifest":
            assert check.args[-1].endswith("test_integration_manifest.py::test_public_integration_manifest")
            assert not check.outputs
        return 1 if check.name == failure else 0

    monkeypatch.setattr(ci_local, "run_pre_pr_check", run)
    assert ci_local.main(["pre-pr", "--base", "origin/main", "--test", FOCUSED]) == 1
    output = capsys.readouterr().out
    assert f"FAIL {failure} (exit 1)" in output
    assert "NOT RUN focused-tests: pending after failure" in output
    if failure == "integration-manifest":
        assert "review CLI/API and hash changes against their sources" in output
        assert "NOT RUN pyright: pending after failure" in output


def test_incomplete_sandbox_run_requires_host_completion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    use_paths(monkeypatch, "docs/design/example.md")
    seen: list[str] = []

    def run(_root: Path, check: ci_local.PrePRCheck) -> int:
        seen.append(check.name)
        return 0

    monkeypatch.setattr(ci_local, "run_pre_pr_check", run)
    args = ["pre-pr", "--base", "origin/main", "--test", FOCUSED]
    assert ci_local.main([*args, "--not-run", "focused-tests"]) == 2
    expected = ["tracked-text-lf", "platform-marker-inventory", "prose-links", "changelog-fragments"]
    assert seen == expected
    output = capsys.readouterr().out
    assert "NOT RUN focused-tests: unavailable in this environment" in output
    assert "Host completion required" in output
    assert ci_local.main(args) == 0
    assert seen == [*expected, *expected, "focused-tests"]


def test_pre_pr_records_generator_and_host_gate_durations_separately(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    use_paths(monkeypatch, "peerhub/cli/app.py")
    clock = [0.0]

    def run(_root: Path, check: ci_local.PrePRCheck) -> int:
        clock[0] += 1.5 if check.outputs else 0.25
        return 0

    monkeypatch.setattr(ci_local, "run_pre_pr_check", run)
    monkeypatch.setattr(ci_local.time, "monotonic", lambda: clock[0])
    checks = ci_local.pre_pr_checks(ci_local.ROOT, {"peerhub/cli/app.py"}, [])
    expected_gen = 1.5 * sum(bool(c.outputs) for c in checks)
    expected_gate = 0.25 * sum(not c.outputs for c in checks)
    assert expected_gen > 0 and expected_gate > 0
    assert ci_local.main(["pre-pr", "--base", "origin/main"]) == 0
    output = capsys.readouterr().out
    assert f"Durations: generators {expected_gen:.2f}s, host-gates {expected_gate:.2f}s" in output
