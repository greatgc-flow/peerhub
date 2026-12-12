import argparse
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from peerhub.extensions import diag_quota, quota_refusal
from peerhub.extensions.diag import DiagnosticReport, Section
from peerhub.extensions import quota_capture
from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_probes import agy, claude, common
from tools import live_gate, quota_report as utilization

NOW = datetime(2026, 12, 6, tzinfo=UTC)
SCOPE = "fixture-account"


def capture(*, source_age=0, capture_age=0, scope=SCOPE, complete=True):
    return {
        "source": "agy_cli_usage",
        "observed_at": (NOW - timedelta(seconds=source_age)).isoformat(),
        "captured_at": (NOW - timedelta(seconds=capture_age)).isoformat(),
        "state": "MEASURED",
        "account_scope": scope,
        "capture_complete": complete,
        "remaining_fraction": 0.0,
        "resets_at": NOW.timestamp() + 600,
    }


@pytest.mark.parametrize(("changes", "state", "reason"), [
    ({"source_age": 61}, "unknown", "source_stale"),
    ({"source_age": 60}, "blocked", None),
    ({"source_age": -2}, "blocked", None),
    ({"source_age": -3}, "unknown", "source_future"),
    ({"source_age": -86400}, "unknown", "source_future"),
    ({"capture_age": 61}, "unknown", "capture_stale"),
    ({"capture_age": -1}, "unknown", "capture_future"),
    ({"complete": False}, "unknown", "incomplete_capture"),
    ({"scope": "fixture-foreign"}, "unknown", "scope_mismatch"),
    ({"scope": None}, "unknown", "scope_unverified"),
])
def test_bound_verdict(changes, state, reason):
    verdict = getattr(diag_quota, "quota_verdict", None)
    assert callable(verdict), "zero must be evaluated with bound scope and both timestamps"
    assert verdict(capture(**changes), account_scope=SCOPE, now=NOW, max_age_s=60) == (state, reason)


@pytest.mark.parametrize(("account_scope", "evidence", "blocked"), [
    (None, {}, True),
    (None, {"account_scope": SCOPE, "capture_complete": True}, True),
    (None, {"quota_capture_id": "legacy-probe"}, True),
    (SCOPE, {}, False),
    (SCOPE, {"account_scope": SCOPE, "capture_complete": True}, True),
    (SCOPE, {"account_scope": "foreign", "capture_complete": True}, False),
    (SCOPE, {"account_scope": SCOPE, "capture_complete": False}, False),
    (None, {"account_scope": "foreign", "capture_complete": True}, True),
    (None, {"account_scope": SCOPE, "capture_complete": False}, True),
])
@pytest.mark.parametrize("source_age", [0, 301])
def test_dispatch_gate(monkeypatch, account_scope, evidence, blocked, source_age):
    row = capture(source_age=source_age, capture_age=source_age)
    blocked = blocked and source_age == 0
    observation = {
        **row,
        "kind": "quota",
        "subject_ref": "ag",
        "resource_pool_ref": "quota:ag:3P-7D",
        "state": "STALE" if source_age else "MEASURED",
        "stored_state": "MEASURED",
        "payload": {"remaining_fraction": 0, "resets_at": row["resets_at"], **evidence},
    }
    report = DiagnosticReport(
        "OK", NOW.timestamp(), {},
        {"observations": Section("observations", "OK", {"items": [observation]})},
    )
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr(Path, "is_file", lambda _: True)
    starts = []
    try:
        kwargs = {} if account_scope is None else {"account_scope": account_scope}
        quota_refusal.refuse_blocked_pool("unused.db", "ag", ["3P-7D"], **kwargs)
        starts.append("provider")
        rc, code = 0, None
    except quota_refusal.QuotaBlockedError as exc:
        rc, code = 2, exc.code
    assert (rc, code, len(starts)) == ((2, "quota_blocked", 0) if blocked else (0, None, 1))


