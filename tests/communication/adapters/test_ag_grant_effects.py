"""#787, #788, #831 and #832: run granted Git display commands for real under the ag grant and the ag and cc child
environments."""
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
from peerhub.extensions.adapters.cc import CcSpec
from peerhub.extensions.adapters.common import git_filter_drivers, git_submodule_names, launch_environment, read_only_check_env
from tests.communication.adapters.test_tool_grants import _ag_command_patterns

pytestmark = [pytest.mark.unit, pytest.mark.platform_sensitive]
_G = "--no-ext-diff --no-textconv"  # #832 guard flags


def _grants() -> list[list]:
    ag = AgSpec()
    return [_ag_command_patterns(ag.argv(None, None, "x", writable=writable)) for writable in (False, True)]


def _granted(command: str) -> bool:
    """True only when both modes grant the command; False only when neither does."""
    matches = {any(pattern.fullmatch(command) for pattern in patterns) for patterns in _grants()}
    assert len(matches) == 1, command
    return matches.pop()


def _run(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=False)


def _ag_env(base: dict[str, str] | None = None) -> dict[str, str]:
    return launch_environment(AgSpec(), dict(os.environ) if base is None else base, model_turn=True)


def test_read_only_git_status_ignores_dirty_submodule(tmp_path):
    base = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    base.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    repo, child = tmp_path / "repo", tmp_path / "child"

    def git(work: Path, *args: str) -> str:
        result = _git(work, *args, env=base)
        assert result.returncode == 0, result.stderr
        return result.stdout

    for work in (repo, child):
        work.mkdir()
        git(work, "init", "-q")
    (child / "tracked.txt").write_bytes(b"original\n")
    git(child, "add", "tracked.txt")
    git(child, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", child.as_posix(), "module")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    (repo / "module" / "tracked.txt").write_bytes(b"changed contents\n")

    assert _granted("git status --short")
    assert git(repo, "status", "--short").strip() == "m module"
    git(repo, "config", "submodule.module.ignore", "none")  # per-submodule setting beats diff.ignoreSubmodules
    assert git(repo, "status", "--short").strip() == "m module"
    env = _ag_env(base)
    drivers = git_filter_drivers(str(repo), env)
    assert drivers == ()
    assert git_submodule_names(str(repo), env) == ("module",)
    (repo / ".gitmodules").unlink()  # Git then reads the tracked copy; the names must still be found
    assert git_submodule_names(str(repo), env) == ("module",)
    env.update(read_only_check_env(env, str(tmp_path / "bt"), drivers, git_submodule_names(str(repo), env)))
    status = _git(repo, "status", "--short", env=env)
    assert (status.returncode, status.stdout) == (0, " D .gitmodules\n"), status.stderr  # no submodule line
    fresh = _ag_env(base)  # negative control: global suppression only, no per-submodule pin
    unpinned = {**fresh, **read_only_check_env(fresh, str(tmp_path / "bt"), drivers)}
    assert "m module" in _git(repo, "status", "--short", env=unpinned).stdout


def test_read_only_git_status_ignores_unstaged_gitmodules_submodule_from_subdir(tmp_path):
    """#1084: a subdirectory workspace still reads the repository root's unstaged `.gitmodules`."""
    base = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    base.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    repo, child = tmp_path / "repo", tmp_path / "child"

    def git(work: Path, *args: str) -> str:
        result = _git(work, *args, env=base)
        assert result.returncode == 0, result.stderr
        return result.stdout

    for work in (repo, child):
        work.mkdir()
        git(work, "init", "-q")
    (child / "tracked.txt").write_bytes(b"original\n")
    git(child, "add", "tracked.txt")
    git(child, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", child.as_posix(), "module")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    (repo / "module" / "tracked.txt").write_bytes(b"changed contents\n")
    (repo / ".gitmodules").write_text(
        f'[submodule "renamed"]\n\tpath = module\n\turl = {child.as_posix()}\n\tignore = none\n',
        encoding="utf-8",
    )
    sub = repo / "sub"
    sub.mkdir()

    env = _ag_env(base)
    drivers = git_filter_drivers(str(sub), env)
    assert drivers == ()
    submodules = git_submodule_names(str(sub), env)
    assert submodules is not None and "renamed" in submodules
    env.update(read_only_check_env(env, str(tmp_path / "bt"), drivers, submodules))
    status = _git(sub, "status", "--short", env=env)
    assert (status.returncode, status.stdout) == (0, " M ../.gitmodules\n"), status.stderr

    fresh = _ag_env(base)  # negative control: without pinning `renamed`, `git status` inspects the submodule
    unpinned = {**fresh, **read_only_check_env(fresh, str(tmp_path / "bt"), drivers, ("module",))}
    assert "m ../module" in _git(sub, "status", "--short", env=unpinned).stdout


@pytest.mark.parametrize(("returncode", "stdout", "stderr", "expected"), [
    (128, b"", b"fatal: unsafe repository\n", None),
    (0, b"\n", b"", None),
    (0, b"", b"", None),
    (128, b"", b"fatal: not a git repository (or any of the parent directories): .git\n", ()),
], ids=["failed-probe", "newline-only-root", "empty-root", "not-a-git-repo"])
def test_git_submodule_names_root_probe_status(monkeypatch, returncode, stdout, stderr, expected):
    """#1084: failed or empty root probes fail closed (None); confirmed non-git directories return ()."""
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", run)
    assert git_submodule_names(str(Path(__file__).parent), {}) is expected


def test_git_submodule_names_reads_the_not_a_repository_message_under_a_translated_locale(monkeypatch, tmp_path):
    """A translated Git still reports a non-repository folder as having no submodules, not as a failed probe."""
    def run(argv, **kwargs):
        message = (b"fatal: not a git repository\n" if kwargs["env"].get("LC_ALL") == "C"
                   else b"Schwerwiegend: Kein Git-Repository\n")
        return subprocess.CompletedProcess(argv, 128, b"", message)

    monkeypatch.setattr(subprocess, "run", run)
    assert git_submodule_names(str(tmp_path), {"LANG": "de_DE.UTF-8"}) == ()


def test_git_submodule_names_fails_closed_on_link_and_access_error(monkeypatch, tmp_path):
    """#1084: linked or unreadable root `.gitmodules` fails closed; confirmed absence returns ()."""
    import stat as stat_mod
    from types import SimpleNamespace

    repo = tmp_path / "repo"
    repo.mkdir()
    gitmodules = repo / ".gitmodules"

    def fake_run(argv, **kwargs):
        if argv[5:6] == ["rev-parse"]:
            return subprocess.CompletedProcess(argv, 0, f"{repo}\n".encode("utf-8"), b"")
        if argv[5:6] == ["cat-file"]:
            return subprocess.CompletedProcess(argv, 1, b"", b"")
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 1. Genuinely absent `.gitmodules` -> confirmed absence, returns ()
    assert git_submodule_names(str(repo), {}) == ()

    # 2. Access denied on `.gitmodules` -> fails closed (None)
    orig_lstat = Path.lstat

    def deny_lstat(self):
        if self == gitmodules:
            raise PermissionError("access denied")
        return orig_lstat(self)

    monkeypatch.setattr(Path, "lstat", deny_lstat)
    assert git_submodule_names(str(repo), {}) is None

    # 3. Linked `.gitmodules` (symlink or reparse point) -> fails closed (None)
    def link_lstat(self):
        if self == gitmodules:
            return SimpleNamespace(st_mode=stat_mod.S_IFLNK | 0o777, st_file_attributes=0)
        return orig_lstat(self)

    monkeypatch.setattr(Path, "lstat", link_lstat)
    assert git_submodule_names(str(repo), {}) is None


def test_git_submodule_names_trims_only_lf_on_posix(monkeypatch, tmp_path):
    """#1084: on POSIX, strip only Git's trailing LF so a root ending in CR is not truncated."""
    from peerhub.extensions.adapters import common as common_module

    repo = tmp_path / "repo"
    repo.mkdir()
    dummy = tmp_path / "gitmodules_file"
    dummy.write_text("", encoding="utf-8")
    seen_args: list[list[str]] = []

    def fake_run(argv, **kwargs):
        if argv[5:6] == ["rev-parse"]:
            return subprocess.CompletedProcess(argv, 0, f"{repo}\r\n".encode("utf-8"), b"")
        if argv[5:6] == ["cat-file"]:
            return subprocess.CompletedProcess(argv, 1, b"", b"")
        if argv[5:6] == ["config"]:
            seen_args.append(argv)
            if "-f" in argv:
                return subprocess.CompletedProcess(argv, 0, b"submodule.cr_mod.path\0", b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"")
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    orig_lstat = Path.lstat

    def fake_lstat(self):
        if self == Path(f"{repo}\r") / ".gitmodules":
            return orig_lstat(dummy)
        return orig_lstat(self)

    monkeypatch.setattr(common_module.sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(Path, "lstat", fake_lstat)
    assert git_submodule_names(str(repo), {}) == ("cr_mod",)
    assert any(f"{repo}\r" in arg for argv in seen_args for arg in argv)


def test_git_submodule_names_reads_gitmodules_at_reported_root(tmp_path):
    """#1084: read .gitmodules at Git's reported root, including a trailing CR in POSIX root names."""
    repo = tmp_path / ("repo with spaces" if sys.platform == "win32" else "repo\r")
    repo.mkdir()
    base = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    base.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    assert _git(repo, "init", "-q", env=base).returncode == 0
    (repo / ".gitmodules").write_text(
        '[submodule "cr_mod"]\n\tpath = cr_mod\n\turl = https://example.invalid/cr_mod.git\n',
        encoding="utf-8",
    )
    assert git_submodule_names(str(repo), _ag_env(base)) == ("cr_mod",)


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


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")
def test_granted_git_display_keeps_the_index_and_skips_fsmonitor(fsmonitor_repo):
    """#788: under the ag child environment no granted Git display command writes .git/index or runs fsmonitor."""
    repo, marker, base = fsmonitor_repo
    control = {key: value for key, value in base.items() if key != "GIT_CONFIG_PARAMETERS"}
    assert any(_effects(repo, marker, "git status", control, 30))  # the fixture really shows the side effects
    commands = ("git status", "git status --short", "git status -sb --porcelain=v2", f"git diff {_G}",
                f"git diff {_G} --stat", f"git diff {_G} HEAD -- f.txt", "git log --stat", "git log -1 --oneline",
                f"git show {_G} --stat", f"git show {_G} HEAD:f.txt", "git ls-files", f"git diff {_G} --cached")
    for age, command in enumerate(commands, start=1):
        assert _granted(command), command
        assert _effects(repo, marker, command, _ag_env(base), age) == (False, False), command


def test_git_side_effect_overrides_stay_outside_the_grant():
    """#788: the grant denies every spelling that could undo the child environment's Git settings."""
    for command in ("git -c core.fsmonitor=x status", "git --config-env=core.fsmonitor=X status",
                    "GIT_OPTIONAL_LOCKS=1 git status", "git status --refresh", "git update-index --refresh",
                    "git -C .. status", "git --git-dir=x status", "git --work-tree=.. status", "git status; git gc",
                    "git diff --ext-diff", "git diff --textconv", "git log --show-signature", "git diff --output=x",
                    "git status && git config core.fsmonitor x", "set GIT_OPTIONAL_LOCKS=1&& git status",
                    # #832: diff and show need the guard flags first, in order, and cannot re-enable the programs.
                    "git diff", "git show", "git diff HEAD", "git show --stat", "git diff --no-ext-diff",
                    "git diff --no-textconv --no-ext-diff", f"git diff HEAD {_G}", f"git show {_G} --ext-diff",
                    f"git diff {_G} --textconv", f"GIT_EXTERNAL_DIFF=x git diff {_G}",
                    # #832: all-untracked status lists names behind a junction.
                    "git status --untracked-files=all", "git status -uall", "git status -u",
                    "git status --untracked-files", "git ls-files --others", "git ls-files -o",
                    # #837 review: --no-index diffs a file behind a junction; --ignored lists names behind one.
                    f"git diff {_G} --no-index f.txt jlink/secret.txt", "git status --ignored",
                    "git status --ignored=matching",
                    # ag's git log takes no patch or pickaxe option, so it needs no guard.
                    "git log -p", "git log -1 -wp", "git log -1 -Rp", "git log --diff-merges=on -1", "git log -S x",
                    "git log -G x", "git log -L1,1:f.txt", "git log --cc", "git log -m"):
        assert not _granted(command), command


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")
def test_ag_child_env_outranks_repository_git_config(fsmonitor_repo):
    """#788/#832: the pinned values win over repository config, including log.showSignature (gpg on display)."""
    repo, _, base = fsmonitor_repo
    _git(repo, "config", "log.showSignature", "true", env=base)
    _git(repo, "config", "diff.autoRefreshIndex", "true", env=base)
    _git(repo, "config", "status.showUntrackedFiles", "all", env=base)
    for key, value in _PINNED:
        assert _git(repo, "config", "--get", key, env=_ag_env(base)).stdout.strip() == value, key
    (repo / "f.txt").write_text("changed\n", encoding="utf-8")
    assert "+changed" in _run(shlex.split("git diff --no-ext-diff --no-textconv"), repo, _ag_env(base)).stdout


def _pairs(env: dict[str, str]) -> list[tuple[str, str]]:
    return [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(int(env["GIT_CONFIG_COUNT"]))]


_PINNED = [("core.fsmonitor", "false"), ("diff.autoRefreshIndex", "false"), ("log.showSignature", "false"),
           ("status.showUntrackedFiles", "normal")]


def test_ag_child_env_pins_git_display_settings(monkeypatch):
    """#788: the settings travel in every ag launch environment, replacing parent values in any case spelling."""
    monkeypatch.setenv("git_optional_locks", "1")
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    env = _ag_env()
    assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["GIT_CONFIG_PARAMETERS"] == "" and env["GIT_PAGER"] == "cat"
    assert _pairs(env) == _PINNED
    assert sum(name.upper() == "GIT_OPTIONAL_LOCKS" for name in env) == 1


@pytest.mark.parametrize(("count", "kept"), [("2", 2), ("0", 0), ("x", 0), ("-1", 0), ("999", 0), ("²", 0)])
def test_ag_child_env_appends_git_pairs_after_the_parent_pairs(count, kept):
    """Valid parent GIT_CONFIG_* pairs survive and come first, so the pinned pairs win; a malformed count drops them."""
    parent = {"GIT_CONFIG_COUNT": count, "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "t",
              "GIT_CONFIG_KEY_1": "core.fsmonitor", "GIT_CONFIG_VALUE_1": "hook"}
    env = launch_environment(AgSpec(), parent, model_turn=True)
    assert _pairs(env) == [*[("user.name", "t"), ("core.fsmonitor", "hook")][:kept], *_PINNED]


def _marker_command(tmp_path: Path, name: str, body: str = "") -> str:
    script = tmp_path / f"{name}.py"
    script.write_text(f"import sys\nopen({str(tmp_path / (name + '.ran'))!r}, 'a').write('x')\n{body}\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"'


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")
def test_granted_git_display_runs_no_configured_diff_program(fsmonitor_repo, tmp_path):
    """#832: diff.external, GIT_EXTERNAL_DIFF, diff.<driver>.command, textconv and pagers never run under the grant."""
    repo, _, base = fsmonitor_repo
    base = {key: value for key, value in base.items() if key != "GIT_CONFIG_PARAMETERS"}
    (repo / ".gitattributes").write_text("*.txt diff=tc\n*.bin diff=drv\n", encoding="utf-8")
    (repo / "b.bin").write_text("x\n", encoding="utf-8")
    _git(repo, "add", ".", env=base)
    assert _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "attrs", env=base).returncode == 0
    for key, name, body in (("diff.external", "external", ""), ("diff.drv.command", "driver", ""),
                            ("diff.tc.textconv", "textconv", "sys.stdout.write(open(sys.argv[1]).read())"),
                            ("core.pager", "pager", ""), ("pager.status", "pager_status", ""),
                            ("pager.diff", "pager_diff", ""), ("gpg.program", "gpg", "")):
        _git(repo, "config", key, _marker_command(tmp_path, name, body), env=base)
    base["GIT_EXTERNAL_DIFF"] = _marker_command(tmp_path, "env_external")
    (repo / "f.txt").write_text("changed\n", encoding="utf-8")
    (repo / "b.bin").write_text("y\n", encoding="utf-8")

    def ran(command: str, env: dict[str, str]) -> list[str]:
        for marker in tmp_path.glob("*.ran"):
            marker.unlink()
        result = _run(shlex.split(command), repo, env)
        assert result.returncode == 0, (command, result.stderr)
        return sorted(marker.stem for marker in tmp_path.glob("*.ran"))

    assert ran("git diff", base) == ["driver", "env_external"]  # the fixture really configures programs
    assert ran("git show HEAD~1", base) == ["textconv"]
    for command in (f"git diff {_G}", f"git diff {_G} HEAD", f"git diff {_G} --stat", f"git diff {_G} --cached",
                    f"git diff {_G} HEAD~1 HEAD", f"git show {_G}", f"git show {_G} HEAD~1", f"git show {_G} HEAD:f.txt",
                    "git log -2 --stat", "git log --name-status", "git status", "git status -sb", "git ls-files"):
        assert _granted(command), command
        assert ran(command, _ag_env(base)) == [], command
    # #832: cc grants git log only behind the guard; its patch, cluster, merge and pickaxe forms then run nothing.
    assert ran("git log -p -2", base) == ["textconv"]
    cc_env = launch_environment(CcSpec(), base, model_turn=True)
    for command in (f"git log {_G} -p -2", f"git log {_G} -2 -wp", f"git log {_G} -2 -Rp", f"git log {_G} -2 -m -p",
                    f"git log {_G} --diff-merges=on -2", f"git log {_G} -G a", f"git log {_G} -S a",
                    f"git log {_G} -L1,1:f.txt", f"git log {_G} --cc -2"):
        assert ran(command, cc_env) == [], command


@pytest.mark.parametrize("spec", [AgSpec(), CcSpec()], ids=["ag", "cc"])
def test_read_only_child_env_runs_no_configured_filter(fsmonitor_repo, tmp_path, spec):
    """#1025: in a read-only ask the configured clean, smudge and process filters never run on granted Git display."""
    repo, _, base = fsmonitor_repo
    base = {key: value for key, value in base.items() if key != "GIT_CONFIG_PARAMETERS"}
    (repo / ".gitattributes").write_text("*.txt filter=Crypt.v2\n", encoding="utf-8")
    for key, name in (("clean", "clean"), ("smudge", "smudge"), ("process", "process")):
        body = "sys.stdout.write(sys.stdin.read())" if key != "process" else "sys.exit(1)"
        _git(repo, "config", f"filter.Crypt.v2.{key}", _marker_command(tmp_path, name, body), env=base)
    _git(repo, "config", "filter.Crypt.v2.required", "true", env=base)
    (repo / "f.txt").write_text("b\n", encoding="utf-8")  # same size: Git must hash the file to compare it
    env = launch_environment(spec, base, model_turn=True)
    drivers = git_filter_drivers(str(repo), env)
    assert drivers == ("Crypt.v2",)
    contained = {**env, **read_only_check_env(env, str(tmp_path / "bt"), drivers)}

    def ran(command: str, child: dict[str, str], age_days: int) -> bool:
        for marker in tmp_path.glob("*.ran"):
            marker.unlink()
        stamp = time.time() - 86400 * age_days
        os.utime(repo / "f.txt", (stamp, stamp))
        result = _run(shlex.split(command), repo, child)
        assert child is env or result.returncode == 0, (command, result.stderr)
        return bool(list(tmp_path.glob("*.ran")))

    for age, command in enumerate(("git status", f"git diff {_G}", f"git diff {_G} --stat", "git status --short"), 1):
        assert ran(command, env, 2 * age), command  # the fixture really runs a filter
        assert not ran(command, contained, 2 * age + 1), command


def test_git_filter_discovery_ignores_inherited_git_config(fsmonitor_repo, tmp_path):
    repo, _, base = fsmonitor_repo
    assert _git(repo, "config", "--local", "extensions.worktreeConfig", "true", env=base).returncode == 0
    assert _git(repo, "config", "--worktree", "filter.local.clean", "cat", env=base).returncode == 0
    separate = tmp_path / "separate.config"
    assert _git(repo, "config", "--file", str(separate), "filter.separate.clean", "cat", env=base).returncode == 0
    env = {**base, "GIT_CONFIG": str(separate)}
    assert git_filter_drivers(str(repo), env) == ("local",)


def test_git_filter_probe_omits_git_config(monkeypatch):
    def run(argv, *, env, **kwargs):
        # GIT_CONFIG is dropped; the launch env's 0 pairs are followed by the #1236 pins from index 0
        assert "GIT_CONFIG" not in {name.upper() for name in env}
        assert int(env["GIT_CONFIG_COUNT"]) > 0 and env["GIT_CONFIG_KEY_0"] == "core.fsmonitor"
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert git_filter_drivers(str(Path(__file__).parent), {"Git_Config": "separate.config", "GIT_CONFIG_COUNT": "0"}) == ()


def test_git_filter_discovery_preserves_unicode_separator():
    driver = "two\u2028parts"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_CONFIG")}
    env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0=f"filter.{driver}.clean", GIT_CONFIG_VALUE_0="cat",
               GIT_CONFIG_KEY_1=f"filter.{driver}.smudge", GIT_CONFIG_VALUE_1="cat")
    assert driver in (git_filter_drivers(str(Path(__file__).parent), env) or ())


@pytest.mark.parametrize(("returncode", "stdout"), [
    (0, b"filter.valid.clean\0invalid\0"),
    (0, b"filter.valid.clean"),
    (1, b"filter.valid.clean\0"),
], ids=["invalid-key", "missing-nul", "unexpected-no-match-output"])
def test_git_filter_discovery_rejects_malformed_output(monkeypatch, returncode, stdout):
    def run(argv, **kwargs):
        assert "-z" in argv
        return subprocess.CompletedProcess(argv, returncode, stdout, b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert git_filter_drivers(str(Path(__file__).parent), {}) is None


def test_read_only_child_env_keeps_pytest_writes_out_of_the_checkout(tmp_path):
    """#1025: granted read-only pytest writes no cache, bytecode or basetemp in the checkout."""
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "pkg").mkdir(parents=True)
    (work / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (work / "pkg" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (work / "test_x.py").write_text("from pkg.mod import VALUE\n\ndef test_x(tmp_path):\n"
                                    "    (tmp_path / 'f').write_text('x')\n    assert VALUE == 1\n", encoding="utf-8")
    env = {**os.environ, **read_only_check_env({}, str(outside), ())}
    env.pop("PYTHONPYCACHEPREFIX", None)
    result = _run([sys.executable, "-m", "pytest", "-q", "test_x.py"], work, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(path.relative_to(work).as_posix() for path in work.rglob("*")) == [
        "pkg", "pkg/__init__.py", "pkg/mod.py", "test_x.py"]
    assert list(outside.rglob("f"))


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")
@pytest.mark.parametrize("spec", [AgSpec(), CcSpec()], ids=["ag", "cc"])
def test_git_child_env_keeps_tracked_attributes_and_pathspec_globs(fsmonitor_repo, spec):
    """#838: an empty-tree attr.tree pin would stop tracked-attribute textconv and clean filters, but it also drops
    eol and LFS attributes for every Git call of the child, tests included; GIT_LITERAL_PATHSPECS breaks globs."""
    repo, _, base = fsmonitor_repo
    base = {key: value for key, value in base.items() if key != "GIT_CONFIG_PARAMETERS"}
    (repo / ".gitattributes").write_text("*.txt text eol=lf\n", encoding="utf-8")
    empty_tree = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    assert "eol=lf" not in _git(repo, "-c", f"attr.tree={empty_tree}", "ls-files", "--eol", "f.txt", env=base).stdout
    env = launch_environment(spec, base, model_turn=True)
    assert "attr/text eol=lf" in _git(repo, "ls-files", "--eol", "f.txt", env=env).stdout
    assert _git(repo, "ls-files", "--", "*.txt", env=env).stdout.split() == ["d/x.txt", "f.txt"]


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":  # a junction needs no symlink privilege
        assert subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True,
                              check=False).returncode == 0
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")
@pytest.mark.parametrize("spec", [AgSpec(), CcSpec()], ids=["ag", "cc"])
def test_git_display_lists_nothing_behind_a_workspace_link(fsmonitor_repo, tmp_path, spec):
    """#831/#832: Git for Windows walks junctions as directories. Under the child environment granted status, ls-files,
    log and diff forms name no file behind a link out of the workspace, even when repository config asks for all
    untracked files."""
    repo, _, base = fsmonitor_repo
    base = {key: value for key, value in base.items() if key != "GIT_CONFIG_PARAMETERS"}
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("SECRET\n", encoding="utf-8")
    _link(repo / "jlink", outside)
    _git(repo, "config", "status.showUntrackedFiles", "all", env=base)
    # Without the pin Git for Windows lists the name behind the junction; POSIX Git lists the symlink itself.
    assert ("secret" if sys.platform == "win32" else "jlink") in _git(repo, "status", "--porcelain", env=base).stdout
    env = launch_environment(spec, base, model_turn=True)
    for command in ("git status", "git status --short", "git status -sb --porcelain=v2", "git status jlink",
                    "git status --untracked-files=normal", "git ls-files", "git ls-files jlink/", "git log -- jlink",
                    "git log --stat -- jlink/secret.txt", f"git diff {_G} -- jlink", f"git diff {_G} HEAD -- jlink/secret.txt",
                    f"git diff {_G} jlink/secret.txt f.txt"):
        assert _granted(command), command
        result = _run(shlex.split(command), repo, env)
        assert "secret" not in (result.stdout + result.stderr).lower(), (command, result.stdout)
