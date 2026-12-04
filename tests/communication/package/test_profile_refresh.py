"""R-profile-overlay-apply: planned effective changes and guarded overlay writes."""
import copy
import hashlib
import json
import re
import tomllib
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions import profile_stats
from peerhub.extensions.adapters import profiles
from tools import profile_refresh
from tools.profile_evidence import PROBE_VERSION, digest, read_json


WORKSPACE = Path(__file__).resolve().parent


@pytest.fixture
def example(monkeypatch):
    """Use fake inputs and commits, with the real TOML decoder and profile resolver."""
    root = WORKSPACE
    paths = {"global": root / "global-models.toml", "workspace": root / "workspace-models.toml"}
    files = {paths["global"]: b'[dispatch]\nexclude_peers=["ag"]\n[profiles."cc.standard"]\nsuggest=false\n'}
    monkeypatch.setattr(profile_refresh, "profile_config_paths", lambda _: list(paths.items()))

    def snapshot(path):
        if path not in files:
            return None, {}
        return hashlib.sha256(files[path]).hexdigest(), tomllib.loads(files[path].decode())

    def write(path, raw, *, before_replace=None):
        if before_replace:
            before_replace()
        files[path] = raw

    monkeypatch.setattr(profile_refresh, "_snapshot", snapshot)
    monkeypatch.setattr(profile_refresh, "atomic_write", write)
    return paths, files


def _plan(scope, edits):
    approval = {**profile_refresh._compute(WORKSPACE, scope, edits), "created_at": "2026-12-03T00:00:00+00:00"}
    return {"schema_version": 1, "revision": digest(approval), "approval": approval}


def _checks(status="OK", failures=None):
    return {"status": status, "installed_versions": {"cx": "9.1.0"}, "catalog_failures": failures or {},
            "version_failures": {}, "missing_models": {}, "unsupported_efforts": {},
            "unknown_efforts": [], "invalid_fallbacks": {}, "fallback_warnings": {}}


def _fake_probes(monkeypatch, *, outcome="pass"):
    recorded = []
    monkeypatch.setattr(profile_refresh, "check_profiles", lambda *args, **kwargs: _checks())
    monkeypatch.setattr(profile_refresh, "real_command", lambda *args: ["test-cli"])
    monkeypatch.setattr(profile_refresh, "executable_fingerprint", lambda *args: "identity")

    def probe(peer, profile, model, effort, *, workspace):
        assert workspace == WORKSPACE
        return {
            "probe_version": PROBE_VERSION, "peer": peer, "profile": profile,
            "requested": {"model": model, "effort": effort}, "observed": {"model": model, "effort": effort},
            "cli": {"version": "9.1.0", "identity": "identity"}, "started_at": "2026-12-03T00:01:00+00:00",
            "outcome": outcome, "provider_cause": "429" if outcome == "pending-quota" else None,
        }

    monkeypatch.setattr(profile_refresh, "probe", probe)

    def record(_, row):
        identifier = digest(row)
        recorded.append({**row, "digest": identifier})
        return identifier

    monkeypatch.setattr(profile_refresh, "record_attempt", record)
    monkeypatch.setattr(profile_refresh, "read_evidence", lambda _: {"attempts": recorded})
    return recorded


def test_plan_includes_aliases_and_workspace_shadow(example):
    paths, files = example
    files[paths["workspace"]] = b'[profiles."cx.effort"]\nmodel="workspace-example"\n'
    plan = _plan("global", {"cx.effort": {"model": "proposed-example"}})
    approval = plan["approval"]
    assert approval["shadowed"] == {"cx.effort": ["model"]}
    assert approval["effective"]["cx.effort"]["after"]["fields"]["model"] == {
        "value": "workspace-example", "source": "workspace",
    }
    with pytest.raises(ValueError, match="shadows"):
        profile_refresh._verify(plan, Path("unused.json"))
    files[paths["workspace"]] += b'reasoning_effort="low"\n'
    alias_plan = _plan("global", {"cx.deepthink": {"effort_override": "xhigh"}})
    assert alias_plan["approval"]["shadowed"] == {"cx.deepthink": ["effort_override"]}
    plan = _plan("workspace", {"cx.effort": {"model": "proposed-example"}})
    affected = plan["approval"]["effective"]
    assert set(affected) == {"cx.effort", "cx.deepthink"}
    assert affected["cx.effort"]["before"]["fields"]["model"]["value"] == "workspace-example"
    assert affected["cx.deepthink"]["after"]["fields"]["model"]["value"] == "proposed-example"
    assert affected["cx.effort"]["before"]["card"] is None
    moved = _plan("workspace", {"cx.deepthink": {"alias_of": "cx.standard"}})
    row = moved["approval"]["effective"]["cx.deepthink"]
    assert row["after"]["fields"]["alias_of"] == {"value": "cx.standard", "source": "workspace"}
    assert row["before"]["fields"]["alias_of"]["value"] != row["after"]["fields"]["alias_of"]["value"]