def _probe(monkeypatch, provider, *, rc=0, malformed=False):
    monkeypatch.setattr(common, "launch_command", lambda *a: ["fake"])
    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    if provider == "claude":
        text = "Current week (all models): 100% used resets 12:00pm"
        if malformed:
            text += "\nCurrent session:\n100% used"
        monkeypatch.setattr(claude, "_parse_claude_usage_reset", lambda *a, **kw: NOW + timedelta(hours=1))
        proc = SimpleNamespace(returncode=rc, communicate=lambda **kw: (text, ""))
        monkeypatch.setattr(common, "spawn_probe", lambda *a, **kw: proc)
        monkeypatch.setattr(common, "finish_probe", lambda *a, **kw: None)
        return claude.poll_claude_usage(quota_capture._Ids(), "cc", "default", clock=NOW.timestamp)

    buckets = [{"id": "gemini-weekly", "remaining_fraction": 0,
                "reset_time": (NOW + timedelta(hours=1)).isoformat()}]
    if malformed:
        buckets.append({"id": "gemini-5h", "remaining_fraction": 0})
    text = json.dumps({"status": "SUCCESS", "usage": {"total_tokens": 0}, "num_turns": 0,
                       "command": {"name": "usage", "data": {"groups": [{"name": "Gemini Models", "buckets": buckets}]}}})
    monkeypatch.setattr(agy, "_agy_cwd_refusal", lambda cwd: None)
    monkeypatch.setattr(common, "run_text_probe", lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, text, ""))
    return agy.poll_agy_usage(quota_capture._Ids(), "ag", "default", clock=NOW.timestamp)


def _project_probe(monkeypatch, provider, **kwargs):
    rows = _probe(monkeypatch, provider, **kwargs)
    kind = "cc" if provider == "claude" else "ag"
    store = Mock()
    store.read_tx.side_effect = OSError
    store.write_tx.return_value = nullcontext()
    report = quota_capture._commit_quota(store, [(kind, kind, rows)], {}, {}, busy=False, cancellation=None,
                                         account_scopes={kind: SCOPE})
    return report["observations"]


@pytest.mark.parametrize("provider", ["claude", "agy"])
def test_incomplete_probe(monkeypatch, provider):
    rows = _project_probe(monkeypatch, provider, rc=1)
    assert rows and all(row["payload"]["capture_complete"] is False for row in rows)


@pytest.mark.parametrize("provider", ["claude", "agy"])
def test_malformed_report(monkeypatch, provider):
    rows = _project_probe(monkeypatch, provider, malformed=True)
    zero = next(row for row in rows if row["payload"].get("remaining_fraction") == 0)
    assert zero["payload"]["capture_complete"] is False
    assert diag_quota.quota_verdict(diag_quota.quota_capture_row(zero), account_scope=SCOPE,
                                   now=NOW, max_age_s=60) == ("unknown", "incomplete_capture")


def test_measured_zero_without_extras_is_persisted():
    value = SimpleNamespace(quota_pool_scope="X-7D", remaining_fraction=0, window_started_at=NOW.timestamp() - 60,
                            resets_at=NOW.timestamp() + 600)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, source_tag="fixture", evidence_ref="probe:test",
                               observed_at=NOW.timestamp(), captured_at=NOW.timestamp())
    store = Mock()
    store.read_tx.side_effect = OSError
    rows = [SimpleNamespace(evidence=evidence)]
    quota_capture._commit_quota(store, [("cx", "cx", rows)], {}, {}, busy=False, cancellation=None)
    persisted = store.persist.call_args.args[0]
    assert persisted.state == EvidenceState.MEASURED
    assert persisted.payload["remaining_fraction"] == 0
    assert persisted.payload["capture_complete"] is False


@pytest.mark.parametrize("source", ["legacy", "provider_refusal"])
def test_diag_leaves_unbound_zero_without_scoped_suffix(monkeypatch, source):
    row = capture()
    row.update(kind="quota", subject_ref="ag", resource_pool_ref="quota:ag:G-7D", source=source, age_seconds=0,
               payload={"remaining_fraction": 0, "resets_at": row["resets_at"]})
    report = DiagnosticReport("OK", NOW.timestamp(), {},
                              {"observations": Section("observations", "OK", {"items": [row]})})
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    quota = diag_quota.quota_report(__file__, peer="ag", read_at=NOW.timestamp())
    assert quota["pools"][0]["items"][0]["capture_complete"] is None
    assert "quota=unknown" not in diag_quota.format_quota_table(quota)


