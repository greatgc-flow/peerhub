import json
import sqlite3
from types import SimpleNamespace

import pytest

from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_capture import refresh_quota
from peerhub.core.store import CoreStore


@pytest.mark.parametrize(("peer", "reason"), [
    ("cc", "claude_usage_timeout"), ("cx", "codex_usage_timeout"), ("ag", "agy_usage_timeout"),
])
def test_failed_quota_refresh_names_reason_age_and_next_step(peer, reason):
    from peerhub.cli.observation_cmd import _format_refresh_text

    result = {"status": "PARTIAL", "observations": [{
        "kind": "quota", "subject_ref": peer, "state": "ERROR",
        "observed_at": "1970-01-01T00:01:40Z", "payload": {"reason": reason},
    }]}
    assert _format_refresh_text(result, now=115).splitlines() == [
        "status: PARTIAL", f"{peer} - ERROR - age=15s | reason={reason} | next: peerhub observation refresh --peers {peer}",
    ]


@pytest.mark.parametrize(("peer", "alias"), [("cc", "claude"), ("cx", "codex"), ("ag", "agy")])
@pytest.mark.parametrize("incremental", [False, True])
def test_refresh_aliases_share_one_account_probe(tmp_path, monkeypatch, peer, alias, incremental):
    from peerhub.extensions.diag_quota import quota_probe_failures

    db = tmp_path / "core.db"
    CoreStore(db)
    monkeypatch.setattr("peerhub.extensions.quota_capture._probe_account_scope", lambda *a, **kw: None)
    monkeypatch.setattr("peerhub.extensions.diag_quota.probe_quota_scope", lambda _: None)
    calls = []

    def fail(*, instance_id, **_options):
        calls.append(instance_id)
        raise TimeoutError

    result = refresh_quota(db, [alias, peer, alias], pollers={peer: fail},
                           version_checker=lambda _: None, incremental=incremental)
    assert calls == [alias]
    assert [row["subject_ref"] for row in result["observations"]] == [alias, peer]
    assert len({row["payload"]["quota_capture_id"] for row in result["observations"]}) == 1
    assert quota_probe_failures(db, peer)[0] == 1


def test_quota_refresh_and_readonly_dashboard(tmp_path, monkeypatch, capsys):
    from peerhub import cli
    db = tmp_path / "core.db"
    CoreStore(db)
    value = SimpleNamespace(quota_pool_scope="account:5h", remaining_fraction=0.75,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:test",
                               source_tag="fake_usage", observed_at=100, captured_at=100)
    poller = lambda **kw: [SimpleNamespace(evidence=evidence)]
    result = refresh_quota(db, ["cx"], pollers={"cx": poller})
    assert result["observations"][0]["payload"]["remaining_fraction"] == 0.75
    with sqlite3.connect(db) as conn:
        before = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    assert not hasattr(cli, "legacy_main")
    assert cli.main(["--db", str(db), "diag"]) == 0
    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if line.split()[:2] == ["cx", "5h"])
    assert "75%" in row and ("expired" in row or "stale" in row)
    assert "FORECAST" in out and "Probes" in out
    assert "Threats: unknown" in out and "No threats" not in out
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == before


def test_fresh_quota_dashboard_row_is_not_stale(tmp_path, capsys):
    import time

    from peerhub import cli

    db = tmp_path / "core.db"
    CoreStore(db)
    now = time.time()
    value = SimpleNamespace(quota_pool_scope="account:5h", remaining_fraction=0.75,
                            window_started_at=now - 4500, resets_at=now + 13500)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, evidence_ref="probe:test",
                               source_tag="fake_usage", observed_at=now, captured_at=now)
    refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: [SimpleNamespace(evidence=evidence)]})
    # Other peers can lack evidence: OK (0) and PARTIAL (4) both allow
    # checking the freshness of this measured row.
    assert cli.main(["--db", str(db), "diag"]) in (0, 4)
    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if line.split()[:2] == ["cx", "5h"])
    assert "75%" in row and "stale" not in row


def test_probe_failure_persists_error_without_measurements(tmp_path):
    CoreStore(tmp_path / "core.db")
    def fail(**kw):
        raise TimeoutError("secret provider error")
    result = refresh_quota(tmp_path / "core.db", ["cx"], pollers={"cx": fail})
    obs = result["observations"][0]
    assert result["status"] == "PARTIAL" and obs["state"] == "ERROR"
    assert "remaining_fraction" not in obs["payload"] and "secret" not in str(obs)


def test_diag_missing_db_does_not_create_it(tmp_path, capsys):
    from peerhub.cli import main
    db = tmp_path / "missing.db"
    assert main(["--db", str(db), "diag", "--json"]) == 5
    assert not db.exists()


