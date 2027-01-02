"""Behavioural option proofs for the new public first-party extension commands."""
import json
import io
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from peerhub.cli.arguments import WORKSPACE_OPTIONS
from peerhub.cli.ask_cmd import ASK_QUERY_FILE_OPTIONS
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.observation_model import EvidenceState
from peerhub.core.store import CoreStore
from tests.communication.fakes import FakeRuntimeTarget


def lead_isolated_env(tmp, base):
    """`base` for a peerhub run that must not read a real Claude folder: CLAUDE_CONFIG_DIR is an empty temporary
    folder and PEERHUB_LEAD_DIRS is removed (#376 test 18)."""
    empty = Path(tmp) / "lead-claude-config"
    empty.mkdir(exist_ok=True)
    env = {name: value for name, value in base.items() if name.upper() != "PEERHUB_LEAD_DIRS"}
    env["CLAUDE_CONFIG_DIR"] = str(empty)
    return env


def ask_effect(e, option):
    db = e.fresh(False)
    captured = []
    def target(kind, workspace, **kw):
        captured.append((kind, workspace, kw))
        rt = FakeRuntimeTarget()
        rt.binding = lambda: f"{kw.get('model')}/{kw.get('effort')}"
        rt.script_deliver(("started", "exec"), ("terminal", {"response": "hello"}))
        return rt
    argv = ["ask", "cx", "prompt", "--json"]
    expected = "prompt"
    if option == "peer":
        argv[1] = "cc"
    elif option == "prompt":
        argv[2] = expected = "different text"
    elif option in ASK_QUERY_FILE_OPTIONS:
        context = e.tmp / "NOW.md"
        context.write_bytes("\ufeff한글 context\r\n\r\n".encode("utf-8"))
        task = e.tmp / "task.md"
        task.write_bytes(b"\ntask prompt\n")
        expected = "한글 context\n\ntask prompt\n"
        argv = ["ask", "cx", option, str(context), option, str(task), "--json"]
    elif option in WORKSPACE_OPTIONS:
        argv += [option, str(e.tmp)]
    elif option in ("--json", "--writable"):
        argv += [option] if option != "--json" else []
    else:
        value = {"--stream": "conversation", "--request-id": "stable", "--author-peer": "operator",
                 "--model": "custom-model", "--effort": "low", "--timeout-seconds": "12",
                 "--profile": "cx.standard", "-p": "cx.standard", "--silence-timeout-seconds": "3",
                 "--max-output-bytes": "1234"}[option]
        argv += [option, value]
    with patch("peerhub.extensions.ask.CliRuntimeTarget", target):
        result = e.j(db, *argv)
        sid = result["stream_id"]
        prompt = next(r for r in CoreStore(db).read_records(sid) if r.kind == "prompt")
        assert prompt.body == expected and result["response"] == "hello"
        if option == "peer":
            assert result["peer_id"] == "cc" and captured[0][0] == "cc"
        elif option == "--stream":
            assert sid == "conversation"
        elif option == "--author-peer":
            assert prompt.author_peer_id == "operator"
        elif option == "--request-id":
            assert e.j(db, *argv)["status"] == "recovered_terminal"
            assert len([r for r in CoreStore(db).read_records(sid) if r.kind == "prompt"]) == 1
        elif option in WORKSPACE_OPTIONS:
            assert captured[0][1] == str(e.tmp)
        elif option in ("--model", "--effort", "--timeout-seconds", "--max-output-bytes", "--profile", "-p", "--silence-timeout-seconds"):
            key = {"--model": "model", "--effort": "effort", "--timeout-seconds": "timeout_s",
                   "--profile": "profile", "-p": "profile", "--silence-timeout-seconds": "silence_timeout_s",
                   "--max-output-bytes": "max_bytes"}[option]
            expected_value = {"model": "custom-model", "effort": "low", "timeout_s": 12, "max_bytes": 1234,
                              "profile": "cx.standard", "silence_timeout_s": 3}[key]
            assert captured[0][2][key] == expected_value
        elif option in ("--writable"):
            key = option.removeprefix("--")
            assert captured[0][2][key] is True
            e.j(db, "ask", "cx", "again", "--json")  # not passing the flag keeps the default
            assert captured[1][2][key] is False
        elif option == "--json":
            code, out, err = e.run(db, "ask", "cx", "next")
            assert code == 0 and not err and out.startswith("ASK-RESULT id=") and "reply=" in out


def ask_usage_phase_effect(e):
    db = e.fresh(False)
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": "hello"}))
    with patch("peerhub.extensions.ask.CliRuntimeTarget", return_value=runtime):
        result = e.j(db, "ask", "cx", "check readiness", "--json", "--usage-phase", "readiness")
    usage = result["phase_usage"]
    assert (usage["phase"], usage["delivery_id"], usage["attempt"]) == ("readiness", result["delivery_id"], 1)


def ask_dry_run_effect(e):
    db = e.fresh()
    before = db.read_bytes()
    with patch("subprocess.Popen", side_effect=AssertionError("ask --dry-run must not spawn")), \
         patch("socket.socket", side_effect=AssertionError("ask --dry-run must not access the network")):
        preview = e.j(db, "ask", "cx", "hello", "--dry-run", "--request-id", "preview")
    assert preview["store_exists"] and not preview["stream_exists"]
    assert preview["request_id"] == "preview" and preview["session_mode"] == "fresh"
    assert db.read_bytes() == before


def ask_final_only_effect(e):
    db = e.fresh(False)
    response = "hello\nworld"
    argv = ["ask", "cx", "prompt", "--request-id", "final-proof"]
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": response}))
    with patch("peerhub.extensions.ask.CliRuntimeTarget", return_value=runtime), \
         patch("peerhub.cli.monitor_refresh.refresh_dispatch_quota"):
        code, out, err = e.run(db, *argv, "--final-only")
        assert code == 0 and not err and len(out.splitlines()) == 1
        first = json.loads(out)
        full = e.j(db, *argv)
    assert full["status"] == "recovered_terminal"
    assert first == {"status": "delivered", "response": response, "requested_record_id": full["requested_record_id"],
                     "session": full["session"]["handle"]}


def ask_receipt_only_effect(e):
    db = e.fresh(False)
    response = "VERDICT: AGREE\nSCORE: 90/100\nREPORT\nChecked.\nEND REPORT"
    argv = ["ask", "cx", "prompt", "--stream", "receipt", "--request-id", "receipt-proof", "--class", "review"]
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": response}))
    with patch("peerhub.extensions.ask.CliRuntimeTarget", return_value=runtime), \
         patch("peerhub.cli.monitor_refresh.refresh_dispatch_quota"):
        for status in ("delivered", "recovered_terminal"):
            code, out, _ = e.run(db, *argv, "--receipt-only")
            assert code == 0 and len(out.splitlines()) == 1
            row, = json.loads(out)["rows"]
            assert row["status"] == status and row["report"] == "Checked."
            stored, = e.j(db, "record", "read", "--stream", "receipt",
                          "--after", str(row["response_position"] - 1), "--limit", "1")
            assert stored["record_id"] == row["response_record_id"] and stored["body"] == response


def batch_receipt_only_effect(e):
    db = e.fresh()
    code, out, err = e.run(db, "batch", "run", "unused.json", "--batch-id", "proof",
                           "--max-parallel", "1", "--dry-run", "--receipt-only")
    assert code == 2 and not out and "--receipt-only requires execution" in err


def batch_chain_effect(e):
    db = e.tmp / "chain.db"
    manifest = e.tmp / "chain.json"
    manifest.write_text(json.dumps({"tasks": [
        {"task_id": "first", "peer": "cx", "prompt": "Find facts", "class": "lookup"},
        {"task_id": "second", "peer": "cx", "prompt": "Review facts", "class": "review", "after": "first"},
    ]}), encoding="utf-8")
    argv = ("batch", "run", str(manifest), "--batch-id", "proof", "--max-parallel=1", "--dry-run")
    code, _, err = e.run(db, *argv)
    assert code == 1 and "unknown keys" in err and "after" in err
    code, out, err = e.run(db, *argv, "--chain")
    assert code == 0 and "first cx chain-" in out and "second cx chain-" in out
    assert not db.exists() and not db.with_suffix(".db.chains").exists()


