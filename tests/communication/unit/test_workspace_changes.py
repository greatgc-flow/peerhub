"""#515: Git change evidence for a writable ask."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from peerhub.extensions import workspace_changes

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "kept.txt").write_text("kept\n", encoding="utf-8")
    (root / "edited.txt").write_text("before\n", encoding="utf-8")
    (root / "removed.txt").write_text("gone soon\n", encoding="utf-8")
    (root / "dirty.txt").write_text("committed\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    (root / "dirty.txt").write_text("dirty before the ask\n", encoding="utf-8")
    return root


def test_changes_cover_added_modified_deleted_and_further_edits_of_dirty_files(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    (repo / "edited.txt").write_text("after\n", encoding="utf-8")
    (repo / "removed.txt").unlink()
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    (repo / "dirty.txt").write_text("edited again by the peer\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["status"] == "observed" and result["head_changed"] is False and result["partial"] is False
    assert {item["path"]: item["change"] for item in result["files"]} == {
        "dirty.txt": "modified", "edited.txt": "modified", "new.txt": "added", "removed.txt": "deleted"}
    assert workspace_changes.summary(result) == "changed: 4 files (dirty.txt, edited.txt, new.txt, removed.txt)"


def test_preexisting_dirty_state_alone_is_not_a_change(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert (result["count"], result["files"]) == (0, [])
    assert workspace_changes.summary(result) == "changed: no files"


def test_restore_and_commit_are_reported(repo: Path) -> None:
    before = workspace_changes.snapshot(repo)
    _git(repo, "checkout", "-q", "--", "dirty.txt")
    (repo / "kept.txt").write_text("committed by the peer\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "peer commit")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "dirty.txt", "change": "restored"}]
    assert result["head_changed"] is True and workspace_changes.summary(result).endswith("; HEAD moved")


def test_progress_counts_commits_and_net_tracked_diff(repo: Path) -> None:
    head = workspace_changes.snapshot(repo)["head"]
    _git(repo, "commit", "-qm", "checkpoint", "--allow-empty")
    (repo / "edited.txt").write_text("a\nb\n", encoding="utf-8")
    _git(repo, "add", "edited.txt")
    (repo / "dirty.txt").write_text("committed\n", encoding="utf-8")
    (repo / "removed.txt").unlink()
    (repo / "untracked.txt").write_text("ignored by tracked diff\n", encoding="utf-8")
    expected = {"files": 2, "insertions": 2, "deletions": 2, "binary_files": 0}
    assert workspace_changes.inspect_progress(str(repo), head) == {
        "commits_since_request": 1, "working_tree_diff_stat": expected,
    }
    assert workspace_changes.inspect_progress(str(repo), "a" * 40) == {
        "commits_since_request": None, "working_tree_diff_stat": expected,
    }
    assert workspace_changes.inspect_progress(None, head) == {
        "commits_since_request": None, "working_tree_diff_stat": None,
    }
    assert workspace_changes.inspect_progress(str(repo), head, deadline=0) == {
        "commits_since_request": None, "working_tree_diff_stat": None,
    }


def test_scope_is_the_workspace_subtree(repo: Path) -> None:
    lane = repo / "lane"
    lane.mkdir()
    before = workspace_changes.snapshot(lane)
    (repo / "outside.txt").write_text("another writer\n", encoding="utf-8")
    (lane / "inside.txt").write_text("this lane\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(lane))
    assert [item["path"] for item in result["files"]] == ["lane/inside.txt"]


def test_outside_a_git_work_tree_the_evidence_is_unavailable(tmp_path: Path) -> None:
    assert workspace_changes.snapshot(tmp_path) is None
    assert workspace_changes.changes(None, None) == {"status": "unavailable"}
    assert workspace_changes.summary({"status": "unavailable"}) is None


def test_writable_ask_reports_the_files_its_peer_changed(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    def target(kind, workspace, **options):
        return CliRuntimeTarget(kind, workspace, command=[sys.executable, FAKE], timeout_s=120,
                                writable=options.get("writable", False),
                                env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(Path(workspace) / "edited.txt")})

    monkeypatch.setattr(ask_mod, "build_ask_target", target)
    db = repo.parent / "store" / "core.db"
    written = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w1")
    assert written["status"] == "delivered", {k: written.get(k) for k in ("detail", "reason", "error", "message")}
    assert written["workspace_changes"]["files"] == [{"path": "edited.txt", "change": "modified"}]
    read_only = ask_mod.ask(db, "cx", "look", workspace=repo, request_id="r1", stream_id="other")
    assert "workspace_changes" not in read_only  # only writable asks are observed


def test_rename_reports_both_ends_and_a_vanished_untracked_file_is_deleted(repo: Path) -> None:
    (repo / "scratch.txt").write_text("untracked before\n", encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    _git(repo, "mv", "kept.txt", "moved.txt")
    (repo / "scratch.txt").unlink()
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert {item["path"]: item["change"] for item in result["files"]} == {
        "kept.txt": "deleted", "moved.txt": "added", "scratch.txt": "deleted"}


def test_hash_limits_never_invent_changes_and_mark_the_evidence_partial(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASHED_FILES", 2)
    for name in ("b.txt", "c.txt", "d.txt"):
        (repo / name).write_text(name, encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    (repo / "a.txt").write_text("sorted first\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert [item["path"] for item in result["files"]] == ["a.txt"] and result["partial"] is True
    assert result["summary"] == "changed: 1 file (a.txt) (partial)"


def test_summary_is_one_line_for_any_file_name() -> None:
    line = workspace_changes.summary({"status": "observed", "count": 1, "files": [{"path": "a\nb\x1b[2J"}]})
    assert line is not None and "\n" not in line and "\x1b" not in line


def test_replayed_writable_ask_observes_nothing(repo: Path, monkeypatch) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=options.get("writable", False),
        env_extra={"FAKE_KIND": kind}))
    db = repo.parent / "store" / "core.db"
    assert ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w1")["workspace_changes"]["count"] == 0
    replay = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w1")
    assert replay["workspace_changes"] == {"status": "unavailable", "reason": "replay"}


def test_inherited_git_variables_never_redirect_the_snapshot(repo: Path, tmp_path: Path, monkeypatch) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    before = workspace_changes.snapshot(repo)
    (repo / "edited.txt").write_text("after\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert [item["path"] for item in result["files"]] == ["edited.txt"]


def test_staged_file_deleted_from_the_worktree_is_deleted(repo: Path) -> None:
    (repo / "staged.txt").write_text("staged\n", encoding="utf-8")
    _git(repo, "add", "staged.txt")
    before = workspace_changes.snapshot(repo)
    (repo / "staged.txt").unlink()
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "staged.txt", "change": "deleted"}]


def test_files_over_the_hash_allowance_are_skipped_not_misreported(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 4)
    (repo / "big.txt").write_text("more than four bytes\n", encoding="utf-8")
    before = workspace_changes.snapshot(repo)
    assert before is not None and before["entries"]["big.txt"][1:] == (None, True) and before["partial"] is True
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["count"] == 0 and result["summary"] == "changed: no files (partial)"


def test_retargeted_symlink_is_a_change(repo: Path) -> None:
    link = repo / "link"
    try:
        link.symlink_to("kept.txt")
    except OSError:
        pytest.skip("symlinks need privileges on this host")
    before = workspace_changes.snapshot(repo)
    link.unlink()
    link.symlink_to("edited.txt")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "link", "change": "added"}] or result["files"] == [{"path": "link", "change": "modified"}]


def test_summary_folds_unicode_line_separators() -> None:
    line = workspace_changes.summary({"status": "observed", "count": 1, "files": [{"path": "a b"}]})
    assert line is not None and " " not in line


def test_oversized_files_are_never_opened(repo: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 4)
    opened: list[Path] = []
    real = workspace_changes._bounded_digest
    monkeypatch.setattr(workspace_changes, "_bounded_digest", lambda path, allowance: opened.append(path) or real(path, allowance))
    for index in range(3):
        (repo / f"big{index}.txt").write_text("more than four bytes\n", encoding="utf-8")
    snap = workspace_changes.snapshot(repo)
    assert snap is not None and snap["partial"] is True
    assert not [path for path in opened if path.name.startswith("big")]


def test_editing_an_unresolved_conflict_is_a_change(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "edited.txt").write_text("side\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "side")
    _git(repo, "checkout", "-q", "-")
    (repo / "dirty.txt").write_text("committed\n", encoding="utf-8")  # clean the fixture's dirty file
    (repo / "edited.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "main")
    subprocess.run(["git", "merge", "-q", "side"], cwd=repo, capture_output=True)  # conflicts on edited.txt
    before = workspace_changes.snapshot(repo)
    (repo / "edited.txt").write_text("resolved by hand, not yet staged\n", encoding="utf-8")
    result = workspace_changes.changes(before, workspace_changes.snapshot(repo))
    assert result["files"] == [{"path": "edited.txt", "change": "modified"}]
