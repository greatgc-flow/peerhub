"""`peerhub guide` (0.25.0 plan D5/D6/A5): decisions only, <= 1600 bytes; the rest moved to `peerhub explain <topic>`.

Tests:
- size cap, one pointer line, every pointer topic resolves
- caller-chosen parallelism and shared resource thresholds
- the vote policy and the verdict template (D6/A5)
- every fact of the former guide is still reachable through `explain`
- works without store or providers; pointers in --help and README.md
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

from peerhub import __version__
from peerhub.cli.app import build_parser, main
from peerhub.cli.lessons import lesson_by_id, load_lessons
from peerhub.cli.guide import GUIDE_MAX_BYTES
from peerhub.core.peer_kinds import QUOTA_CAPABLE_PEERS
from tools.release_notes import release_notes

pytestmark = [pytest.mark.unit]

REPO = Path(__file__).resolve().parents[3]
TOPICS = ("ask-basics", "writes-and-uncertain", "store-and-upgrade", "discovery-commands", "report-issues")


def _guide(capsys) -> str:
    assert main(["guide"]) == 0
    return capsys.readouterr().out.replace("\r\n", "\n")


def _explained(topic: str) -> str:
    """The whole text of one topic (title, symptom, fix) with whitespace folded."""
    (lesson,) = lesson_by_id(topic)
    return " ".join(" ".join([lesson["title"], lesson["symptom"], lesson["fix"]]).split())


def _topics_named_by(guide: str) -> list[str]:
    named = re.findall(r"peerhub explain ([a-z][a-z0-9-]+)", guide)
    listed = re.search(r"peerhub explain <topic> for: ([a-z0-9, -]+?);", guide)
    assert listed, "the guide has one pointer line: 'peerhub explain <topic> for: a, b, c; ...'"
    return [*named, *listed.group(1).split(", ")]


# ---- size and shape ---------------------------------------------------------------------------------------------

def test_guide_is_at_most_1600_bytes_of_lf_text(capsys):
    out = _guide(capsys)
    assert len(out.encode("utf-8")) <= GUIDE_MAX_BYTES, f"{len(out.encode('utf-8'))} bytes"
    assert "\r" not in out and out.isascii()
    assert len(out.splitlines()) <= 14


def test_guide_does_not_read_profiles_and_ignores_a_hostile_overlay(capsys, monkeypatch, tmp_path):
    """The profile table moved to `peerhub profile list`: a broken or hostile overlay cannot change the guide."""
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    baseline = _guide(capsys)
    home = tmp_path / "cfg"
    home.mkdir()
    (home / "models.toml").write_text('schema_version = 1\n[profiles."cx.standard"]\nselection_mode = "pinned"\n'
                                      'model = "X\\u001b[2JINJECTED"\n', encoding="utf-8")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))
    assert _guide(capsys) == baseline
    (home / "models.toml").write_text("[not toml", encoding="utf-8")
    assert _guide(capsys) == baseline


def test_guide_works_without_store_or_providers(tmp_path, monkeypatch, capsys):
    empty_dir = tmp_path / "empty_workspace"
    empty_dir.mkdir()
    monkeypatch.chdir(empty_dir)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    monkeypatch.delenv("PEERHUB_CONFIG_HOME", raising=False)
    assert main(["guide"]) == 0
    assert "PeerHub guide" in capsys.readouterr().out
    assert not (empty_dir / ".peerhub").exists()


def test_guide_json_carries_the_same_text(capsys):
    import json

    assert main(["guide"]) == 0
    text = capsys.readouterr().out
    assert main(["guide", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["guide"].strip() == text.strip()


def test_guide_lists_orchestrator_check_within_budget(capsys):
    out = _guide(capsys)
    topic_line = "More: `peerhub profile list`; peerhub explain <topic> for: setup, ask-basics, writes-and-uncertain, store-and-upgrade, parallel-quota, discovery-commands, report-issues, ag-recipe, api-peers, collaboration, orchestrator-check; `peerhub explain lessons`."
    lines = out.splitlines()
    assert lines.count(topic_line) == 1
    lead = "Lead: Chain read-only tasks; read receipts first. See orchestrator-check."
    assert lines[-2] == lead and lines[-1].startswith("Uncertain:")
    assert len(out.encode("ascii")) <= 1600 and len(out.splitlines()) <= 14 and "\r" not in out
    assert main(["guide", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["guide"] == out.removesuffix("\n")
    assert main(["explain", "orchestrator-check"]) == 0
    assert capsys.readouterr().out.startswith("orchestrator-check:")


def test_readme_quota_peers_match_the_cli_defaults(capsys):
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    peers = " ".join(QUOTA_CAPABLE_PEERS)
    defaults = re.search(r"Observation refresh defaults to (.+?)\.", readme)
    assert defaults and re.findall(r"`([a-z]+)`", defaults[1]) == list(QUOTA_CAPABLE_PEERS)

    parser = build_parser()
    assert parser.parse_args(["observation", "refresh"]).peers == list(QUOTA_CAPABLE_PEERS)
    assert parser.parse_args(["monitor"]).peers == list(QUOTA_CAPABLE_PEERS)
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["observation", "refresh", "--help"])
    assert exc.value.code == 0
    assert f"(default: {peers})" in " ".join(capsys.readouterr().out.split())


# ---- the decisions ----------------------------------------------------------------------------------------------

def test_guide_states_the_decision_order_and_points_to_operational_details(capsys):
    out = _guide(capsys)
    routing = next(line for line in out.splitlines() if line.startswith("Among peers permitted by this workspace"))
    order = [routing.index(term) for term in ("freshness", "capability and minimum tier", "PACE among comparable pools")]
    assert order == sorted(order) and "profile cards" in routing
    assert {"ask-basics", "ask-timeouts", "writes-and-uncertain", "independent-peer-votes"} <= set(_topics_named_by(out))
    assert "Stop the stream" in out


def test_guide_votes_point_to_the_policy_and_verdict_template(capsys):
    out = _guide(capsys)
    votes = next(line for line in out.splitlines() if line.startswith("Votes: "))
    assert "peerhub explain independent-peer-votes" in votes
    assert "VERDICT / BLOCKERS / NITS" not in out


def test_guide_has_no_vote_command_and_no_new_cli_surface():
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["vote"])
    subparsers = next(action for action in parser._actions if action.dest == "subcommand")  # pyright: ignore[reportPrivateUsage]
    assert "vote" not in subparsers.choices


def test_guide_example_commands_parse_via_real_argparse(capsys):
    out = _guide(capsys)
    parser = build_parser()
    found = 0
    for match in re.finditer(r"(?m)^Votes: .*?`(peerhub batch run [^`]+)`", out):
        command = shlex.split(match.group(1))[1:]
        position = command.index("--max-parallel") + 1
        assert command[position] == "n"
        command[position] = "2"
        args = parser.parse_args(command)
        assert args.targets == ["<peer1>:<profile1>", "<peer2>:<profile2>"] and args.prompt_file == "F"
        found += 1
    assert found == 1
    for command in ("peerhub profile list", "peerhub explain lessons"):
        assert command in out
        parser.parse_args(shlex.split(command)[1:])


# ---- pointers ---------------------------------------------------------------------------------------------------

def test_every_pointer_topic_resolves_to_its_own_lesson(capsys):
    out = _guide(capsys)
    topics = _topics_named_by(out)
    assert {*TOPICS, "parallel-quota", "setup"} <= set(topics)
    ids = {lesson["id"] for lesson in load_lessons()}
    for topic in dict.fromkeys(topics):
        assert topic in ids or topic == "lessons", topic
        assert main(["explain", topic]) == 0, topic
        printed = capsys.readouterr().out
        assert topic == "lessons" or printed.splitlines()[0].startswith(f"{topic}:"), topic


@pytest.mark.parametrize("topic", ["ask-basics", "independent-peer-votes"])
def test_guide_pointer_uses_the_registered_lesson_id(capsys, monkeypatch, topic):
    from peerhub.cli import lessons

    catalog = load_lessons()
    for lesson in catalog:
        if lesson["id"] == topic:
            lesson["id"] = f"renamed-{topic}"
    monkeypatch.setattr(lessons, "load_lessons", lambda: catalog)
    topics = _topics_named_by(_guide(capsys))
    assert f"renamed-{topic}" in topics and topic not in topics


def test_topic_ids_do_not_shadow_guidance_codes_or_profile_ids():
    from peerhub.cli.recovery import REGISTRY

    assert not set(TOPICS) & set(REGISTRY)
    assert all("." not in topic for topic in TOPICS)


def test_every_topic_is_one_short_explain_entry(capsys):
    from peerhub.cli.lessons import render_lesson

    for topic in TOPICS:
        (lesson,) = lesson_by_id(topic)
        assert len(render_lesson(lesson).splitlines()) <= 5 and lesson["keywords"] and lesson["issue"], topic


def test_guide_points_to_batch_validation_and_load_rules(capsys):
    line = next(line for line in _guide(capsys).splitlines() if line.startswith("Batch: "))
    assert "parallel-quota" in line
    lesson = _explained("parallel-quota")
    assert "Validation makes no provider calls" in lesson and "Execution spends quota" in lesson
    assert "active asks from other sessions" in lesson and "load thresholds" in lesson


def test_no_fixed_parallelism_in_guide_docs_or_lessons(capsys):
    texts = {"guide": _guide(capsys)}
    for rel in ("README.md", "docs/batch.md", "peerhub/config_data/lessons.toml", "docs/lessons.md"):
        texts[rel] = (REPO / rel).read_text(encoding="utf-8")
    serial_chain = "peerhub batch run MANIFEST --chain --batch-id ID --max-parallel 1"
    exception = re.compile(r"(?<![\w-])" + re.escape(serial_chain) + r"(?=\n|`| for dependent read-only tasks\.)")
    for name, text in texts.items():
        remaining = exception.sub("", text)
        assert "--max-parallel n" in remaining and not re.search(r"--max-parallel \d", remaining), name
    assert re.search(r"--max-parallel \d", exception.sub("", serial_chain.replace(" --chain", "") + "\n"))


# ---- the former guide: every fact is still reachable --------------------------------------------------------------

FORMER_GUIDE_FACTS: dict[str, tuple[str, ...]] = {
    "ask-basics": ("--dry-run", "docs/commands.md#ask"),
    "writes-and-uncertain": ("partial edits", "same request ID", "docs/guidance-reference.md#ask_uncertain"),
    "store-and-upgrade": ("peerhub update --plan", "Back up the store", "README.md#upgrade"),
    "parallel-quota": ("--max-parallel n --dry-run", "Execution spends quota", "docs/batch.md"),
    "discovery-commands": ("peerhub explain lessons", "peerhub diag --plan", "peerhub profile list", "docs/commands.md"),
    "report-issues": ("peerhub --version", "exact command", "CONTRIBUTING.md#reporting-issues-and-requesting-features"),
    "api-peers": ("--query-file", "one ask per stream", "API credits", "docs/api-credits.md"),
}


@pytest.mark.parametrize("topic", sorted(FORMER_GUIDE_FACTS))
def test_former_guide_facts_are_reachable_through_explain(topic, capsys):
    text = _explained(topic).replace("’", "'")
    missing = [fact for fact in FORMER_GUIDE_FACTS[topic] if " ".join(fact.split()).casefold() not in text.casefold()]
    assert not missing, missing
    assert main(["explain", topic]) == 0
    assert capsys.readouterr().out.splitlines()[0].startswith(f"{topic}:")


# ---- D6 text in the existing explain topic -----------------------------------------------------------------------

def test_independent_peer_votes_is_extended_not_duplicated():
    ids = [lesson["id"] for lesson in load_lessons()]
    assert ids.count("independent-peer-votes") == 1 and not [i for i in ids if "vote" in i and i != "independent-peer-votes"]
    text = _explained("independent-peer-votes")
    for needle in ("routine check = ONE reviewer, FRESH", "consequential work (release, schema, deletion, public API)",
                   "two seats of different families", "--fresh on a used stream",
                   "up to 100 earlier records", "24 KB", "VERDICT / BLOCKERS / NITS", "<= 300 tokens",
                   "no `vote` command", "--max-parallel n --responses",
                   # the earlier facts stay
                   "reviewers who did not author the document", "not writable", "private empty directory"):
        assert needle in text, needle
    assert "11 s" not in text
    observations = Path("docs/history/observations.md").read_text(encoding="utf-8")
    assert "Three peers answered in 11 s" in observations


# ---- freeze rule (D12) --------------------------------------------------------------------------------------------

def test_0_25_0_changelog_records_the_freeze_rule():
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    body = release_notes(changelog, "0.25.0")
    assert "no further monitor cosmetics" in body
    assert "no top-tier benchmark reruns" in body
    assert "0.25.0 telemetry data exists" in body


def test_0_25_0_changelog_names_each_m1_change():
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    changed = release_notes(changelog, "0.25.0").split("### Changed", 1)[1].split("\n### ", 1)[0]
    flat = " ".join(changed.split())
    for needle in ("`peerhub guide`", "1600 bytes", "--max-parallel 3", "VERDICT / BLOCKERS / NITS", "`alias_of`",
                   "`effort_override`", "`suggest`", "`measurement`", "`cx.deepthink`", "unmeasured", "0.25.0 plan"):
        assert needle in flat, needle
    assert "## [Unreleased]" in changelog or f"## [{__version__}]" in changelog
    assert "\r" not in changed


# ---- pointers elsewhere -------------------------------------------------------------------------------------------

def test_guide_pointers_in_help_and_readme(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "guide" in capsys.readouterr().out
    readme_path = Path("README.md")
    assert readme_path.is_file()
    assert "peerhub guide" in readme_path.read_text(encoding="utf-8")


def test_remote_ask_ag_silence_timeout_guidance():
    """Issue #118: docs/remote-ask.md documents ag silence timeout behavior."""
    remote_ask = Path("docs/remote-ask.md")
    assert remote_ask.is_file()
    text = remote_ask.read_text(encoding="utf-8")
    assert "ag prints nothing until done" in text
    assert "--silence-timeout-seconds" in text
    assert "--timeout-seconds 7200" in text