def test_different_claude_root(monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "fixture-root-b")
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", "fixture-root-a")
    captured = quota_capture._probe_account_scope("cc")
    assert captured == diag_quota.runtime_quota_scope("cc", config_root="fixture-root-a")
    scope = diag_quota.runtime_quota_scope("cc")
    assert captured != scope
    assert diag_quota.quota_verdict(capture(scope=captured), account_scope=scope,
                                   now=NOW, max_age_s=60) == ("unknown", "scope_mismatch")


@pytest.fixture
def ask_entry(tmp_path, monkeypatch):
    from peerhub.cli.app import main
    from peerhub.core.models import Peer
    from peerhub.core.store import CoreStore
    from peerhub.extensions import ask
    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget

    db = tmp_path / "core.db"
    CoreStore(db).register_peer(Peer(peer_id="quota-worker", adapter_ref="cc"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "default"))
    override_root = tmp_path / "override"
    real_ask = ask.ask
    starts = Mock()
    monkeypatch.setattr(CliRuntimeTarget, "deliver", starts)

    def run(*, use_override=True, env_extra=None):
        def ask_with_runtime(*args, **kwargs):
            override = CliRuntimeTarget("cc", tmp_path, command=["unused"], writable=True, env_extra=(
                {"CLAUDE_CONFIG_DIR": override_root.name} if env_extra is None else env_extra))
            return real_ask(*args, runtime=override, **kwargs)

        monkeypatch.setattr(ask, "ask", ask_with_runtime if use_override else real_ask)
        # Writable: `deliver` is mocked, so no contained process can prove a read-only ask left the workspace alone.
        return main(["--db", str(db), "ask", "quota-worker", "question", "--fresh", "--json",
                     *(() if use_override else ("--writable",))])

    return db, override_root, run, starts


def test_confirmed_zero_through_ask_entry(ask_entry, monkeypatch, capsys):
    db, override_root, run, starts = ask_entry
    scope = diag_quota.runtime_quota_scope("cc", config_root=override_root)
    _persist_ask_zero(db, scope)
    gate = quota_refusal.refuse_blocked_pool

    def checked_gate(path, peer, pools, **kwargs):
        assert peer == "cc"
        assert pools == ["C-7D", "C-5H"]
        assert kwargs == {"account_scope": scope}
        gate(path, peer, pools, **kwargs)

    monkeypatch.setattr(quota_refusal, "refuse_blocked_pool", checked_gate)
    assert run() == 2
    assert "quota_blocked" in capsys.readouterr().err
    starts.assert_not_called()


def test_override_refusal_not_recorded(ask_entry, capsys):
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.runtime_contract import reply_evidence

    db, _, run, starts = ask_entry
    ObservationStore(str(db))
    starts.side_effect = [
        [("started", "override-execution"),
         ("refusal", {"outcome": "NOT_EXECUTED", "reason": "quota_exhausted",
                      "reset_time": "10m", "termination_confirmed": True})],
        [("started", "default-execution"),
         ("terminal", {"response": "ok", **reply_evidence(terminal=True, answer_loss=False)})],
    ]

    assert run() != 0
    assert json.loads(capsys.readouterr().out)["reason"] == "quota_exhausted"
    starts.assert_called_once()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM observations WHERE source=?",
                            (quota_refusal.REFUSAL_SOURCE,)).fetchone() == (0,)
    starts.reset_mock()
    assert run(use_override=False) == 0
    starts.assert_called_once()


def test_unresolved_scope_through_ask_entry(ask_entry, monkeypatch, capsys):
    db, _, run, starts = ask_entry
    _persist_ask_zero(db, SCOPE)
    monkeypatch.setattr(diag_quota, "runtime_quota_scope", Mock(return_value=None))
    gate = Mock(wraps=quota_refusal.refuse_blocked_pool)
    monkeypatch.setattr(quota_refusal, "refuse_blocked_pool", gate)

    assert run() == 2
    gate.assert_called_once_with(db, "cc", ["C-7D", "C-5H"])
    assert "quota_blocked" in capsys.readouterr().err
    starts.assert_not_called()


