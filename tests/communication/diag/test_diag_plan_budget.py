"""Design 08 D4: the AI diag view fits its byte budgets and keeps one decision per line kind."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub._version import __version__
from peerhub.cli import diag_cmd
from peerhub.cli.app import main
from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS
from peerhub.core.load_limits import ResourceSample, load_snapshot
from peerhub.extensions.diag import DiagnosticReport, Section
from peerhub.extensions.dispatch_policy import PACT_PATH_ENV, StartDecision
from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, NOW, _item

pytestmark = [pytest.mark.unit]

GIB = 1024 ** 3
WEEK = 7 * DAY
# Baseline on b433262f, measured on this fixture before the change: --plan text 976 bytes, --plan --json 15,157,
# --plan --json --monitor 16,035 (stub monitor snapshot), bare --json 27,017.
# With #1267, dashboard JSON on the 40-stream fixture is about 11.6 KB by default and 27.2 KB with --all.
TEXT_BYTES, SUMMARY_BYTES = 2400, 2000
# 12 pools in 5 families (X, C, F, G, 3P); X-1D and G-1D are n/a.
POOLS = [("cx", "X-7D", .624, WEEK, 3 * DAY), ("cx", "X-5H", .81, 5 * HOUR, 2 * HOUR),
         ("cc", "C-7D", .215, WEEK, 5 * DAY), ("cc", "C-5H", .9, 5 * HOUR, HOUR),
         ("cc", "F-7D", .5, WEEK, 4 * DAY), ("cc", "F-5H", .7, 5 * HOUR, HOUR),
         ("ag", "G-7D", .7, WEEK, 2 * DAY), ("ag", "G-5H", .6, 5 * HOUR, HOUR),
         ("ag", "3P-7D", 0.0, WEEK, 5 * DAY), ("ag", "3P-5H", .5, 5 * HOUR, HOUR)]
NA_POOLS = [("cx", "X-1D"), ("ag", "G-1D")]
PROFILES = {"cx.default": ["X-5H", "X-7D"], "cx.fast": ["X-5H", "X-7D"], "cx.astra": ["X-5H", "X-7D"],
            "ag.default": ["G-5H", "G-7D"], "ag.neon": ["G-5H", "G-7D"], "ag.third": ["3P-5H", "3P-7D"],
            "cc.standard": ["C-5H", "C-7D"], "cc.fable": ["F-5H", "F-7D", "C-7D"]}
TOP_TIER = {"cx.astra", "ag.neon", "cc.fable"}  # the packaged top_tier profiles (#994: Neon High is the ag top)
ALERTS = [{"code": "a1", "kind": "failed", "subject": "cx.default review", "age_s": 60.0, "severity": "high",
           "id": "a1:ask-1", "ask": "ask-1"},
          {"code": "a3", "kind": "pool_out", "subject": "3P-7D", "age_s": None, "severity": "high", "id": "a3:3P-7D"},
          {"code": "a5", "kind": "token_expiring", "subject": "cx", "age_s": None, "severity": "low", "id": "a5:cx"}]
GPUS = [{"index": 0, "name": "gpu", "utilization_pct": 72, "vram_used_mib": 8192, "vram_total_mib": 12288},
        {"index": 1, "name": "gpu", "utilization_pct": 5, "vram_used_mib": 512, "vram_total_mib": 8192}]
DESIGN_KEYS = {"schema_version", "read_at", "host", "running", "peers", "start_admission", "alerts", "pools",
               "profiles", "pick", "usable", "omitted", "next"}
SUMMARY_KEYS = {"v", "at", "run", "peers", "leads", "start_deferred", "alerts", "pool_cols", "pools",
                "pools_omitted", "pick", "usable", "next", "more", "run_open", "lead_coverage", "db_read", "capacity"}


def _observations() -> list[dict[str, object]]:
    items = [_item(peer, pool, left, span=span, elapsed=elapsed) for peer, pool, left, span, elapsed in POOLS]
    items += [_item(peer, pool, None, span=DAY, elapsed=HOUR, state="ABSENT", reason="not reported by provider")
              for peer, pool in NA_POOLS]
    return items


def _quota_report(*_a: object, **_k: object) -> DiagnosticReport:
    return DiagnosticReport("OK", NOW, {}, {
        "observations": Section("observations", "OK", {"items": _observations()}),
        "resource_pools": Section("resource_pools", "OK", {"pools": []})})


class _Diag:
    def __init__(self, *_a: object, **_k: object) -> None:
        pass

    def render(self, *_a: object, **_k: object) -> DiagnosticReport:
        streams = [{"stream_id": f"stream-{i:02d}", "title": f"work item {i}", "state": "open" if i % 4 else "closed",
                    "revision": i, "head_position": i * 3, "record_count": i * 3, "members": ["cx", "lead"],
                    "offsets": {"cx": i, "lead": i}} for i in range(40)]
        peers = [{"peer_id": peer, "display_name": peer, "adapter_ref": peer, "created_at": "2026-11-01T00:00:00Z"}
                 for peer in ("cx", "ag", "cc")]
        return DiagnosticReport("OK", NOW, {"records_total": 120, "observations_total": 12}, {
            "peers": Section("peers", "OK", {"peers": peers}),
            "streams": Section("streams", "OK", {"streams": streams}),
            "resource_pools": Section("resource_pools", "OK", {"pools": []}),
            "observations": Section("observations", "OK", {"items": _observations()})})


def _profiles(catalog: list[dict[str, object]] | None = None, *, cost_read_at: float | None = None, strict_cost: bool = False):
    by_pool: dict[str, list[str]] = {}
    for name, pools in PROFILES.items():
        for pool in pools:
            by_pool.setdefault(pool, []).append(name)
        if catalog is not None:
            catalog.append({"profile": name, "fields": {}, "card": None, "mapped_pools": pools, "mapping": "verified",
                            "tier": "top" if name in TOP_TIER else "standard"})
    return dict(PROFILES), {pool: sorted(names) for pool, names in by_pool.items()}


class _Pact:
    @classmethod
    def configured(cls) -> _Pact:
        return cls()

    def preview(self, peers):
        return {peer: StartDecision(False, "at cap 3/3") if peer == "cc" else StartDecision(True, "within pact")
                for peer in peers}

    def caps(self):
        return 8, {"cx": 3, "ag": 2, "cc": 3}


@pytest.fixture
def diag_plan_fixture(monkeypatch):
    """3 peers, 12 pools in 5 families (2 n/a), 8 profiles, 3 alerts, 2 GPUs, 4 running asks, 40 streams."""
    db = Path(__file__)
    monkeypatch.delenv(PACT_PATH_ENV, raising=False)
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **k: False)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", _quota_report)
    monkeypatch.setattr("peerhub.extensions.diag_quota.plan_history", lambda *_: {})
    monkeypatch.setattr("peerhub.extensions.diag.ReadonlyDiag", _Diag)
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **k: load_snapshot(
        {"cx": 1, "cc": 3}, ResourceSample(16 * GIB, 33.0, 12), {"X-5H": 1, "X-7D": 1, "C-5H": 3, "C-7D": 3}))
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions", lambda *a, **k: {})
    monkeypatch.setattr(diag_cmd, "_diagnostic_profiles", _profiles)
    monkeypatch.setattr(diag_cmd, "_instruction_section", lambda args: ({"instruction_files": {"status": "OK"}}, ""))
    system = {"version": __version__, "ram_free_gb": 16.0, "ram_total_gb": 32.0, "cpu_busy_pct": 33.0,
              "gpu_status": "ok", "gpu_observed_at": NOW, "gpu_reason": None, "gpus": [dict(gpu) for gpu in GPUS]}
    observations = [{**row, "peer_id": row["subject_ref"], "pool_ref": row["resource_pool_ref"],
                     "stored_state": row["state"], "reason": row["payload"].get("reason"),
                     "last_measurements": row["payload"]} for row in _observations()]
    profiles = [{"profile": name, "fields": {"pools": {"value": pools}}} for name, pools in PROFILES.items()]
    monkeypatch.setattr("peerhub.cli.monitor._cached_profiles", lambda *a: profiles)
    monkeypatch.setattr("peerhub.extensions.monitor_read_model.render_monitor_frame", lambda *a, **k: {
        "schema_version": "2.0", "status": "OK", "read_at": NOW, "errors": {}, "alerts": list(ALERTS),
        "_human_observations": observations,
        "groups": {"system": {"status": "OK", "data": system},
                   "capacity": {"status": "OK", "data": {"observations": observations}},
                   "activity": {"status": "OK", "data": {"counts": {"running": 4}}}}})
    return db


def _run(db: Path, capsys, *argv: str) -> str:
    assert main(["--db", str(db), "diag", *argv]) == 0
    return capsys.readouterr().out


def _kinds(text: str) -> list[str]:
    return [line.split()[0] for line in text.splitlines() if line and not line.startswith((" ", "("))]


def test_plan_text_within_2400_bytes_with_required_lines(diag_plan_fixture, capsys):
    out = _run(diag_plan_fixture, capsys, "--plan")
    assert len(out.encode()) <= TEXT_BYTES, len(out.encode())
    lines = out.splitlines()
    kinds = _kinds(out)
    assert kinds[:2] == ["HOST", "RUN"] and kinds.count("ALERT") == len(ALERTS)
    order = [kind for kind in dict.fromkeys(kinds) if kind in {"HOST", "RUN", "ALERT", "POOL", "PICK", "USABLE"}]
    assert order == ["HOST", "RUN", "ALERT", "POOL", "PICK", "USABLE"]
    assert all("->" in line for line in lines if line.startswith("ALERT"))
    assert lines[0].startswith(f"HOST  peerhub {__version__}") and "GPU0 72%" in lines[0] and "GPU1 5%" in lines[0]
    assert "(2 n/a pools omitted; --all lists them)" in lines
    assert not any("X-1D" in line or "G-1D" in line for line in lines)
    roots = [line.split()[1] for line in lines if re.match(r"(cx|ag|cc) \S+ ", line)]
    assert roots[-1] == "3P-7D"  # the out family sorts last (D1 order)


# Allow for host temp paths. The dashboard budget excludes the opt-in stream list.
LEGACY_JSON_CEILING, BARE_JSON_CEILING = 20000, 16000


def test_plan_json_adds_the_decision_keys(diag_plan_fixture, capsys):
    data = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json"))
    assert DESIGN_KEYS <= set(data) and {"load", "legend", "gaps", "config_files"} <= set(data)
    assert isinstance(data["decision"], dict)
    assert {pool["pool"] for pool in data["pools"]} >= {pool for _, pool in NA_POOLS}  # the existing rows stay
    assert data["omitted"] == {"na_pools": len(NA_POOLS), "streams": None}
    assert data["host"]["version"] == __version__ and data["host"]["upgrade"] == "unknown"
    assert [gpu["util_pct"] for gpu in data["host"]["gpus"]] == [72, 5] and data["host"]["gpus"][0]["vram_total_gib"] == 12
    assert data["running"] == {"used": 4, "cap": None}
    assert data["peers"] == [{"peer": "cx", "used": 1, "cap": None}, {"peer": "ag", "used": 0, "cap": None},
                             {"peer": "cc", "used": 3, "cap": None}]
    assert [alert["code"] for alert in data["alerts"]] == ["a1", "a3", "a5"]
    assert all(alert["action"] for alert in data["alerts"]) and data["pick"]["profile"] == data["usable"][0]
    assert data["next"] == {"action": "use", "pool": data["pick"]["pool"], "reason": data["pick"]["reason"]}
    assert {name for name, facts in data["profiles"].items() if facts["tier"] == "top"} == TOP_TIER


def test_plan_decision_matches_monitor_json(diag_plan_fixture, capsys):
    plan = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json"))
    monitor = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json", "--monitor", "all"))
    decision, shared = plan["decision"], monitor["monitor"]["decision"]
    assert {"families", "host", "lead", "next"} <= set(decision)
    decision = {key: value for key, value in decision.items() if key in shared}
    # Groups the plan never reads say so; every other fact is the same object.
    skipped = {group for group, state in decision["coverage"].items() if state == "not_selected"}
    assert skipped and all(shared["coverage"][group] in ("unknown", "not_selected") for group in skipped)
    shared["coverage"] = {**shared["coverage"], **{group: "not_selected" for group in skipped}}
    assert decision == shared


def test_plan_json_stays_under_the_legacy_ceiling(diag_plan_fixture, capsys):
    out = _run(diag_plan_fixture, capsys, "--plan", "--json")
    assert len(out.encode()) <= LEGACY_JSON_CEILING - 500, len(out.encode())
    data = json.loads(out)
    assert DESIGN_KEYS <= set(data)
    pools = {row["resource_pool_ref"]: row for row in data["pools"]}
    for family in data["decision"]["families"]:
        for candidate in family["candidates"]:
            assert candidate["profile"] in data["profiles"]
            assert candidate.get("pool") is None or candidate["pool"] in pools
            assert set(candidate) <= {"profile", "pool", "state", "reason"} and None not in candidate.values()


def test_compact_pool_inputs_keep_the_effective_measurements():
    from peerhub.cli.diag_plan_view import compact_plan_pool_inputs

    parent = {"resource_pool_ref": "quota:cc:C-7D", "remaining_fraction": .5}
    child = {"resource_pool_ref": "quota:cc:F-7D", "remaining_fraction": .7}
    rows = [{"resource_pool_ref": parent["resource_pool_ref"], "pace_inputs": {"own": parent, "effective": parent}},
            {"resource_pool_ref": child["resource_pool_ref"], "pace_inputs": {"own": child, "effective": parent}}]
    compact_plan_pool_inputs(rows)
    assert rows[0]["pace_inputs"] == {"own": parent, "effective": "own"}
    assert rows[1]["pace_inputs"] == {"own": child, "effective": parent["resource_pool_ref"]}
    rows[1]["pace_inputs"]["effective"] = parent
    compact_plan_pool_inputs(rows[1:])
    assert rows[1]["pace_inputs"] == {"own": child, "effective": parent}


def test_plan_monitor_summary_within_2000_bytes(diag_plan_fixture, capsys):
    out = _run(diag_plan_fixture, capsys, "--plan", "--json", "--monitor", "summary")
    assert len(out.encode()) <= SUMMARY_BYTES, len(out.encode())
    summary = json.loads(out)
    assert set(summary) == SUMMARY_KEYS
    assert summary["run"] == [4, None] and summary["pools_omitted"] == 0
    assert summary["pool_cols"] == ["ref", "state", "left_pct", "pace_pp", "resets_in", "resets_at", "action", "parent"]
    assert [row[0] for row in summary["pools"][-2:]] == ["quota:ag:3P-7D", "quota:ag:3P-5H"]  # the out family last
    assert summary["pick"][0] == summary["usable"][0]
    refs = [row[0] for row in summary["pools"]]
    assert len(refs) == len(set(refs)) == len(POOLS)  # each pool once, n/a pools dropped
    stored = {f"quota:{peer}:{pool}": left * 100 for peer, pool, left, _, _ in POOLS}
    for ref, _, left, _, _, resets_at, action, parent in summary["pools"]:
        assert left == (min(stored[ref], stored[parent]) if parent else stored[ref])
        assert action in {"use", "ok", "rest", "wait"}
        assert datetime.fromisoformat(resets_at).utcoffset().total_seconds() == 0
    full = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json", "--monitor", "all"))
    assert "selected_groups" in full["monitor"]
    bare = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json", "--monitor"))
    assert bare["monitor"] == full["monitor"]  # lead decision: the bare flag keeps the full projection
    assert "pools" in bare and "load" in bare


def test_the_scripts_example_reads_brief_json_by_column_name(diag_plan_fixture, capsys, monkeypatch):
    docs = (Path(__file__).parents[3] / "docs" / "commands.md").read_text(encoding="utf-8")
    code = re.search(r"### For scripts\n.*?```python\n(.*?)```", docs, re.S).group(1)
    assert len(code.splitlines()) <= 6
    out = _run(diag_plan_fixture, capsys, "--plan", "--json", "--brief")
    plan = json.loads(out)
    assert plan["pools"] and {len(row) for row in plan["pools"]} == {len(plan["pool_cols"])}
    assert {"ref", "state", "action"} <= set(plan["pool_cols"])
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(stdout=out))
    exec(code, {})
    state = next(row for row in plan["pools"] if row[0] == "quota:cx:X-7D")[plan["pool_cols"].index("state")]
    assert capsys.readouterr().out == f"{state}\n"


def test_pick_skips_top_tier_and_orders_by_pace(diag_plan_fixture, capsys, monkeypatch):
    pick = _run(diag_plan_fixture, capsys, "--plan", "--pick").strip()
    name = pick.split()[1].removeprefix("profile=")
    assert name == "cx.default"  # Codex has the lowest weekly PACE. The profile ID breaks its internal tie.
    top = _run(diag_plan_fixture, capsys, "--plan", "--pick", "--tier", "top").strip()
    assert top.split()[1] == "profile=cx.astra"  # The top-tier profile joins the same pool and wins by ID.
    even = [(peer, f"{family}-{window}", left, span, elapsed) for peer, family in (("cx", "X"), ("ag", "G"), ("cc", "C"))
            for window, left, span, elapsed in (("7D", .6, WEEK, 3 * DAY), ("5H", .8, 5 * HOUR, 2 * HOUR))]
    monkeypatch.setattr(f"{__name__}.POOLS", even)
    tied = _run(diag_plan_fixture, capsys, "--plan", "--pick").strip()
    assert tied.split()[1] == "profile=ag.default"  # The profile ID breaks an exact tie.
    monkeypatch.delitem(PROFILES, "ag.default")
    assert _run(diag_plan_fixture, capsys, "--plan", "--pick").split()[1] == "profile=cc.standard"


def test_packaged_top_tier_profiles_carry_the_top_tier():
    catalog: list[dict[str, object]] = []
    diag_cmd._diagnostic_profiles(catalog)
    tiers = {str(entry["profile"]): entry["tier"] for entry in catalog}
    assert {name for name, tier in tiers.items() if tier == "top"} == TOP_TIER


def test_top_tier_follows_the_effective_profile_layers(tmp_path, monkeypatch):
    """#796 E5: a global or workspace layer may mark or unmark the top tier; a non-boolean value is rejected."""
    from peerhub.extensions.adapters.profiles import inspect_profile

    home = tmp_path / "cfg"
    home.mkdir()
    (home / "models.toml").write_text('schema_version = 1\n[profiles."cx.effort"]\ntop_tier = true\n'
                                      '[profiles."cx.astra"]\ntop_tier = false\n', encoding="utf-8")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    catalog: list[dict[str, object]] = []
    diag_cmd._diagnostic_profiles(catalog)
    top = {str(entry["profile"]) for entry in catalog if entry["tier"] == "top"}
    assert top == TOP_TIER - {"cx.astra"} | {"cx.effort"}
    assert "cx.deepthink" not in top  # an alias never inherits the target's tier
    assert inspect_profile("cx.effort", tmp_path, include_meta=True)["fields"]["top_tier"] == {"value": True, "source": "global"}
    (home / "models.toml").write_text('schema_version = 1\n[profiles."cx.effort"]\ntop_tier = "yes"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="top_tier must be true or false"):
        inspect_profile("cx.effort", tmp_path, include_meta=True)


def test_bare_json_stays_under_the_legacy_ceiling(capsys, monkeypatch):
    db = Path(__file__).resolve()
    monkeypatch.setattr("peerhub.extensions.diag.ReadonlyDiag", _Diag)
    monkeypatch.setattr(diag_cmd, "_diagnostic_profiles", _profiles)
    monkeypatch.setattr(diag_cmd, "_instruction_section", lambda args: ({"instruction_files": {"status": "OK"}}, ""))
    out = _run(db, capsys, "--json")
    assert len(out.encode()) <= BARE_JSON_CEILING, len(out.encode())
    data = json.loads(out)
    streams = data["streams"]
    assert set(streams) == {"total", "by_state", "sample"} and streams["total"] == 40
    assert streams["by_state"] == {"closed": 10, "open": 30} and streams["sample"] == [f"stream-{i:02d}" for i in range(5)]
    section = data["sections"]["streams"]
    assert section["status"] == "OK" and section["data"] == {}
    full = json.loads(_run(db, capsys, "--json", "--all"))
    assert full["streams"] == streams
    assert len(full["sections"]["streams"]["data"]["streams"]) == 40


def test_pick_skips_configured_profile_aliases(capsys, monkeypatch):
    from peerhub.extensions.adapters import profiles

    db = Path(__file__).resolve()
    names = {"cx.effort", "cx.deepthink"}
    list_profiles = profiles.list_profiles
    monkeypatch.setattr(profiles, "profile_config_paths", lambda *_: [])
    monkeypatch.setattr(profiles, "list_profiles", lambda *a, **k: [
        entry for entry in list_profiles(*a, **k) if entry["profile"] in names])
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", _quota_report)
    monkeypatch.delenv(PACT_PATH_ENV, raising=False)
    assert _run(db, capsys, "--plan", "--pick", "--peer", "cx").split()[1] == "profile=cx.effort"
    names.remove("cx.effort")
    assert _run(db, capsys, "--plan", "--pick", "--peer", "cx").strip() == (
        "PICK profile=- pool=- reason=compatibility alias 1")


def test_brief_json_budgets_and_offline_version(capsys, monkeypatch):
    db = Path(__file__).resolve()
    monkeypatch.setattr("peerhub.extensions.diag.ReadonlyDiag", _Diag)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", _quota_report)
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **k: {})
    monkeypatch.setattr(diag_cmd, "_diagnostic_profiles", _profiles)
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **k: {})
    full = json.loads(_run(db, capsys, "--plan", "--json"))
    out = _run(db, capsys, "--plan", "--brief", "--json")
    plan = json.loads(out)
    assert len(out.encode()) <= 6000 and plan["next"] == full["next"]
    assert plan["usable"] == full["usable"] and len(plan["pools"]) == len(POOLS)
    assert plan["host"]["version"] == __version__ and plan["host"]["latest"] == plan["host"]["upgrade"] == "unknown"
    assert full["host"]["latest"] is None and "config_files" in full
    assert "(latest unknown)" in _run(db, capsys, "--plan")
    out = _run(db, capsys, "--brief", "--json")
    dashboard = json.loads(out)
    assert len(out.encode()) <= 4000 and dashboard["sections"]["streams"] == "OK"
    assert dashboard["streams"]["total"] == 40 and len(dashboard["streams"]["sample"]) == 5


