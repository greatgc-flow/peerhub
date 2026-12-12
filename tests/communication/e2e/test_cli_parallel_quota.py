"""`peerhub explain parallel-quota`: using quota evidence to plan parallel work.

Hints only (no new command). Every number and direction is read from its one source, not retyped here.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.lessons import lesson_by_id
from peerhub.cli.monitor_format import POOLS_USE_FIRST_ASCENDING
from peerhub.core import load_limits as L
from peerhub.cli.guide import GUIDE_MAX_BYTES

pytestmark = [pytest.mark.unit]

REPO = Path(__file__).resolve().parents[3]
TOPIC = "parallel-quota"


def _text() -> str:
    (lesson,) = lesson_by_id(TOPIC)
    return " ".join(" ".join([lesson["title"], lesson["symptom"], lesson["fix"]]).split())


def _batch_guide() -> str:
    return " ".join((REPO / "docs" / "batch.md").read_text(encoding="utf-8").split())


def test_topic_exists_and_is_named_by_the_guide(capsys):
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    assert f"peerhub explain {TOPIC}" in guide
    assert len(guide.replace("\r\n", "\n").encode("utf-8")) <= GUIDE_MAX_BYTES


def test_topic_points_to_the_wave_procedure():
    text = _text()
    assert text.startswith("Route eligible parallel work by lowest PACE")
    assert "PACE is even-burn remaining minus actual remaining, in percentage points" in text
    assert "Negative PACE means slower use than even burn" in text
    steps = ["peerhub diag --plan", "qualify for the task and workspace policy", "lowest 7D PACE",
             "same freshness tier", "no fixed peer order",
             "--max-parallel", "Refresh and reread if a launch depends on stale quota",
             "docs/batch.md#parallel-work-over-the-least-quota"]
    positions = [text.index(step) for step in steps]
    assert positions == sorted(positions), "read quota, pick pools, split, run a wave, reread when needed"


def test_docs_match_the_pool_order_and_resource_thresholds():
    text = _text()
    assert ("lowest 7D PACE" if POOLS_USE_FIRST_ASCENDING else "highest 7D PACE") in text
    assert "--max-parallel n" in text
    text = _batch_guide()
    assert "whether the next wave needs fresh G-5H evidence" in text
    for word in ("spend", "hold", "rest", "blocked", "stale"):
        assert word in text
    assert "short windows that can gate it" in text


def test_batch_guide_names_the_cost_rules():
    text = _batch_guide()
    for rule in ("lowest tier that fits", "fresh", "facts inline", "different model", "no shared files",
                 "peerhub observation refresh", "peerhub monitor"):
        assert rule in text


def test_lessons_doc_points_to_the_topic():
    docs = (REPO / "docs" / "lessons.md").read_text(encoding="utf-8")
    assert f"(`{TOPIC}`)" in docs


def test_batch_doc_explains_the_loop():
    doc = (REPO / "docs" / "batch.md").read_text(encoding="utf-8")
    assert f"peerhub explain {TOPIC}" in doc
    for needle in ("peerhub diag --plan", "peerhub observation refresh", "--max-parallel"):
        assert needle in doc


def test_ai_reads_diag_and_never_the_monitor(capsys):
    text = _text()
    assert "HOST and RUN" in text and "load line in peerhub diag --plan --all" in text
    assert "peerhub monitor` is the human screen" in _batch_guide()
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    assert "diag --plan" in guide and "monitor" in guide and "Human" in guide


def test_docs_match_the_resource_thresholds():
    doc = (REPO / "docs" / "batch.md").read_text(encoding="utf-8")
    assert f"| Free RAM | Below {L.MIN_FREE_RAM_GB} GB |" in doc
    assert f"| CPU load | At or above {L.CPU_BUSY_WARN_PCT}% |" in doc
    assert "the `load:` line" in doc and "human screen" in (REPO / "docs" / "monitor.md").read_text(encoding="utf-8")


def test_batch_guide_gives_facts_and_leaves_the_decision_to_the_ai():
    text = _batch_guide()
    assert "Size the wave" in _text() and "Choose `n`" in text


def test_guide_batch_line_does_not_cap_parallel_work_at_a_fixed_number(capsys):
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    batch = next(line for line in guide.splitlines() if line.startswith("Batch:"))
    assert "--max-parallel n = up to n at once" in batch and TOPIC in guide


def test_batch_guide_covers_inflight_spend_mid_wave_refusal_and_replay():
    text = _batch_guide()
    assert "in-flight" in text and "margin" in text
    assert "refused" in text and "still run" in text and "same batch ID replays" in text
    after_wave = text.split("5. After each wave", 1)[1].split("6.", 1)[0]
    assert "refresh only if the next launch depends on a stale pool" in after_wave
    assert "peerhub observation refresh --peers cx" in after_wave
    assert "Read `peerhub diag --plan` again" in after_wave
    assert text.index("5. After each wave") > text.index("--max-parallel n")


def test_help_start_line_and_batch_doc_point_to_the_one_recipe(capsys):
    top = _help_top(capsys)
    for needle in ("peerhub guide", "peerhub explain setup", "peerhub --db DB ask"):
        assert needle in top
    doc = (REPO / "docs" / "batch.md").read_text(encoding="utf-8")
    section_h = doc[doc.index("**H. Balancing rule**"):doc.index("**I. Concurrency**")]
    assert f"peerhub explain {TOPIC}" in section_h
    section_j = doc[doc.index("### Size a parallel wave"):]
    assert "peerhub observation refresh" in section_j.split("5. After each wave")[1]


def _help_top(capsys) -> str:
    with pytest.raises(SystemExit):
        main(["--help"])
    return " ".join(capsys.readouterr().out.split())


def test_batch_guide_says_the_json_rows_name_their_profiles():
    text = _batch_guide()
    assert "--json" in text and "profiles" in text and "`load` object" in text


def test_batch_guidance_points_to_plan_policy_and_leaves_selection_to_the_caller():
    doc = (REPO / "docs" / "batch.md").read_text(encoding="utf-8")
    h = doc[doc.index("**H. Balancing rule**"):doc.index("**I. Concurrency**")]
    j = doc[doc.index("### Size a parallel wave"):]
    assert all(word in h for word in ("peerhub diag --plan", "PLAN_SPEND_PACE_PT", "PLAN_REST_PACE_PT", "quota_policy.py"))
    assert "under 5%" not in h + j and "max(days_to_reset" not in h + j
    assert "Compare PACE among candidates that fit the task" in j and "freshness" in j


def test_guide_distinguishes_plan_reads_from_refreshes_and_points_to_recovery(capsys):
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    from peerhub.cli.app import build_parser

    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["diag", "--help"])
    assert exit_info.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    for text in (guide, help_text, lesson_by_id("instruction-diet")[0]["fix"], _text()):
        assert "once per turn" in text
        assert "Refresh and reread if a launch depends on stale quota" in text
    assert "peerhub observation refresh --peers PEER" in _text()
    assert "writes-and-uncertain" in guide and "diag running" in lesson_by_id("writes-and-uncertain")[0]["fix"]


def test_batch_guide_has_the_throttle_rule_and_the_reconcile_steps():
    text = _batch_guide()
    assert "do not reroute" in text and "reduce concurrency" in text
    assert "diag health --stream" in text and "diag running" in text


def test_upgrade_makes_the_backup_a_checked_step_before_the_install():
    windows = (REPO / "docs/windows.md").read_text(encoding="utf-8")
    upgrade = windows[windows.index("## Upgrade"):windows.index("## Uninstall")]
    backup = upgrade[:upgrade.index("pip install -U peerhub")]
    assert "printed backup command" in backup and "exact path" in backup
    assert "must exit 0" in backup and "new modified time" in backup


def test_batch_guide_explains_the_unmapped_count():
    text = _batch_guide()
    assert "unmapped" in text and "in-flight" in text and L.PLAN_NA_POOLS_LABEL in text


def test_batch_guide_says_a_profile_under_several_pools_spends_each_of_them():
    text = _batch_guide()
    assert "under several pools" in text and "spends each" in text