def test_runtime_without_launch_context_omits_quota_scope(ask_entry, monkeypatch, capsys):
    from peerhub.extensions import ask

    db, _, run, starts = ask_entry
    target = Mock(spec=["runtime_kind", "binding", "fingerprint", "quota_pools"])
    target.runtime_kind = "cc"
    target.binding.return_value = {}
    target.fingerprint.return_value = "fixture"
    target.quota_pools.return_value = ["quota:cc:C-7D", "quota:cc:C-5H"]
    monkeypatch.setattr(ask, "CliRuntimeTarget", lambda *args, **kwargs: target)
    _persist_ask_zero(db, SCOPE)
    gate = Mock(wraps=quota_refusal.refuse_blocked_pool)
    monkeypatch.setattr(quota_refusal, "refuse_blocked_pool", gate)

    assert run(use_override=False) == 2, capsys.readouterr().err
    gate.assert_called_once_with(db, "cc", ["C-7D", "C-5H"])
    assert "quota_blocked" in capsys.readouterr().err
    starts.assert_not_called()


def test_child_home_through_ask_entry(ask_entry, monkeypatch, capsys):
    from peerhub.extensions.runtime_contract import reply_evidence

    db, override_root, run, starts = ask_entry
    home_var = "USERPROFILE" if os.name == "nt" else "HOME"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    monkeypatch.setenv(home_var, str(db.parent / "parent"))
    _persist_ask_zero(db, diag_quota.runtime_quota_scope("cc"))
    starts.return_value = [
        ("started", "child-execution"),
        ("terminal", {"response": "ok", **reply_evidence(terminal=True, answer_loss=False)}),
    ]

    assert run(env_extra={home_var: str(override_root)}) == 0, capsys.readouterr().err
    starts.assert_called_once()


@pytest.mark.parametrize("config_root", ["~dir/settings", "~user/settings"])
@pytest.mark.parametrize("workspace", [Path("fixture-workspace"), Path(".")])
def test_tilde_prefixed_config_root_is_workspace_relative(config_root, workspace):
    expected = diag_quota.runtime_quota_scope("cc", config_root=Path.cwd() / workspace / config_root)
    assert expected is not None
    assert quota_refusal.resolve_ask_quota_scope(
        "cc", env={"CLAUDE_CONFIG_DIR": config_root}, workspace=workspace,
    ) == expected


@pytest.mark.parametrize(("os_name", "home_var"), [("posix", "HOME"), ("nt", "USERPROFILE")])
def test_relative_child_home_leaves_scope_unresolved(monkeypatch, os_name, home_var):
    monkeypatch.setattr(diag_quota, "os", SimpleNamespace(name=os_name, path=os.path))
    assert quota_refusal.resolve_ask_quota_scope(
        "cc", env={home_var: "relative-home"}, workspace=Path.cwd(),
    ) is None


@pytest.mark.parametrize("config_root", [None, "fixture-relative", "~fixture-user/.claude"])
def test_child_scope_does_not_resolve_against_parent(monkeypatch, config_root):
    parent_home = Path.cwd() / "fixture-parent-home"
    monkeypatch.setenv("HOME", str(parent_home))
    monkeypatch.setenv("USERPROFILE", str(parent_home))
    expanduser = Path.expanduser

    def expand_named_home(path):
        if path.parts[:1] == ("~fixture-user",):
            return parent_home.joinpath(*path.parts[1:])
        return expanduser(path)

    monkeypatch.setattr(Path, "expanduser", expand_named_home)
    assert diag_quota.runtime_quota_scope("cc", config_root=config_root, env={}) is None


@pytest.mark.parametrize("error", [OSError, RuntimeError, ValueError, TypeError])
def test_quota_scope_omits_config_lookup_errors(error):
    env = Mock()
    env.get.side_effect = error
    assert quota_refusal.resolve_ask_quota_scope("cc", env=env, workspace=Path.cwd()) is None
    assert diag_quota.runtime_quota_scope("cc", env=env) is None


def test_quota_scope_omits_invalid_paths():
    assert quota_refusal.resolve_ask_quota_scope("cc", env={"CLAUDE_CONFIG_DIR": "fixture"}, workspace=42) is None
    assert diag_quota.runtime_quota_scope("cc", env={"CLAUDE_CONFIG_DIR": 42}) is None


