"""R-profile-checklist: keep packaged profiles aligned with evidence and caller guidance."""
import json
import os
import re
import subprocess
import tomllib
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.explain_cmd import render_guidance_reference
from peerhub.core.peer_kinds import TASK_CLASSES
from peerhub.extensions import profile_stats
from peerhub.extensions.adapters.common import CliVersion
from peerhub.extensions.adapters.profiles import list_profiles
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.quota_probes.agy import AGY_QUOTA_FAMILIES
from peerhub.extensions.quota_probes.claude import _CC_CONFIGURED_POOLS as CC_CONFIGURED_POOLS
from peerhub.extensions.quota_probes.codex import CODEX_QUOTA_POOLS

from tools.profile_evidence import EVIDENCE, read_evidence
from tools.render_model_profiles import current_evidence

ROOT = Path(__file__).resolve().parents[3]
DEFAULTS = "peerhub/config_data/model-defaults.toml"
PACKAGED = tomllib.loads((ROOT / DEFAULTS).read_text(encoding="utf-8"))
MENTION = re.compile(r"`([a-z]+\.[a-z0-9.-]+)`")
DATED_EVIDENCE = re.compile(r"docs/(?:model-profiles/live-check-\d{4}-\d\d-\d\d\.md|benchmarks/.*\d{4}-\d\d-\d\d.*)")
BINDING_ROW = re.compile(
    r"^\| ([a-z]+\.[\w.-]+) \| (\S+) \| (\S+) \| (\d{4}-\d\d-\d\d) \| (PONG(?: pending)?) \|$",
    re.MULTILINE,
)
pytestmark = pytest.mark.package


@pytest.fixture
def packaged_profiles(monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(ROOT / "peerhub/config_data"))
    return {row["profile"]: row for row in list_profiles(ROOT / "docs", include_meta=True)}


def test_packaged_profile_bindings_have_dated_evidence(packaged_profiles):
    """An old PONG cannot satisfy a changed model or effort, including an alias target move."""
    assert packaged_profiles.keys() == PACKAGED["profiles"].keys()
    probes = {profile["profile"]: row for profile, row in current_evidence(PACKAGED, read_evidence(EVIDENCE))}
    for pid, config in PACKAGED["profiles"].items():
        profile = packaged_profiles[pid]
        card = profile["card"]
        assert card and {"use_for", "avoid_for", "traits", "evidence", "card_checked", "effort_evidence"} <= card.keys(), pid
        assert date.fromisoformat(card["card_checked"]["value"]) >= date.fromisoformat(config["checked"]), pid
        paths = [ROOT / ref for ref in card["evidence"]["value"] if DATED_EVIDENCE.fullmatch(ref)]
        assert all(path.is_file() for path in paths), pid
        model, effort = (profile["fields"][field]["value"] for field in ("model", "effort"))
        spec = SPECS.get(pid.partition(".")[0])
        if spec is not None:
            effort = spec.profile_effort(model, effort)
            if effort and not spec.catalog_args:
                assert effort in (spec.supported_profile_efforts(model) or ()), (pid, model, effort)
        probe = probes[pid]
        assert probe["outcome"] in {"pass", "pending", "pending-quota"}, pid
        assert probe["requested"]["model"] == model, pid
        if not card["effort_evidence"]["value"].casefold().startswith("unmeasured"):
            assert any(path.is_relative_to(ROOT / "docs/benchmarks") for path in paths), pid


def test_single_top_tier_seat_per_cli_family_matches_batch_guidance():
    top = {pid for pid, profile in PACKAGED["profiles"].items() if profile.get("top_tier") is True}
    assert Counter(pid.partition(".")[0] for pid in top) == dict.fromkeys(SPECS, 1)
    for pid in top:
        use_for = PACKAGED["profiles"][pid]["use_for"]
        assert all(phrase in use_for for phrase in ("opt-in", "one seat", "analysis, design or review")), pid
    doc = (ROOT / "docs/batch.md").read_text(encoding="utf-8")
    (tier_line,) = (line for line in doc.splitlines() if line.startswith("`<peer>.<top>`"))
    assert set(MENTION.findall(tier_line)) == top
    assert "never a default" in tier_line and "when the stage's usual tier is insufficient" in tier_line


