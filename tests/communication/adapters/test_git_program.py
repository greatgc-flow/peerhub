"""#1233: PeerHub's own Git reads start git by absolute path, never a git in the current folder or a writable root."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from peerhub.cli import store_select
from peerhub.core.git_program import GIT_NAME, GitUnavailable, block_current_folder_search, git_program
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
