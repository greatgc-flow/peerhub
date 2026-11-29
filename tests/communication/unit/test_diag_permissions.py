"""#518: the static peer permission check flags the risks docs/permissions.md describes, and only those."""
from __future__ import annotations

import json
from pathlib import Path

from peerhub.extensions.diag_permissions import format_permissions, permissions_report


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


def test_cli_prints_text_and_json_and_exits_four_on_findings(tmp_path: Path, monkeypatch, capsys) -> None:
    from peerhub.cli.app import main

    home = tmp_path / "home"
    _write(home / ".codex/config.toml", "[sandbox_workspace_write]\nnetwork_access = true\n")
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(tmp_path)
    assert main(["diag", "permissions", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["status"] == "WARN"
