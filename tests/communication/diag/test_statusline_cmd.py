"""Settings ownership and preservation for the statusline installer."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from peerhub.cli.statusline_install import (
    SettingsError,
    build_statusline_entry,
    install_statusline,
    is_our_entry,
    splice_statusline,
    statusline_status,
    uninstall_statusline,
    user_settings_path,
)


@pytest.mark.parametrize(("name", "raw"), [
    ("empty", b"{}"),
    ("empty_crlf", b"{\r\n}\r\n"),
    ("bom_4spaces_single", b'\xef\xbb\xbf{\r\n    "a": 1\r\n}\r\n'),
    ("tabs_multiple", b'{\n\t"a": 1,\n\t"b": 2\n}\n'),
])
def test_splice_add_preserves_other_bytes(name: str, raw: bytes) -> None:
    entry = {"type": "command", "command": "peerhub statusline --glyphs unicode"}
    out = splice_statusline(raw, entry)
    assert out.startswith(b"\xef\xbb\xbf") == raw.startswith(b"\xef\xbb\xbf")
    parsed = json.loads(out.decode("utf-8-sig"))
    old = json.loads(raw.decode("utf-8-sig"))
    assert parsed == {**old, "statusLine": entry}
    if b"\r\n" in raw:
        assert b"\r\n" in out
    if b"\t" in raw:
        assert b'\t"a": 1' in out


@pytest.mark.parametrize("raw", [
    b'{"statusLine": {"type": "command", "command": "old"}}',
    b'{\n  "statusLine": {"type": "command", "command": "old"},\n  "b": 2\n}\n',
    b'{\n  "a": 1,\n  "statusLine": {"type": "command", "command": "old"},\n  "b": 2\n}\n',
    b'{\n  "a": 1,\n  "statusLine": {"type": "command", "command": "old"}\n}\n',
])
def test_splice_remove_first_middle_last_only(raw: bytes) -> None:
    out = splice_statusline(raw, None)
    old = json.loads(raw.decode("utf-8-sig"))
    old.pop("statusLine")
    assert json.loads(out.decode("utf-8-sig")) == old


def test_install_idempotent_foreign_uninstall_and_dry_run(tmp_path: Path) -> None:
    settings = tmp_path / ".claude" / "settings.json"
    now = datetime(2026, 12, 25, 12, 0, 0, 123456)

    # dry-run creates nothing
    rc, msg = install_statusline(settings, dry_run=True, now_fn=lambda: now, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 0 and not settings.exists() and "statusLine" in msg

    # install creates file
    rc, msg = install_statusline(settings, now_fn=lambda: now, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 0 and settings.exists()
    first_bytes = settings.read_bytes()

    # idempotent: no write, no backup
    rc, msg = install_statusline(settings, now_fn=lambda: now, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 0 and "already installed" in msg
    assert list(settings.parent.glob("settings.json.bak-*")) == []

    # change flags -> updates and backs up
    rc, _ = install_statusline(settings, max_lines=3, now_fn=lambda: now, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 0
    assert len(list(settings.parent.glob("settings.json.bak-*"))) == 1
    assert "--max-lines 3" in settings.read_text(encoding="utf-8")

    # status sees installed
    rc, status_msg = statusline_status(settings, cwd=tmp_path)
    assert rc == 0 and "installed" in status_msg

    # uninstall removes ours
    rc, _ = uninstall_statusline(settings, now_fn=lambda: datetime(2026, 12, 25, 12, 0, 1, 0))
    assert rc == 0
    assert "statusLine" not in json.loads(settings.read_text(encoding="utf-8"))

    # uninstall again -> says not installed, exit 0
    rc, msg = uninstall_statusline(settings)
    assert rc == 0 and "not installed" in msg.lower()

    # foreign entry refused without --force, kept by uninstall
    settings.write_bytes(b'{"statusLine": {"type": "command", "command": "custom"}}\n')
    rc, _ = install_statusline(settings, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 2
    rc, msg = statusline_status(settings, cwd=tmp_path)
    assert rc == 0 and "foreign entry" in msg
    rc, _ = uninstall_statusline(settings)
    assert rc == 2

    # --force replaces foreign entry
    rc, _ = install_statusline(settings, force=True, now_fn=lambda: datetime(2026, 12, 25, 12, 0, 2, 0), which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 0
    assert is_our_entry(json.loads(settings.read_text(encoding="utf-8"))["statusLine"])


@pytest.mark.parametrize("bad_bytes", [
    b"{not json",
    b"[]",
    b'{"statusLine": 1, "statusLine": 2}',
])
def test_install_refuses_bad_settings_with_exit_2(tmp_path: Path, bad_bytes: bytes) -> None:
    settings = tmp_path / "settings.json"
    settings.write_bytes(bad_bytes)
    rc, _ = install_statusline(settings, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 2
    assert settings.read_bytes() == bad_bytes


def test_user_settings_path_respects_claude_config_dir(tmp_path: Path) -> None:
    assert user_settings_path({"CLAUDE_CONFIG_DIR": str(tmp_path)}) == tmp_path / "settings.json"


def test_status_names_project_override(tmp_path: Path) -> None:
    user_settings = tmp_path / "user" / "settings.json"
    user_settings.parent.mkdir()
    user_settings.write_bytes(json.dumps({"statusLine": build_statusline_entry(launcher=tmp_path / "peerhub")}).encode())
    proj = tmp_path / "repo"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.local.json").write_bytes(b'{"statusLine": {"type": "command", "command": "x"}}')
    rc, msg = statusline_status(user_settings, cwd=proj)
    assert rc == 0 and "settings.local.json" in msg


@pytest.mark.parametrize("raw", [b"{   }", b"\xef\xbb\xbf \r\n{ \r\n\t  }\r\n"])
def test_blank_settings_splice_is_reversible(raw: bytes) -> None:
    entry = {"type": "command", "command": "fixture"}
    out = splice_statusline(raw, entry)
    assert out.endswith(raw.split(b"{", 1)[1])
    assert splice_statusline(out, None) == raw


def test_splice_refuses_non_json_constants() -> None:
    with pytest.raises(SettingsError, match="invalid JSON"):
        splice_statusline(b'{"other": NaN}', {"type": "command", "command": "fixture"})


def test_unreadable_settings_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(path: Path) -> bytes:
        raise PermissionError("fixture settings unreadable")

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    settings = Path("fixture-settings.json")
    assert install_statusline(settings)[0] == 2
    assert uninstall_statusline(settings)[0] == 2
    rc, message = statusline_status(settings, cwd=Path("fixture-project"))
    assert rc == 2 and "unreadable" in message


def test_install_uninstall_preserves_blank_settings(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    original = b" \r\n{ \r\n\t  }\r\n"
    settings.write_bytes(original)
    assert install_statusline(settings, which_fn=lambda _: str(tmp_path / "peerhub"))[0] == 0
    assert uninstall_statusline(settings)[0] == 0
    assert settings.read_bytes() == original


@pytest.mark.parametrize(("platform", "spaced", "git_bash", "expected_prefix"), [
    ("linux", False, None, ""),
    ("linux", True, None, "'"),
    ("win32", False, None, ""),
    ("win32", True, None, "& '"),
    ("win32", True, "configured", "'"),
    ("win32", True, "git-path", "'"),
    ("win32", True, "ProgramFiles", "'"),
    ("win32", True, "ProgramFiles(x86)", "'"),
    ("win32", True, "LOCALAPPDATA", "'"),
])
def test_launcher_quoting(platform: str, spaced: bool, git_bash: str | None, expected_prefix: str,
                          monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path("/statusline-fixture").absolute()
    launcher = root / ("with space" if spaced else "bin") / "peerhub"
    env: dict[str, str] = {}
    git = root / "Git" / "cmd" / "git.exe"
    if git_bash == "configured":
        bash = root / "configured-bash.exe"
        env["CLAUDE_CODE_GIT_BASH_PATH"] = str(bash)
    elif git_bash == "git-path":
        bash = git.parent.parent / "bin" / "bash.exe"
    elif git_bash:
        env[git_bash] = str(root)
        parent = root / "Programs" if git_bash == "LOCALAPPDATA" else root
        bash = parent / "Git" / "bin" / "bash.exe"
    else:
        # Missing override and a PATH bash alone do not qualify as Git Bash.
        env["CLAUDE_CODE_GIT_BASH_PATH"] = str(root / "missing.exe")
        bash = root / "bash.exe"
    monkeypatch.setattr(Path, "is_file", lambda p: p == bash)
    programs = {"bash": str(bash), "bash.exe": str(bash)}
    if git_bash == "git-path":
        programs.update(git=str(git), **{"git.exe": str(git)})
    entry = build_statusline_entry(launcher=launcher, max_lines=3, platform=platform,
                                   env=env, which_fn=programs.get)
    suffix = "'" if expected_prefix else ""
    assert entry["command"] == (
        f"{expected_prefix}{launcher.as_posix()}{suffix} statusline --peerhub-entry --glyphs unicode --max-lines 3"
    )
    assert is_our_entry(entry)


def test_ownership_checks_whole_command_and_status_checks_launcher(tmp_path: Path) -> None:
    other = tmp_path / "different" / "peerhub"
    entry = build_statusline_entry(launcher=other, platform="linux", env={})
    command = entry["command"]
    assert is_our_entry(entry)
    for foreign in (f"ENV=1 {command}", f"{command} && another", f"{command}\n"):
        assert not is_our_entry({**entry, "command": foreign})
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": {**entry, "command": f"ENV=1 {command}"}}), encoding="utf-8")
    assert install_statusline(settings, which_fn=lambda _: str(other))[0] == 2
    assert uninstall_statusline(settings)[0] == 2
    settings.write_text(json.dumps({"statusLine": entry}), encoding="utf-8")
    rc, msg = statusline_status(settings, cwd=tmp_path)
    assert rc == 0 and "installed" in msg and command in msg and "install" in msg.splitlines()[-1]
    other.parent.mkdir()
    other.touch()
    assert "missing" not in statusline_status(settings, cwd=tmp_path)[1]


@pytest.mark.parametrize("launcher", [None, "peer'hub"])
def test_install_refuses_missing_or_unquotable_launcher(tmp_path: Path, launcher: str | None) -> None:
    settings = tmp_path / "settings.json"
    rc, _ = install_statusline(settings, which_fn=lambda _: str(tmp_path / launcher) if launcher else None)
    assert rc == 2 and not settings.exists()