def ask_role_file_effect(e):
    db = e.fresh(False)
    role, task = e.tmp / "role.md", e.tmp / "task.md"
    role.write_text("Reviewer", encoding="utf-8")
    task.write_text("Review the change", encoding="utf-8")
    from peerhub.extensions.runtime_contract import reply_evidence

    result = {"status": "delivered", "response": "OK", "certainty": "TERMINAL",
              "record_id": "ask", "requested_record_id": "ask", **reply_evidence(terminal=True, answer_loss=False)}
    with patch("peerhub.extensions.ask.ask", return_value=result) as ask:
        code, _, _ = e.run(db, "ask", "codex", "--role-file", str(role), "--query-file", str(task))
    assert code == 0
    assert ask.call_args.args[2] == f"Reviewer\n\nTOOLS: {CxSpec.brief_tools}\n\nReview the change"


def ask_compact_effect(e, option):
    db = e.fresh(False)
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": "hello"}))
    output = e.tmp / "response.txt"
    args = [option, str(output)] if option == "--response-out" else [option]
    with patch("peerhub.extensions.ask.CliRuntimeTarget", return_value=runtime), \
         patch("peerhub.cli.monitor_refresh.refresh_dispatch_quota"):
        code, out, err = e.run(db, "ask", "cx", "prompt", *args)
    if option == "--verbose":
        assert code == 0 and out.startswith("hello\nsession: sess_")
        return
    assert code == 0 and not err and out.startswith("ASK-RESULT rc=0 ")
    if option == "--response-out":
        assert len(out.splitlines()) == 1 and output.read_bytes() == b"hello"
    else:
        assert out.splitlines()[1:] == ["hello"]


def ask_probe_quota_effect(e):
    from peerhub.extensions.quota_refusal import QuotaBlockedError

    db = e.fresh(False)
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": "hello"}))
    with patch("peerhub.extensions.ask.CliRuntimeTarget", return_value=runtime), \
         patch("peerhub.cli.monitor_refresh.refresh_dispatch_quota"), \
         patch("peerhub.extensions.quota_refusal.refuse_blocked_pool", side_effect=QuotaBlockedError("quota exhausted")) as gate:
        blocked = e.j(db, "ask", "cx", "probe", code=2)
        reply = e.j(db, "ask", "cx", "probe", "--probe-quota")
    assert blocked["class"] == "quota" and reply["response"] == "hello" and gate.call_count == 1


def diag_json(e):
    from peerhub.extensions.observation import ObservationStore
    db = e.fresh()
    ObservationStore(db)
    result = e.j(db, "diag", "--json")
    assert result["status"] == "OK" and "peers" in result["sections"]
    assert not e.run(db, "diag")[1].lstrip().startswith("{")


def diag_instruction_effect(e, option):
    from peerhub.extensions import accounts, diag_instructions as diag

    db = e.fresh(False)
    workspace = e.tmp.resolve()
    args = ["diag", "--instructions"]
    if option == "--workspace":
        args += [option, str(workspace)]
    provider = {"--cc-account": "cc", "--cx-account": "cx"}.get(option)
    if provider is not None:
        args += [option, "fixture-slot"]
    roots = {"cc": "CLAUDE_CONFIG_DIR", "cx": "CODEX_HOME"}
    ambient = {var: str(workspace / f"ambient-{peer}") for peer, var in roots.items()}
    bound_root = workspace / "bound"

    def evidence(peer, env):
        path = Path(env[roots[peer]]) / "instructions.md"
        return diag.Evidence(peer, "fixture", "exact", "complete", files=(diag.Source(path),))

    with (patch.dict(os.environ, ambient),
          patch.object(accounts, "get_binding", return_value=SimpleNamespace(provider=provider)) as lookup,
          patch.object(accounts, "validate_launch", return_value=SimpleNamespace(root_realpath=bound_root)),
          patch.object(diag, "_collect_cc_evidence", side_effect=lambda cwd, env: evidence("cc", env)),
          patch.object(diag, "real_command", return_value=["fake-codex"]),
          patch.object(diag, "cached_cx", side_effect=lambda command, settings, cwd, root, home, env: evidence("cx", env)),
          patch.object(diag, "collect_ag", return_value=diag.Evidence("ag", diag.AG_METHOD, "unverified", "complete"))):
        if option == "--instructions":
            assert e.j(db, "diag", code=5)["status"] == "UNAVAILABLE"
        report = e.j(db, *args)["instruction_files"]
    assert report["cwd"] == str(workspace if option == "--workspace" else Path.cwd())
    if provider is not None:
        lookup.assert_called_once_with(str(db.resolve()), "fixture-slot")
    paths = {row["peer"]: row["files"][0]["path"] for row in report["peers"] if row["files"]}
    for peer, var in roots.items():
        expected = bound_root if peer == provider else Path(ambient[var])
        assert paths[peer] == str(expected / "instructions.md")


def seed_running_caller(db):
    import time
    from contextlib import closing

    from peerhub.extensions import bridge_claims, bridge_schema, caller
    from tests.communication.diag.test_diag_running import add

    facts = {**caller.detect_caller(), "label": "shared-folder", "owner": "other-lead"}
    generation = db.parent / "workspace.generation"
    with closing(sqlite3.connect(db)) as conn, conn:
        for statement in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
            conn.execute(statement)
        conn.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]
    add(db, 1, claim_expires=time.time() + 60, workspace_generation=(
        generation.read_text(encoding="utf-8") if generation.is_file() else "effect-proof"),
        evidence_rows=[("caller", "NOT_STARTED", json.dumps(facts))])
    return facts


def diag_plan(e):
    from peerhub.cli.view import PLAN_BUDGET_COLUMN
    from peerhub.extensions.caller import OWNER_ENV

    db = e.fresh()
    seed_view_pool(db)
    seed_running_caller(db)
    before = db.read_bytes()
    # --plan replaces the dashboard with the per-pool action table, read from stored observations only.
    # HOST reads GPUs through nvidia-smi, a local probe rather than a provider; it is stubbed under the spawn guard.
    with patch.dict(os.environ, {OWNER_ENV: "current-lead", "COLUMNS": "180"}), \
         patch("subprocess.Popen", side_effect=AssertionError("diag --plan must not spawn providers")), \
         patch("peerhub.extensions.monitor_system.probe_gpus", return_value=NO_GPU):
        result = e.j(db, "diag", "--plan", "--json")
        code, table, err = e.run(db, "diag", "--plan", "--all")
        compact_code, compact, compact_err = e.run(db, "diag", "--plan")
    with patch("peerhub.cli.diag_cmd._instruction_section", return_value=({}, "")):
        dash = e.j(db, "diag", "--json")
        _, dashboard, _ = e.run(db, "diag")
    assert result["schema_version"] == "1.0" and [p["pool"] for p in result["pools"]] == ["view-5H"]
    assert result["pools"][0]["action"] in {"spend", "hold", "rest", "blocked"} and "pools" not in dash
    counts = result["load"]["active_by_relation"]
    assert result["load"]["active"] == counts["other"] == 1
    assert "asks owned by another caller 1" in table
    assert code == 0 and not err and "ACTION " in table and PLAN_BUDGET_COLUMN not in dashboard
    assert compact_code == 0 and not compact_err and compact.startswith("HOST ") and "ACTION " not in compact
    assert compact.splitlines()[-1].startswith("USABLE ") and "view-peer view-5H" in compact
    assert db.read_bytes() == before


def diag_all_effect(e):
    db = e.fresh()
    seed_view_pool(db)
    with patch("peerhub.extensions.monitor_system.probe_gpus", return_value=NO_GPU):
        code, full, err = e.run(db, "diag", "--plan", "--all")
        _, compact, _ = e.run(db, "diag", "--plan")
    assert code == 0 and not err and "ACTION " in full and not full.startswith("HOST ")
    assert compact.startswith("HOST ") and "ACTION " not in compact


def diag_tier_effect(e):
    from peerhub.extensions.observation import ObservationStore
    from tests.communication.e2e.test_cli_diag_quota import seed

    db = e.fresh()
    ObservationStore(db)
    ref = "quota:view-peer:view-5H"
    seed(db, pools=[(ref, "QUOTA")], rows=[("view-peer", "quota", ref, "MEASURED", 5, {"remaining_fraction": 0.5}, "view")])

    def profiles(catalog=None, **_):
        if catalog is not None:
            catalog.append({"profile": "view-peer.top", "fields": {}, "card": None, "mapped_pools": ["view-5H"],
                            "mapping": "verified", "tier": "top"})
        return {"view-peer.top": ["view-5H"]}, {"view-5H": ["view-peer.top"]}

    with patch("peerhub.cli.diag_cmd._diagnostic_profiles", profiles):
        _, standard, _ = e.run(db, "diag", "--plan", "--pick")
        code, top, err = e.run(db, "diag", "--plan", "--pick", "--tier", "top")
    assert standard.startswith("PICK profile=- pool=- ")
    assert code == 0 and not err and top.startswith(f"PICK profile=view-peer.top pool={ref} ")


