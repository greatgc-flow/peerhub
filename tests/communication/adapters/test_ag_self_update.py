"""#1201: agy 1.5.32 spawns its self-updater on `-p` launches despite AGY_CLI_DISABLE_AUTO_UPDATE=1, so diag reports an
agy `.new` staging file beside the executable and an installed agy the bypass check has not measured. Display only:
diag never launches agy for these facts."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from peerhub.cli import diag_cmd
from peerhub.cli.app import main
from peerhub.extensions.adapters import ag_self_update
from peerhub.extensions.adapters.ag_bypass import MEASURED_AGY_VERSIONS
from peerhub.extensions.adapters.common import CliVersion
from peerhub.extensions.diag import ReadonlyDiag
from peerhub.extensions.quota_probes import common as probe_common
from tests.communication.diag.test_diag_plan_339 import _report

MEASURED = sorted(MEASURED_AGY_VERSIONS)[0]


def _agy(tmp_path: Path, *, staged: bool) -> list[str]:
    exe = tmp_path / "agy.exe"
    exe.write_bytes(b"MZ")
    if staged:
        (tmp_path / ".new").write_bytes(b"MZ partial")
    return [str(exe)]


def test_a_staging_file_beside_the_executable_is_a_high_alert(tmp_path):
    command = _agy(tmp_path, staged=True)
    alerts = ag_self_update.self_update_alerts(command, MEASURED)
    assert [(a["code"], a["subject"], a["severity"]) for a in alerts] == [("ag_self_update_staged", "ag", "high")]
    assert str(tmp_path / ".new") in alerts[0]["kind"] and ag_self_update.SELF_UPDATE_DOC in alerts[0]["action"]


def test_no_staging_file_and_a_measured_version_raise_nothing(tmp_path):
    assert ag_self_update.self_update_alerts(_agy(tmp_path, staged=False), MEASURED) == []
    assert ag_self_update.self_update_alerts(None, None) == []
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".new").mkdir()  # a directory is not agy's download
    assert ag_self_update.staging_file([str(tmp_path / "sub" / "agy.exe")]) is None


def test_an_unmeasured_version_is_a_high_alert_and_an_unknown_one_is_not(tmp_path):
    command = _agy(tmp_path, staged=False)
    alerts = ag_self_update.self_update_alerts(command, "9.9.9")
    assert [a["code"] for a in alerts] == ["ag_version_unmeasured"]
    assert "agy 9.9.9 not measured" in alerts[0]["kind"] and MEASURED in alerts[0]["kind"]
    assert ag_self_update.self_update_alerts(command, None) == []  # unknown: diag permissions already says unverified


@pytest.fixture
def no_launch(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("diag launched agy")

    monkeypatch.setattr(probe_common, "spawn_probe", refuse)
    monkeypatch.setattr(probe_common, "run_text_probe", refuse)
    monkeypatch.setattr("subprocess.Popen", refuse)


def test_diag_reads_the_cached_version_and_never_launches_agy(tmp_path, monkeypatch, no_launch):
    command = _agy(tmp_path, staged=True)
    monkeypatch.setattr(probe_common, "real_command", lambda peer, _sys=None: command if peer == "ag" else None)
    monkeypatch.setattr("peerhub.extensions.adapters.common.read_cached_cli_version",
                        lambda base, env: CliVersion("1.6.0") if base == command else None)
    codes = [a["code"] for a in diag_cmd._ag_self_update_alerts()]  # pyright: ignore[reportPrivateUsage]
    assert codes == ["ag_self_update_staged", "ag_version_unmeasured"]


def test_an_unresolvable_agy_never_fails_diag(monkeypatch, no_launch):
    def missing(peer, _sys=None):
        raise FileNotFoundError("PEERHUB_AG_BINARY points to a missing file")

    monkeypatch.setattr(probe_common, "real_command", missing)
    assert diag_cmd._ag_self_update_alerts() == []  # pyright: ignore[reportPrivateUsage]


ALERT = {"code": "ag_self_update_staged", "subject": "ag", "severity": "high",
         "kind": "agy self-update staging file X:/agy/.new (a swap may change the agy version)", "action": "check it"}


@pytest.fixture
def staged_diag(monkeypatch):
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [dict(ALERT)])
    monkeypatch.setattr(ReadonlyDiag, "render", lambda *_args, **_kwargs: _report())
    monkeypatch.setattr("peerhub.extensions.diag_running.running_report",
                        lambda *_args, **_kwargs: {"status": "OK", "rows": [], "truncated": False})
    return ["--db", str(Path(__file__).resolve()), "diag"]


def test_diag_plan_shows_the_alert_in_text_and_json(capsys, staged_diag):
    assert main([*staged_diag, "--plan"]) == 0
    assert f"ALERT ag: {ALERT['kind']} -> check it" in capsys.readouterr().out.splitlines()
    assert main([*staged_diag, "--plan", "--json"]) == 0
    alerts = json.loads(capsys.readouterr().out)["alerts"]
    assert any(a["code"] == "ag_self_update_staged" and a["kind"] == ALERT["kind"] for a in alerts)


def test_plain_diag_shows_the_alert_without_changing_the_exit_code(capsys, staged_diag, monkeypatch):
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [])
    clean = main(staged_diag)
    capsys.readouterr()
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [dict(ALERT)])
    assert main(staged_diag) == clean
    assert f"ALERT ag: {ALERT['kind']} -> check it" in capsys.readouterr().out.splitlines()
    assert main([*staged_diag, "--json"]) == clean
    assert json.loads(capsys.readouterr().out)["agy_self_update"] == [ALERT]
    assert main([*staged_diag, "--json", "--brief"]) == clean
    assert json.loads(capsys.readouterr().out)["agy_self_update"] == ["ag_self_update_staged"]
