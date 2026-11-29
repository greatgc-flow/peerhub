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