def diag_pick_effect(e):
    db = e.fresh()
    seed_view_pool(db)
    code, out, err = e.run(db, "diag", "--plan", "--pick")
    assert code == 0 and not err and len(out.splitlines()) == 1 and out.startswith("PICK profile=- pool=- ")


def diag_value_effect(e):
    from peerhub.extensions.observation import ObservationStore
    from tests.communication.e2e.test_cli_diag_quota import seed

    db = e.fresh()
    ObservationStore(db)
    ref = "quota:view-peer:view-5H"
    seed(db, pools=[(ref, "QUOTA")], rows=[("view-peer", "quota", ref, "MEASURED", 5, {"remaining_fraction": 0.5}, "view")])

    def profiles(catalog=None, **kwargs):
        names = {"view-peer.strong": ["view-5H"], "view-peer.cheap": ["view-5H"]}
        if catalog is not None:
            for name, score, cost in (("view-peer.strong", 100, 2), ("view-peer.cheap", 80, .1)):
                catalog.append({"profile": name, "fields": {}, "card": None, "mapped_pools": names[name],
                                "mapping": "verified", "rate": {"unit": "usd"},
                                "bench": {"model": "fixture", "effort": "medium", "score_pct": score,
                                          "cost": cost, "seconds": 20}})
        return names, {"view-5H": list(names)}

    with patch("peerhub.cli.diag_cmd._diagnostic_profiles", profiles):
        code, pace, _ = e.run(db, "diag", "--plan", "--pick", "--by", "pace")
        assert code == 0 and pace.startswith("PICK profile=view-peer.cheap ")
        entered = ["diag", "--plan", "--pick", "--by", "value"]
        assert e.j(db, *entered)["pick"]["profile"] == "view-peer.strong"
        assert e.j(db, *entered, "--min-score", "80")["pick"]["profile"] == "view-peer.cheap"


def pace_ceiling_effect(e, command):
    """A ceiling below the pool's pace blocks its only profile; an expired one does not."""
    from peerhub.cli import monitor
    from tests.communication.diag.test_diag_plan_budget import _quota_report
    from tests.communication.diag.test_monitor_pool_health import frame, reading

    db = e.fresh()
    layer = {"profiles": {"cx.standard": {"selection_mode": "pinned", "model": "fixture-pro", "pools": ["X-7D"],
                                          "pools_source": "fixture", "reasoning_effort": "medium"}}}
    argv = {"diag": ["diag", "--plan", "--pick"],
            "monitor": ["monitor", "--snapshot", "--group", "capacity", "--view", "plain"]}[command]
    chosen = {"diag": "PICK profile=cx.standard ", "monitor": "NEXT   cx.standard"}[command]
    payload = {**frame(reading("cx", "X-7D", .624, -5.26)), "status": "OK"}
    monitor._cached_profiles.cache_clear()
    monitor._monitor_exclusions.cache_clear()
    try:
        with patch("peerhub.extensions.adapters.profiles._load_layers", lambda *_: [("workspace", layer)]), \
             patch("peerhub.extensions.adapters.profiles.dispatch_exclusions", lambda *_: {}), \
             patch("peerhub.extensions.diag_quota.read_quota_snapshot", _quota_report), \
             patch("peerhub.extensions.dispatch_policy.WorkspacePact.configured", lambda: None), \
             patch("peerhub.extensions.monitor_read_model.render_monitor_frame", return_value=payload):
            code, free, err = e.run(db, *argv)
            assert code == 0 and chosen in free, (free, err)
            code, blocked, _ = e.run(db, *argv, "--max-pace-pp", "cx=-6")
            assert code == 0 and chosen not in blocked
            code, expired, _ = e.run(db, *argv, "--max-pace-pp", "cx=-6", "--pace-until", "2000-01-01T00:00:00Z")
            assert code == 0 and chosen in expired
    finally:
        monitor._cached_profiles.cache_clear()
        monitor._monitor_exclusions.cache_clear()


def diag_monitor_effect(e):
    from peerhub.cli.diag_plan_view import DECISION_GROUPS
    from peerhub.core.monitor_groups import DEFAULT_GROUPS

    db = e.fresh()
    seed_view_pool(db)
    before = db.read_bytes()
    frame = {"schema_version": "2.0", "status": "PARTIAL"}
    with patch("peerhub.extensions.monitor_read_model.render_monitor_frame", return_value=frame) as render:
        assert "monitor" not in e.j(db, "diag", "--plan")
        render.assert_called_once()  # design 08: one read of the decision groups, never embedded
        assert render.call_args.args[1] == list(DECISION_GROUPS)
        snapshot = e.j(db, "diag", "--plan", "--monitor")["monitor"]
        assert render.call_count == 2 and render.call_args.args[1] == list(DEFAULT_GROUPS)
        summary = e.j(db, "diag", "--plan", "--monitor", "summary")
        assert "monitor" not in summary and summary["pool_cols"][0] == "ref" and render.call_count == 3
    assert {key: snapshot[key] for key in frame} == frame
    assert db.read_bytes() == before


def diag_brief_effect(e):
    db = e.fresh()
    seed_view_pool(db)
    code, out, err = e.run(db, "diag", "--plan", "--brief")
    assert code == 0 and not err
    assert out.splitlines() == ["view-peer view-5H LEFT 50% hold", "blocked: -"]


def diag_plan_filter_effect(e, option):
    from peerhub.extensions.observation import ObservationStore
    from tests.communication.e2e.test_cli_diag_quota import seed

    db = e.fresh()
    seed_view_pool(db)
    baseline = e.j(db, "diag", "--plan")
    if option == "--class":
        result = e.j(db, "diag", "--plan", option, "review")
        assert baseline["task_class"] is None and result["task_class"] == "review"
        return
    if option == "--peer":
        result = e.j(db, "diag", "--plan", option, baseline["pools"][0]["peer"] + "-other")
        assert baseline["pools"] and result["pools"] == []
        return
    alternate = e.fresh()
    ObservationStore(alternate)
    pool, peer, remaining = "alternate-5H", "alternate-peer", 0.25
    seed(alternate, pools=[(pool, "QUOTA")], rows=[
        (peer, "quota", pool, "MEASURED", 5, {"remaining_fraction": remaining}, "alternate-fixture"),
    ])
    before = (db.read_bytes(), alternate.read_bytes())
    result = e.j(db, "diag", "--plan", option, str(alternate))
    assert result["store_selection"] == baseline["store_selection"]
    assert [(row["peer"], row["pool"], row["left_pct"]) for row in result["pools"]] == [
        (peer, pool, remaining * 100),
    ]
    assert result["pools"] != baseline["pools"]
    assert (db.read_bytes(), alternate.read_bytes()) == before


def diag_quota_age_effect(e):
    db = e.fresh()
    seed_view_pool(db)
    baseline = e.j(db, "diag", "quota")
    items = [item for group in baseline["pools"] for item in group["items"]]
    cutoff = min(int(item["age_seconds"]) for item in items) - 1
    result = e.j(db, "diag", "quota", "--max-age-seconds", str(cutoff))
    assert result["pools"] == [] and result["hidden_count"] == len(items)


def readiness_json(e):
    from peerhub.extensions.observation import ObservationStore

    db = e.fresh()
    ObservationStore(db)
    before = db.read_bytes()
    # The command reads cached facts; --json changes its representation.
    with patch("subprocess.Popen", side_effect=AssertionError("readiness must not spawn providers")):
        result = e.j(db, "diag", "readiness", "--json")
        code, table, err = e.run(db, "diag", "readiness")
    assert result["schema_version"] == "1.0" and result["basis"] == "cached" and result["status"] == "OK"
    assert result["profiles"] and all(p["state"] == "UNKNOWN" for p in result["profiles"])
    assert code == 0 and not err and "PROFILE POOLS STATE LAST NEXT" in table
    assert not table.lstrip().startswith("{") and db.read_bytes() == before
    missing = e.tmp / "missing-readiness" / "core.db"
    assert e.j(missing, "diag", "readiness", "--json", code=5)["status"] == "UNAVAILABLE"
    assert not missing.parent.exists()


