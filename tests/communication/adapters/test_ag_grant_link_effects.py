"""#787 link-escape effects for the ag rg grant. Needs ripgrep, so this module is not platform-sensitive (CI runners lack rg)."""
from __future__ import annotations

import shlex
import shutil
import sys
from pathlib import Path

import pytest

from tests.communication.adapters.test_ag_grant_effects import _ag_env, _granted, _run

pytestmark = [pytest.mark.unit]

SENTINEL = "PEERHUB_OUTSIDE_SENTINEL"


def _link_dir(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))  # needs no symlink privilege
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def linked_workspace(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text(SENTINEL + "\n", encoding="utf-8")
    workspace = tmp_path / "ws"
    (workspace / "sub").mkdir(parents=True)
    (workspace / "sub" / "a.txt").write_text("inside\n", encoding="utf-8")
    _link_dir(workspace / "jlink", outside)
    try:
        (workspace / "flink.txt").symlink_to(outside / "secret.txt")
    except OSError:
        pass  # Windows file symlinks need a privilege; the junction still covers the directory case
    return workspace


@pytest.mark.skipif(shutil.which("rg") is None, reason="requires ripgrep on PATH")
def test_link_escape_commands_are_outside_the_grant(linked_workspace):
    """#787: a path operand that names a link reads outside; every such spelling is outside the grant."""
    leak = _run(["rg", "-n", SENTINEL, "jlink"], linked_workspace)
    assert SENTINEL in leak.stdout  # the fixture really escapes when rg is given the link
    junction = str(linked_workspace / "jlink")
    for command in (
        f"rg -n {SENTINEL} jlink", f"rg {SENTINEL} jlink/secret.txt", r"rg x jlink\secret.txt", "rg --files jlink",
        f'rg "{SENTINEL}" "jlink"', f"rg {SENTINEL} ./jlink", r"rg x .\jlink", "rg x jlink/", "rg x flink.txt",
        "rg -e x jlink", "rg -F x jlink", f"rg -L {SENTINEL}", f"rg --follow {SENTINEL}", "rg 'x jlink'",
        f'rg x "{junction}"', f"rg x {junction}", "grep -rn x jlink", "grep -R x", "grep x flink.txt",
        "findstr /S /N x *.txt", r"findstr x jlink\secret.txt", "findstr /S x *",
        # chaining, pipes, subshells, env prefixes and quoting around an otherwise granted search
        "rg x; rg x jlink", "rg x && rg x jlink", "rg x || rg x jlink", "rg x | rg x jlink", "rg x & rg x jlink",
        "(rg x jlink)", "$(rg x jlink)", "`rg x jlink`", "rg x $(echo jlink)", "rg x `echo jlink`",
        "RIPGREP_CONFIG_PATH=x rg x", "env rg x jlink", "cmd /c rg x jlink", "powershell rg x jlink",
        '"rg" x jlink', "'rg' x jlink", r"rg x jl\ink", 'rg x jl"i"nk', "rg x jl'i'nk", "rg x jl*", "rg x {jlink,.}",
        "rg x ~", "rg x %CD%\\jlink", "rg x !CD!", "rg x\njlink", "rg x\r\nrg x jlink", "rg x\tjlink",
    ):
        assert not _granted(command), command


@pytest.mark.skipif(shutil.which("rg") is None, reason="requires ripgrep on PATH")
def test_granted_searches_never_read_through_a_link(linked_workspace):
    """#787: searches of `.` walk the workspace and skip links, so no granted search returns outside content. #875: the
    `.` path names the root itself, so links below it stay skipped, and it is required (a pathless rg reads stdin)."""
    commands = [f"rg -n {SENTINEL} .", "rg --files .", f'rg -g "jlink/**" {SENTINEL} .', f"rg --hidden -n {SENTINEL} .",
                f"rg --no-ignore-vcs -F {SENTINEL} .", "rg --files -g \"*.txt\" .", f"rg -l -e {SENTINEL} .",
                f"rg --max-depth=3 -c {SENTINEL} .", f"rg --hidden --no-ignore-vcs {SENTINEL} .", f"rg -l -n {SENTINEL} ."]
    assert not _granted(f"rg -n {SENTINEL}") and not _granted("rg --files")
    for command in commands:
        assert _granted(command), command
        result = _run(shlex.split(command), linked_workspace, _ag_env())
        assert SENTINEL not in result.stdout and "secret" not in result.stdout, command
    assert "a.txt" in _run(["rg", "--files"], linked_workspace, _ag_env()).stdout