def test_repeat_global_assignment_still_reports_workspace_shadow(example):
    paths, files = example
    files[paths["global"]] += b'[profiles."cx.effort"]\nmodel="global-example"\n'
    files[paths["workspace"]] = b'[profiles."cx.effort"]\nmodel="workspace-example"\n'
    plan = _plan("global", {"cx.effort": {"model": "global-example"}})
    assert plan["approval"]["previous"]["cx.effort"]["model"] == "global-example"
    assert plan["approval"]["shadowed"] == {"cx.effort": ["model"]}
    with pytest.raises(ValueError, match="shadows"):
        profile_refresh._verify(plan, Path("unused.json"))


def test_verify_holds_partial_catalog_with_successful_exit(example, monkeypatch):
    plan = _plan("global", {"cx.effort": {"model": "example"}})
    monkeypatch.setattr(profile_refresh, "check_profiles", lambda *args, **kwargs: _checks("PARTIAL", {"cx": "no model rows"}))
    monkeypatch.setattr(profile_refresh, "probe", lambda *args, **kwargs: pytest.fail("do not spend quota on a partial catalog"))
    with pytest.raises(ValueError, match="PARTIAL.*no model rows"):
        profile_refresh._verify(plan, Path("unused.json"))


def test_quota_pending_keeps_existing_overlay(example, monkeypatch):
    paths, files = example
    previous = files[paths["global"]]
    plan = _plan("global", {"cx.effort": {"model": "example"}})
    recorded = _fake_probes(monkeypatch, outcome="pending-quota")
    with pytest.raises(ValueError, match="pending-quota"):
        profile_refresh._verify(plan, Path("unused.json"))
    assert len(recorded) == 2
    assert files[paths["global"]] == previous
    with pytest.raises(ValueError, match="run verify"):
        profile_refresh._apply(plan, Path("unused.json"))


def test_apply_checks_concurrent_edit_and_rollback_restores_only_owned_fields(example, monkeypatch):
    paths, files = example
    path = paths["global"]
    evidence = Path("unused.json")
    plan = _plan("global", {"cx.effort": {"model": "new-example", "reasoning_effort": "low"}})
    recorded = _fake_probes(monkeypatch)
    plan["verified"] = profile_refresh._verify(plan, evidence)
    assert len(recorded) == 1  # Target and alias resolve to the same requested model and effort.
    assert profile_refresh._rollback(plan, dry_run=True)["cx.effort"]["before"]["fields"]["model"]["value"] == "new-example"

    old = files[path]
    real_write = profile_refresh.atomic_write

    def concurrent_write(path, raw, *, before_replace=None):
        files[path] += b"\n# concurrent manual edit\n"
        real_write(path, raw, before_replace=before_replace)

    monkeypatch.setattr(profile_refresh, "atomic_write", concurrent_write)
    with pytest.raises(ValueError, match="changed since plan"):
        profile_refresh._apply(plan, evidence)
    assert files[path].endswith(b"# concurrent manual edit\n")
    files[path] = old
    monkeypatch.setattr(profile_refresh, "atomic_write", real_write)
    profile_refresh._apply(plan, evidence)
    applied = tomllib.loads(files[path].decode())
    assert applied["dispatch"] == {"exclude_peers": ["ag"]}
    assert applied["profiles"]["cc.standard"] == {"suggest": False}
    assert applied["profiles"]["cx.effort"]["model"] == "new-example"

    conflicting = copy.deepcopy(applied)
    conflicting["profiles"]["cx.effort"]["model"] = "user-model"
    files[path] = profile_refresh._toml_bytes(conflicting)
    with pytest.raises(ValueError, match="rollback conflict"):
        profile_refresh._rollback(plan, dry_run=False)
    assert tomllib.loads(files[path].decode()) == conflicting

    applied["profiles"]["cx.effort"]["suggest"] = False
    applied["stream_budget"] = {"resumed_turns": 22}
    files[path] = profile_refresh._toml_bytes(applied)
    profile_refresh._rollback(plan, dry_run=False)
    restored = tomllib.loads(files[path].decode())
    assert restored == {"dispatch": {"exclude_peers": ["ag"]}, "stream_budget": {"resumed_turns": 22},
                        "profiles": {"cc.standard": {"suggest": False}, "cx.effort": {"suggest": False}}}