def test_default_refresh_in_non_repository_refuses_missing_store(tmp_path, monkeypatch, capsys):
    from peerhub.cli.app import main
    from peerhub.cli.store_select import StoreSelection
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    monkeypatch.setattr("peerhub.cli.app.select_store", lambda *a, **kw: StoreSelection(".peerhub/core.db", "default"))
    monkeypatch.setattr("peerhub.extensions.quota_capture.refresh_quota",
                        lambda *a, **kw: pytest.fail("missing-store refresh must not probe"))
    assert main(["observation", "refresh", "--peers", "cx", "--json"]) == 5
    cap = capsys.readouterr()
    assert json.loads(cap.out)["status"] == "UNAVAILABLE"
    assert f"database not found: {tmp_path / '.peerhub' / 'core.db'}" in cap.err
    assert not (tmp_path / ".peerhub").exists()


def test_collector_missing_store_never_calls_poller(tmp_path):
    db = tmp_path / "missing" / "core.db"
    with pytest.raises(FileNotFoundError, match="database not found"):
        refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: pytest.fail("probe")})
    assert not db.parent.exists()


def test_collector_does_not_recreate_store_removed_during_open(tmp_path, monkeypatch):
    from peerhub.extensions.observation import ObservationStore
    db = tmp_path / "core.db"
    CoreStore(db)

    def remove_before_open(path, **kwargs):
        db.unlink()
        return ObservationStore(path, **kwargs)

    monkeypatch.setattr("peerhub.extensions.quota_capture.ObservationStore", remove_before_open)
    with pytest.raises(sqlite3.OperationalError):
        refresh_quota(db, ["cx"], pollers={"cx": lambda **kw: pytest.fail("probe")})
    assert not db.exists()


def test_diag_fresh_is_not_a_mutating_compatibility_escape(tmp_path, monkeypatch):
    from peerhub import cli
    assert not hasattr(cli, "legacy_main")
    with pytest.raises(SystemExit) as exc:
        cli.main(["--db", str(tmp_path / "core.db"), "diag", "--fresh"])
    assert exc.value.code == 2
    assert not (tmp_path / "core.db").exists()


def test_first_refresh_bootstraps_a_usable_workspace(tmp_path, monkeypatch, capsys):
    from peerhub.cli.app import main
    from peerhub.extensions import quota_probes
    evidence = SimpleNamespace(state=EvidenceState.ABSENT, value=None, source_tag="fake", evidence_ref="test",
                               observed_at=100, captured_at=100)
    monkeypatch.setattr(quota_probes, "poll_codex_usage", lambda **kw: [SimpleNamespace(evidence=evidence)])
    db = tmp_path / ".peerhub" / "core.db"
    assert main(["--db", str(db), "observation", "refresh", "--peers", "cx"]) == 0
    assert main(["--db", str(db), "diag"]) == 0