@pytest.mark.parametrize("source", ["USERPROFILE", "drive-path", "HOME", "incomplete-drive-path"])
def test_windows_child_home_precedence(monkeypatch, source):
    parent_home = Path.cwd() / "fixture-parent-home"
    child_home = Path.cwd() / "fixture-child-home"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("HOME", str(parent_home))
    monkeypatch.setenv("USERPROFILE", str(parent_home))
    drive = str(child_home.drive or child_home.parent)
    home_path = str(child_home)[len(drive):]
    env = {
        "USERPROFILE": {"userprofile": str(child_home), "HOMEDRIVE": str(parent_home), "HOMEPATH": os.sep,
                        "HOME": str(parent_home)},
        "drive-path": {"homedrive": drive, "homepath": home_path, "HOME": str(parent_home)},
        "HOME": {"home": str(child_home)},
        "incomplete-drive-path": {"HOMEDRIVE": drive, "HOME": str(child_home)},
    }[source]
    parent_scope = diag_quota.runtime_quota_scope("cc", env=None)
    child_scope = diag_quota.runtime_quota_scope("cc", config_root=child_home / ".claude", env={})
    assert parent_scope is not None and child_scope is not None and parent_scope != child_scope
    monkeypatch.setattr(diag_quota, "os", SimpleNamespace(name="nt", path=os.path))
    assert quota_refusal.resolve_ask_quota_scope("cc", env=env, workspace=Path.cwd()) == child_scope


def test_cli_runtime_exposes_read_only_launch_context():
    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget

    workspace = Path.cwd()
    target = CliRuntimeTarget("cc", workspace, command=["unused"], env_extra={"CLAUDE_CONFIG_DIR": "fixture"})
    assert target.workspace == str(workspace)
    assert target.env["CLAUDE_CONFIG_DIR"] == "fixture"
    with pytest.raises(AttributeError):
        target.workspace = "other"
    with pytest.raises(AttributeError):
        target.env = {}
    with pytest.raises(TypeError):
        target.env["CLAUDE_CONFIG_DIR"] = "other"


def test_cli_runtime_env_uses_bound_account_environment(monkeypatch):
    from peerhub.extensions.accounts import AccountRef, AccountSnapshot
    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget, PrespawnError

    workspace = Path.cwd()
    account = AccountRef("fixture-slot")
    parent_root = workspace / "fixture-parent-root"
    bound_root = workspace / "fixture-bound-root"
    target = CliRuntimeTarget("cc", workspace, command=["unused"], account=account,
                              env_extra={"CLAUDE_CONFIG_DIR": str(parent_root)})
    with pytest.raises(PrespawnError):
        _ = target.env
    target.bind_account_env(AccountSnapshot(account.slot_id, "cc", bound_root))
    assert target.env["CLAUDE_CONFIG_DIR"] == str(bound_root)

    # Pin the bound lookup independently of any future changes to the fallback accessor.
    monkeypatch.setattr(CliRuntimeTarget, "_env", property(lambda _: {"CLAUDE_CONFIG_DIR": str(parent_root)}))
    assert target.env["CLAUDE_CONFIG_DIR"] == str(bound_root)
    with pytest.raises(TypeError):
        target.env["CLAUDE_CONFIG_DIR"] = str(parent_root)


def _persist_ask_zero(db, scope):
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import Observation, ResourcePool

    store = ObservationStore(str(db))
    pool = "quota:cc:C-7D"
    now = datetime.now(UTC)
    store.register_resource_pool(ResourcePool(resource_pool_id=pool, provider="cc", kind="QUOTA"))
    store.persist(Observation(
        observation_id="fixture-zero", kind="quota", subject_ref="cc", resource_pool_ref=pool,
        source="claude_cli_usage", state=EvidenceState.MEASURED, observed_at=now.isoformat(),
        captured_at=now.isoformat(),
        payload={"remaining_fraction": 0, "resets_at": now.timestamp() + 600,
                 "account_scope": scope, "capture_complete": True},
    ))