@pytest.mark.parametrize("dry_run", [False, True])
def test_rollback_rejects_revised_plan_with_original_receipts(example, monkeypatch, dry_run):
    paths, files = example
    path = paths["global"]
    evidence = Path("unused.json")
    plan = _plan("global", {"cx.effort": {"model": "new-example", "reasoning_effort": "low"}})
    _fake_probes(monkeypatch)
    plan["verified"] = profile_refresh._verify(plan, evidence)
    profile_refresh._apply(plan, evidence)
    applied = files[path]

    plan["approval"]["previous"]["cx.effort"]["model"] = "altered-example"
    plan["revision"] = digest(plan["approval"])
    with pytest.raises(ValueError, match="rollback conflict"):
        profile_refresh._rollback(plan, dry_run=dry_run)
    assert files[path] == applied


def test_profile_check_keeps_packaged_drift_visible_after_local_verification(monkeypatch, capsys):
    from peerhub.extensions.adapters.common import CliVersion

    workspace = WORKSPACE
    raw = profiles.packaged_profile_layer()
    rows = [row for row in profiles.list_profiles_from_layers([("packaged", raw)], include_meta=True, include_pool_source=True)
            if row["profile"].startswith("cx.")]
    registry = profiles.model_pools_from_layers([("packaged", raw)])
    version = "9.1.0"
    identity = "local-identity"
    installed = {"cx": version}
    candidates = {row["profile"]: [{"revision": "approval-123456789", "binding": profiles.profile_binding_digest(row, registry),
                                    "attempt": "probe-digest", "version": version, "identity": identity}]
                  for row in rows}
    monkeypatch.setattr(profiles, "list_profiles", lambda *args, **kwargs: rows)
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *args, **kwargs: [])
    monkeypatch.setattr(profile_stats, "packaged_defaults_meta", lambda: {**profiles.packaged_defaults_meta(), "observed_versions": {"cx": raw["observed_versions"]["cx"]}})
    monkeypatch.setattr(profile_stats, "known_model_pools", lambda _: registry)
    monkeypatch.setattr(profile_stats, "local_profile_verifications", lambda _: candidates)
    monkeypatch.setattr(profile_stats, "real_command", lambda *args: ["cx"])
    monkeypatch.setattr(profile_stats, "executable_fingerprint", lambda *args: identity)
    monkeypatch.setattr(profile_stats, "read_cached_cli_version", lambda *args: None)
    monkeypatch.setattr(profile_stats, "cached_cli_version", lambda command, *a, **kw: CliVersion(installed[command[0]]))
    monkeypatch.setattr(profile_stats, "_installed_catalog", lambda *_: (
        {row["fields"]["model"]["value"]: frozenset({"low", "medium", "high"}) for row in rows}, None))
    command = ["profile", "check", "--workspace", str(workspace)]
    assert main([*command, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PARTIAL" and result["version_drift"]["cx"]["installed"] == version
    assert result["packaged_revision"] == raw["defaults_revision"]
    assert {row["status"] for row in result["local_verifications"].values()} == {"verified"}
    assert result["unverified_version_drift"] == []
    assert main(command) == 0
    text = capsys.readouterr().out
    assert "installed 9.1.0" in text and "local cx." in text and "packaged " + raw["defaults_revision"] in text
    identity = "replacement-with-same-version"
    assert main([*command, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PARTIAL"
    assert set(result["unverified_version_drift"]) == candidates.keys()
    assert {row["status"] for row in result["local_verifications"].values()} == {"executable-changed"}
    assert main(command) == 0
    captured = capsys.readouterr()
    assert "WARN: cx: version_drift" in captured.out and captured.err == ""


def test_prune_only_offers_still_owned_promoted_values(example, monkeypatch):
    paths, files = example
    plan = _plan("global", {"cx.deepthink": {"effort_override": "low", "measurement": "unmeasured"}})
    evidence = Path("unused.json")
    _fake_probes(monkeypatch)
    plan["verified"] = profile_refresh._verify(plan, evidence)
    profile_refresh._apply(plan, evidence)
    with pytest.raises(ValueError, match="no still-owned"):
        profile_refresh._prunable(WORKSPACE, "global", plan)
    packaged = profiles.packaged_profile_layer()
    packaged["profiles"]["cx.deepthink"].update({"effort_override": "low", "measurement": "unmeasured"})
    monkeypatch.setattr(profile_refresh, "packaged_profile_layer", lambda: packaged)
    overlay = tomllib.loads(files[paths["global"]].decode())
    overlay["profiles"]["cx.deepthink"]["measurement"] = "measured"
    files[paths["global"]] = profile_refresh._toml_bytes(overlay)
    assert profile_refresh._prunable(WORKSPACE, "global", plan) == {"cx.deepthink": {"effort_override": None}}


def test_workspace_refresh_requires_selecting_the_inherited_overlay_root(tmp_path, capsys):
    overlay = tmp_path / ".peerhub" / "config" / "models.toml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("[profiles]\n", encoding="utf-8")
    nested = tmp_path / "src"
    nested.mkdir()
    proposal = tmp_path / "proposed.toml"
    proposal.write_text('[profiles."cx.standard"]\nmodel="example"\n', encoding="utf-8")
    plan = tmp_path / "plan.json"

    args = ["plan", str(proposal), str(plan), "--workspace"]
    assert profile_refresh.main([*args, str(nested)]) == 1
    assert str(overlay) in capsys.readouterr().err
    assert not plan.exists()
    assert profile_refresh.main([*args, str(tmp_path)]) == 0
    assert read_json(plan)["approval"]["paths"]["workspace"] == str(overlay)


def test_apply_and_rollback_dry_run_do_not_write_overlay(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    proposal = tmp_path / "proposed.toml"
    plan_path = tmp_path / "plan.json"
    evidence = tmp_path / "probes.json"
    overlay = tmp_path / ".peerhub" / "config" / "models.toml"
    proposal.write_text('[profiles."cx.effort"]\nmodel="new-example"\n', encoding="utf-8")
    assert profile_refresh.main(["plan", str(proposal), str(plan_path), "--workspace", str(tmp_path)]) == 0
    assert read_json(plan_path)["approval"]["scope"] == "workspace"
    capsys.readouterr()
    for action in ("apply", "rollback"):
        assert profile_refresh.main([action, str(plan_path), "--dry-run"]) == 0
        diff = json.loads(capsys.readouterr().out)["effective"]["cx.effort"]
        assert diff["after" if action == "apply" else "before"]["fields"]["model"]["value"] == "new-example"
    assert not overlay.exists() and not evidence.exists()


def test_shadowed_noop_names_workspace_file(example):
    paths, files = example
    files[paths["global"]] += b'[profiles."cx.effort"]\nmodel="global-example"\n'
    files[paths["workspace"]] = b'[profiles."cx.effort"]\nmodel="workspace-example"\n'
    plan = _plan("global", {"cx.effort": {"model": "global-example"}})
    with pytest.raises(ValueError, match=re.escape(str(paths["workspace"]))):
        profile_refresh._verify(plan, Path("unused.json"))


def test_null_verified_rollback_is_conflict(example, monkeypatch):
    paths, files = example
    path = paths["global"]
    plan = _plan("global", {"cx.effort": {"model": "new-example"}})
    _fake_probes(monkeypatch)
    plan["verified"] = profile_refresh._verify(plan, Path("unused.json"))
    profile_refresh._apply(plan, Path("unused.json"))
    before = files[path]
    plan["verified"] = None
    with pytest.raises(ValueError, match="rollback conflict"):
        profile_refresh._rollback(plan, dry_run=False)
    assert files[path] == before