def test_observation_refresh_text_mode_is_concise_and_json_has_raw_observations(tmp_path, monkeypatch, capsys):
    import time

    from peerhub.cli.app import main
    from peerhub.extensions import quota_probes

    value = SimpleNamespace(quota_pool_scope="X-5H", remaining_fraction=0.75,
                            window_started_at=100, resets_at=18100)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, source_tag="fake", evidence_ref="test",
                               observed_at=100, captured_at=100, extra=None)
    monkeypatch.setattr(quota_probes, "poll_codex_usage",
                        lambda **kw: [SimpleNamespace(evidence=evidence, extra={"warning": "probe warning"})])
    monkeypatch.setattr(time, "time", lambda: 112.0)
    db = tmp_path / ".peerhub" / "core.db"
    assert main(["--db", str(db), "observation", "refresh", "--peers", "cx"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == ["status: OK", "cx X-5H MEASURED 75% 12s"]
    assert "observations:" not in out and "{" not in out
    assert main(["--db", str(db), "observation", "refresh", "--peers", "cx", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "OK" and isinstance(payload["observations"], list) and payload["observations"]


@pytest.mark.parametrize(("fraction", "display"), [(0.86837238073349, "86.84%"), (1e-18, "<0.01%"), (0.0, "0%")])
def test_refresh_fraction_reaches_store_plan_and_human_view(tmp_path, monkeypatch, capsys, fraction, display):
    import time
    from contextlib import closing

    from peerhub.cli.app import main
    from peerhub.extensions import quota_capture, quota_probes

    now = int(time.time())
    start = now - 3600
    value = SimpleNamespace(quota_pool_scope="X-7D", remaining_fraction=fraction,
                            window_started_at=start, resets_at=start + 7 * 86400)
    evidence = SimpleNamespace(state=EvidenceState.MEASURED, value=value, source_tag="fake", evidence_ref="test",
                               observed_at=now, captured_at=now, extra=None)
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setattr(quota_probes, "poll_codex_usage", lambda **kw: [SimpleNamespace(evidence=evidence)])
    monkeypatch.setattr(quota_capture, "_probe_cli_version", lambda *a, **kw: None)
    monkeypatch.setattr(quota_capture, "default_account_pollers", lambda *a, **kw: {})
    db = tmp_path / ".peerhub" / "core.db"
    base = ["--db", str(db)]
    pool_ref = "quota:cx:X-7D"

    assert main([*base, "observation", "refresh", "--peers", "cx"]) == 0
    assert capsys.readouterr().out.splitlines() == ["status: OK", f"cx X-7D MEASURED {display} 0s"]
    with closing(sqlite3.connect(db)) as conn:
        (raw,) = conn.execute("SELECT payload_json FROM observations WHERE resource_pool_ref=?", (pool_ref,)).fetchone()
    assert json.loads(raw)["remaining_fraction"] == fraction

    assert main([*base, "diag", "--plan", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    row = next(row for row in plan["pools"] if row["resource_pool_ref"] == pool_ref)
    assert row["left_pct"] == fraction * 100
    assert (row["health"]["reserve"] == "out") == (fraction == 0)

    assert main([*base, "monitor", "--snapshot", "--json"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["status"] == "OK" and snapshot["errors"] == {}
    assert snapshot["groups"]["sessions"]["data"]["items"] == []
    assert snapshot["groups"]["execution"]["data"]["scopes"] == []

    assert main([*base, "monitor", "--snapshot", "--view", "plain"]) == 0
    pool_line = next(line for line in capsys.readouterr().out.splitlines() if line.split()[:2] == ["cx", "X-7D"])
    assert display in {cell.removesuffix("!") for cell in pool_line.split()}


def test_format_refresh_text_uses_refresh_time_age_dash_on_bad_timestamp_and_null_observations():
    from peerhub.cli.observation_cmd import _format_refresh_text

    assert _format_refresh_text({"status": "FAILED", "observations": None}) == "status: FAILED"
    text = _format_refresh_text({
        "status": "OK",
        "observations": [
            {"kind": "quota", "subject_ref": "cx", "resource_pool_ref": "quota:cx:X-5H", "state": "MEASURED",
             "observed_at": "1970-01-01T00:01:40Z", "captured_at": "1970-01-01T00:01:40Z",
             "payload": {"remaining_fraction": 0.75}},
            {"kind": "quota", "subject_ref": "cc", "resource_pool_ref": "quota:cc:C-7D", "state": "MEASURED",
             "observed_at": None, "payload": {"remaining_fraction": 1e-18}},
            {"kind": "quota", "subject_ref": "ag", "resource_pool_ref": "quota:ag:G-7D", "state": "MEASURED",
             "observed_at": "not-a-timestamp", "payload": {"remaining_fraction": 0.868362728273391724}},
        ],
    }, now=115.0)
    assert text.splitlines() == [
        "status: OK",
        "cx X-5H MEASURED 75% 15s",
        "cc C-7D MEASURED <0.01% -",
        "ag G-7D MEASURED 86.84% -",
    ]


def test_refresh_carries_only_known_resolution_and_exact_reserve(monkeypatch):
    from peerhub.extensions import quota_capture
    from peerhub.extensions.quota_types import EvidenceRef, EvidenceValue, UsageMeasurement, UsageObserved

    stored = []
    store = SimpleNamespace(persist=stored.append, register_resource_pool=lambda _: None)
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *a, **kw: store)
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda _: None)

    reserve = 1e-18
    def poller(pool, fraction, step=None):
        def poll(ids, instance_id, profile_id, **_):
            measurement = UsageMeasurement(pool, 1.0 - fraction, fraction, 100, 18100, step)
            evidence = EvidenceValue(EvidenceState.MEASURED, "fixture", "fixture", "1.0", 100, 100, 300,
                                     EvidenceRef("probe:test"), measurement)
            return [UsageObserved(ids.new_id("fixture"), instance_id, profile_id, evidence)]
        return poll

    result = refresh_quota(__file__, ["cc", "ag"], pollers={
        "cc": poller("C-5H", 0.97, 0.01), "ag": poller("G-5H", reserve),
    }, account_pollers={}, version_checker=lambda _: None)
    by_peer = {obs["subject_ref"]: obs["payload"] for obs in result["observations"]}
    assert by_peer["cc"]["remaining_step"] == 0.01
    assert "remaining_step" not in by_peer["ag"]
    assert by_peer["ag"]["remaining_fraction"] == reserve
    assert {obs.subject_ref: obs.payload for obs in stored} == by_peer


def test_automatic_missing_store_uses_selected_output_format(tmp_path, capsys, monkeypatch):
    from peerhub.cli.app import main
    from peerhub.cli.store_select import StoreSelection
    missing = tmp_path / "absent.db"
    monkeypatch.setattr("peerhub.cli.app.select_store", lambda *a, **kw: StoreSelection(str(missing), "default"))
    for flags in ([], ["--json"]):
        assert main(["observation", "refresh", *flags]) == 5
        output = capsys.readouterr()
        assert len(output.err.splitlines()) == 1
        assert "[store_missing]" in output.err and "next:" in output.err
        if flags:
            assert json.loads(output.out)["status"] == "UNAVAILABLE"
        else:
            assert output.out == ""
        assert not missing.exists()