def running_json(e):
    from peerhub.extensions.caller import OWNER_ENV

    db = e.fresh()
    before = db.read_bytes()
    # The command reads stored lease facts; --json changes its representation.
    with patch("subprocess.Popen", side_effect=AssertionError("diag running must not spawn providers")):
        result = e.j(db, "diag", "running", "--json")
        code, table, err = e.run(db, "diag", "running")
    assert result["schema_version"] == "1.0" and result["status"] == "OK" and result["rows"] == [] and result["truncated"] is False
    assert code == 0 and not err and table.rstrip().endswith("(none)")
    assert not table.lstrip().startswith("{") and db.read_bytes() == before
    facts = seed_running_caller(db)
    before = db.read_bytes()
    with patch.dict(os.environ, {OWNER_ENV: "current-lead", "COLUMNS": "180"}):
        (row,) = e.j(db, "diag", "running")["rows"]
        code, table, err = e.run(db, "diag", "running")
    assert row["relation"] == "other" and row["caller"]["label"] == facts["label"]
    assert code == 0 and not err and f"label={facts['label']}" in table and row["relation"] in table
    assert db.read_bytes() == before
    missing = e.tmp / "missing-running" / "core.db"
    assert e.run(missing, "diag", "running", "--json")[0] == 5
    assert not missing.parent.exists()


def session_selector_effect(e, option):
    from tests.communication.fakes.runtime import NativeRuntimeTarget
    rt = NativeRuntimeTarget()
    db = e.fresh(False)
    with patch("peerhub.extensions.ask.CliRuntimeTarget", lambda *a, **kw: rt):
        first = e.j(db, "ask", "cx", "first", "--json")
        fresh = e.j(db, "ask", "cx", "second", "--fresh", "--json")
        assert fresh["session"]["handle"] != first["session"]["handle"]
        assert fresh["session"]["reason"] == "explicit_fresh"
        if option == "--session":
            exact = e.j(db, "ask", "cx", "third", "--session", first["session"]["handle"], "--json")
            assert exact["session"]["handle"] == first["session"]["handle"]
            assert exact["session"]["mode"] == "resumed"