@pytest.mark.parametrize("limit", [4000, 6000])
def test_brief_json_counts_escaped_bytes_and_reports_oversize_fields(limit):
    fields = {"status": "OK", "usable": ["池" * 1001], "pick": None}
    out = diag_cmd._brief_json(fields, limit)
    assert len(out.encode()) + 2 <= limit
    assert json.loads(out) == {"status": "OK", "pick": None, "omitted_fields": ["usable"]}


def test_brief_json_preserves_error_codes_on_failure(monkeypatch, capsys):
    from peerhub.extensions.adapters.profiles import DispatchConfigError

    def invalid_config():
        raise DispatchConfigError("x" * 6000)

    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", _quota_report)
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions", invalid_config)
    assert main(["--db", __file__, "diag", "--plan", "--json", "--brief"]) == 1
    out = capsys.readouterr().out
    assert len(out.encode()) <= 6000
    assert json.loads(out) == {"status": "ERROR", "error": "profile_config_error", "omitted_fields": ["message"]}
    missing = Path(__file__).with_suffix(".missing")
    assert main(["--db", str(missing), "diag", "--json", "--brief"]) == 5
    assert json.loads(capsys.readouterr().out) == {"status": "UNAVAILABLE", "error": "database not found"}


def test_offline_host_without_version_evidence():
    from peerhub.cli.diag_plan_view import plan_decision

    decision = plan_decision({"read_at": NOW, "profiles": {}, "pools": []}, frame=None, admission={},
                             deferred_kinds=frozenset(), version="")
    assert decision["host"]["version"] == decision["host"]["upgrade"] == "unknown"
    assert decision["host"]["latest"] is None


