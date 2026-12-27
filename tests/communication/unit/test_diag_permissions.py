"""#518: the static peer permission check flags the risks docs/permissions.md describes, and only those."""
from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import pytest

from peerhub.extensions.diag_permissions import format_permissions, permissions_report


@pytest.fixture(autouse=True)
def _not_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")  # the Windows sandbox checks are selected per test


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def _report(tmp_path: Path, *, ag=None, cx=None, cc=None) -> dict:
    home, ws = tmp_path / "home", tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    if ag is not None:
        _write(home / ".gemini/antigravity-cli/settings.json", {**ag, "trustedWorkspaces": [str(ws)]})
    if cx is not None:
        _write(home / ".codex/config.toml", cx)
    if cc is not None:
        _write(home / ".claude/settings.json", {"permissions": {"allow": cc}})
    return permissions_report(env={}, home=home, workspace=ws)


def _peer(report: dict, name: str) -> dict:
    return next(p for p in report["peers"] if p["peer"] == name)


def test_safe_settings_pass(tmp_path: Path) -> None:
    safe = r"[^|;&<>$`()\r\n:~\]"
    report = _report(tmp_path, cx="[sandbox_workspace_write]\nnetwork_access = false\n", cc=["Bash(git status)"], ag={
        "permissions": {"allow": [f"command(regex:python -m pytest( {safe}*)?)", "command(regex:markitdown-gc --version)",
                                  f"command(regex:(cat|head|tail) {safe}+)"]}})
    assert report["status"] == "OK", report
    assert format_permissions(report).splitlines()[0].startswith("Peer permissions: OK")


def test_each_documented_risk_is_flagged(tmp_path: Path) -> None:
    report = _report(tmp_path, cx="[sandbox_workspace_write]\nnetwork_access = true\n",
                     cc=["Bash(gh pr *)", "Bash(git push:*)", "Bash(gh pr merge:*)", "Bash(git status)"],
                     ag={"permissions": {"allow": ["command(regex:python -m pytest( .*)?)",
                                                   "command(regex:(cat|head) [^|;&>]+)"]}})
    assert report["status"] == "WARN"
    assert len(_peer(report, "cc")["findings"]) == 3
    assert _peer(report, "cx")["findings"] == ["writable lanes have network ([sandbox_workspace_write] network_access = true)"]
    ag = " ".join(_peer(report, "ag")["findings"])
    assert "can chain a second command: python -m pytest" in ag and "can chain a second command: (cat|head)" in ag


