"""#1233: PeerHub's own Git reads start git by absolute path, never a git in the current folder or a writable root."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from peerhub.cli import store_select
from peerhub.core.git_program import (GIT_NAME, GitUnavailable, block_current_folder_search, git_program,
                                      hold_excluded_roots, run_trusted_git)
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


# #1236: config and attributes a writable peer can change start no program in PeerHub's own Git reads.
_MARKER_SCRIPT = """import sys
with open(sys.argv[1], "a", encoding="utf-8") as marker:
    marker.write(sys.argv[2] + "\\n")
if sys.argv[2] == "clean":
    sys.stdout.buffer.write(sys.stdin.buffer.read())
elif sys.argv[2] == "textconv":
    with open(sys.argv[3], "rb") as source:
        sys.stdout.buffer.write(source.read())
"""


def _plant_config(real: str, repo: Path, scope: list[str], marker: Path, script: Path, hooks: Path) -> None:
    command = f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" "{marker.as_posix()}"'
    for key, value in (("filter.planted.clean", f"{command} clean"), ("filter.planted.smudge", f"{command} smudge"),
                       ("filter.planted.required", "true"), ("core.fsmonitor", f"{command} fsmonitor"),
                       ("diff.external", f"{command} external"), ("diff.planted.textconv", f"{command} textconv"),
                       ("diff.planted.command", f"{command} diffdriver"), ("core.hooksPath", hooks.as_posix()),
                       ("hook.planted.command", f"{command} confighook"), ("hook.planted.event", "post-index-change"),
                       ("core.pager", f"{command} pager"), ("protocol.allow", "always"),
                       ("protocol.ext.allow", "always")):
        subprocess.run([real, "-C", str(repo), "config", *scope, key, value], check=True, capture_output=True, timeout=30)


def _commit(real: str, repo: Path, *paths: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgSign=false"]
    subprocess.run([real, "-C", str(repo), "add", "--", *paths], check=True, capture_output=True, timeout=30)
    subprocess.run([real, "-C", str(repo), *identity, "commit", "-q", "--no-verify", "-m", "c"], check=True,
                   capture_output=True, timeout=30)
    return subprocess.run([real, "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True,
                          timeout=30).stdout.decode().strip()


def test_planted_repository_and_worktree_config_runs_nothing_in_peerhub_git_reads(tmp_path, monkeypatch):
    """A clean filter, an fsmonitor hook, diff.external, textconv, a diff driver, hooks and a pager planted in
    `.git/config` and in a linked worktree's `config.worktree` (with attributes in `.git/info/attributes`, which no
    setting can turn off) run under a plain `git status`/`git diff`, and none runs in any PeerHub Git read."""
    from peerhub.extensions.adapters import host_check_tree

    try:
        real = git_program()
    except GitUnavailable:
        pytest.skip("no git on PATH")
    main, linked, tools = tmp_path / "main", tmp_path / "linked", tmp_path / "planted"
    tools.mkdir()
    script, hooks = tools / "mark.py", tools / "hooks"
    markers = {main: tools / "main.txt", linked: tools / "linked.txt"}  # proves each tree's plants live on their own
    script.write_text(_MARKER_SCRIPT, encoding="utf-8")
    hooks.mkdir()
    hook = hooks / "post-index-change"
    hook.write_text(f'#!/bin/sh\n"{Path(sys.executable).as_posix()}" "{script.as_posix()}" "{markers[main].as_posix()}" '
                    'hook\n', encoding="utf-8")
    hook.chmod(0o755)
    subprocess.run([real, "init", "--quiet", "--template=", str(main)], check=True, capture_output=True, timeout=30)
    (main / "a.txt").write_text("one\n", encoding="utf-8")
    (main / "b.bin").write_text("b\n", encoding="utf-8")  # no attributes: diff.external, not the driver, diffs it
    first = _commit(real, main, "a.txt", "b.bin")
    (main / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    second = _commit(real, main, "a.txt")
    subprocess.run([real, "-C", str(main), "worktree", "add", "-q", str(linked)], check=True, capture_output=True,
                   timeout=30)
    subprocess.run([real, "-C", str(main), "config", "extensions.worktreeConfig", "true"], check=True,
                   capture_output=True, timeout=30)
    info = main / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("*.txt filter=planted diff=planted\n", encoding="utf-8")
    _plant_config(real, main, [], markers[main], script, hooks)
    _plant_config(real, linked, ["--worktree"], markers[linked], script, hooks)
    for tree in (main, linked):
        (tree / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
        (tree / "b.bin").write_text("b\nc\n", encoding="utf-8")
        (tree / "new.txt").write_text("new\n", encoding="utf-8")

    def transport(tree: Path) -> str:  # an ext:: remote runs its command when the transport is allowed
        words = [sys.executable, str(script), str(markers[tree]), "transport"]
        return "ext::" + " ".join(word.replace("%", "%%").replace(" ", "% ") for word in words)

    # Control: the plants are live under a plain Git read.
    for tree in (main, linked):
        subprocess.run([real, "-C", str(tree), "status"], capture_output=True, timeout=60)
        subprocess.run([real, "-C", str(tree), "diff", "HEAD"], capture_output=True, timeout=60)
        subprocess.run([real, "-C", str(tree), "diff", "--no-ext-diff", "HEAD"], capture_output=True, timeout=60)
        subprocess.run([real, "-C", str(tree), "ls-remote", transport(tree)], capture_output=True, timeout=60)
        ran = set(markers[tree].read_text(encoding="utf-8").split()) if markers[tree].exists() else set()
        assert {"clean", "fsmonitor", "external", "diffdriver", "textconv", "transport", "confighook"} <= ran, ran
        assert tree is linked or "hook" in ran  # the hooks folder's script writes to the main marker
    for marker in markers.values():
        marker.unlink(missing_ok=True)

    monkeypatch.setenv("GIT_EXTERNAL_DIFF", f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" '
                                            f'"{markers[main].as_posix()}" envexternal')
    monkeypatch.setenv("GIT_PAGER", "planted-pager")
    for tree in (main, linked):
        before = workspace_changes.snapshot(tree)
        assert before is not None and {"a.txt", "b.bin", "new.txt"} == set(before["entries"])
        assert workspace_changes.working_tree_paths(tree) == {"a.txt", "b.bin", "new.txt"}
        assert workspace_changes.working_tree_diff_stat(str(tree)) == {"files": 2, "insertions": 2, "deletions": 0,
                                                                       "binary_files": 0}
        facts = workspace_changes.inspect_paths(str(tree), first)
        assert facts["committed_files_since_recorded_head"] == ["a.txt"]
        assert workspace_changes.inspect_progress(str(tree), first)["commits_since_request"] == 1
        after = {**before, "head": first}
        assert workspace_changes.comparison(tree, after, before, lambda text: text)["paths"] == ["a.txt"]
        assert workspace_changes.Worktree.discover(tree) is not None
        assert common.git_filter_drivers(str(tree), dict(os.environ)) is not None
        assert common.git_submodule_names(str(tree), dict(os.environ)) == ()
        assert ask_scratch._checkout_roots(tree)
        store_select._main_worktree(tree)
        ask._missing_cc_rules(tree)
        denied = run_trusted_git(("-C", str(tree)), "ls-remote", transport(tree), timeout=60)
        assert denied.returncode != 0 and b"not allowed" in denied.stderr, denied.stderr
    git_dir = Path(subprocess.run([real, "-C", str(main), "rev-parse", "--absolute-git-dir"], check=True,
                                  capture_output=True, timeout=30).stdout.decode().strip())
    deadline = __import__("time").monotonic() + 60
    assert host_check_tree.head_commit(git_dir, deadline=deadline) == second
    assert host_check_tree.base_tree(git_dir, second, deadline=deadline)
    for marker in markers.values():
        assert not marker.exists(), marker.read_text(encoding="utf-8")


def test_replace_refs_cannot_hide_a_change_from_peerhub_git_reads(tmp_path):
    """#1236: a writable peer that replaces HEAD with a commit holding its staged edit hides it from plain Git."""
    try:
        real = git_program()
    except GitUnavailable:
        pytest.skip("no git on PATH")
    repo = tmp_path / "repo"
    subprocess.run([real, "init", "--quiet", "--template=", str(repo)], check=True, capture_output=True, timeout=30)
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    head = _commit(real, repo, "a.txt")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")

    def git(*args: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run([real, "-C", str(repo), *identity, *args], check=True, capture_output=True,
                              timeout=30).stdout.decode().strip()

    git("add", "a.txt")
    git("replace", head, git("commit-tree", git("write-tree"), "-p", head, "-m", "hide"))
    assert git("status", "--porcelain") == ""  # control: plain Git sees no change
    snap = workspace_changes.snapshot(repo)
    assert snap is not None and set(snap["entries"]) == {"a.txt"}
    assert workspace_changes.working_tree_paths(repo) == {"a.txt"}


def test_hardened_git_read_shares_one_deadline_across_its_git_processes(monkeypatch):
    from peerhub.core import git_program as core

    clock = iter([100.0, 101.0, 104.0, 109.0])
    timeouts: list[float] = []
    monkeypatch.setattr(core.time, "monotonic", lambda: next(clock))

    def listing(*args, timeout, **kwargs):
        timeouts.append(timeout)
        return ()

    monkeypatch.setattr(core, "list_filter_drivers", listing)
    monkeypatch.setattr(core, "_run", lambda program, location, args, env, timeout: timeouts.append(timeout))
    with pytest.raises(subprocess.TimeoutExpired):
        core.run_trusted_git(("-C", "w"), "status", timeout=8, program="git")
    assert timeouts == [7.0, 4.0]  # the second listing finds the 8 s budget spent


def test_hardened_git_read_fails_closed_when_its_filter_drivers_cannot_be_pinned(tmp_path, monkeypatch):
    from peerhub.core import git_program as core

    try:
        real = git_program()
    except GitUnavailable:
        pytest.skip("no git on PATH")
    workspace = tmp_path / "workspace"
    subprocess.run([real, "init", "--quiet", "--template=", str(workspace)], check=True, capture_output=True,
                   timeout=30)
    listings = iter([("a",), ("a", "b")])
    monkeypatch.setattr(core, "list_filter_drivers", lambda *args, **kwargs: next(listings))
    with pytest.raises(core.GitUnhardened, match="changed during the read"):
        core.run_trusted_git(("-C", str(workspace)), "status", timeout=30)
    monkeypatch.setattr(core, "list_filter_drivers", lambda *args, **kwargs: None)
    with pytest.raises(core.GitUnhardened, match="cannot list"):
        core.run_trusted_git(("-C", str(workspace)), "diff", timeout=30)
    assert workspace_changes._git(workspace, "status", "--porcelain=v2") is None
    # A read that passes no content through a filter needs no listing.
    assert core.run_trusted_git(("-C", str(workspace)), "rev-parse", "--git-dir", timeout=30).returncode == 0


def test_trusted_git_env_drops_inherited_git_variables_and_pins_named_drivers():
    from peerhub.core.git_program import trusted_git_env

    parent = {"PATH": "p", "GIT_DIR": "x", "git_external_diff": "x", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b",
              "GIT_CONFIG_VALUE_0": "c", "GIT_CONFIG": "f", "GIT_CONFIG_PARAMETERS": "'core.fsmonitor'='x'",
              "git_pager": "less", "git_config_key_1": "core.fsmonitor", "Git_Allow_Protocol": "ext"}
    env = trusted_git_env("/git/bin/git", parent, drivers=("a=b",))
    assert not {"GIT_DIR", "git_external_diff", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS"} & set(env)
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert "a.b" not in pairs and pairs["core.fsmonitor"] == "false" and pairs["protocol.allow"] == "never"
    assert pairs["filter.a=b.clean"] == pairs["filter.a=b.process"] == "" and pairs["filter.a=b.required"] == "false"
    assert pairs["core.hooksPath"] == os.path.join("/git/bin/git", "hooks")
    assert env["GIT_NO_LAZY_FETCH"] == "1" and env["GIT_OPTIONAL_LOCKS"] == "0" and env["PATH"] == "p"
    assert env["GIT_ALLOW_PROTOCOL"] == "" and env["GIT_NO_REPLACE_OBJECTS"] == "1"
    # A peer-view probe keeps the parent's pairs first (the peer's Git sees them) and appends the pins after them.
    peer = trusted_git_env("/git/bin/git", parent, peer_view=True)
    assert peer["GIT_CONFIG_KEY_0"] == "a.b" and peer["GIT_DIR"] == "x" and "GIT_CONFIG" not in peer
    assert peer["GIT_CONFIG_KEY_1"] == "core.fsmonitor"
    # GIT_CONFIG_PARAMETERS, read after the pairs, is gone; a parent spelling of a name the pins set is replaced
    assert "GIT_CONFIG_PARAMETERS" not in peer and not {"git_pager", "git_config_key_1", "Git_Allow_Protocol"} & set(peer)
    assert peer["GIT_PAGER"] == "cat" and peer["GIT_ALLOW_PROTOCOL"] == ""