def test_plan_keeps_start_admission(diag_plan_fixture, capsys, monkeypatch):
    out = _run(diag_plan_fixture, capsys, "--plan")
    assert "START" not in _kinds(out)
    assert json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json"))["start_admission"] is None
    monkeypatch.setattr("peerhub.extensions.dispatch_policy.WorkspacePact", _Pact)
    kinds = _kinds(_run(diag_plan_fixture, capsys, "--plan"))
    assert kinds[kinds.index("RUN") + 1:kinds.index("ALERT")] == ["START"] * len(BUILTIN_PEER_KINDS) == ["START"] * kinds.count("START")
    data = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json"))
    assert data["start_admission"]["cc"]["allowed"] is False
    summary = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json", "--monitor", "summary"))
    assert summary["start_deferred"] == {"cc": "at cap 3/3"}


def test_plan_shows_pact_caps_and_cap_alerts(diag_plan_fixture, capsys, monkeypatch):
    """#796 E1/E3: a configured pact fills RUN caps and raises one alert per peer at its cap."""
    monkeypatch.setattr("peerhub.extensions.dispatch_policy.WorkspacePact", _Pact)
    monkeypatch.setattr(f"{__name__}.POOLS", [
        (peer, pool, .9 if pool in {"G-7D", "G-5H"} else left, span, elapsed)
        for peer, pool, left, span, elapsed in POOLS
    ])
    lines = _run(diag_plan_fixture, capsys, "--plan").splitlines()
    assert lines[1].split() == ["RUN", "4/8", "cx", "1/3", "ag", "0/2", "cc", "3/3"]
    alerts = [line for line in lines if line.startswith("ALERT")]
    assert alerts[0] == "ALERT cc: at cap 3/3 -> queue or use ag" and len(alerts) == len(ALERTS) + 1
    data = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json"))
    assert data["running"] == {"used": 4, "cap": 8} and data["peers"][2] == {"peer": "cc", "used": 3, "cap": 3}
    summary = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json", "--monitor", "summary"))
    assert summary["run"] == [4, 8] and summary["alerts"][0] == ["cc_at_cap", "cc", "queue or use ag"]


