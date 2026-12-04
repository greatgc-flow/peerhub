"""`peerhub explain parallel-quota`: using quota evidence to plan parallel work.

Hints only (no new command). Every number and direction is read from its one source, not retyped here.
"""
from __future__ import annotations

import re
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
    assert TOPIC in re.search(r"peerhub explain <topic> for: ([a-z0-9, -]+?);", guide).group(1).split(", ")
    assert len(guide.replace("\r\n", "\n").encode("utf-8")) <= GUIDE_MAX_BYTES


def test_topic_points_to_the_wave_procedure():
    text = _text()
    assert text.startswith("Size parallel work: policy, freshness, task fit, then PACE")
    assert "Negative PACE means behind even burn" in text
    steps = ["peerhub diag --plan", "workspace policy", "check freshness", "fit the task", "lowest 7D PACE",
             "--max-parallel", "Reread the plan only if a launch depends on a stale pool",
             "docs/batch.md#parallel-work-over-the-least-quota"]
    positions = [text.index(step) for step in steps]
    assert positions == sorted(positions), "read quota, pick pools, split, run a wave, reread when needed"


def test_docs_match_the_pool_order_and_resource_thresholds():
    text = _text()
    assert ("lowest 7D PACE first" if POOLS_USE_FIRST_ASCENDING else "highest 7D PACE first") in text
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


def test_agents_file_and_docs_point_to_the_topic():
    docs = (REPO / "docs" / "lessons.md").read_text(encoding="utf-8")
    assert f"(`{TOPIC}`)" in docs
    agents = REPO.parent / "AGENTS.md"  # the workspace file lives outside the repository: checked only where it exists
    if agents.is_file():
        assert f"peerhub explain {TOPIC}" in agents.read_text(encoding="utf-8")


def test_batch_doc_explains_the_loop():
    doc = (REPO / "docs" / "batch.md").read_text(encoding="utf-8")
    assert f"peerhub explain {TOPIC}" in doc
    for needle in ("peerhub diag --plan", "peerhub observation refresh", "--max-parallel"):
        assert needle in doc


def test_ai_reads_diag_and_never_the_monitor(capsys):
    text = _text()
    assert "load line" in text and "peerhub diag --plan" in text
    assert "peerhub monitor` is the human screen" in _batch_guide()
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    assert "diag --plan" in guide and "monitor" in guide and "human" in guide
    agents = REPO.parent / "AGENTS.md"
    if agents.is_file():
        assert "never `peerhub monitor`" in agents.read_text(encoding="utf-8")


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
    for needle in ("peerhub guide", "peerhub diag --plan", "peerhub monitor", "peerhub explain report-issues", "peerhub ask"):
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
    refresh = "Refresh only the stale pool that would change the decision"
    assert "AI: diag --plan | human, read once: monitor --snapshot | live watch with TTY probes: monitor" in guide
    assert "Read the plan once per session" in guide
    assert "Refresh and reread only if a launch depends on a stale pool" in guide
    assert refresh in lesson_by_id("instruction-diet")[0]["fix"] and refresh in _text()
    assert "writes-and-uncertain" in guide and "diag running" in lesson_by_id("writes-and-uncertain")[0]["fix"]


def test_batch_guide_has_the_throttle_rule_and_the_reconcile_steps():
    text = _batch_guide()
    assert "do not reroute" in text and "reduce concurrency" in text
    assert "diag health --stream" in text and "diag running" in text


def test_readme_upgrade_makes_the_backup_a_checked_step_before_the_install():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    upgrade = readme[readme.index("### Upgrade"):readme.index("### Uninstall")]
    backup = upgrade[:upgrade.index("pip install -U peerhub")]
    assert "printed backup command" in backup and "exact path" in backup
    assert "must exit 0" in backup and "new modified time" in backup


def test_batch_guide_explains_the_unmapped_count():
    text = _batch_guide()
    assert "unmapped" in text and "in-flight" in text and L.PLAN_NA_POOLS_LABEL in text


def test_batch_guide_says_a_profile_under_several_pools_spends_each_of_them():
    text = _batch_guide()
    assert "under several pools" in text and "spends each" in text
