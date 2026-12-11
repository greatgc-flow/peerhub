"""Pin path routing and review evidence required by the PR merge gate."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from tools import ci_platform, ci_review_gate, release_ci

pytestmark = [pytest.mark.package, pytest.mark.ci]
ROOT = Path(__file__).resolve().parents[3]
HEAD = "a" * 40
OLD = "b" * 40
AUTHOR = 11


@pytest.mark.parametrize(("changed", "expected"), [
    (".github/workflows/CI.yml", True),
    ("tools/release_ci.py", True),
    ("tools/ci_review_gate.py", True),
    ("peerhub/core/store.py", True),
    ("peerhub/extensions/backup.py", True),
    ("peerhub/cli/guide.py", False),
    ("README.md", False),
])
def test_classifies_pr_diff_using_base_protected_manifest(
    monkeypatch: pytest.MonkeyPatch, changed: str, expected: bool,
) -> None:
    def merge_base(_root: Path, *args: str) -> str:
        assert args == ("merge-base", "base", HEAD)
        return "fork\n"

    def diff(_root: Path, *args: str) -> str:
        assert args == ("diff", "--no-renames", "--name-only", "-z", "fork", HEAD, "--")
        return changed + "\0"

    def manifest(_root: Path, *args: str) -> str:
        assert args == release_ci.git_show_args("base", release_ci.PROTECTED_MANIFEST_REL)
        return (ROOT / release_ci.PROTECTED_MANIFEST_REL).read_text(encoding="utf-8")

    monkeypatch.setattr(ci_review_gate, "git_output", merge_base)
    monkeypatch.setattr(ci_platform, "git_output", diff)
    monkeypatch.setattr(release_ci, "git_output", manifest)
    assert ci_review_gate.gated_paths(ROOT, "base", HEAD) == ({changed} if expected else set())


def frame(sha: str = HEAD, safety: str = ": none") -> str:
    return (f"VERDICT: AGREE\nSCORE: 95/100\nREPORT\nSAFETY{safety}\n"
            f"PRE-EXISTING: none\nEDGE: none\nReviewed-SHA: {sha}\nEND REPORT")


def review(**overrides: Any) -> dict[str, Any]:
    return {"commit_id": HEAD, "state": "APPROVED", "author_association": "MEMBER",
            "user": {"id": 22, "type": "User"}, "body": frame(), **overrides}


@pytest.mark.parametrize("overrides", [
    {"commit_id": OLD},
    {"state": "PENDING"},
    {"state": "DISMISSED"},
    {"state": "COMMENTED"},
    {"user": {"id": AUTHOR, "type": "User"}},
    {"user": {"id": 22, "type": "Bot"}},
    {"author_association": "NONE"},
    {"body": "LGTM"},
])
def test_requires_independent_current_head_approval(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="independent GitHub approval"):
        ci_review_gate.review_frames([review(**overrides)], HEAD, AUTHOR)


@pytest.mark.parametrize(("reviews", "error"), [
    ([review()], None),
    ([review(), review(commit_id=OLD, body=frame(OLD, ":\n- old finding"))], None),
    ([review(body=frame(OLD))], "Review summary failed"),
    ([review(body="VERDICT: AGREE")], "Review summary failed"),
    ([review(), review(state="CHANGES_REQUESTED", body=frame(safety=":\n- open finding"))], "SAFETY"),
])
def test_all_current_frames_must_pass_summary(
    monkeypatch: pytest.MonkeyPatch, reviews: list[dict[str, Any]], error: str | None,
) -> None:
    bodies = ci_review_gate.review_frames(reviews, HEAD, AUTHOR)
    files = {Path(f"review-{index}.txt"): body for index, body in enumerate(bodies)}
    monkeypatch.setattr(Path, "read_text", lambda path, **_kwargs: files[path])
    if error is None:
        ci_review_gate.verify_review_files(list(files), HEAD)
    else:
        with pytest.raises(ValueError, match=error):
            ci_review_gate.verify_review_files(list(files), HEAD)


def test_ci_pass_requires_plan_with_base_review_gate() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    plan = workflow["jobs"]["plan"]
    step = next(step for step in plan["steps"] if step.get("name") == "Enforce head-bound PR review")
    assert step["if"] == "github.event_name == 'pull_request'"
    assert step["working-directory"] == "${{ runner.temp }}/plan-base"
    assert step["env"]["EVENT_HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert plan["permissions"]["pull-requests"] == "read"
    assert 'if [ "$requires_review" = true ]; then\n  python -m pip install' in step["run"]
    assert 'python -m tools.ci_review_gate verify "$GITHUB_REPOSITORY" "$PR_NUMBER" "$EVENT_HEAD" "$PR_AUTHOR_ID"' in step["run"]
    assert not step.get("continue-on-error")
    aggregate = workflow["jobs"]["ci-pass"]
    assert "plan" in aggregate["needs"]
    assert any('test "$PLAN_RESULT" = success' in s.get("run", "") for s in aggregate["steps"])