def test_readme_upgrade_guidance():
    """Issue #123: README Upgrade section documents monitor stopping and PyPI lag."""
    readme_path = Path("README.md")
    assert readme_path.is_file()
    text = readme_path.read_text(encoding="utf-8")
    assert "peerhub monitor" in text
    assert "locks `peerhub.exe` on Windows" in text
    assert "PyPI index lag" in text


def test_contributing_release_steps_cover_sharded_candidate_ci_the_full_commit_id_and_the_exe_lock():
    """#390 and #571: document the shard timeout, retry, and candidate gates."""
    steps = Path("CONTRIBUTING.md").read_text(encoding="utf-8").split("\n## Releasing\n", 1)[1].split("\n### Release lessons\n", 1)[0]
    steps = " ".join(steps.split())
    workflow = yaml.safe_load(Path(".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    limit = jobs["candidate-shard"]["timeout-minutes"]
    assert f"{limit}-minute `candidate-shard` limit is cancelled and fails `ci-pass`" in steps
    assert "one retry with `gh run rerun <RUN-ID> --failed`" in steps
    for job in ("candidate-shard", "candidate-serial", "candidate-inventory", "candidate-merge"):
        assert job in jobs["ci-pass"]["needs"] and f"`{job}`" in steps
    assert "`gh workflow run ci.yml --ref main -f full_matrix=true`" in steps
    assert "run's `head_sha`" in steps and "junit-g2-rc-matrix-*" in steps
    assert "the 40-character commit id" in steps.casefold() and "`git rev-parse HEAD`" in steps
    assert "locks `peerhub.exe` on Windows" in steps