def test_cli_family_tier_ladders_are_complete_and_not_redundant(packaged_profiles):
    """One top tier per family is covered above. Here: each family has the standard/effort/deepthink ladder, no two
    profiles of a family resolve to the same model, effort and pools, and no two share a `use_for`."""
    for peer in SPECS:
        family = {pid: row for pid, row in packaged_profiles.items() if pid.partition(".")[0] == peer}
        assert {f"{peer}.{tier}" for tier in ("standard", "effort", "deepthink")} <= family.keys(), peer
        bindings, uses = {}, {}
        for pid, row in family.items():
            fields = row["fields"]
            binding = (fields["model"]["value"], fields["effort"]["value"], tuple(fields["pools"]["value"] or ()))
            assert bindings.setdefault(binding, pid) == pid, f"{pid} repeats the binding of {bindings[binding]}"
            use_for = row["card"]["use_for"]["value"]
            assert uses.setdefault(use_for, pid) == pid, f"{pid} repeats the use_for of {uses[use_for]}"


def test_every_known_quota_pool_is_mapped_or_declared_unmapped(packaged_profiles):
    """A pool PeerHub observes must back at least one packaged profile, or be named in `[unmapped_pools]` with a reason."""
    known = {pool for _, pool in AGY_QUOTA_FAMILIES} | set(CC_CONFIGURED_POOLS) | set(CODEX_QUOTA_POOLS)
    mapped = {pool for row in packaged_profiles.values() for pool in row["fields"]["pools"]["value"] or ()}
    declared = PACKAGED["unmapped_pools"]
    assert all(isinstance(reason, str) and reason.strip() for reason in declared.values())
    assert declared.keys() <= known, f"declared pools PeerHub no longer knows: {sorted(declared.keys() - known)}"
    assert not declared.keys() & mapped, f"declared unmapped but mapped: {sorted(declared.keys() & mapped)}"
    assert known - mapped == declared.keys(), f"pools without a packaged profile: {sorted(known - mapped - declared.keys())}"


def test_december_2_lead_pings_distinguish_deliveries_from_3p_refusal():
    note = (ROOT / "docs/model-profiles/live-check-2026-12-02.md").read_text(encoding="utf-8")
    results = {pid: status for pid, _, _, checked, status in BINDING_ROW.findall(note) if checked == "2026-12-02"}
    verified = {
        "ag.standard", "ag.effort", "ag.deepthink", "ag.neon",
        "cx.effort", "cx.astra", "cc.fable", "cc.effort", "cc.standard",
    }
    for pid in verified:
        assert results[pid] == "PONG", pid
        assert all("PONG pending" not in trait for trait in PACKAGED["profiles"][pid]["traits"]), pid
    assert results["ag.opus"] == "PONG pending"
    assert 'logged selection of `claude-opus-5-5-medium`' in note
    assert '`RESOURCE_EXHAUSTED` (429), "Third-party quota reached"' in note


def test_profile_composition_994():
    profiles = PACKAGED["profiles"]
    assert all("X-5H" not in p.get("pools", ()) for pid, p in profiles.items() if pid.startswith("cx."))
    assert "C-5H" in profiles["cc.fable"]["pools"]
    assert profiles["ag.neon"].get("top_tier") is True
    assert "measurement" not in profiles["cx.astra"]  # measured on 2026-12-22
    assert profiles["ag.sonnet"]["fallback"] == "ag.effort"
    assert "code review" not in profiles["cc.standard"]["avoid_for"]
    assert not any("suggest" in p for p in profiles.values())


def test_packaged_provider_optional_pool_fallbacks(packaged_profiles):
    invalid, _ = profile_stats.fallback_findings(list(packaged_profiles.values()))
    assert not invalid, invalid