def test_reader_without_path_limits_and_untrusted_workspace(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _write(home / ".gemini/antigravity-cli/settings.json", {
        "trustedWorkspaces": [str(tmp_path / "elsewhere")],
        "permissions": {"allow": [r"command(regex:(grep|rg) [^|;&<>$`()\r\n]+)"]}})
    (tmp_path / "ws").mkdir()
    ag = _peer(permissions_report(env={}, home=home, workspace=tmp_path / "ws"), "ag")
    assert any("open any path" in f for f in ag["findings"]) and any("trustedWorkspaces" in f for f in ag["findings"])


def test_missing_settings_are_unknown_not_ok_for_ag(tmp_path: Path) -> None:
    report = _report(tmp_path)
    assert _peer(report, "ag")["status"] == "UNKNOWN" and _peer(report, "cx")["status"] == "OK"


def test_cc_unreadable_layer_preserves_known_risks(monkeypatch: pytest.MonkeyPatch) -> None:
    home, ws = Path("fixture-home"), Path("fixture-workspace")
    project_file = ws / ".claude" / "settings.json"
    local_file = ws / ".claude" / "settings.local.json"
    reads: dict[Path, str | OSError] = {
        home / ".gemini" / "antigravity-cli" / "settings.json": json.dumps({"trustedWorkspaces": [str(ws)]}),
    }

    def read(path: Path, **_: object) -> str:
        contents = reads.get(path, FileNotFoundError(path))
        if isinstance(contents, OSError):
            raise contents
        return contents

    monkeypatch.setattr(Path, "read_text", read)
    assert permissions_report(env={}, home=home, workspace=ws)["status"] == "OK"
    warning = "Claude settings file is unreadable; check permissions and JSON"
    for malformed in ("PRIVATE-MARKER", "[]", PermissionError(), IsADirectoryError()):
        reads[local_file] = malformed
        report = permissions_report(env={}, home=home, workspace=ws)
        assert report["status"] == "UNKNOWN"
        assert _peer(report, "cc")["findings"] == [warning]
    reads[local_file] = "PRIVATE-MARKER"
    reads[home / ".claude" / "settings.json"] = "[]"
    reads[project_file] = json.dumps({"permissions": {"allow": ["Bash(git push:*)"]}})
    report = permissions_report(env={}, home=home, workspace=ws)
    assert report["status"] == "WARN"
    cc = _peer(report, "cc")
    assert cc["findings"] == [warning, "allow rule deletes, writes or publishes: Bash(git push:*)"]
    assert len(cc["fixes"]) == 2
    assert format_permissions(report).count(warning) == 1 and "PRIVATE-MARKER" not in json.dumps(report)


def test_cli_prints_text_and_json_and_exits_four_on_findings(tmp_path: Path, monkeypatch, capsys) -> None:
    from peerhub.cli.app import main

    home = tmp_path / "home"
    _write(home / ".codex/config.toml", "[sandbox_workspace_write]\nnetwork_access = true\n")
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(tmp_path)
    assert main(["diag", "permissions", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["status"] == "WARN"


def test_every_fix_clears_its_finding_and_readers_stay_under_trusted_roots(tmp_path: Path) -> None:
    # #520: applying the --json fixes turns a WARN into OK; a rooted reader still matches trusted absolute paths.
    import re

    home, ws = tmp_path / "home", tmp_path / "ws"
    ws.mkdir()
    settings = home / ".gemini/antigravity-cli/settings.json"
    rules = ["command(regex:python -m pytest( .*)?)", r"command(regex:(cat|head|tail) [^|;&<>$`()\r\n]+)",
             "command(regex:git log.*)"]
    _write(settings, {"trustedWorkspaces": [str(ws)], "permissions": {"allow": rules, "deny": []}})
    _write(home / ".codex/config.toml", "[sandbox_workspace_write]\nnetwork_access = true\n")
    report = permissions_report(env={}, home=home, workspace=ws)
    ag = _peer(report, "ag")
    data = json.loads(settings.read_text(encoding="utf-8"))
    for fix in ag["fixes"]:
        if "replace" in fix:
            data["permissions"]["allow"][data["permissions"]["allow"].index(fix["replace"])] = fix["with"]
        else:
            data["permissions"]["deny"].append(fix["add_deny"])
    settings.write_text(json.dumps(data), encoding="utf-8")
    assert _peer(report, "cx")["fixes"] == [{"set": "[sandbox_workspace_write] network_access", "to": "false"}]
    assert _peer(permissions_report(env={}, home=home, workspace=ws), "ag")["status"] == "OK"
    reader = next(r for r in data["permissions"]["allow"] if r.startswith("command(regex:(cat"))[len("command(regex:"):-1]
    root = str(ws).replace("\\", "/")
    assert re.fullmatch(reader, f"cat {root}/notes.txt") and re.fullmatch(reader, "cat notes.txt")
    assert not re.fullmatch(reader, "cat C:/secret.txt") and not re.fullmatch(reader, "cat notes.txt; echo x")
    pytest_rule = next(r for r in data["permissions"]["allow"] if "pytest" in r)[len("command(regex:"):-1]
    assert re.fullmatch(pytest_rule, "python -m pytest -q") and not re.fullmatch(pytest_rule, "python -m pytest; echo x")


_UNELEVATED = ("[windows] sandbox = unelevated does not isolate the network (a command could open an outside TCP "
               "connection with network_access = false); set it to elevated. Elevated still reaches 127.0.0.1")
_UNKNOWN = ("[windows] sandbox does not name a recognized mode, so what Codex isolates is unknown; "
            "set it to elevated. Elevated still reaches 127.0.0.1")
_MXC_NOTE = ("The Windows MXC container uses no elevated sandbox logon accounts and fails if unavailable. "
             "One workspace-write probe with network_access = false refused an outside write and a public "
             "TCP 443 connection. Codex documents loopback access.")
_FALLBACK = ("[windows] sandbox = prefer_mxc can fall back when MXC is unavailable. "
             "The fallback may allow outside TCP connections even with network_access = false.")
_DISABLED = "[windows] allow_mxc = false disables MXC. With these settings, the MXC sandbox cannot start."
_SET_ELEVATED = {"set": "[windows] sandbox", "to": "elevated"}
_AVOID_FALLBACK = {"check": "[windows] sandbox", "action": "Choose mxc (fails if unavailable, with no fallback) or elevated."}
_ENABLE_MXC = {"check": "[windows] allow_mxc", "action": "Remove allow_mxc = false or choose elevated."}


@pytest.mark.parametrize(("config", "mode", "status", "findings", "fixes"), [
    ('[windows]\nsandbox = "elevated"\n', "elevated", "OK", [], []),
    ('[windows]\nsandbox = "unelevated"\n', "unelevated", "WARN", [_UNELEVATED], [_SET_ELEVATED]),
    ('[windows]\nsandbox = "mxc"\n', "mxc", "OK", [], []),
    ('[windows]\nsandbox = "mxc"\nallow_mxc = false\n', "mxc", "WARN", [_DISABLED], [_ENABLE_MXC]),
    ('[windows]\nsandbox = "prefer_mxc"\n', "prefer_mxc", "WARN", [_FALLBACK], [_AVOID_FALLBACK]),
    ('[windows]\nsandbox = "prefer_mxc"\nallow_mxc = false\n', "prefer_mxc", "WARN",
     [_FALLBACK, _DISABLED], [_AVOID_FALLBACK, _ENABLE_MXC]),
    ("[sandbox_workspace_write]\nnetwork_access = false\n", "unknown", "UNKNOWN", [_UNKNOWN], [_SET_ELEVATED]),
    ('[windows]\nsandbox = "PRIVATE-MARKER"\n', "unknown", "UNKNOWN", [_UNKNOWN], [_SET_ELEVATED]),
    (None, "unknown", "UNKNOWN", [_UNKNOWN], [_SET_ELEVATED]),
    ("not toml [", "unknown", "UNKNOWN", ["config.toml is unreadable"], []),
])
def test_windows_names_the_sandbox_mode_of_the_cx_home(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        config: str | None, mode: str, status: str, findings: list[str], fixes: list[dict[str, str]]) -> None:
    from peerhub.cli.app import main

    monkeypatch.setattr(sys, "platform", "win32")
    home, ws = tmp_path / "home", tmp_path / "ws"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    ws.mkdir()
    if config is not None:
        _write(codex_home / "config.toml", config)
    _write(home / ".gemini/antigravity-cli/settings.json", {"trustedWorkspaces": [str(ws)]})
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.chdir(ws)

    exit_code = 0 if status == "OK" else 4
    assert main(["diag", "permissions", "--json"]) == exit_code
    raw_json = capsys.readouterr().out
    report = json.loads(raw_json)
    cx = _peer(report, "cx")
    note = "only this home is read; an account-bound ask uses its own"
    if mode == "mxc":
        note += f". {_MXC_NOTE}"
    assert (report["schema_version"], report["status"], cx["status"]) == ("1.0", status, status)
    assert cx["windows_sandbox"] == {"home": str(codex_home), "mode": mode, "note": note}
    assert cx["findings"] == findings
    assert cx["fixes"] == fixes

    assert main(["diag", "permissions"]) == exit_code
    output = capsys.readouterr().out
    assert f"[windows] sandbox: {mode} ({codex_home}; {note})" in output
    for finding in findings:
        assert finding in output
    assert "PRIVATE-MARKER" not in raw_json and "PRIVATE-MARKER" not in output


@pytest.mark.parametrize("config", ['[windows]\nsandbox = "unelevated"\n', None])
def test_windows_finding_gives_the_setting_and_what_stays_true(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str | None) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    (tmp_path / "home/.codex").mkdir(parents=True)
    cx = _peer(_report(tmp_path, cx=config), "cx")
    (finding,) = cx["findings"]
    assert "set it to elevated" in finding and "127.0.0.1" in finding
    assert ("TCP" if config else "unknown") in finding
    assert cx["fixes"] == [{"set": "[windows] sandbox", "to": "elevated"}]
    _write(tmp_path / "home/.codex/config.toml", '[windows]\nsandbox = "elevated"\n')  # applying the fix clears it
    assert _peer(_report(tmp_path), "cx")["findings"] == []


@pytest.mark.parametrize(("mode", "settings", "sandbox_findings", "sandbox_fixes"), [
    ("unknown", "", [_UNKNOWN], [_SET_ELEVATED]),
    ("mxc", '[windows]\nsandbox = "mxc"\n', [], []),
    ("prefer_mxc", '[windows]\nsandbox = "prefer_mxc"\nallow_mxc = false\n',
     [_FALLBACK, _DISABLED], [_AVOID_FALLBACK, _ENABLE_MXC]),
])
def test_windows_keeps_the_writable_network_finding_and_reads_codex_home(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, settings: str,
        sandbox_findings: list[str], sandbox_fixes: list[dict[str, str]]) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    other = tmp_path / "account"
    _write(other / "config.toml", "[sandbox_workspace_write]\nnetwork_access = true\n" + settings)
    cx = _peer(permissions_report(env={"CODEX_HOME": str(other)}, home=tmp_path, workspace=tmp_path), "cx")
    assert cx["status"] == "WARN"
    assert cx["findings"] == ["writable lanes have network ([sandbox_workspace_write] network_access = true)",
                              *sandbox_findings]
    assert cx["fixes"] == [{"set": "[sandbox_workspace_write] network_access", "to": "false"}, *sandbox_fixes]
    assert (cx["windows_sandbox"]["home"], cx["windows_sandbox"]["mode"]) == (str(other), mode)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_documented_cx_baseline_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    text = (Path(__file__).resolve().parents[3] / "docs/permissions.md").read_text(encoding="utf-8")
    block = text.split("## cx (Codex)", 1)[1].split("```toml", 1)[1].split("```", 1)[0]
    cx = _peer(_report(tmp_path, cx=textwrap.dedent(block)), "cx")
    assert (cx["status"], cx["findings"]) == ("OK", [])
    assert "[windows]" in block and "network_access = false" in block


def test_windows_without_a_codex_home_is_not_a_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    cx = _peer(_report(tmp_path), "cx")
    assert cx == {"peer": "cx", "status": "OK", "files": [], "findings": [], "fixes": []}  # as cc without settings


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_config_that_is_not_utf8_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    path = tmp_path / "home/.codex/config.toml"
    path.parent.mkdir(parents=True)
    path.write_bytes('[windows]\nsandbox = "elevated"\n'.encode("utf-16"))  # PowerShell 5.1 redirection
    cx = _peer(_report(tmp_path), "cx")
    assert (cx["status"], cx["findings"]) == ("UNKNOWN", ["config.toml is unreadable"])


def test_other_platforms_have_no_windows_sandbox_text(tmp_path: Path) -> None:
    report = _report(tmp_path, cx='[windows]\nsandbox = "unelevated"\n')
    cx = _peer(report, "cx")
    assert cx["status"] == "OK" and cx["findings"] == [] and "windows_sandbox" not in cx
    assert "[windows]" not in format_permissions(report)