@pytest.mark.parametrize("source_age,expected_rc,expected_starts", [(301, 0, 1), (0, 1, 0)])
def test_g3_deferral_requires_bound_capture(monkeypatch, capsys, source_age, expected_rc, expected_starts):
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    row = capture(source_age=source_age)
    observation = {**row, "kind": "quota", "subject_ref": "ag", "resource_pool_ref": "quota:ag:G-7D", "payload": row}
    report = DiagnosticReport("OK", NOW.timestamp(), {},
                              {"observations": Section("observations", "OK", {"items": [observation]})})
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr(diag_quota, "probe_quota_scope", lambda peer: SCOPE)
    monkeypatch.setattr(live_gate, "datetime", FrozenClock)
    monkeypatch.setattr(live_gate, "select_store", lambda *a, **kw: SimpleNamespace(path=__file__))
    report_file = Mock()
    out = MagicMock(spec=Path)
    out.__truediv__.return_value = report_file
    args = argparse.Namespace(out=out, only="live", peer="ag", yes=True)
    starts = []

    def start(*args, **kwargs):
        report_file.unlink.assert_called_once_with(missing_ok=True)
        starts.append("pytest")
        return 0

    monkeypatch.setattr(live_gate.subprocess, "call", start)
    assert live_gate.run_stages(args) == expected_rc
    assert len(starts) == expected_starts
    report_file.unlink.assert_called_once_with(missing_ok=True)
    assert ("source_stale" if source_age else "confirmed_zero") in capsys.readouterr().err


def test_schema_version_unchanged(tmp_path, monkeypatch):
    from peerhub.core.store import CoreStore

    db = tmp_path / "core.db"
    CoreStore(db)
    rows = _probe(monkeypatch, "claude")
    report = quota_capture.refresh_quota(db, ["cc"], pollers={"cc": lambda **kw: rows},
                                         version_checker=lambda _: None)
    assert report["schema_version"] == "1.0"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
    diag = diag_quota.quota_report(db, peer="cc", pool="quota:cc:C-7D", read_at=NOW.timestamp())
    row = diag["pools"][0]["items"][0]
    assert row["observed_at"] == row["captured_at"]
    assert row["source"] == "claude_cli_usage"
    assert row["capture_complete"] is True
    assert row["account_scope"] == diag_quota.runtime_quota_scope("cc")
    assert row["quota_state"] == "blocked"


def test_quota_report_keeps_accounts_separate():
    reset = NOW.timestamp() + 3600
    samples = [{"pool": "quota:cc:C-7D", "state": "MEASURED", "account_scope": scope, "capture_complete": complete,
                "used_fraction": 1 - left, "remaining_fraction": left, "measured_at": NOW.timestamp(),
                "window_start": reset - 7 * 86400, "resets_at": reset}
               for scope, left, complete in (("account-a", 0, True), ("account-b", .5, True), ("account-c", 0, False))]
    report = utilization.build_report(samples, now=NOW.timestamp())
    assert report["invalid_samples"] == 1
    assert {r["account_scope"]: r["left"] for r in report["open_7d"]} == {"account-a": 0, "account-b": .5}


def test_quota_report_merges_legacy_with_only_one_bound_scope():
    scope = "0123456789abcdef" * 4
    now = NOW.timestamp()
    samples = [{"pool": "quota:cc:C-7D", "state": "MEASURED", "account_scope": account, "used_fraction": .5,
                "remaining_fraction": .5, "measured_at": now - age, "window_start": now - 86400, "resets_at": now + 3600}
               for age, account in enumerate((scope, None, None, None, None))]
    report = utilization.build_report(samples, now=now)
    assert [row["account_scope"] for row in report["open_7d"]] == [scope]
    rendered = utilization.render_markdown(report)
    assert "[01234567]" in rendered and scope not in rendered
    assert utilization.backtest(samples, now=now)["windows"][0]["samples"] == 5


ZERO_WEEK = "Current week (all models): 100% used resets 12:00pm"


def _two_scope_store(tmp_path, monkeypatch, own_age, *, own_text=ZERO_WEEK, foreign_text="garbage"):
    """#816: this account's capture, then another account's newer probe (failed by default), in one store."""
    from peerhub.core.store import CoreStore

    db = tmp_path / "core.db"
    CoreStore(db)
    now = time.time()
    monkeypatch.delenv("PEERHUB_CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(common, "launch_command", lambda *a: ["fake"])
    monkeypatch.setattr(common, "finish_probe", lambda *a, **kw: None)
    monkeypatch.setattr(claude, "_parse_claude_usage_reset",
                        lambda *a, **kw: datetime.fromtimestamp(now + 3600, UTC))
    for root, text, age in (("own", own_text, own_age), ("foreign", foreign_text, 30)):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / root))
        proc = SimpleNamespace(returncode=0, communicate=lambda text=text, **kw: (text, ""))
        monkeypatch.setattr(common, "spawn_probe", lambda *a, proc=proc, **kw: proc)
        rows = claude.poll_claude_usage(quota_capture._Ids(), "cc", "default", clock=lambda age=age: now - age)
        quota_capture.refresh_quota(db, ["cc"], pollers={"cc": lambda rows=rows, **kw: rows}, version_checker=lambda _: None)
    return db, now


