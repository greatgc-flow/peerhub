"""#787 and #788: run granted search and Git display commands for real under ag's grant and child environment."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.common import launch_environment
from tests.communication.adapters.test_tool_grants import _ag_command_patterns

pytestmark = [pytest.mark.unit, pytest.mark.platform_sensitive]

SENTINEL = "PEERHUB_OUTSIDE_SENTINEL"


def _grants() -> list[list]:
    ag = AgSpec()
    return [_ag_command_patterns(ag.argv(None, None, "x", writable=writable)) for writable in (False, True)]


def _granted(command: str) -> bool:
    """True only when both modes grant the command; False only when neither does."""
    matches = {any(pattern.fullmatch(command) for pattern in patterns) for patterns in _grants()}
    assert len(matches) == 1, command
    return matches.pop()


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


def _run(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=False)


def _ag_env(base: dict[str, str] | None = None) -> dict[str, str]:
    return launch_environment(AgSpec(), dict(os.environ) if base is None else base, model_turn=True)


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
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


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
def test_granted_searches_never_read_through_a_link(linked_workspace):
    """#787: path-less searches walk the workspace and skip links, so no granted search returns outside content."""
    commands = [f"rg -n {SENTINEL}", "rg --files", f'rg -g "jlink/**" {SENTINEL}', f"rg --hidden -n {SENTINEL}",
                f"rg --no-ignore-vcs -F {SENTINEL}", "rg --files -g \"*.txt\"", f"rg -l -e {SENTINEL}",
                f"rg --max-depth=3 -c {SENTINEL}"]
    for command in commands:
        assert _granted(command), command
        result = _run(shlex.split(command), linked_workspace, _ag_env())
        assert SENTINEL not in result.stdout and "secret" not in result.stdout, command
    assert "a.txt" in _run(["rg", "--files"], linked_workspace, _ag_env()).stdout


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return _run(["git", *args], repo, env)


@pytest.fixture
def fsmonitor_repo(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    base = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    repo = tmp_path / "repo"
    (repo / "d").mkdir(parents=True)
    (repo / "f.txt").write_text("a\n", encoding="utf-8")
    (repo / "d" / "x.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, "init", "-q", env=base).returncode == 0
    _git(repo, "add", ".", env=base)
    assert _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", env=base).returncode == 0
    marker = tmp_path / "hook-ran.txt"
    hook = tmp_path / "hook.py"
    hook.write_text(f"open({str(marker)!r}, 'a').write('ran')\n", encoding="utf-8")
    command = f'"{Path(sys.executable).as_posix()}" "{hook.as_posix()}"'
    _git(repo, "config", "core.fsmonitor", command, env=base)
    # A stray parent -c override must not bring the hook back.
    base["GIT_CONFIG_PARAMETERS"] = f"'core.fsmonitor'='{command}'"
    return repo, marker, base


def _effects(repo: Path, marker: Path, command: str, env: dict[str, str], age_days: int) -> tuple[bool, bool]:
    """(index bytes changed, fsmonitor hook ran) for one command after a stat-only change to a tracked file."""
    stamp = time.time() - 86400 * age_days
    os.utime(repo / "f.txt", (stamp, stamp))
    before = (repo / ".git" / "index").read_bytes()
    marker.unlink(missing_ok=True)
    result = _run(shlex.split(command), repo, env)
    assert result.returncode == 0, (command, result.stderr)
    return (repo / ".git" / "index").read_bytes() != before, marker.exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_granted_git_display_keeps_the_index_and_skips_fsmonitor(fsmonitor_repo):
    """#788: under the ag child environment no granted Git display command writes .git/index or runs fsmonitor."""
    repo, marker, base = fsmonitor_repo
    control = {key: value for key, value in base.items() if key != "GIT_CONFIG_PARAMETERS"}
    assert any(_effects(repo, marker, "git status", control, 30))  # the fixture really shows the side effects
    commands = ("git status", "git status --short", "git status -sb --porcelain=v2", "git diff", "git diff --stat",
                "git diff HEAD -- f.txt", "git log --stat", "git log -1 --oneline", "git show --stat",
                "git show HEAD:f.txt", "git ls-files", "git diff --cached")
    for age, command in enumerate(commands, start=1):
        assert _granted(command), command
        assert _effects(repo, marker, command, _ag_env(base), age) == (False, False), command


def test_git_side_effect_overrides_stay_outside_the_grant():
    """#788: the grant denies every spelling that could undo the child environment's Git settings."""
    for command in ("git -c core.fsmonitor=x status", "git --config-env=core.fsmonitor=X status",
                    "GIT_OPTIONAL_LOCKS=1 git status", "git status --refresh", "git update-index --refresh",
                    "git -C .. status", "git --git-dir=x status", "git --work-tree=.. status", "git status; git gc",
                    "git diff --ext-diff", "git diff --textconv", "git log --show-signature", "git diff --output=x",
                    "git status && git config core.fsmonitor x", "set GIT_OPTIONAL_LOCKS=1&& git status"):
        assert not _granted(command), command


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_ag_child_env_outranks_repository_git_config(fsmonitor_repo):
    """#788/#832: the pinned values win over repository config, including log.showSignature (gpg on display)."""
    repo, _, base = fsmonitor_repo
    _git(repo, "config", "log.showSignature", "true", env=base)
    _git(repo, "config", "diff.autoRefreshIndex", "true", env=base)
    for key in ("core.fsmonitor", "diff.autoRefreshIndex", "log.showSignature"):
        assert _git(repo, "config", "--get", key, env=_ag_env(base)).stdout.strip() == "false", key
    (repo / "f.txt").write_text("changed\n", encoding="utf-8")
    assert "+changed" in _run(["git", "diff"], repo, _ag_env(base)).stdout


def _pairs(env: dict[str, str]) -> list[tuple[str, str]]:
    return [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(int(env["GIT_CONFIG_COUNT"]))]


_PINNED = [("core.fsmonitor", "false"), ("diff.autoRefreshIndex", "false"), ("log.showSignature", "false")]


def test_ag_child_env_pins_git_display_settings(monkeypatch):
    """#788: the settings travel in every ag launch environment, replacing parent values in any case spelling."""
    monkeypatch.setenv("git_optional_locks", "1")
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    env = _ag_env()
    assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["GIT_CONFIG_PARAMETERS"] == ""
    assert _pairs(env) == _PINNED
    assert sum(name.upper() == "GIT_OPTIONAL_LOCKS" for name in env) == 1


@pytest.mark.parametrize(("count", "kept"), [("2", 2), ("0", 0), ("x", 0), ("-1", 0), ("999", 0), ("²", 0)])
def test_ag_child_env_appends_git_pairs_after_the_parent_pairs(count, kept):
    """Valid parent GIT_CONFIG_* pairs survive and come first, so the pinned pairs win; a malformed count drops them."""
    parent = {"GIT_CONFIG_COUNT": count, "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "t",
              "GIT_CONFIG_KEY_1": "core.fsmonitor", "GIT_CONFIG_VALUE_1": "hook"}
    env = launch_environment(AgSpec(), parent, model_turn=True)
    assert _pairs(env) == [*[("user.name", "t"), ("core.fsmonitor", "hook")][:kept], *_PINNED]
