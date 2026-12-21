"""Role files and the collaboration guidance (peer efficiency, Slice A)."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_role_index_paths_exist_and_reviewer_sections_are_present() -> None:
    agents = (REPO / "AGENTS.md").read_text(encoding="utf-8")
    lane = agents[agents.index("## Lane rules"):]
    assert "Keep secrets, credentials and personal data out of files, commits, issues and replies." in lane
    roles = re.findall(r"\]\((docs/roles/[a-z-]+\.md)\)", lane)
    assert roles == ["docs/roles/implementer.md", "docs/roles/reviewer.md", "docs/roles/lead.md"]
    for role in roles:
        path = REPO / role
        assert path.is_file() and path.stat().st_size < 3072, role
    reviewer = (REPO / "docs/roles/reviewer.md").read_text(encoding="utf-8")
    for section in ("## Gate review or vote", "## Scoring review", "## Design consult", "## Fact-finding"):
        assert section in reviewer
    implementer = (REPO / "docs/roles/implementer.md").read_text(encoding="utf-8")
    for duty in ("NOW.md", "regression test", "owner row", "changelog.d/", "NOT RUN"):
        assert duty in implementer


def test_reviewer_fix_guide_covers_each_affected_sibling() -> None:
    reviewer = (REPO / "docs/roles/reviewer.md").read_text(encoding="utf-8")
    gate = reviewer.split("## Gate review or vote\n", 1)[1].split("\n## ", 1)[0]
    bullets = [" ".join(bullet.split()) for bullet in gate.split("\n- ")[1:]]
    assert any("every finding and every further improvement, including edge cases, a fix guide" in bullet
               for bullet in bullets)
    assert "For each blocking finding, name the violated invariant" in " ".join(bullets)
    assert any("Report the defect once." in bullet and
               "For each affected sibling, name its fix location and the negative test that proves the fix." in bullet
               for bullet in bullets)
    assert bullets[-1].startswith("End the reply with a MECE improvement map.")
    assert "mutually exclusive categories that together cover every item, and list each item once." in bullets[-1]


def test_collaboration_doc_has_routing_brief_sync_handoff_and_tiers() -> None:
    doc = (REPO / "docs/collaboration.md").read_text(encoding="utf-8")
    for needle in ("## Route by task class", "**Brief card**", "## Sync before work", "SCOPE: NONE | WRITE:",
                   "**Handoff**", "| T0 |", "| T1 |", "| T2 |", "| T3 |", "--expect-paths", "mark if unusable:"):
        assert needle in doc, needle
    assert "Review verdicts are at most 1.5 KB" in doc
    assert "Writable implementers reply inline using the [hand-back template](roles/implementer.md#hand-back)" in doc
    assert "A read-only peer's reply is its verdict." in doc


def test_collaboration_lesson_routes_every_task_class() -> None:
    lessons = tomllib.loads((REPO / "peerhub/config_data/lessons.toml").read_text(encoding="utf-8"))["lessons"]
    fix = next(lesson for lesson in lessons if lesson["id"] == "collaboration")["fix"]
    for needle in ("--class", "votes", "short reviews", "lookups", "implementation", "releases", "--expect-paths", "mark if unusable:"):
        assert needle in fix, needle


def test_feedback_loop_is_complete_and_reachable() -> None:
    page = REPO / "docs/feedback-loop.md"
    text = page.read_text(encoding="utf-8")
    principles, loop = text.split("\n## The loop\n", 1)
    assert re.findall(r"(?m)^- \*\*(P\d+)\.", principles) == [f"P{n}" for n in range(1, 7)]
    assert re.findall(r"(?m)^(\d+)\. \*\*", loop) == [str(n) for n in range(1, 7)]
    for source, section in (("README.md", "Doc map"), ("docs/index.md", None),
                            ("docs/collaboration.md", "Share what you learn")):
        path = REPO / source
        body = path.read_text(encoding="utf-8")
        if section:
            body = body.split(f"\n## {section}\n", 1)[1].split("\n## ", 1)[0]
        links = re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", body)
        assert any((path.parent / link).resolve() == page for link in links if "://" not in link), source


def test_ag_effort_card_avoids_short_votes() -> None:
    profiles = tomllib.loads((REPO / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))["profiles"]
    card = profiles["ag.effort"]
    assert "short votes" in card["avoid_for"] and len(card["avoid_for"]) <= 80
    assert "cross-reviews" not in card["use_for"]
    assert "docs/design/peer-efficiency-2026-11-29.md" in card["evidence"]