def test_foreign_scope_probe_does_not_supersede_this_accounts_capture(tmp_path, monkeypatch):
    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=60)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    scope = diag_quota.runtime_quota_scope("cc")
    report = diag_quota.quota_report(db, peer="cc", read_at=now)
    items = {item["resource_pool_ref"]: item for group in report["pools"] for item in group["items"]}
    assert (items["quota:cc:C-7D"]["quota_state"], items["quota:cc:C-7D"]["quota_reason"]) == ("blocked", None)
    foreign = items[None]
    assert (foreign["state"], foreign["account_match"], foreign["quota_reason"]) == ("ERROR", False, "scope_mismatch")
    with pytest.raises(quota_refusal.QuotaBlockedError):
        quota_refusal.refuse_blocked_pool(db, "cc", ["C-7D"], now=now, account_scope=scope)


def test_foreign_scope_probe_does_not_suppress_this_accounts_refresh(tmp_path, monkeypatch):
    from peerhub.cli import monitor_refresh
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
    from peerhub.extensions.observation_model import QUOTA_MAX_AGE_SECONDS

    db, _ = _two_scope_store(tmp_path, monkeypatch, own_age=QUOTA_MAX_AGE_SECONDS + 120)
    for root, recent in (("own", False), ("foreign", True)):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / root))
        assert diag_quota.has_recent_quota(db, "cc") is recent
        assert ("cc" in monitor_refresh._recent_quota_peers(db, QUOTA_TTL_SECONDS)) is recent


FOREIGN_WEEK = "Current week (all models): 40% used resets 12:00pm"


def _own_items(db, now):
    report = diag_quota.quota_report(db, peer="cc", read_at=now)
    return [item for group in report["pools"] for item in group["items"]]


def test_foreign_measured_rows_do_not_hide_this_accounts_zero(tmp_path, monkeypatch):
    """#823: another account's newer MEASURED pool rows must not hide this account's zero from diag, the ask gate or G3."""
    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=60, foreign_text=FOREIGN_WEEK)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    scope = diag_quota.runtime_quota_scope("cc")
    week = [item for item in _own_items(db, now) if item["resource_pool_ref"] == "quota:cc:C-7D"]
    assert sorted((item["quota_state"], item["quota_reason"], item["account_match"]) for item in week) == [
        ("blocked", None, True), ("unknown", "scope_mismatch", False)]
    with pytest.raises(quota_refusal.QuotaBlockedError):
        quota_refusal.refuse_blocked_pool(db, "cc", ["C-7D"], now=now, account_scope=scope)
    monkeypatch.setattr(live_gate, "select_store", lambda *a, **kw: SimpleNamespace(path=str(db)))
    assert live_gate._selected_peer_deferred("cc") is True
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "foreign"))
    assert live_gate._selected_peer_deferred("cc") is False
    assert not quota_refusal.refuse_blocked_pool(db, "cc", ["C-7D"], now=now,
                                                 account_scope=diag_quota.runtime_quota_scope("cc"))


def test_two_accounts_poolless_errors_do_not_hide_each_other(tmp_path, monkeypatch):
    """#823: each account's failed probe stays visible and recent for that account; neither forces a re-probe of the other."""
    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=60, own_text="garbage")
    errors = [item for item in _own_items(db, now) if item["resource_pool_ref"] is None]
    assert len(errors) == 2 and {item["state"] for item in errors} == {"ERROR"}
    for root in ("own", "foreign"):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / root))
        assert diag_quota.has_recent_quota(db, "cc") is True


def test_quota_report_scope_honors_probe_config_override(tmp_path, monkeypatch):
    """#823: diag compares rows with the scope the probe records, including PEERHUB_CLAUDE_CONFIG_DIR."""
    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=60)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "unrelated"))
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    week = [item for item in _own_items(db, now) if item["resource_pool_ref"] == "quota:cc:C-7D"]
    assert [(item["quota_state"], item["account_match"]) for item in week] == [("blocked", True)]


