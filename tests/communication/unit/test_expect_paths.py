"""--expect-paths: a writable ask reports changed files outside the expected globs (peer efficiency, Slice C)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from peerhub.extensions.workspace_changes import scope_breach

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires Git on PATH")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "docs" / "a.md").write_text("a\n", encoding="utf-8")
    (root / "edited.txt").write_text("before\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


def test_scope_breach_lists_files_matching_no_glob() -> None:
    observed = {"status": "observed", "count": 3, "files": [
        {"path": "docs/a.md", "change": "modified"}, {"path": "src/x.py", "change": "added"},
        {"path": "new/name.md", "change": "renamed", "from": "docs/old.md"}]}
    assert scope_breach(observed, ["docs/*"]) == {"status": "observed", "expected": ["docs/*"],
                                                  "count": 2, "files": ["src/x.py", "new/name.md"]}
    assert scope_breach(observed, ["docs/*", "src/*.py", "new/*"])["count"] == 0
    assert scope_breach({"status": "unavailable"}, ["docs/*"]) == {"status": "unavailable", "expected": ["docs/*"]}
    moved_in = {"status": "observed", "files": [{"path": "docs/core.py", "change": "renamed", "from": "src/core.py"}]}
    assert scope_breach(moved_in, ["docs/*"])["files"] == ["src/core.py"]  # the source left scope too
    assert scope_breach({"status": "observed", "files": [{"path": "docs/a.md", "change": "modified"}]},
                        ["docs" + chr(92) + "*"])["count"] == 0  # a Windows-style glob matches Git's / paths
    partial = dict(observed, partial=True, count=5)
    assert scope_breach(partial, ["docs/*"])["partial"] is True  # more changes exist than were listed


def test_changes_outside_expected_paths_are_reported_as_scope_breach(repo: Path, monkeypatch, capsys) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    def target(kind, workspace, **options):
        return CliRuntimeTarget(kind, workspace, command=[sys.executable, FAKE], timeout_s=120,
                                writable=options.get("writable", False),
                                env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(Path(workspace) / "edited.txt")})

    monkeypatch.setattr(ask_mod, "build_ask_target", target)
    db = repo.parent / "store" / "core.db"
    result = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, expect_paths=["docs/*"], request_id="w1")
    assert result["scope_breach"] == {"status": "observed", "expected": ["docs/*"], "count": 1, "files": ["edited.txt"]}
    inside = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, expect_paths=["*.txt"], request_id="w2",
                         stream_id="other")
    assert inside["scope_breach"]["count"] == 0
    plain = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, request_id="w3", stream_id="third")
    assert "scope_breach" not in plain  # without the option nothing changes
    replay = ask_mod.ask(db, "cx", "edit", workspace=repo, writable=True, expect_paths=["docs/*"], request_id="w1")
    assert replay["scope_breach"] == {"status": "unavailable", "expected": ["docs/*"]}


def test_cli_requires_writable_and_prints_one_breach_line(repo: Path, monkeypatch, capsys) -> None:
    from peerhub.extensions.runtime_contract import reply_evidence
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module

    code = main(["--db", str(repo.parent / "core.db"), "ask", "cx", "x", "--expect-paths", "docs/*", "--json"])
    assert code != 0 and "--expect-paths needs --writable" in capsys.readouterr().err
    monkeypatch.setattr(ask_module, "ask", lambda db, peer, prompt, **options: {
        "status": "delivered", "response": "ok", "certainty": "TERMINAL", "record_id": "a", "requested_record_id": "a",
        **reply_evidence(terminal=True, answer_loss=False),
        "scope_breach": {"status": "observed", "expected": options["expect_paths"], "count": 2, "files": ["x.py", "y.py"]}})
    assert main(["--db", "unused.db", "ask", "cx", "x", "--writable", "--expect-paths", "docs/*", "--verbose"]) == 0
    err = capsys.readouterr().err
    assert "scope breach: 2 files outside --expect-paths (x.py, y.py)" in err
    many = [f"f{i}.py" for i in range(7)]
    monkeypatch.setattr(ask_module, "ask", lambda db, peer, prompt, **options: {
        "status": "delivered", "response": "ok", "certainty": "TERMINAL", "record_id": "a", "requested_record_id": "a",
        **reply_evidence(terminal=True, answer_loss=False),
        "scope_breach": {"status": "observed", "expected": options["expect_paths"], "count": 7, "files": many}})
    assert main(["--db", "unused.db", "ask", "cx", "x", "--writable", "--expect-paths", "docs/*", "--verbose"]) == 0
    assert "scope breach: 7 files outside --expect-paths (f0.py, f1.py, f2.py, f3.py, f4.py +2)" in capsys.readouterr().err
