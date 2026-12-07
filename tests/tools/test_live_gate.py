"""Offline tests for selecting G3 quota observations."""
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.diag import DiagnosticReport, Section
from tools import live_gate


@pytest.fixture
def canonical_quota_row(monkeypatch):
    now = datetime.now(UTC)
    row = {
        "kind": "quota",
        "subject_ref": "cx",
        "resource_pool_ref": "codex-primary",
        "state": "MEASURED",
        "source": "codex_app_server",
        "observed_at": now.isoformat(),
        "captured_at": now.isoformat(),
        "payload": {
            "account_scope": "test-account",
            "capture_complete": True,
            "remaining_fraction": 0,
            "resets_at": (now + timedelta(hours=1)).timestamp(),
        },
    }
    report = DiagnosticReport("OK", now.timestamp(), {}, {
        "observations": Section("observations", "OK", {"items": [row]}),
    })
    monkeypatch.setattr(live_gate.diag_quota, "runtime_quota_scope", lambda peer: "test-account")
    monkeypatch.setattr(live_gate, "select_store", lambda *args, **kwargs: SimpleNamespace(path=Path(__file__)))
    monkeypatch.setattr(live_gate.diag_quota, "read_quota_snapshot", lambda *args, **kwargs: report)


def test_alias_peer_matches_subject_ref(canonical_quota_row):
    assert live_gate._selected_peer_deferred("codex")


def test_canonical_peer_still_matches(canonical_quota_row):
    assert live_gate._selected_peer_deferred("cx")