def test_signed_g3_capture_reads_this_accounts_rows(tmp_path, monkeypatch):
    """#823: the signed G3 quota capture keeps this account's zero beside another account's newer probe."""
    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=60, foreign_text=FOREIGN_WEEK)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    rows = live_gate._g3_quota_rows(db, datetime.fromtimestamp(now, UTC))
    week = [row for row in rows if row["resource_pool_ref"] == "quota:cc:C-7D"]
    assert [(row["state"], row["remaining_fraction"]) for row in week] == [("MEASURED", 0.0)]


def test_another_accounts_zero_does_not_block_this_accounts_plan(tmp_path, monkeypatch):
    """#826: diag --plan, the monitor and dispatch_policy read this account's row; the other account's zero does not gate it."""
    from peerhub.extensions import diag_read_model

    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=60, own_text=FOREIGN_WEEK, foreign_text=ZERO_WEEK)

    def week():
        report = diag_quota.read_quota_snapshot(db, read_at=now)
        plan = [row for _, row, _ in diag_read_model.plan_pools(report) if row["resource_pool_ref"] == "quota:cc:C-7D"]
        rows = [row for row in diag_read_model.dashboard_quota_rows(report) if row.ref == "quota:cc:C-7D"]
        return [(row["left_pct"], row["action"] == "blocked") for row in plan], [row.left_fraction for row in rows]

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    assert week() == ([(60, False)], [0.6])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "foreign"))
    assert week() == ([(0, True)], [0.0])


def test_live_gate_deferral_uses_the_probe_scope(tmp_path, monkeypatch):
    """#826: the live-gate deferral compares with the scope the probe records (PEERHUB_CLAUDE_CONFIG_DIR), like diag and G3."""
    db, _ = _two_scope_store(tmp_path, monkeypatch, own_age=60, foreign_text=FOREIGN_WEEK)
    monkeypatch.setattr(live_gate, "select_store", lambda *a, **kw: SimpleNamespace(path=str(db)))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "unrelated"))
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    assert live_gate._selected_peer_deferred("cc") is True


def test_aged_own_reading_stays_behind_another_scopes_newer_rows(tmp_path, monkeypatch):
    """#852: another config root's newer rows must not turn this account's aged reading into a bare unknown in diag --plan."""
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
    from peerhub.extensions import diag_read_model

    db, now = _two_scope_store(tmp_path, monkeypatch, own_age=QUOTA_TTL_SECONDS * 3, own_text=FOREIGN_WEEK,
                               foreign_text=FOREIGN_WEEK)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "own"))
    report = diag_quota.read_quota_snapshot(db, read_at=now, include_quota_samples=True)
    plan = [row for _, row, _ in diag_read_model.plan_pools(report) if row["resource_pool_ref"] == "quota:cc:C-7D"]
    assert [(row["left_pct"], row["stale"], row["age_seconds"] > QUOTA_TTL_SECONDS) for row in plan] == [(60, True, True)]
    assert plan[0]["reason"].startswith(diag_read_model.PLAN_STALE_TAG)


def test_another_scopes_newer_report_does_not_retire_this_scopes_window():
    """#852: plan-omitted retirement compares reports within one account scope; a retired row keeps its scope."""
    from peerhub.extensions.quota_windows import quota_observations

    def row(scope, pool, at, state="MEASURED"):
        return {"kind": "quota", "subject_ref": "cc", "resource_pool_ref": f"quota:cc:{pool}", "source": "claude_cli_usage",
                "stored_state": "MEASURED", "state": state, "effective_at_us": at,
                "payload": {"account_scope": scope, "remaining_fraction": 0.5}}

    account = {"kind": "account", "subject_ref": "cc", "stored_state": "MEASURED", "state": "MEASURED",
               "payload": {"plan_status": "reported", "plan": "max"}}
    items = [account, row("own", "C-7D", 1, "STALE"), row("other", "C-7D", 3),
             row("third", "C-5H", 1, "STALE"), row("third", "C-7D", 2)]
    retired = {(item["payload"].get("account_scope"), item["resource_pool_ref"]): item.get("display_retired", False)
               for item in quota_observations(items) if item["state"] in ("STALE", "ABSENT")}
    # "other"'s newer report does not retire the own aged week; "third"'s own newer report omits its C-5H window.
    assert retired == {("own", "quota:cc:C-7D"): False, ("third", "quota:cc:C-5H"): True}