NO_GPU = {"gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "utility_unavailable", "gpus": []}


def seed_view_pool(db):
    from peerhub.extensions.observation import ObservationStore
    from tests.communication.e2e.test_cli_diag_quota import seed

    ObservationStore(db)
    seed(db, pools=[("view-5H", "QUOTA")], rows=[
        ("view-peer", "quota", "view-5H", "MEASURED", 5,
         {"remaining_fraction": 0.5}, "view-fixture"),
    ])


def assert_view_glyph_effect(rich, plain):
    assert rich != plain
    from peerhub.cli.monitor_layout import RICH_GLYPHS

    rules = tuple(f"{glyphs['rule'] * 2} POOLS " for glyphs in RICH_GLYPHS.values())
    assert any(line.startswith(rules) for line in rich.splitlines())
    assert any(line.startswith("POOLS ") for line in plain.splitlines())
    assert "\x1b" not in rich and "\x1b" not in plain


def assert_vt_view_effect(e, db):
    """The --view help promise applies to both ASCII and rich VT frames."""
    class Output(io.StringIO):
        @property
        def encoding(self):
            return "utf-8"

        def isatty(self):
            return True

    for style in ("plain", "rich"):
        for vt in (True, False):
            output = Output()
            with patch("sys.stdout", output), patch("peerhub._console.enable_vt", lambda: vt), \
                    patch.dict("os.environ", {"TERM": "xterm"}):
                assert e.run(db, "monitor", "--view", style, "--cycles", "1", "--no-probe")[0] in (0, 4)
            text = output.getvalue()
            if vt:
                from peerhub._console import NO_AUTOWRAP
                assert "\x1b[?25l" + NO_AUTOWRAP + "\x1b[H\x1b[2J" in text
                assert "\x1b[?1049h" not in text and "\x1b[?1049l" not in text
                assert text.endswith("\x1b[0m\x1b[?25h\r\n")
            else:
                assert "\x1b" not in text
            assert " [H" not in text


def refresh_effect(e, option):
    db = e.fresh()
    captured = []

    def probe(**kw):
        captured.append(kw)
        ev = SimpleNamespace(state=EvidenceState.ABSENT, value=None, evidence_ref="test", source_tag="fake",
                             observed_at=100, captured_at=100)
        return [SimpleNamespace(evidence=ev)]
    argv = ["observation", "refresh", "--peers", "cc"]
    if option == "--peers":
        argv[-1] = "cx"
    elif option == "--system-dir":
        argv += [option, str(e.tmp)]
    elif option == "--timeout-seconds":
        argv += [option, "2"]
    with patch("peerhub.extensions.quota_probes.poll_claude_usage", probe), \
         patch("peerhub.extensions.quota_probes.poll_codex_usage", probe), \
         patch("peerhub.extensions.quota_capture.default_account_pollers", return_value={}), \
         patch("peerhub.extensions.quota_capture._probe_cli_version", return_value=None), \
         patch("peerhub.extensions.quota_capture.probe_timeout_factor", return_value=1):
        result = e.j(db, *argv)
        if option == "--json":
            code, out, _ = e.run(db, *argv)
            assert code == 0 and out.startswith(f"status: {result['status']}\n")
    assert result["observations"][0]["state"] == "ABSENT"
    if option == "--peers":
        assert captured[0]["instance_id"] == "cx" and result["observations"][0]["subject_ref"] == "cx"
        assert captured[0]["deadline_sec"] == 15
    elif option == "--system-dir":
        assert captured[0]["sys_dir"] == e.tmp
    elif option == "--timeout-seconds":
        assert captured[0]["deadline_sec"] == 2
    else:
        assert [call["deadline_sec"] for call in captured] == [120, 120]


def monitor_effect(e, option):
    from peerhub.cli.monitor_refresh import RefreshJob

    db = e.fresh()
    if option == "--view":
        seed_view_pool(db)
        # Seed a binding 5-hour row so both styles have the same POOLS data to render.
        from tests.communication.e2e.test_cli_diag_quota import seed
        seed(db, pools=[("G-7D", "QUOTA"), ("G-5H", "QUOTA")], rows=[
            ("view-peer", "quota", "G-7D", "MEASURED", 6, {"remaining_fraction": 0.9}, "view-fixture"),
            ("view-peer", "quota", "G-5H", "MEASURED", 7, {"remaining_fraction": 0.2}, "view-fixture")])
    collecting = option in {"--peers", "--system-dir", "--timeout-seconds", "--allow-agy-token-use"}
    argv = ["monitor", "--cycles", "2" if collecting else "1"]
    if option == "--interval-seconds":
        argv = ["monitor", "--cycles", "2", option, "3.14"]  # the pause happens between cycles: two cycles, one sleep
    elif option == "--cycles":
        argv = ["monitor", "--cycles", "2"]
    elif option == "--peers":
        argv += [option, "cx"]
    elif option == "--system-dir":
        argv += [option, str(e.tmp)]
    elif option == "--timeout-seconds":
        argv += [option, "2"]
    elif option == "--allow-agy-token-use":
        argv += ["--peers", "ag", "--json", option]
    elif option == "--json":
        argv += [option]
    elif option == "--view":
        argv += [option, "rich"]
    sleeps = []
    fake_now = [0.0]
    captured = []

    def refresh(db_path, peers, **kwargs):
        captured.append((peers, kwargs))
        if option == "--allow-agy-token-use":
            kwargs["cancellation"].token_use.report("agy /usage")
            return {"status": "PARTIAL", "observations": [
                {"subject_ref": "ag", "kind": "quota", "state": "ERROR",
                 "payload": {"evidence_ref": "agy_usage_consumed_tokens"}},
            ], "warnings": []}
        return {"status": "OK", "observations": [], "warnings": []}

    start = RefreshJob.start

    def finish_before_next_cycle(*args, **kwargs):
        job = start(*args, **kwargs)
        assert job is not None
        job._worker.join(5)
        assert job.done()
        return job

    def fake_sleep(seconds):
        sleeps.append(seconds)
        fake_now[0] += seconds

    with patch.object(sys.stdout, "isatty", return_value=collecting), \
         patch.dict(os.environ, {"PEERHUB_MONITOR_PROBE": "on"}), \
         patch("peerhub._console.enable_vt", return_value=False), \
         patch.object(RefreshJob, "start", side_effect=finish_before_next_cycle), \
         patch("peerhub.extensions.quota_capture.refresh_quota", refresh), \
         patch("peerhub.cli.monitor.monotonic", lambda: fake_now[0]), \
         patch("peerhub.cli.monitor.sleep", fake_sleep):
        code, out, err = e.run(db, *argv)
        if option == "--view":
            plain_code, plain, _ = e.run(db, "monitor", "--cycles", "1", "--view", "plain")
        elif option == "--allow-agy-token-use":
            stopped_code, stopped_out, stopped_err = e.run(e.fresh(), *argv[:-1])
    if option == "--view":
        assert code in (0, 4) and plain_code == code and not captured
        assert_view_glyph_effect(out, plain)
        assert_vt_view_effect(e, db)
    elif option == "--interval-seconds":
        import pytest
        assert sleeps == pytest.approx([3.14], abs=0.1)
    elif option == "--cycles": assert len(sleeps) == 1
    elif option == "--peers":
        assert len(captured) == 1 and captured[0][0] == ["cx"]
    elif option == "--system-dir":
        assert code in (0, 4) and len(captured) == 1 and captured[0][1]["sys_dir"] == e.tmp
    elif option == "--timeout-seconds":
        assert len(captured) == 1 and captured[0][1]["deadline_sec"] == 2
    elif option == "--allow-agy-token-use":
        assert code in (1, 4) and stopped_code == 1
        assert [peers for peers, _ in captured] == [["ag"], ["ag"]]
        assert [json.loads(line)["phase"] for line in out.splitlines()] == ["initial", "complete", "complete"]
        assert [json.loads(line)["phase"] for line in stopped_out.splitlines()] == ["initial", "complete"]
        assert "stopping watch mode" in stopped_err and "stopping watch mode" not in err
    elif option == "--json": assert "cycle" in json.loads(out.splitlines()[0])


def monitor_management_effect(e, argv, *, needs_bridge=False):
    import os
    from pathlib import Path
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    db = e.tmp / "monitor-management" / "core.db"
    env_dir = e.tmp / "monitor-config-home"
    environ = lead_isolated_env(e.tmp, {**os.environ, "PEERHUB_CONFIG_HOME": str(env_dir)})
    with patch.dict(os.environ, environ, clear=True), \
         patch("pathlib.Path.cwd", return_value=e.tmp):
        if needs_bridge:
            from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime
            harness = BridgeHarness(db.parent)
            bseed(harness)
            harness.delivery_cycle("b", "s", _ProviderTelemetryRuntime())
        code, out, _ = e.run(db, *argv)
        assert code == 0
        if "--json" in argv:
            payload = json.loads(out)
            assert payload["status"] in ("OK", "PARTIAL")
        if not needs_bridge:
            assert not db.exists()


def monitor_snapshot_effect(e, option):
    monitor_management_effect(e, ["monitor", "--snapshot", "--group", "usage", "--json"], needs_bridge=True)


def monitor_session_cursor_effect(e, option):
    db = e.fresh()
    args = ("monitor", "--snapshot", "--group", "activity", "--group", "context")
    keyword = option.removeprefix("--").replace("-", "_")
    with patch("peerhub.extensions.monitor_read_model.render_monitor_frame", return_value={"status": "OK"}) as render:
        e.j(db, *args)
        assert render.call_args.kwargs.get(keyword) is None
        e.j(db, *args, option, "next-page")
        assert render.call_args.kwargs[keyword] == "next-page"
        assert render.call_args.args[1] == ["activity", "context"]


def monitor_no_probe_effect(e):
    db = e.fresh()
    argv = ["monitor", "--cycles", "2", "--interval-seconds", "0.001", "--group", "store", "--json"]
    with patch.dict(os.environ), patch("sys.stdout.isatty", return_value=True), \
         patch("peerhub.cli.monitor_refresh.RefreshJob.start", return_value=None) as refresh:
        os.environ.pop("PEERHUB_MONITOR_PROBE", None)
        code, baseline, _ = e.run(db, *argv)
        assert code == 0 and json.loads(baseline.splitlines()[-1])["phase"] == "complete"
        refresh.assert_called_once()
        code, selected, _ = e.run(db, *argv, "--no-probe")
        assert code == 0 and json.loads(selected.splitlines()[-1])["phase"] == "complete"
        refresh.assert_called_once()


def monitor_display_effect(e, option):
    from tests.communication.diag.test_monitor_plain_golden import full_payload

    db = e.fresh()
    before = db.read_bytes()
    args = ["monitor", "--snapshot", "--view", "plain"]
    payload = full_payload()
    with patch("peerhub.extensions.monitor_read_model.render_monitor_frame", return_value=payload):
        code, baseline, _ = e.run(db, *args)
        assert code == 0
        code, selected, _ = e.run(db, *args, option)
        assert code == 0
        assert selected == baseline
        assert e.run(db, *args, "--expand")[1] != selected
    assert db.read_bytes() == before


def monitor_repair_effect(e, option):
    args = ["monitor", "repair", "--json"]
    if option == "--chunk-size":
        args += ["--chunk-size", "10"]
    monitor_management_effect(e, args, needs_bridge=True)


def profile_effect(e, command, option):
    workspace = e.tmp / "profiles-workspace"
    workspace.mkdir(exist_ok=True)
    argv = ["profile", command]
    if command == "show":
        argv.append("cx.standard")
    if option in WORKSPACE_OPTIONS:
        argv += [option, str(workspace)]
    code, out, _ = e.run(e.tmp / "unused-profile.db", *argv, "--json")
    assert code == 0 and not (e.tmp / "unused-profile.db").exists()
    if option == "profile":
        import json
        assert json.loads(out)["profile"] == "cx.standard"
    else:
        import json
        result = json.loads(out)
        assert result["schema_version"] == "1.0"
        if option in WORKSPACE_OPTIONS:
            assert result["workspace"] == str(workspace)


def session_inspection_effect(e, command, option):
    db = e.fresh(False)

    def target(*args, **kwargs):
        runtime = FakeRuntimeTarget()
        runtime.script_deliver(("started", "exec"), ("terminal", {"response": "ok"}))
        return runtime

    with patch("peerhub.extensions.ask.CliRuntimeTarget", target):
        for index in range(2):
            code, _, _ = e.run(db, "ask", "cx", f"prompt {index}", "--fresh", "--json")
            assert code == 0
    if command == "show":
        sessions = json.loads(e.run(db, "session", "list", "--json")[1])["items"]
        argv = ["session", "show", sessions[0]["handle"]]
    else:
        argv = ["session", "list"]
    if option == "--stream":
        argv += [option, "peer:cx:chat"]
    elif option == "--peer":
        argv += [option, "cx"]
    elif option == "--limit":
        argv += [option, "1"]
    elif option == "--cursor":
        first = json.loads(e.run(db, "session", "list", "--limit", "1", "--json")[1])
        argv += ["--limit", "1", option, first["next_cursor"]]
    code, out, _ = e.run(db, *argv, "--json")
    assert code == 0
    result = json.loads(out)
    rows = result.get("items", [])
    if option == "--stream":
        assert all(row["stream_id"] == "peer:cx:chat" for row in rows)
    elif option == "--peer":
        assert all(row["peer_id"] == "cx" for row in rows)
    elif option == "--limit":
        assert len(rows) == 1 and result["next_cursor"]
    elif option == "--cursor":
        assert len(rows) == 1 and rows[0]["generation"] < 2
    elif command == "list":
        assert len(rows) == 2 and all(row["peer_id"] == "cx" for row in rows)
    else:
        assert result["session"]["handle"] == argv[2]

def account_effect(e, action, option):
    db = e.fresh(False)
    home, root, other = e.tmp / "account-home", e.tmp / "account-root", e.tmp / "other-account-root"
    for directory in (home, root, other):
        directory.mkdir(exist_ok=True)
    isolated = {name: value for name, value in os.environ.items()
                if name.upper() not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "PEERHUB_LEAD_DIRS")}  # ~/.claude is below `home`
    isolated.update(HOME=str(home), USERPROFILE=str(home))
    base = ["account", "bind", "--peer", "worker", "--provider", "cc", "--alias", "work", "--root", str(root), "--json"]
    with patch.dict(os.environ, isolated, clear=True), patch.object(Path, "home", return_value=home):
        if action == "bind":
            if option != "--json":
                base[base.index(option) + 1] = {"--peer": "worker-other", "--provider": "cx",
                                               "--alias": "other-label", "--root": str(other)}[option]
            result = e.j(db, *base)
            expected = {"--peer": ("peer_id", "worker-other"), "--provider": ("provider", "cx"),
                        "--alias": ("alias", "other-label")}
            if option in expected:
                field, value = expected[option]
                assert result[field] == value
            elif option == "--root":
                with sqlite3.connect(db) as conn:
                    assert conn.execute("SELECT config_root FROM account_bindings").fetchone()[0] == str(other)
            else:
                assert result["peer_id"] == "worker" and "config_root" not in result
                assert CoreStore(db).get_peer("worker").metadata == {"account_bound": True}
            return
        e.j(db, *base)
        argv = ["account", action] + (["--peer", "worker"] if action == "show" else [])
        if option == "--json":
            result = e.j(db, *argv, "--json")
            row = result[0] if action == "list" else result
            assert row["peer_id"] == "worker" and "config_root" not in row
            code, out, _ = e.run(db, *argv)
            assert code == 0 and "PEER PROVIDER ALIAS SLOT_ID" in out
        elif option == "--show-root":
            hidden = e.j(db, *argv, "--json")
            visible = e.j(db, *argv, "--json", "--show-root")
            assert "config_root" not in (hidden[0] if action == "list" else hidden)
            assert (visible[0] if action == "list" else visible)["config_root"] == str(root)
        else:
            base[base.index("--peer") + 1] = "worker-other"
            base[base.index("--root") + 1] = str(other)
            e.j(db, *base)
            argv[argv.index("--peer") + 1] = "worker-other"
            assert e.j(db, *argv, "--json")["peer_id"] == "worker-other"