def test_suggested_batch_seats_have_distinct_families_and_models(packaged_profiles):
    doc = (ROOT / "docs/batch.md").read_text(encoding="utf-8")
    _, heading, section = doc.partition("### Suggested seats\n")
    assert heading
    classes = set()
    for line in section.partition("\n**H.")[0].splitlines():
        match = re.fullmatch(r"\| (\w+) \| (.+) \|", line)
        if not match or match[1] == "Class":
            continue
        task_class, cell = match.groups()
        assert task_class in TASK_CLASSES and task_class not in classes
        classes.add(task_class)
        seats = MENTION.findall(cell)
        peers = {pid.partition(".")[0] for pid in seats}
        assert len(peers) >= 2, (task_class, seats)
        models = set()
        for pid in seats:
            model = packaged_profiles[pid]["fields"]["model"]["value"]
            spec = SPECS.get(pid.partition(".")[0])
            models.add(spec.profile_model_family(model) if spec else model)
        if task_class in {"review", "vote"}:
            assert None not in models and len(models) == len(seats), (task_class, seats)
    assert {"review", "vote"} <= classes


def test_retired_profile_ids_do_not_leak_into_active_files():
    retired = PACKAGED["retired_profiles"]
    assert retired and len(set(retired)) == len(retired)
    assert set(retired).isdisjoint(PACKAGED["profiles"])
    pattern = re.compile(r"(?<![\w.-])(?:" + "|".join(map(re.escape, retired)) + r")(?![\w-]|\.[\w-])")
    history = {
        "CHANGELOG.md",
        "docs/benchmarks/profiles-2026-11-08.md",
        "docs/benchmarks/profiles-2026-11-08/results.txt",
        "docs/benchmarks/profiles-2026-11-08/rerun-2026-11-09/bindings.json",
    }
    # A benchmark page or live check with the full date in its own file name states what was true that day. The probe log,
    # changelog notes and the finished roadmap are records too.
    record = re.compile(r"(?:docs/(?:benchmarks|model-profiles)/[^/]*20\d\d-\d\d-\d\d[^/]*\.md|changelog\.d/[^/]+\.md"
                        r"|docs/model-profiles/probe-evidence\.json|docs/design/roadmap-2026-12/.+\.md)")
    assert not record.fullmatch("docs/benchmarks/profiles-top-2026-11-10/task.md")
    assert not record.fullmatch("docs/design/peer-efficiency-2026-11-29.md") and not record.fullmatch("docs/adapters/ag.md")
    findings = []
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8", errors="replace").split("\0")
    for relative in tracked:
        if not relative:
            continue
        path = ROOT / relative
        if (relative in history or record.fullmatch(relative) or relative.startswith(("docs/history/", "docs/m1_spec/"))
                or path.is_symlink() or not path.is_file() or path.suffix not in {
                    ".md", ".py", ".toml", ".json", ".jsonl", ".yaml", ".yml", ".txt", ".sh", ".ps1", ".csv", ".rst",
                }):
            continue
        for line, text in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if relative == DEFAULTS and text.startswith("retired_profiles = "):
                continue
            if match := pattern.search(text):
                findings.append(f"{relative}:{line}: {match[0]}")
    assert not findings, "\n".join(findings)


def test_rendered_profile_guidance_is_current(packaged_profiles, capsys, tmp_path):
    guidance = (ROOT / "docs/guidance-reference.md").read_text(encoding="utf-8")
    assert guidance.strip() == render_guidance_reference().strip()
    store = str(tmp_path / "absent.db")  # cards need no ask history; without this the command reads the host's real store
    assert main(["--db", store, "profile", "list", "--workspace", str(ROOT / "docs"), "--json"]) == 0
    rows = {row["profile"]: row for row in json.loads(capsys.readouterr().out)["profiles"]}
    assert rows.keys() == packaged_profiles.keys()
    for pid, row in rows.items():
        assert row["card"] == packaged_profiles[pid]["card"], pid


def _seat(profile, model, *, effort=None, pools=()):
    return {"profile": profile, "card": {},
            "fields": {"model": {"value": model}, "effort": {"value": effort}, "pools": {"value": pools}}}


