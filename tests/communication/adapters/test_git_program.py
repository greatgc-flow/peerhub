"""#1233: PeerHub's own Git reads start git by absolute path, never a git in the current folder or a writable root."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from peerhub.cli import store_select
from peerhub.core.git_program import (GIT_NAME, GitUnavailable, block_current_folder_search, git_program,
                                      hold_excluded_roots)
from peerhub.extensions import ask, workspace_changes
from peerhub.extensions.adapters import ask_scratch, common


def _plant(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    planted = folder / GIT_NAME
    planted.write_bytes(b"#!/bin/sh\nexit 0\n")
    planted.chmod(0o755)
    return planted


def test_git_program_skips_the_current_folder_relative_entries_and_writable_roots(tmp_path, monkeypatch):
    here, workspace, added, trusted = (tmp_path / name for name in ("here", "workspace", "added", "trusted"))
    for folder in (here, workspace / "tools", added, trusted):
        _plant(folder)
    real = trusted / GIT_NAME
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", os.pathsep.join(
        [".", "here", "", f'"{here}"', str(here), str(workspace / "tools"), str(added), f'"{trusted}"']))
    assert git_program((workspace, added)) == str(real)
    # The current folder is skipped even when it is not a writable root, and a writable root's whole tree is.
    monkeypatch.setenv("PATH", os.pathsep.join([str(here), str(workspace / "tools"), str(added)]))
    with pytest.raises(GitUnavailable) as raised:
        git_program((workspace, added))
    assert not isinstance(raised.value, FileNotFoundError)  # "no Git here" handlers must not read it as absence
    assert "outside the current folder and the writable roots" in str(raised.value)


def test_git_program_skips_a_path_entry_that_links_into_a_writable_root(tmp_path, monkeypatch):
    workspace, outside = tmp_path / "workspace", tmp_path / "outside"
    _plant(workspace / "bin")
    outside.mkdir()
    link = outside / "bin"
    try:
        if sys.platform == "win32":  # a junction needs no symlink privilege
            import _winapi

            _winapi.CreateJunction(str(workspace / "bin"), str(link))
        else:
            link.symlink_to(workspace / "bin", target_is_directory=True)
    except OSError as e:
        pytest.skip(f"cannot create a directory link here: {e}")
    monkeypatch.setenv("PATH", str(link))
    with pytest.raises(GitUnavailable):
        git_program((workspace,))


def test_cli_start_up_blocks_current_folder_search_on_windows(monkeypatch):
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setattr("peerhub.cli.app.main", lambda args: 0)
    from peerhub.cli import main

    assert main([]) == 0
    expected = "1" if sys.platform == "win32" else None
    assert os.environ.get("NoDefaultCurrentDirectoryInExePath") == expected
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    block_current_folder_search()
    assert os.environ.get("NoDefaultCurrentDirectoryInExePath") == expected


def test_every_peerhub_git_read_runs_the_trusted_git_not_one_planted_in_the_workspace(tmp_path, monkeypatch):
    try:
        real = git_program()
    except GitUnavailable:
        pytest.skip("no git on PATH")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run([real, "init", "--quiet", "--template=", str(workspace)], check=True, capture_output=True,
                   timeout=30)
    planted = _plant(workspace)
    monkeypatch.chdir(workspace)
    # The planted folder comes first, as the current folder and as an absolute entry, then the real Git's folder.
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(workspace), os.path.dirname(real)]))
    started: list[str] = []
    run = subprocess.run

    def spy(argv, *args, **kwargs):
        started.append(argv[0])
        # The child runs in Git's own folder; -C or --git-dir names the repository.
        assert os.path.normcase(kwargs["cwd"]) == os.path.normcase(os.path.dirname(real))
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    assert common.git_filter_drivers(str(workspace), dict(os.environ)) is not None  # global config may name lfs
    assert common.git_submodule_names(str(workspace), dict(os.environ)) == ()
    assert workspace_changes._git(workspace, "rev-parse", "--show-toplevel") is not None
    assert ask._missing_cc_rules(workspace) is None  # not a linked worktree
    assert store_select._main_worktree(workspace) == workspace.resolve()
    assert workspace.resolve() in ask_scratch._checkout_roots(workspace)
    assert started and set(started) == {real}
    assert os.path.normcase(str(planted)) not in {os.path.normcase(path) for path in started}


def test_peerhub_git_reads_fail_closed_without_a_trusted_git(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    (workspace / ".git").mkdir(parents=True)
    _plant(workspace)
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(workspace)]))

    def refuse(argv, *args, **kwargs):
        raise AssertionError(f"started {argv[0]}")

    monkeypatch.setattr(subprocess, "run", refuse)
    assert common.git_filter_drivers(str(workspace), {}) is None
    assert common.git_submodule_names(str(workspace), {}) is None
    assert workspace_changes._git(workspace, "rev-parse", "--show-toplevel") is None
    assert ask._missing_cc_rules(workspace) is None
    assert store_select._main_worktree(workspace) is None
    with pytest.raises(GitUnavailable):
        ask_scratch._checkout_roots(workspace)


def test_read_only_ask_refuses_with_a_clear_error_without_a_trusted_git(tmp_path, monkeypatch):
    from peerhub.extensions.runtime_contract import PrespawnError
    from tests.communication.adapters.test_api_peers_wiring import _deliver_env

    workspace = tmp_path / "workspace"
    _plant(workspace)
    monkeypatch.setenv("PATH", str(workspace))
    with pytest.raises(PrespawnError, match="git was not found on PATH outside the current folder"):
        _deliver_env(monkeypatch, workspace, writable=False)


def test_git_program_skips_every_path_entry_inside_the_current_folder(tmp_path, monkeypatch):
    workspace, trusted = tmp_path / "workspace", tmp_path / "trusted"
    _plant(workspace / ".venv" / "Scripts")
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("PATH", str(workspace / ".venv" / "Scripts"))
    with pytest.raises(GitUnavailable):
        git_program()
    sibling = _plant(tmp_path / "workspace2" / "bin")  # a name that only starts like the current folder is outside it
    monkeypatch.setenv("PATH", os.pathsep.join([str(workspace / ".venv" / "Scripts"), str(sibling.parent)]))
    assert git_program() == str(sibling)
    # A current folder that is a drive or filesystem root excludes only itself, not every entry below it.
    _plant(trusted)
    monkeypatch.chdir(Path(tmp_path.anchor))
    monkeypatch.setenv("PATH", str(trusted))
    assert git_program() == str(trusted / GIT_NAME)


def test_held_roots_cover_a_git_read_of_another_root_until_released(tmp_path, monkeypatch):
    try:
        real = git_program()
    except GitUnavailable:
        pytest.skip("no git on PATH")
    workspace, other, elsewhere = tmp_path / "workspace", tmp_path / "other", tmp_path / "elsewhere"
    planted = _plant(workspace / ".venv" / "Scripts")
    other.mkdir()
    elsewhere.mkdir()
    subprocess.run([real, "init", "--quiet", "--template=", str(other)], check=True, capture_output=True, timeout=30)
    monkeypatch.chdir(elsewhere)  # the cwd rule does not help here: the workspace is not the current folder
    monkeypatch.setenv("PATH", os.pathsep.join([str(planted.parent), os.path.dirname(real)]))
    started: list[str] = []
    run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **kw: started.append(argv[0]) or run(argv, *a, **kw))
    release = hold_excluded_roots((workspace, other))
    try:
        assert workspace_changes.Worktree.discover(other) is not None
        assert git_program((other,)) == real
    finally:
        release()
    release()  # a second release is a no-op
    assert set(started) == {real}
    assert git_program((other,)) == str(planted)  # released: only the explicit roots apply again


def test_an_ask_holds_its_workspace_and_added_roots_for_the_delivery(tmp_path, monkeypatch):
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    added = tmp_path / "added"
    added.mkdir()
    held: list[set[str]] = []
    released: list[bool] = []

    def hold(roots):
        held.append({os.path.normcase(os.path.abspath(root)) for root in roots})
        return lambda: released.append(True)

    monkeypatch.setattr(ask, "hold_excluded_roots", hold)
    runtime = CliRuntimeTarget("cx", tmp_path, command=[sys.executable, FAKE], env_extra={"FAKE_KIND": "cx"},
                               timeout_s=120, writable=True, add_dirs=[added])
    result = ask.ask(tmp_path / "core.db", "cx", "question", request_id="r1", writable=True, runtime=runtime)
    assert result["status"] == "delivered"
    assert held == [{os.path.normcase(str(tmp_path.resolve())), os.path.normcase(str(added.resolve()))}]
    assert released == [True]


def test_read_only_check_env_excludes_the_added_roots(tmp_path, monkeypatch):
    from contextlib import ExitStack

    from peerhub.extensions.adapters import CliRuntimeTarget

    workspace, added = tmp_path / "workspace", tmp_path / "added"
    workspace.mkdir()
    added.mkdir()
    seen: list[tuple[str, ...]] = []

    def listing(workspace, env, exclude=()):
        seen.append(tuple(exclude))
        return ()

    monkeypatch.setattr(common, "git_filter_drivers", listing)
    monkeypatch.setattr(common, "git_submodule_names", listing)
    target = CliRuntimeTarget("cc", workspace, command=["fake-claude"], writable=False, add_dirs=[added])
    with ExitStack() as stack:
        target._read_only_check_env(stack, {})
    assert seen == [(str(added.resolve()),)] * 2
