"""Read-only inspection breadth (lane a1): cc rg path operands that the gate checks on disk, and git log and guarded
show formats for cc and ag. Links, junctions, special files, devices, `..`, stdin reads, grep and the Bash readers, a
cwd that is not the workspace directory itself, and unguarded patches stay denied."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from peerhub.extensions.adapters import cc_bash_gate
from peerhub.extensions.adapters.cc import CcSpec
from peerhub.extensions.adapters.grant_classifier import allows
from tests.communication.adapters.test_ag_grant_tokenizer import _regex_allows, oracle_allows
from tests.communication.adapters.test_native_resume_adapters import _ALLOW_DECISION, _bash_event, _gate_run, _matches

pytestmark = [pytest.mark.unit, pytest.mark.platform_sensitive]


def _link(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


_RG = "rg.exe" if os.name == "nt" else "rg"


def _put_rg(directory: Path, name: str = _RG) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(b"")
    (directory / name).chmod(0o755)
    return directory


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    for directory in (workspace / "docs", outside):
        directory.mkdir(parents=True)
    monkeypatch.setenv("PATH", str(_put_rg(tmp_path / "bin")))  # S3c: the rg Bash would run, outside every root
    (workspace / "docs" / "a.md").write_text("B2\n")
    (outside / "secret.txt").write_text("B2\n")
    _link(workspace / "jlink", outside)
    _link(workspace / "docs" / "jlink", outside)
    if hasattr(os, "mkfifo"):
        os.mkfifo(workspace / "waiting.fifo")
    return workspace


def _gate(workspace: Path, command: str, writable: bool, cwd: Path | None = None) -> bool:
    settings = CcSpec().launch_settings(writable=writable, workspace=workspace)
    code, out = _gate_run(settings, _bash_event(command, cwd or workspace))
    if code != 0:
        return False
    assert json.loads(out) == _ALLOW_DECISION  # an explicit allow, never a rewritten command
    assert not [rule for rule in settings["permissions"]["deny"] if _matches(rule, command)], command
    return True


CC_GRANTED = (
    "rg -n B2 docs", "rg -n B2 docs/a.md", "rg -n B2 .", "rg --files docs", "rg -n B2 docs docs/a.md",
    "git log -1 --format=oneline", "git log --date=short --pretty=fuller -2",
    "git log --no-ext-diff --no-textconv -p --format=oneline -1", "git show --no-ext-diff --no-textconv --format=short HEAD",
    "git log --format=oneline --date=iso -- docs", "git show --no-ext-diff --no-textconv --pretty=short HEAD -- docs",
    # row 7 (2026-12-16): guarded --stat summaries
    "git diff --no-ext-diff --no-textconv --stat", "git show --no-ext-diff --no-textconv --stat HEAD",
)
# E6: after the first `--` Git reads display options as pathspecs
AFTER_SEPARATOR = (
    "git log -- --format=oneline", "git log -- --pretty=short", "git log -- --date=iso",
    "git log --format=oneline -- docs --date=iso", "git log --no-ext-diff --no-textconv -p -- --format=oneline",
    "git show --no-ext-diff --no-textconv HEAD -- --format=short", "git show --no-ext-diff --no-textconv HEAD -- --date=iso",
    "git show --no-ext-diff --no-textconv HEAD -- --pretty=raw",
)
CC_DENIED = (
    # #787: a link or junction anywhere in the path, `..`, absolute, drive, stream or device operands
    "rg x jlink", "rg x jlink/secret.txt", "rg x docs/jlink", "rg x ./jlink", "rg --files jlink", "rg x ../outside",
    "rg x docs/../../outside/secret.txt", "rg x CON", "rg x CON:", "rg x docs/a.md:stream", "rg x docs/nul.txt",
    "rg x docs/missing.md", "rg x waiting.fifo",
    # S4 and E3: a search needs a path (no stdin), and paths come last
    "rg -n B2", "rg --files", "rg B2 docs -n",
    # S3a: MSYS readers and grep can follow emulated links the Win32 lstat gate sees as files; findstr follows junctions
    "grep -n B2 docs/a.md", "grep -rn B2 .", "cat docs/a.md", "head -n 5 docs/a.md", "tail -2 docs/a.md",
    "wc -l docs/a.md", "sha256sum docs/a.md", "ls", "ls docs", "sed -n 1p docs/a.md", "findstr /S x docs",
    # git -C, unguarded diff and show, and E2: format and date words only once and only on log and guarded show
    "git -C docs status", "git diff", "git diff --stat", "git show --stat HEAD", "git diff -- --stat", "git log -p",
    "git diff --stat --no-ext-diff --no-textconv", "git show --no-ext-diff --stat HEAD",  # guard first, both flags
    "git diff --no-ext-diff --stat --no-textconv", "git show --no-ext-diff --stat --no-textconv HEAD",
    "git log --format=oneline --format=short", "git log --pretty=short --format=oneline", "git log --date=iso --date=short",
    "git show --no-ext-diff --no-textconv --format=short --pretty=raw HEAD", "git status --format=short",
    "git ls-files --date=iso", "git diff --no-ext-diff --no-textconv --format=short", "git grep --format=short x",
    "git grep x -- --date=iso",
    # E1: cc denies every quote and percent sign (the headless note); quoted patterns go to native Grep
    'rg -n "B2" .', "rg -n 'B2' .", "git log -1 --format=%H",
    "git show --no-ext-diff --no-textconv --format=%s HEAD",  # E5: placeholders are ag-only
    *AFTER_SEPARATOR,
)


@pytest.mark.parametrize("command", CC_GRANTED)
def test_cc_grants_checked_rg_paths_and_git_formats(workspace, command):
    for writable in (False, True):
        assert _gate(workspace, command, writable), (command, writable)


@pytest.mark.parametrize("command", CC_DENIED)
def test_cc_denies_link_special_stdin_reader_and_patch_reads(workspace, command):
    for writable in (False, True):
        assert not _gate(workspace, command, writable), (command, writable)


def test_cc_gate_checks_the_cwd_identity(workspace, monkeypatch):
    """S3b: the event cwd must be the workspace directory itself (samefile), not a case-folded path match. On
    case-sensitive NTFS `ws` and `WS` are distinct directories; the test simulates that sibling, since setting the
    case-sensitive attribute needs fsutil on a host volume. A cwd that cannot be looked up is denied."""
    for command in ("rg -n B2 docs/a.md", "rg -n B2 ."):
        assert _gate(workspace, command, False)
        assert not _gate(workspace, command, False, cwd=workspace / "docs")
        assert not _gate(workspace, command, False, cwd=workspace.parent / "missing")
        sibling = workspace.parent / workspace.name.upper()
        real_samefile = os.path.samefile
        monkeypatch.setattr(cc_bash_gate.os.path, "samefile",
                            lambda a, b: False if Path(a).name == sibling.name else real_samefile(a, b))
        assert not _gate(workspace, command, False, cwd=sibling)  # a distinct case-sensitive sibling
        monkeypatch.undo()
        monkeypatch.setenv("PATH", str(workspace.parent / "bin"))  # undo also restored the host PATH


def test_cc_rg_paths_need_a_native_rg_outside_the_ask_roots(workspace, monkeypatch):
    """S3c: every cc rg command, `.` and listings included, is allowed only when the rg the hook resolves from PATH (as
    Bash would, in order, a relative entry under the cwd) is a regular file outside the workspace and every added root,
    and on Windows a native `.exe` rather than an extensionless wrapper script."""
    added = _put_rg(workspace.parent / "added")
    settings = CcSpec().launch_settings(writable=False, workspace=workspace, roots=(str(added),))
    bin_dir = str(workspace.parent / "bin")
    cases = {
        bin_dir: True,  # outside every root
        "": False,  # unresolvable
        str(workspace.parent / "missing"): False,
        str(_put_rg(workspace / "tools")): False,  # inside the workspace
        "tools": False,  # a relative entry resolves under the cwd, the workspace
        str(added): False,  # inside an added directory
    }
    if os.name == "nt":  # an extensionless MSYS wrapper ahead of the native rg.exe
        cases[os.pathsep.join([str(_put_rg(workspace.parent / "wrap", "rg")), bin_dir])] = False
    for path, allowed in cases.items():
        monkeypatch.setenv("PATH", path)
        for command in ("rg -n B2 docs/a.md", "rg --files docs", "rg -n B2 .", "rg --files .", "rg -n B2 . ."):
            code, out = _gate_run(settings, _bash_event(command, workspace))
            assert (code == 0) is allowed, (path, command, out)


AG_GRANTED = (
    'rg -n "a|b" .', 'rg -n "B2" .', "rg -n 'B2' .", "rg -i needle .", "git log -1 --format=%H", "git log --pretty=oneline -3",
    "git log --date=short --format=%ad -2", "git log --format=fuller --date=iso",
    "git show --no-ext-diff --no-textconv --format=%s HEAD", "git show --no-ext-diff --no-textconv --stat HEAD",
    "git log --format=%H --date=iso -- docs", "git show --no-ext-diff --no-textconv --pretty=short HEAD -- docs",
    "git diff --no-ext-diff --no-textconv --stat",
)
AG_DENIED = (
    # ag's static rules cannot see links, so rg takes one terminal `.` and nothing after it (#787, E3)
    "rg -n B2 docs", "rg -n B2 docs/adapters/ag.md", "rg -n B2", "rg needle . .", "rg needle . -i",
    "git -C sub status", "ls", "ls .", "cat x", "head x",
    # two `%` signs pair into a cmd variable; %G placeholders run gpg; E2 scope and multiplicity
    "git log --format=%H --format=%s", "git log --format=oneline --pretty=short", "git log --date=iso --date=short",
    "git log --format=%GG", "git log --format=%G?", "git log --format=%H%n", "git log --pretty=format:%H",
    "git log --date=format:%Y", "git status --format=short", "git ls-files --date=iso",
    "git diff --no-ext-diff --no-textconv --format=short", "git show --no-ext-diff --no-textconv --format=short --format=raw",
    # unguarded diff and show, pathspec spellings too
    "git diff", "git show HEAD", "git diff --stat", "git show --stat HEAD", "git diff -- --stat",
    "git show -- --name-only", "git show --stat HEAD:sample.txt",
    "git diff --stat --no-ext-diff --no-textconv", "git show --no-ext-diff --stat HEAD",  # guard first, both flags
    "git diff --no-ext-diff --stat --no-textconv", "git show --no-ext-diff --stat --no-textconv HEAD",
    # quoting: substitution, smart quotes, cmd variables
    'rg -n "$(whoami)" .', 'rg -n "`whoami`" .', "rg -n “B2” .", 'rg -n "%PATH%" .', "rg -n %PATH% .",
    # E4: a lone `%` only in a log or show placeholder
    'rg "100%" .', "rg 100% .", "rg -g %x .", "git status %", "git log -1 %H", "git log --format=%H main%",
    "git log -- --format=%H", *AFTER_SEPARATOR,
)


@pytest.mark.parametrize("command", AG_GRANTED)
def test_ag_grants_git_formats_and_quoted_patterns(command):
    for writable in (False, True):
        assert _regex_allows(command, writable) and oracle_allows(command, writable), command


@pytest.mark.parametrize("command", AG_DENIED)
def test_ag_denies_paths_unguarded_patches_and_expansions(command):
    for writable in (False, True):
        assert not _regex_allows(command, writable), command
        assert "“" in command or not oracle_allows(command, writable), command  # the oracle reads curly quotes


# `git mv` writes: Git follows a link on the way to the source or the destination, out of the workspace. Operands get
# rg's on-disk check, except that the names Git is still to create may be missing.
MV_THROUGH_LINK = (
    "git mv docs/a.md jlink", "git mv docs/a.md jlink/new.md", "git mv docs/a.md jlink/deep/new.md",
    "git mv docs/a.md docs/jlink/new.md", "git mv docs/a.md ./jlink/new.md", "git mv -f docs/a.md jlink/secret.txt",
    "git mv -k docs/a.md jlink/new.md", "git mv docs/a.md b.md jlink", "git mv jlink/secret.txt c.md",
    "git mv -- jlink/secret.txt c.md", "git mv jlink c",
    # as for rg, a link that stays inside the workspace is refused too
    "git mv docs/a.md ilink/new.md",
    # Windows names: another letter case and a trailing dot open the same junction
    *(("git mv docs/a.md JLink/new.md", "git mv docs/a.md jlink./new.md") if os.name == "nt" else ()),
)
MV_GRANTED = (
    "git mv docs/a.md docs/b.md", "git mv docs/a.md b.md", "git mv b.md docs", "git mv b.md docs/new/b.md",
    "git mv docs moved/", "git mv -f b.md docs/a.md", "git mv -k docs/a.md b.md docs", "git mv -n -v -- docs/a.md c.md",
)


@pytest.mark.parametrize("command", MV_THROUGH_LINK)
def test_cc_writable_grant_denies_git_mv_through_a_link(workspace, command):
    _link(workspace / "ilink", workspace / "docs")
    assert not _gate(workspace, command, True)


@pytest.mark.parametrize("command", MV_GRANTED)
def test_cc_writable_grant_allows_git_mv_of_plain_and_new_names(workspace, command):
    (workspace / "b.md").write_text("b\n")
    assert _gate(workspace, command, True)
    assert not _gate(workspace, command, False)


@pytest.mark.parametrize("command", ["git mv docs/a.md out.md", "git mv out.md c.md", "git mv docs/a.md gone.md"])
def test_cc_writable_grant_denies_git_mv_on_a_symlink(workspace, command):
    try:
        (workspace / "out.md").symlink_to(workspace.parent / "outside" / "secret.txt")
        (workspace / "gone.md").symlink_to(workspace.parent / "outside" / "gone.txt")
    except OSError as error:
        pytest.skip(f"cannot create a symlink: {error}")
    assert not _gate(workspace, command, True)


def test_git_mv_needs_the_on_disk_check():
    """Without it (no gate) no operand is known to stay inside the workspace."""
    assert not allows("git mv a b", writable=True, bash_only=True)


# After the first `--` Git takes every word as an operand, so a dash word there is not a flag: the gate would leave it
# unchecked (`git mv`), or read it and the next word as an option and its value (`git grep -e`, `git log -G`).
DASH_AFTER_SEPARATOR = (
    "git mv -- docs/a.md b.md -f", "git mv -- docs/a.md -v", "git mv -- -k docs/a.md b.md", "git mv -- docs/a.md -- b.md",
    "git grep B2 -- -e nul", "git grep -e B2 -- -n",
    "git log --no-ext-diff --no-textconv -- -G nul", "git log --no-ext-diff --no-textconv -- -S :/docs",
    "git status -- -s", "git ls-files -- -s",
)


@pytest.mark.parametrize("command", DASH_AFTER_SEPARATOR)
def test_cc_gate_denies_a_dash_word_after_the_separator(workspace, command):
    (workspace / "-f").mkdir()
    assert not _gate(workspace, command, True)


@pytest.mark.parametrize("command", ["git mv -f -- docs/a.md b.md", "git grep -n -e B2 -- docs", "git grep -- B2 docs",
                                     "git log --no-ext-diff --no-textconv -G B2 -- docs", "git status -s -- docs"])
def test_cc_gate_grants_flags_before_the_separator(workspace, command):
    assert _gate(workspace, command, True)


@pytest.mark.parametrize("force", [[], ["-f"]], ids=["plain", "force"])
@pytest.mark.parametrize("name", ["b.md", "sub"])
def test_git_mv_does_not_write_through_a_link_at_the_destination_it_derives(tmp_path, name, force):
    """`git mv NAME docs` writes `docs/NAME`, which the command does not spell, so the gate cannot check it: real Git
    must leave a link there alone. The proof for docs/permissions.md."""
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    for directory in (repo / "docs", repo / "sub", outside):
        directory.mkdir(parents=True)
    (repo / "b.md").write_text("b\n")
    (repo / "sub" / "f.md").write_text("f\n")
    (outside / "sentinel.txt").write_text("sentinel\n")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}

    def git(*args: str) -> int:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, check=False).returncode

    assert git("init", "-q") == 0 and git("add", "b.md", "sub") == 0
    _link(repo / "docs" / name, outside)
    code = git("mv", *force, name, "docs")
    assert {path.name: path.read_text() for path in outside.iterdir()} == {"sentinel.txt": "sentinel\n"}
    if os.name == "nt":  # POSIX -f replaces the link itself
        assert code != 0 and (repo / name).exists()
