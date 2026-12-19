"""#1250: a resumed writable cx ask keeps the config writable_roots a fresh one gets through `--add-dir`."""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters import SPECS
from tests.communication.adapters.conftest import FAKE

PREFIX = "sandbox_workspace_write.writable_roots="


def _roots(argv: list[str]) -> list[str]:
    [value] = [arg.removeprefix(PREFIX) for arg in argv if arg.startswith(PREFIX)]
    return tomllib.loads("v=" + value)["v"]


def _home(tmp_path: Path, text: str) -> Path:
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(text, encoding="utf-8")
    return home


def test_config_roots_come_first_and_nothing_is_added(tmp_path: Path) -> None:
    home = _home(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/cfg/a', '/cfg/b']\n")
    notes: list[str] = []
    cx = SPECS["cx"]
    merged = cx.resume_roots(("/ask/x", "/cfg/a"), {"CODEX_HOME": str(home)}, str(tmp_path), lambda e, **k: notes.append(e))
    assert merged == ("/cfg/a", "/cfg/b", "/ask/x") and not notes
    assert _roots(cx.argv(None, None, "q", writable=True, vendor_session_id="s", add_dirs=merged)) == list(merged)


def test_missing_config_or_no_roots_keeps_the_ask_roots(tmp_path: Path) -> None:
    cx = SPECS["cx"]
    note = lambda *a, **k: None  # noqa: E731
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": str(tmp_path / "none")}, str(tmp_path), note) == ("/ask",)
    home = _home(tmp_path, "model = 'x'\n")
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": str(home)}, str(tmp_path), note) == ("/ask",)


def test_home_comes_from_the_child_environment_and_names_are_exact_off_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cx = SPECS["cx"]
    note = lambda *a, **k: None  # noqa: E731
    (tmp_path / "h" / ".codex").mkdir(parents=True)
    (tmp_path / "h" / ".codex" / "config.toml").write_text("[sandbox_workspace_write]\nwritable_roots = ['/cfg']\n", encoding="utf-8")
    var = "USERPROFILE" if sys.platform == "win32" else "HOME"
    assert cx.resume_roots(("/ask",), {var: str(tmp_path / "h")}, str(tmp_path), note) == ("/cfg", "/ask")
    monkeypatch.setattr("peerhub.extensions.adapters.cx.sys", type("S", (), {"platform": "linux"}))
    home = _home(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/cfg']\n")
    assert cx.resume_roots(("/ask",), {"codex_home": str(home)}, str(tmp_path), note) == ("/ask",)


@pytest.mark.parametrize("text", ["not = [toml", "[sandbox_workspace_write]\nwritable_roots = [1]\n",
                                  "[sandbox_workspace_write]\nwritable_roots = 'x'\n",
                                  "sandbox_workspace_write = 'bad'\n"])
def test_unreadable_config_fails_safe_with_a_note(tmp_path: Path, text: str) -> None:
    home = _home(tmp_path, text)
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": str(home)}, str(tmp_path), lambda e, **k: notes.append(e))
    assert out == ("/ask",) and notes == ["config_roots_unread"]


def test_relative_codex_home_resolves_against_the_workspace(tmp_path: Path) -> None:
    _home(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/cfg']\n")
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": "codex-home"}, str(tmp_path), lambda *a, **k: None) == ("/cfg", "/ask")


def test_read_only_resume_and_fresh_argv_are_unchanged() -> None:
    cx = SPECS["cx"]
    read_only = cx.argv(None, None, "q", writable=False, vendor_session_id="s", add_dirs=("/x",))
    assert not any(arg.startswith(PREFIX) for arg in read_only)
    fresh = cx.argv(None, None, "q", writable=True, add_dirs=("/x",))
    assert fresh[fresh.index("--add-dir") + 1] == "/x" and not any(a.startswith(PREFIX) for a in fresh)
    assert cx.enforces_read_only(cx.argv(None, None, "q", writable=False))
    assert not cx.enforces_read_only(read_only)


def test_resumed_ask_launch_carries_the_config_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import ask as ask_mod

    repo, lane = tmp_path / "repo", tmp_path / "lane"
    repo.mkdir()
    lane.mkdir()
    cfg_root = str(tmp_path / "cfgroot")
    home = _home(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{json.dumps(cfg_root)}]\n")
    log = tmp_path / "launch.jsonl"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(ask_mod, "build_ask_target", lambda kind, workspace, **options: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, FAKE], timeout_s=120, writable=True,
        add_dirs=options.get("add_dirs", ()), env_extra={"FAKE_KIND": kind, "FAKE_LAUNCH_LOG": str(log)}))
    db = tmp_path / "store" / "core.db"
    for n in ("one", "two"):
        got = ask_mod.ask(db, "cx", n, workspace=repo, writable=True, add_dirs=[lane], stream_id="lane", request_id=n)
        assert got["status"] == "delivered"
    fresh, resumed = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert "--add-dir" in fresh and "resume" in resumed
    roots = _roots(resumed)
    assert roots[0] == cfg_root and str(lane.resolve()) in roots


def _project(tmp_path: Path, project_text: str | None, trust: str | None, *, nested: bool = False) -> tuple[Path, Path, str]:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    work = root / "sub" if nested else root
    work.mkdir(exist_ok=True)
    if project_text is not None:
        (root / ".codex").mkdir()
        (root / ".codex" / "config.toml").write_text(project_text, encoding="utf-8")
    projects = f"[projects.{json.dumps(str(root))}]\ntrust_level = '{trust}'\n" if trust else ""
    home = _home(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/user']\n" + projects)
    return root, work, str(home)


def test_trusted_project_roots_replace_the_user_roots_like_a_fresh_layer(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/proj']\n", "trusted", nested=True)
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == ("/proj", "/ask") and not notes


def test_project_without_roots_keeps_the_user_roots(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "model = 'x'\n", "trusted")
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda *a, **k: None) == ("/user", "/ask")


@pytest.mark.parametrize("trust", [None, "untrusted"])
def test_untrusted_project_config_is_ignored_with_a_note(tmp_path: Path, trust: str | None) -> None:
    _, work, home = _project(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/proj']\n", trust)
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == ("/user", "/ask") and notes == ["project_roots_skipped"]


def test_unreadable_project_config_keeps_the_user_roots_with_a_note(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "not = [toml", "trusted")
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == ("/user", "/ask") and notes == ["project_roots_skipped"]


def test_no_project_config_is_silent(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, None, "trusted")
    notes: list[str] = []
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e)) == ("/user", "/ask")
    assert not notes


def test_explicitly_untrusted_workspace_inside_a_trusted_root_is_ignored(tmp_path: Path) -> None:
    root, work, home = _project(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/proj']\n", "trusted", nested=True)
    config = Path(home) / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + f"[projects.{json.dumps(str(work))}]\ntrust_level = 'untrusted'\n",
                      encoding="utf-8")
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == ("/user", "/ask") and notes == ["project_roots_skipped"]


def test_nearest_layer_wins_falls_through_and_empty_clears(tmp_path: Path) -> None:
    root, work, home = _project(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/root']\n", "trusted", nested=True)
    (work / ".codex").mkdir()
    layer = work / ".codex" / "config.toml"
    cx = SPECS["cx"]
    run = lambda: cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda *a, **k: None)  # noqa: E731
    layer.write_text("[sandbox_workspace_write]\nwritable_roots = ['/near']\n", encoding="utf-8")
    assert run() == ("/near", "/ask")
    layer.write_text("model = 'x'\n", encoding="utf-8")
    assert run() == ("/root", "/ask")
    layer.write_text("[sandbox_workspace_write]\nwritable_roots = []\n", encoding="utf-8")
    assert run() == ("/ask",)


def test_invalid_project_root_markers_skip_the_project_layer(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "[sandbox_workspace_write]\nwritable_roots = ['/proj']\n", "trusted")
    config = Path(home) / "config.toml"
    config.write_text("project_root_markers = 'x'\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == ("/user", "/ask") and notes == ["project_roots_skipped"]