def test_pact_caps_reader(tmp_path, monkeypatch):
    from peerhub.extensions.dispatch_policy import PACT_WORKSPACE_ENV, WorkspacePact

    pact = tmp_path / "pact.json"
    pact.write_text(json.dumps({"version": 1, "workspaces": ["w"], "peer_caps": {"cc": 3}, "total_cap": 8,
                                "min_free_ram_gib": 1, "pause_reason": None, "expires_at": 4e9}), encoding="utf-8")
    monkeypatch.setenv(PACT_PATH_ENV, str(pact))
    monkeypatch.setenv(PACT_WORKSPACE_ENV, "w")
    assert WorkspacePact.configured().caps() == (8, {"cc": 3})
    monkeypatch.setenv(PACT_WORKSPACE_ENV, "other")
    assert WorkspacePact.configured().caps() is None  # outside the pact: no caps
    pact.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(PACT_WORKSPACE_ENV, "w")
    assert WorkspacePact.configured().caps() is None  # an invalid pact gives no caps


def test_plan_text_ends_with_usable_line(diag_plan_fixture, capsys, monkeypatch):
    lines = _run(diag_plan_fixture, capsys, "--plan").splitlines()
    usable = lines[-1].split()
    assert usable[0] == "USABLE" and usable[2] == "profiles:"
    data = json.loads(_run(diag_plan_fixture, capsys, "--plan", "--json"))
    assert usable[1] == f"{len(data['usable'])}/{len(PROFILES)}" and usable[3:] == data["usable"]
    pick = next(line for line in lines if line.startswith("PICK"))
    assert pick.split()[1] == usable[3] == data["pick"]["profile"]
    for name in list(PROFILES):
        monkeypatch.setitem(PROFILES, name, ["quota:ag:3P-5H", "quota:ag:3P-7D"])
    last = _run(diag_plan_fixture, capsys, "--plan").splitlines()[-1]
    assert re.fullmatch(r"USABLE 0/8 profiles; next: ag 3P-7D resets in \S+ \(.+Z\)", last), last


def test_pick_output_shape_is_unchanged(diag_plan_fixture, capsys):
    out = _run(diag_plan_fixture, capsys, "--plan", "--pick")
    assert len(out.splitlines()) == 1
    assert re.fullmatch(r"PICK profile=\S+ pool=quota:\S+ reason=eligible left=\S+%\n", out), out
    assert "START" not in out and "USABLE" not in out