def batch_effect(e, option):
    # ask binds Workspace at import: import it before --verbose patches that class, or the mock stays in this worker
    from peerhub.extensions import ask, batch  # noqa: F401

    path = e.tmp / "batch.json"
    path.write_text(json.dumps({"tasks": [{"task_id": "a", "peer": "cx", "prompt": "review"}]}), encoding="utf-8")
    db = e.tmp / "unused-batch.db"
    argv = ["batch", "run", str(path), "--batch-id", "proof", "--max-parallel", "2", "--dry-run", "--json"]
    if option == "manifest":
        argv[2] = str(e.tmp / "absent.json")
        code, out, err = e.run(db, *argv)
        assert code == 1 and json.loads(out)["error"]["code"] == "invalid_manifest" and "[invalid_manifest]" in err
    elif option == "--json":
        code, out, err = e.run(db, *argv)
        assert code == 0 and json.loads(out)["dry_run"] and not err
        argv.remove("--json")
        code, out, err = e.run(db, *argv)
        assert code == 0 and "TASK PEER STREAM REQUEST_ID WRITABLE" in out and not err
    elif option == "--dry-run":
        def forbidden(*args, **kwargs):
            raise AssertionError("dry run executed")

        with patch.object(batch, "run_batch", forbidden):
            result = e.j(db, *argv)
        assert result["dry_run"] is True
        assert result["load"]["active_by_relation"] == dict.fromkeys(("mine", "other", "unknown"))
    elif option == "--responses":  # a dry run ran nothing, so it has no replies to show
        code, out, err = e.run(db, *argv, "--responses")
        assert code == 0 and json.loads(out)["dry_run"] and "response" not in out and not err
    elif option == "--verbose":
        report = dict(batch_id="proof", max_parallel=2, tasks=[dict(task_id="a", peer="cx", status="COMPLETED")])
        with patch.object(batch, "run_batch", return_value=report), \
             patch("peerhub.core.workspace.Workspace"), patch("peerhub.extensions.bridge_ledger.reap_dead_asks"):
            code, out, err = e.run(db, *argv[:-2], "--verbose")
        assert code == 0 and not err and out.startswith("batch proof max-parallel 2\n")
    else:
        first = e.j(db, *argv)
        argv[argv.index(option) + 1] = "other" if option == "--batch-id" else "3"
        second = e.j(db, *argv)
        if option == "--batch-id":
            assert first["batch_id"] != second["batch_id"]
            assert first["tasks"][0]["stream"] != second["tasks"][0]["stream"]
            assert first["tasks"][0]["request_id"] != second["tasks"][0]["request_id"]
        else:
            assert first["max_parallel"] == 2 and second["max_parallel"] == 3
    assert not db.exists()


def ask_add_dir_effect(e):
    # #517: --add-dir reaches the runtime only together with --writable, and the record lists the root.
    db = e.fresh(False)
    lane = e.tmp / "lane"
    lane.mkdir(exist_ok=True)
    captured = []

    def target(kind, workspace, **kw):
        captured.append(kw)
        rt = FakeRuntimeTarget()
        rt.binding = lambda: "b"
        rt.add_dirs = tuple(str(Path(d).resolve()) for d in kw.get("add_dirs", ()))
        rt.script_deliver(("started", "exec"), ("terminal", {"response": "hello"}))
        return rt

    with patch("peerhub.extensions.ask.CliRuntimeTarget", target):
        result = e.j(db, "ask", "cx", "prompt", "--writable", "--add-dir", str(lane), "--json")
    assert [str(Path(d)) for d in captured[0]["add_dirs"]] == [str(lane)]
    prompt = next(r for r in CoreStore(db).read_records(result["stream_id"]) if r.kind == "prompt")
    assert prompt.metadata["add_dirs"] == [str(lane.resolve())]


def _ask_with_options(e, *options):
    db = e.fresh(False)

    def target(kind, workspace, **kw):
        rt = FakeRuntimeTarget()
        rt.binding = lambda: "b"
        if "--writable" in options:
            rt.workspace_access = "write"  # stands in for a writable CLI peer, so the ask reports workspace changes
        rt.script_deliver(("started", "exec"), ("terminal", {"response": "hello"}))
        return rt

    with patch("peerhub.extensions.ask.CliRuntimeTarget", target):
        result = e.j(db, "ask", "cx", "prompt", *options, "--json")
    prompt = next(r for r in CoreStore(db).read_records(result["stream_id"]) if r.kind == "prompt")
    return db, result, prompt


def ask_class_effect(e):
    # peer efficiency: the class is stored with the prompt so profile stats can filter by it.
    _, _, prompt = _ask_with_options(e, "--class", "review")
    assert prompt.metadata["task_class"] == "review"


def ask_web_effect(e):
    _, default, default_prompt = _ask_with_options(e)
    _, granted, granted_prompt = _ask_with_options(e, "--web")
    assert default["web"] is default_prompt.metadata["web"] is False
    assert granted["web"] is granted_prompt.metadata["web"] is True


def ask_exclusive_root_effect(e):
    # #1301: the option is a promise about writes, so without --writable (or off Windows) nothing is stored.
    db = e.fresh(False)
    refused = e.j(db, "ask", "cx", "prompt", "--exclusive-writable-root", str(e.tmp), code=2)["error"]
    assert (refused["code"], refused["reason"]) == (
        "exclusive_root_refused", "not_writable" if sys.platform == "win32" else "unsupported_peer")
    assert not db.exists()


def ask_read_dir_effect(e):
    # #997: the option is a promise about edits, so a read-only ask (or another system) stores nothing.
    db = e.fresh(False)
    refused = e.j(db, "ask", "cc", "prompt", "--read-dir", str(e.tmp), code=2)["error"]
    assert (refused["code"], refused["reason"]) == (
        "read_dir_refused", "not_writable" if sys.platform == "win32" else "unsupported_peer")
    assert not db.exists()


@patch.dict(os.environ, PEERHUB_OWNER="fixture-reader", CLAUDE_CODE_SESSION_ID="", CODEX_THREAD_ID="")
def download_effect(e, option):
    # #987: the list of the named reply; saving is refused for a host or a folder nobody named, and off Windows.
    db = e.fresh(False)

    def reply(name):
        listed = json.dumps([{"url": f"https://files.example.org/{name}", "name": name}])
        runtime = FakeRuntimeTarget()
        runtime.binding = lambda: "b"
        runtime.script_deliver(("started", "exec"), ("terminal", {"response": f"```peerhub-download\n{listed}\n```"}))
        with patch("peerhub.extensions.ask.CliRuntimeTarget", lambda *args, **options: runtime):
            return e.j(db, "ask", "cx", name, "--json")["requested_record_id"]

    first, second = reply("a.pdf"), reply("b.pdf")
    if option in ("record_id", "--json"):
        assert [e.j(db, "download", found)["files"][0]["name"] for found in (first, second)] == ["01-a.pdf", "01-b.pdf"]
        assert e.run(db, "download", first)[1].startswith("listed 1 files from files.example.org")
        return
    folder = e.tmp / "saved"
    for host, reason in (("other.example.org", "host"), ("files.example.org", "roots")):
        code, out, err = e.run(db, "download", first, "--to", str(folder), "--host", host)
        assert (code, out) == (2, "") and not folder.exists()
        assert f"download_refused {reason if sys.platform == 'win32' else 'unsupported_platform'}: " in err


