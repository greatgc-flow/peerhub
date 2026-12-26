"""#1201: agy 1.5.32 spawns its self-updater on `-p` launches despite AGY_CLI_DISABLE_AUTO_UPDATE=1, so diag reports an
agy `.new` staging file beside each agy executable PeerHub would launch, an agy folder it cannot inspect, and an
installed agy the bypass check has not measured. Display only: collecting these rows launches no process."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from peerhub.cli import diag_cmd
from peerhub.cli.app import main
from peerhub.extensions.adapters import ag_self_update, registry
from peerhub.extensions.adapters.ag_bypass import MEASURED_AGY_VERSIONS
from peerhub.extensions.adapters.common import CliVersion
from peerhub.extensions.diag import DiagnosticReport, ReadonlyDiag, Section
from peerhub.extensions.quota_probes import common as probe_common

MEASURED = sorted(MEASURED_AGY_VERSIONS)[0]


def _agy(folder: Path, *, staged: bool, name: str = "agy.exe") -> str:
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / name
    exe.write_bytes(b"MZ")
    if staged:
        (folder / ".new").write_bytes(b"MZ partial")
    return str(exe)


def _codes(alerts):
    return [alert["code"] for alert in alerts]


def test_a_staging_file_beside_the_executable_is_a_high_alert(tmp_path):
    exe = _agy(tmp_path, staged=True)
    alerts = ag_self_update.self_update_alerts([exe], [(exe, MEASURED)])
    assert [(a["code"], a["subject"], a["severity"]) for a in alerts] == [("ag_self_update_staged", "ag", "high")]
    assert "beside the agy executable" in alerts[0]["kind"] and alerts[0]["executable"] == exe
    assert alerts[0]["path"] == str(tmp_path / ".new") and ag_self_update.SELF_UPDATE_DOC in alerts[0]["action"]


def test_no_staging_file_and_a_measured_version_raise_nothing(tmp_path):
    exe = _agy(tmp_path, staged=False)
    assert ag_self_update.self_update_alerts([exe], [(exe, MEASURED)]) == []
    assert ag_self_update.self_update_alerts([]) == []
    other = _agy(tmp_path / "sub", staged=False)
    (tmp_path / "sub" / ".new").mkdir()  # a directory is not agy's download
    assert ag_self_update.self_update_alerts([other]) == []


def test_two_launchers_of_one_folder_report_the_stage_once(tmp_path):
    exe = _agy(tmp_path, staged=True)
    assert _codes(ag_self_update.self_update_alerts([exe, exe.upper() if os.name == "nt" else exe])) == [
        "ag_self_update_staged"]


def test_a_link_is_disclosed_and_only_its_target_folder_is_inspected(tmp_path):
    target = _agy(tmp_path / "install", staged=True)
    link = tmp_path / "bin" / "agy.exe"
    link.parent.mkdir()
    (link.parent / ".new").write_bytes(b"beside the link only")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks need a privilege this host lacks")
    alerts = ag_self_update.self_update_alerts([str(link)])
    assert _codes(alerts) == ["ag_self_update_staged", "ag_self_update_unchecked"]
    assert alerts[0]["path"] == str(tmp_path / "install" / ".new") and "started through the link" in alerts[1]["kind"]


@pytest.mark.parametrize("content", ['@"{target}" %*\r\n', "@node %~dp0\\agy.js %*\r\n"])
def test_a_batch_launcher_is_unchecked_and_never_followed(tmp_path, content):
    target = _agy(tmp_path / "install", staged=True)
    shim = tmp_path / "bin" / "agy.cmd"
    shim.parent.mkdir()
    shim.write_text(content.format(target=target), encoding="utf-8", newline="")
    (shim.parent / ".new").write_bytes(b"unrelated")
    alerts = ag_self_update.self_update_alerts([str(shim)])
    assert _codes(alerts) == ["ag_self_update_unchecked"] and "is a batch file" in alerts[0]["kind"]


def test_a_denied_read_is_unchecked_and_keeps_the_other_evidence(tmp_path, monkeypatch):
    denied = _agy(tmp_path / "denied", staged=True)
    readable = _agy(tmp_path / "readable", staged=True)
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if self.name == ".new" and self.parent.name == "denied":
            raise PermissionError("denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    alerts = ag_self_update.self_update_alerts([denied, readable])
    assert _codes(alerts) == ["ag_self_update_staged", "ag_self_update_unchecked"]
    assert alerts[0]["path"] == str(tmp_path / "readable" / ".new")
    assert str(tmp_path / "denied" / ".new") in alerts[1]["kind"] and "(PermissionError)" in alerts[1]["kind"]


def test_text_names_exactly_one_value_on_any_console():
    shown = ag_self_update._shown  # pyright: ignore[reportPrivateUsage]
    assert shown("D:\\agy\\.new") == "D:\\agy\\.new"  # plain paths stay readable
    assert shown("a\x07b") == "'a\\x07b'" and shown("'quoted") == ascii("'quoted")
    spellings = ["C:\\a\u00e9\\.new", "C:\\a\\xe9\\.new", "'\u00e9/agy", "\"'\\xe9/agy\"", "'\\xe9/agy'", ascii("\u00e9")]
    assert len({shown(text) for text in spellings}) == len(spellings)  # two real spellings never collide
    assert all(shown(text).isascii() and shown(text).isprintable() for text in ("a\x07", "\u5de5", "C:\\a\\xe9"))


def test_hard_linked_stages_in_two_folders_are_both_reported(tmp_path):
    first = _agy(tmp_path / "one", staged=True)
    second = _agy(tmp_path / "two", staged=False)
    try:
        os.link(tmp_path / "one" / ".new", tmp_path / "two" / ".new")
    except OSError:
        pytest.skip("hard links unavailable here")
    alerts = ag_self_update.self_update_alerts([first, second])
    assert [a["path"] for a in alerts] == [str(tmp_path / "one" / ".new"), str(tmp_path / "two" / ".new")]


def test_text_fields_stay_ascii_for_any_console(tmp_path):
    folder = tmp_path / "\u5de5"
    exe = _agy(folder, staged=True)
    alerts = ag_self_update.self_update_alerts([exe], [(exe, "1.6.99\u5de5")])
    assert _codes(alerts) == ["ag_self_update_staged", "ag_version_unmeasured"]
    assert all(alert["kind"].isascii() and alert["action"].isascii() for alert in alerts)
    assert alerts[0]["path"] == str(folder / ".new")  # JSON keeps the real path


def test_an_unmeasured_version_is_a_high_alert_and_an_unknown_one_is_not(tmp_path):
    exe = _agy(tmp_path, staged=False)
    alerts = ag_self_update.self_update_alerts([exe], [(exe, "9.9.9")])
    assert _codes(alerts) == ["ag_version_unmeasured"] and alerts[0]["executable"] == exe
    assert f"agy 9.9.9 at {exe} not measured" in alerts[0]["kind"] and MEASURED in alerts[0]["kind"]
    assert ag_self_update.self_update_alerts([exe], [(exe, None)]) == []


@pytest.fixture
def launches(monkeypatch):
    """Records any process start; every test asserts the list is still empty afterwards."""
    seen: list[object] = []

    def record(*args, **_kwargs):
        seen.append(args)
        raise OSError("recorded, not launched")

    monkeypatch.setattr(subprocess, "Popen", record)
    monkeypatch.setattr(probe_common, "spawn_probe", record)
    monkeypatch.setattr(probe_common, "run_text_probe", record)
    return seen


@pytest.fixture
def resolvers(monkeypatch):
    def install(ask, quota, cache=lambda base, env: None):
        monkeypatch.setattr(registry, "resolve_binary", ask)
        monkeypatch.setattr(probe_common, "real_command", quota)
        monkeypatch.setattr("peerhub.extensions.adapters.common.read_cached_cli_version", cache)
    return install


def _helper():
    return diag_cmd._ag_self_update_alerts()  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("permissions", [False, True])
def test_A3_T1_cached_diag_reads_leave_update_stamp_alone(tmp_path, monkeypatch, resolvers, launches, permissions):
    home = tmp_path / "home"
    stamp = home / ag_self_update.CHECK_STAMP
    stamp.parent.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    executable = _agy(tmp_path / "bin", staged=True)
    resolvers(lambda _spec: [executable], lambda *_args: [executable], lambda *_args: CliVersion(MEASURED))
    if permissions:
        assert diag_cmd._sandbox_bypass_check_state("ag") is not None  # pyright: ignore[reportPrivateUsage]
    else:
        assert _codes(_helper()) == ["ag_self_update_staged"]
    assert not stamp.exists() and not launches


def test_the_ask_and_quota_executables_are_both_inspected(tmp_path, resolvers, launches):
    ask_exe = _agy(tmp_path / "path", staged=True)
    quota_exe = _agy(tmp_path / "override", staged=True)
    resolvers(lambda spec: [ask_exe], lambda peer, _sys=None: [quota_exe],
              lambda base, env: CliVersion("1.6.99") if base == [quota_exe] else None)
    alerts = _helper()
    assert _codes(alerts) == ["ag_self_update_staged", "ag_self_update_staged", "ag_version_unmeasured"]
    assert alerts[2]["executable"] == quota_exe
    assert {alert.get("path") for alert in alerts[:2]} == {str(tmp_path / "path" / ".new"), str(tmp_path / "override" / ".new")}
    assert launches == []


@pytest.mark.parametrize("ask_version,quota_version", [(MEASURED, "1.6.99"), ("1.6.99", MEASURED), (None, "1.6.99")])
def test_each_executable_keeps_its_own_version_evidence(tmp_path, resolvers, launches, ask_version, quota_version):
    ask_exe = _agy(tmp_path / "path", staged=False)
    quota_exe = _agy(tmp_path / "override", staged=False)
    by_exe = {ask_exe: ask_version, quota_exe: quota_version}
    resolvers(lambda spec: [ask_exe], lambda peer, _sys=None: [quota_exe],
              lambda base, env: None if by_exe[base[0]] is None else CliVersion(by_exe[base[0]]))
    alerts = _helper()
    assert [(a["code"], a["executable"]) for a in alerts] == [
        ("ag_version_unmeasured", exe) for exe, version in by_exe.items() if version == "1.6.99"]
    assert launches == []


def test_a_broken_override_does_not_hide_the_stage_on_the_ask_path(tmp_path, resolvers, launches):
    ask_exe = _agy(tmp_path, staged=True)

    def missing(peer, _sys=None):
        raise FileNotFoundError("PEERHUB_AG_BINARY points to a missing file")

    resolvers(lambda spec: [ask_exe], missing)
    alerts = _helper()
    assert _codes(alerts) == ["ag_self_update_staged", "ag_self_update_unchecked"]
    assert "quota path could not resolve agy (FileNotFoundError)" in alerts[1]["kind"]
    assert launches == []


def test_a_cache_failure_only_drops_the_version_row(tmp_path, resolvers, launches):
    exe = _agy(tmp_path, staged=True)

    def broken(base, env):
        raise OverflowError("cached timeout too large")

    resolvers(lambda spec: [exe], lambda peer, _sys=None: [exe], broken)
    assert _codes(_helper()) == ["ag_self_update_staged"]
    assert launches == []


def test_no_agy_anywhere_raises_nothing(resolvers, launches):
    resolvers(lambda spec: None, lambda peer, _sys=None: None)
    assert _helper() == [] and launches == []


def _report():
    return DiagnosticReport("OK", 1794134880.0, {}, {"observations": Section("observations", "OK", {"items": []}),
                                                     "resource_pools": Section("resource_pools", "OK", {"pools": []})})


@pytest.fixture
def staged_diag(tmp_path, monkeypatch, resolvers):
    exe = _agy(tmp_path, staged=True)
    resolvers(lambda spec: [exe], lambda peer, _sys=None: [exe])  # the real helper, on a temporary agy
    monkeypatch.setattr(ReadonlyDiag, "render", lambda *_args, **_kwargs: _report())
    monkeypatch.setattr(diag_cmd, "_instruction_section", lambda args: ({"instruction_files": {}}, ""))
    monkeypatch.setattr("peerhub.extensions.diag_running.running_report",
                        lambda *_args, **_kwargs: {"status": "OK", "rows": [], "truncated": False})
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    return ["--db", str(Path(__file__).resolve()), "diag"], str(tmp_path / ".new")


def _alert_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("ALERT ag: staging file ")]


def test_diag_plan_shows_the_alert_in_text_and_json(capsys, staged_diag):
    argv, stage = staged_diag
    assert main([*argv, "--plan"]) == 0
    assert len(_alert_lines(capsys.readouterr().out)) == 1
    assert main([*argv, "--plan", "--json"]) == 0
    alerts = json.loads(capsys.readouterr().out)["alerts"]
    staged = [a for a in alerts if a["code"] == "ag_self_update_staged"]
    assert len(staged) == 1 and staged[0]["path"] == stage and staged[0]["kind"].endswith("(a self-update swap may change agy)")


def test_a_stage_never_hides_an_unread_monitor(capsys, staged_diag, monkeypatch):
    argv, _ = staged_diag
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *_args, **_kwargs: {})  # the monitor read failed
    assert main([*argv, "--plan"]) == 0
    out = capsys.readouterr().out
    assert "ALERT alerts: unread -> peerhub monitor" in out and len(_alert_lines(out)) == 1
    assert main([*argv, "--plan", "--json", "--monitor", "summary"]) == 0
    codes = [row[0] for row in json.loads(capsys.readouterr().out)["alerts"]]
    assert "alerts_unread" in codes and "ag_self_update_staged" in codes


def test_plain_diag_shows_the_alert_without_changing_the_exit_code(capsys, staged_diag, monkeypatch):
    argv, stage = staged_diag
    staged_code = main(argv)
    out = capsys.readouterr().out
    assert len(_alert_lines(out)) == 1
    Path(stage).unlink()
    assert main(argv) == staged_code and _alert_lines(capsys.readouterr().out) == []
    Path(stage).write_bytes(b"MZ")
    assert main([*argv, "--json"]) == staged_code
    assert [a["path"] for a in json.loads(capsys.readouterr().out)["agy_self_update"]] == [stage]
    assert main([*argv, "--json", "--brief"]) == staged_code
    assert json.loads(capsys.readouterr().out)["agy_self_update"] == ["ag_self_update_staged"]