def test_profile_check_exits_one_for_confirmed_catalog_effort_and_version_findings(monkeypatch, capsys):
    observed = PACKAGED["observed_versions"]
    versions = {**observed, "cx": "0.0.1"}
    profiles = [
        _seat("cx.hidden", "hidden-model", effort="low"),
        _seat("cx.unsupported", "visible-model", effort="xhigh"),
        _seat("cx.unknown", "no-levels-model", effort="high"),
        _seat("ag.conflicting", "gemini-model-xhigh", effort="high", pools=("G-7D",)),
    ]
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles", lambda *a, **kw: profiles)
    monkeypatch.setattr(profile_stats, "real_command", lambda peer, _: [peer])
    monkeypatch.setattr(profile_stats, "run_version_probe", lambda argv, **_: CliVersion(versions[argv[0]]))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *a, **kw: [])

    def run(argv, **_):
        if argv[0] == "cx":
            catalog = {"models": [
                {"slug": "hidden-model", "visibility": "hide"},
                {"slug": "visible-model", "supported_reasoning_levels": [{"effort": "high"}]},
                {"slug": "no-levels-model"},
            ]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(catalog) + "\ntrailing text", "")
        return subprocess.CompletedProcess(argv, 0, "", "gemini-model-xhigh\tVisible\n")

    monkeypatch.setattr(profile_stats, "run_text_probe", run)
    args = ["--db", str(ROOT / "docs/missing.db"), "profile", "check", "--workspace", str(ROOT / "docs")]
    assert main([*args, "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.out, captured.err
    result = json.loads(captured.out)
    assert result["status"] == "FAIL"
    assert result["missing_models"] == {"cx.hidden": "hidden-model"}
    assert result["unsupported_efforts"] == {
        "cx.unsupported": "visible-model at xhigh (supported: high)",
        "ag.conflicting": "gemini-model-xhigh at high (supported: xhigh)",
    }
    assert result["unknown_efforts"] == ["cx.unknown"]
    assert result["version_drift"] == {"cx": {"expected": observed["cx"], "installed": versions["cx"]}}
    assert main(args) == 1
    captured = capsys.readouterr()
    assert "version_drift" in captured.out and "unsupported_effort" in captured.out and "OK:" not in captured.out
    assert "[profile_check_failed]" in captured.err


def test_profile_check_offline_warns_if_no_fallback_seat_exists(monkeypatch, capsys):
    def unexpected(*_args, **_kwargs):
        pytest.fail("offline mode attempted to probe a CLI")

    monkeypatch.setattr(profile_stats, "real_command", unexpected)
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *a, **kw: [])
    seat = _seat("ag.optional", "model-high", pools=("3P-7D",))
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles", lambda *a, **kw: [seat])
    args = ["profile", "check", "--offline"]
    assert main([*args, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PARTIAL"
    assert result["fallback_warnings"] == {"ag.optional": "no same-peer seat on a different pool"}
    assert result["missing_models"] == result["version_drift"] == {}
    assert main(args) == 0
    assert "WARN: ag.optional: no same-peer seat on a different pool" in capsys.readouterr().out


@pytest.mark.parametrize("fallback", [None, "cc.other", "ag.overlap", "ag.missing"])
def test_profile_check_rejects_missing_or_ineligible_named_fallback(fallback):
    seat = _seat("ag.optional", "model-high", pools=("3P-7D",))
    alternative = _seat("ag.other", "other-model", pools=("G-7D",))
    overlapping = _seat("ag.overlap", "model-medium", pools=("3P-5H",))
    overlapping["card"]["fallback"] = {"value": "ag.other"}
    cross_peer = _seat("cc.other", "other-model", pools=("C-7D",))
    if fallback is not None:
        seat["card"]["fallback"] = {"value": fallback}
    available = [seat, alternative, overlapping, cross_peer]
    invalid, warnings = profile_stats.fallback_findings(available)
    assert set(invalid) == {"ag.optional"} and not warnings
    seat["card"]["fallback"] = {"value": "ag.other"}
    assert profile_stats.fallback_findings(available) == ({}, {})


def test_retired_scan_uses_only_tracked_active_text(tmp_path, monkeypatch):
    retired = PACKAGED["retired_profiles"][0]
    (tmp_path / "_review").mkdir()
    (tmp_path / "_review" / "capture.md").write_text(f"untracked {retired}\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(f"history {retired}\n", encoding="utf-8")
    (tmp_path / "active.md").write_text("clean active file\n", encoding="utf-8")

    monkeypatch.setattr("tests.communication.package.test_profile_checklist.ROOT", tmp_path)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"CHANGELOG.md\x00active.md\x00")
    test_retired_profile_ids_do_not_leak_into_active_files()