def ask_capabilities_effect(e):
    # #1301: answered without a prompt, a store or a provider.
    db = e.fresh(False)
    assert e.j(db, "ask", "cx", "--capabilities") == {
        "schema_version": 1, "peer": "cx", "profile": None, "exclusive_writable_root": sys.platform == "win32"}
    assert not db.exists()


def ask_expect_paths_effect(e, option):
    # peer efficiency: the globs are stored, and the result carries scope_breach for the observed changes.
    _, result, prompt = _ask_with_options(e, "--writable", option, "docs/*")
    assert prompt.metadata["expect_paths"] == ["docs/*"]
    assert result["scope_breach"]["expected"] == ["docs/*"]


def profile_stats_class_effect(e):
    # peer efficiency: --class filters the cohort and names the class in JSON and text.
    db, _, _ = _ask_with_options(e, "--class", "vote")
    assert e.j(db, "profile", "stats", "--class", "implement", "--json")["class"] == "implement"
    code, out, _ = e.run(db, "profile", "stats", "--class", "implement")
    assert code == 0 and out.splitlines()[0] == "class: implement"


def profile_stats_since_effect(e):
    from peerhub.extensions.ask import ask

    db = e.fresh(False)
    runtime = FakeRuntimeTarget(binding="cx.standard/gpt-6-luna/low").script_deliver(
        ("started", "exec"), ("terminal", {"response": "ok"}))
    with patch("peerhub.extensions.ask.utc_now_iso", return_value="2000-01-01T00:00:00+00:00"):
        ask(db, "cx", "question", task_class="vote", runtime=runtime)
    args = ("profile", "stats", "--class", "vote")
    assert sum(row["n"] for row in e.j(db, *args)["profiles"]) == 1
    recent = e.j(db, *args, "--since", "1d")
    assert recent["since"] == "1d" and all(row["n"] == 0 for row in recent["profiles"])


def ask_allow_heavy_effect(e):
    # sync P1: the override of the HEAVY guard is recorded with the prompt.
    _, _, prompt = _ask_with_options(e, "--allow-heavy")
    assert prompt.metadata["allow_heavy"] is True


def batch_to_effect(e, option):
    # #523: the consultation form builds one read-only task per target in its own folder under the store.
    prompt = e.tmp / "consult.md"
    prompt.write_text("review", encoding="utf-8")
    db = e.tmp / "consult" / "core.db"
    argv = ["batch", "run", "--prompt-file", str(prompt), "--to", "cx", "--to", "ag:ag.standard", "--batch-id", "proof",
            "--max-parallel", "2", "--dry-run", "--json"]
    if option == "--class":
        argv += ["--class", "vote"]
    if option == "--timeout-seconds":
        argv += ["--timeout-seconds", "-1"]
        code, out, err = e.run(db, *argv)
        assert code == 2 and "expected finite positive seconds" in err
        return
    if option == "--silence-timeout-seconds":
        argv += [option, "off"]
    rows = e.j(db, *argv)["tasks"]
    assert [(row["task_id"], row["writable"]) for row in rows] == [("cx", False), ("ag.standard", False)]
    assert {Path(row["workspace"]).parent for row in rows} == {(db.parent / "work" / "batch" / "proof").resolve()}
    if option == "--silence-timeout-seconds":
        assert all(row["timeout_policy"]["silence_mode"] == "off"
                   and row["timeout_policy"]["sources"]["silence_seconds"]["layer"] == "argument" for row in rows)


def ask_downstream_effect(e):
    from peerhub.extensions.ask import ask

    db = e.fresh(False)
    old = FakeRuntimeTarget().script_deliver(("started", "old"), ("timeout", 5, True))
    ask(db, "cx", "question", stream_id="older", runtime=old)
    argv = ["ask", "cx", "new question", "--stream", "older~2", "--downstream-of", "older", "--fresh", "--request-id", "new"]
    fresh = FakeRuntimeTarget().script_deliver(("started", "new"), ("terminal", {"response": "reply"}))
    with patch("peerhub.extensions.ask.CliRuntimeTarget", lambda *a, **kw: fresh):
        assert e.j(db, *argv)["from_stream"] == "older"


def diag_health_peer_effect(e):
    # #522: --peer selects whose session health is judged.
    db, result, _ = _ask_with_options(e, "--class", "review")
    health = e.j(db, "diag", "health", "--stream", result["stream_id"], "--peer", "cx")["health"]
    assert health["facts"]["peer_id"] == "cx" and health["verdict"] in ("OK", "DRIFTED", "UNKNOWN")
    other = e.j(db, "diag", "health", "--stream", result["stream_id"], "--peer", "ag")["health"]
    assert other["verdict"] == "UNKNOWN" and other["facts"]["peer_id"] == "ag"


def permissions_json(e):
    # #518: a static read of the CLIs' settings; --json changes the representation, no provider runs.
    db = e.tmp / "unused-permissions.db"
    with patch("subprocess.Popen", side_effect=AssertionError("permissions must not spawn providers")):
        code, out, err = e.run(db, "diag", "permissions", "--json")
        code2, text, err2 = e.run(db, "diag", "permissions")
    payload = json.loads(out)
    assert payload["schema_version"] == "1.0" and {p["peer"] for p in payload["peers"]} == {"cc", "cx", "ag"}
    assert code == code2 and not err and not err2 and text.startswith("Peer permissions: ") and not db.exists()


def explain_since_effect(e):
    # #518: --since narrows the lessons index to later releases.
    db = e.tmp / "unused-explain.db"
    code1, all_lessons, _ = e.run(db, "explain", "lessons")
    code2, recent, _ = e.run(db, "explain", "lessons", "--since", "0.28.3")
    assert code1 == code2 == 0 and 0 < len(recent.splitlines()) < len(all_lessons.splitlines()) and not db.exists()


def explain_effect(e, option):
    db = e.tmp / "unused-explain.db"
    if option == "--json":
        code, out, err = e.run(db, "explain", "ask_uncertain", "--json")
        assert code == 0 and not err and not db.exists()
        payload = json.loads(out)
        assert payload["code"] == "ask_uncertain" and "meaning" in payload
    else:
        from peerhub.cli.lessons import lesson_by_id, render_lesson

        topic = "caller-ownership"
        code1, out1, err1 = e.run(db, "explain", "ask_uncertain")
        code2, out2, err2 = e.run(db, "explain", topic)
        assert code1 == code2 == 0 and not err1 and not err2 and not db.exists()
        assert "ask_uncertain" in out1 and out1 != out2
        assert out2.strip() == render_lesson(lesson_by_id(topic)[0])


EFFECT = {f"ask {option}": (lambda e, option=option: ask_effect(e, option)) for option in (
    "peer", "prompt", *ASK_QUERY_FILE_OPTIONS, "--stream", "--request-id", "--author-peer", *WORKSPACE_OPTIONS, "--model",
    "--effort", "-p", "--profile", "--writable", "--timeout-seconds", "--silence-timeout-seconds",
    "--max-output-bytes", "--json")}
EFFECT.update({f"ask {option}": (lambda e, option=option: session_selector_effect(e, option))
               for option in ("--fresh", "--session")})
EFFECT.update({f"explain {option}": (lambda e, option=option: explain_effect(e, option))
               for option in ("code", "--json")})
EFFECT.update({f"batch run {option}": (lambda e, option=option: batch_effect(e, option))
               for option in ("manifest", "--batch-id", "--max-parallel", "--dry-run", "--json", "--responses", "--verbose")})
EFFECT.update({f"account {action} {option}": (lambda e, action=action, option=option: account_effect(e, action, option))
               for action, options in (("bind", ("--peer", "--provider", "--alias", "--root", "--json")),
                                       ("list", ("--json", "--show-root")),
                                       ("show", ("--peer", "--json", "--show-root"))) for option in options})
EFFECT["ask --dry-run"] = ask_dry_run_effect
EFFECT["ask --web"] = ask_web_effect
EFFECT["ask --exclusive-writable-root"] = ask_exclusive_root_effect
EFFECT["ask --read-dir"] = ask_read_dir_effect
EFFECT.update({f"download {option}": (lambda e, option=option: download_effect(e, option))
               for option in ("record_id", "--to", "--host", "--json")})
EFFECT["ask --capabilities"] = ask_capabilities_effect
EFFECT["ask --add-dir"] = ask_add_dir_effect
EFFECT["ask --class"] = ask_class_effect
EFFECT["ask --usage-phase"] = ask_usage_phase_effect
EFFECT.update({f"ask {option}": (lambda e, option=option: ask_expect_paths_effect(e, option))
               for option in ("--expect-paths", "--expect-glob")})
EFFECT.update({f"ask {option}": (lambda e, option=option: ask_compact_effect(e, option))
               for option in ("--quiet", "--response-out", "--verbose")})
EFFECT["ask --probe-quota"] = ask_probe_quota_effect
EFFECT["ask --allow-heavy"] = ask_allow_heavy_effect
EFFECT["ask --downstream-of"] = ask_downstream_effect
EFFECT.update({f"batch run {option}": (lambda e, option=option: batch_to_effect(e, option))
               for option in ("--prompt-file", "--to", "--class", "--timeout-seconds", "--silence-timeout-seconds")})
EFFECT["diag health --peer"] = diag_health_peer_effect
EFFECT["profile stats --class"] = profile_stats_class_effect
EFFECT["profile stats --since"] = profile_stats_since_effect
EFFECT["diag permissions --json"] = permissions_json
EFFECT["explain --since"] = explain_since_effect
EFFECT["ask --final-only"] = ask_final_only_effect
EFFECT["ask --receipt-only"] = ask_receipt_only_effect
EFFECT["ask --role-file"] = ask_role_file_effect
EFFECT["batch run --receipt-only"] = batch_receipt_only_effect
EFFECT["batch run --chain"] = batch_chain_effect
EFFECT["diag --json"] = diag_json
EFFECT["diag --plan"] = diag_plan
EFFECT["diag --monitor"] = diag_monitor_effect
EFFECT["diag --all"] = diag_all_effect
EFFECT["diag --tier"] = diag_tier_effect
for _option in ("--instructions", "--workspace", "--cc-account", "--cx-account"):
    EFFECT[f"diag {_option}"] = lambda e, option=_option: diag_instruction_effect(e, option)
EFFECT["diag --pick"] = diag_pick_effect
EFFECT["diag --by"] = diag_value_effect
EFFECT["diag --min-score"] = diag_value_effect
EFFECT["diag --brief"] = diag_brief_effect
EFFECT.update({f"{command} {option}": (lambda e, command=command: pace_ceiling_effect(e, command))
               for command in ("diag", "monitor") for option in ("--max-pace-pp", "--pace-until")})
EFFECT.update({f"diag {option}": (lambda e, option=option: diag_plan_filter_effect(e, option))
               for option in ("--peer", "--observation-db", "--class")})
EFFECT["diag quota --max-age-seconds"] = diag_quota_age_effect
EFFECT["diag readiness --json"] = readiness_json
EFFECT["diag running --json"] = running_json
EFFECT.update({f"observation refresh {option}": (lambda e, option=option: refresh_effect(e, option))
               for option in ("--peers", "--system-dir", "--timeout-seconds")})
EFFECT.update({f"monitor {option}": (lambda e, option=option: monitor_effect(e, option))
               for option in ("--interval-seconds", "--cycles", "--peers", "--system-dir", "--timeout-seconds", "--json", "--allow-agy-token-use", "--view")})
EFFECT.update({"monitor --snapshot": lambda e: monitor_management_effect(e, ["monitor", "--snapshot", "--group", "usage", "--json"], needs_bridge=True),
               "monitor --no-probe": monitor_no_probe_effect,
               "monitor --group": lambda e: monitor_management_effect(e, ["monitor", "--snapshot", "--group", "usage", "--json"], needs_bridge=True),
               "monitor --expand": lambda e: monitor_management_effect(e, ["monitor", "--snapshot", "--expand", "--group", "usage", "--view", "plain"], needs_bridge=True),
               "monitor --compact": lambda e: monitor_display_effect(e, "--compact"),
               "monitor repair --chunk-size": lambda e: monitor_management_effect(e, ["monitor", "repair", "--chunk-size", "1", "--json"], needs_bridge=True),
               "monitor repair --json": lambda e: monitor_management_effect(e, ["monitor", "repair", "--json"], needs_bridge=True)})
EFFECT.update({f"monitor {option}": (lambda e, option=option: monitor_session_cursor_effect(e, option))
               for option in ("--session-after", "--session-before")})
def monitor_efficiency_effect(e):
    from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    harness = BridgeHarness(e.tmp / "efficiency")
    bseed(harness)
    harness.delivery_cycle("b", "s", _ProviderTelemetryRuntime())
    db = str(harness.db_path)
    code, text, _ = e.run(db, "monitor", "--snapshot", "--expand", "--group", "context", "--view", "plain")
    assert code == 0
    ref = next(word for word in text.split() if word.startswith("peer_session-"))
    assert e.j(db, "monitor", "inspect-efficiency", ref)["actor"]["ref"] == ref
    assert e.j(db, "monitor", "inspect-efficiency", ref[:-1] + "g", code=1)["reason"] == "invalid_ref"
    assert e.run(db, "monitor", "inspect-efficiency", ref)[1].startswith(ref)


EFFECT["monitor inspect-efficiency --json"] = monitor_efficiency_effect
EFFECT["monitor inspect-efficiency actor_ref"] = monitor_efficiency_effect

EFFECT.update({f"profile {command} {option}": (lambda e, command=command, option=option: profile_effect(e, command, option))
               for command in ("list", "show") for option in WORKSPACE_OPTIONS})
EFFECT["profile show profile"] = lambda e: profile_effect(e, "show", "profile")


def profile_store_workspace_effect(e, command, option):
    workspace = e.tmp / f"profiles-{command}"
    workspace.mkdir(exist_ok=True)
    flags = ["--offline"] if command == "check" else []
    result = e.j(e.fresh(), "profile", command, option, str(workspace), *flags)
    assert result["workspace"] == str(workspace)


def profile_check_offline_effect(e):
    db = e.tmp / "unused-profile.db"
    argv = ("profile", "check", "--workspace", str(e.tmp))
    with patch.dict(os.environ, {"PEERHUB_CONFIG_HOME": str(e.tmp)}), \
            patch("peerhub.extensions.profile_stats._installed_catalog", return_value=({}, "test unavailable")) as catalog, \
            patch("peerhub.extensions.profile_stats._installed_version", return_value=(None, "test unavailable")) as version:
        online = e.j(db, *argv)
        assert catalog.called and version.called
        catalog.reset_mock()
        version.reset_mock()
        offline = e.j(db, *argv, "--offline")
        catalog.assert_not_called()
        version.assert_not_called()
    for key in ("catalog_failures", "version_failures"):
        assert set(online[key].values()) == {"test unavailable"}
        assert offline[key] == dict.fromkeys(online[key], "offline")


def running_option_effect(e, option):
    value = {"--peer": "cx", "--limit": "5"}[option]
    result = e.j(e.fresh(), "diag", "running", option, value, "--json")
    assert result[option[2:]] == (value if option == "--peer" else int(value)) and result["rows"] == []


EFFECT.update({f"profile {command} {option}": (lambda e, command=command, option=option: profile_store_workspace_effect(e, command, option))
               for command in ("stats", "check") for option in WORKSPACE_OPTIONS})
EFFECT["profile check --offline"] = profile_check_offline_effect
EFFECT.update({"diag running --peer": lambda e: running_option_effect(e, "--peer"),
               "diag running --limit": lambda e: running_option_effect(e, "--limit")})
EFFECT.update({f"session list {option}": (lambda e, option=option: session_inspection_effect(e, "list", option))
               for option in ("--stream", "--peer", "--limit", "--cursor")})
EFFECT.update({"session show handle": lambda e: session_inspection_effect(e, "show", "handle")})

def monitor_open_effect(e, *, as_json=False):
    from peerhub.core.store import CoreStore

    db = e.fresh()
    record = CoreStore(db).append_record(stream_id="s", author_peer_id="a", kind="prompt", body="inspect me",
                                         created_at="2026-11-27T00:00:00Z", idempotency_key="inspect")
    code, output, _ = e.run(db, "monitor", "open", record.record_id.removeprefix("rec-"), *(["--json"] if as_json else []))
    assert code == 0
    assert (json.loads(output)["prompt"] if as_json else json.loads(output)) == "inspect me"


EFFECT["monitor open id"] = monitor_open_effect
EFFECT["monitor open --json"] = lambda e: monitor_open_effect(e, as_json=True)
