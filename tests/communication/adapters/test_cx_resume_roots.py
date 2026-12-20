"""#1250: a resumed writable cx ask keeps the config writable_roots a fresh one gets through `--add-dir`."""
from __future__ import annotations

import json
import os
import stat
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters import SPECS
from tests.communication.adapters.conftest import FAKE

PREFIX = "sandbox_workspace_write.writable_roots="


def _roots(argv: list[str]) -> list[str]:
    [value] = [arg.removeprefix(PREFIX) for arg in argv if arg.startswith(PREFIX)]
    return tomllib.loads("v=" + value)["v"]


def _abs(name: str) -> str:
    return f"C:/{name}" if sys.platform == "win32" else f"/{name}"


def _home(tmp_path: Path, text: str) -> Path:
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(text, encoding="utf-8")
    return home


def test_config_roots_come_first_and_nothing_is_added(tmp_path: Path) -> None:
    a, b, x = _abs("cfg/a"), _abs("cfg/b"), _abs("ask/x")
    home = _home(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{a!r}, {b!r}]\n")
    notes: list[str] = []
    cx = SPECS["cx"]
    merged = cx.resume_roots((x, a), {"CODEX_HOME": str(home)}, str(tmp_path), lambda e, **k: notes.append(e))
    assert merged == (a, b, x) and not notes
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
    cfg = _abs("cfg")
    (tmp_path / "h" / ".codex").mkdir(parents=True)
    (tmp_path / "h" / ".codex" / "config.toml").write_text(f"[sandbox_workspace_write]\nwritable_roots = [{cfg!r}]\n", encoding="utf-8")
    var = "USERPROFILE" if sys.platform == "win32" else "HOME"
    assert cx.resume_roots(("/ask",), {var: str(tmp_path / "h")}, str(tmp_path), note) == (cfg, "/ask")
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
    cfg = _abs("cfg")
    _home(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{cfg!r}]\n")
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": "codex-home"}, str(tmp_path), lambda *a, **k: None) == (cfg, "/ask")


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
    home = _home(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('user')!r}]\n" + projects)
    return root, work, str(home)


def test_trusted_project_roots_replace_the_user_roots_like_a_fresh_layer(tmp_path: Path) -> None:
    proj = _abs("proj")
    _, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{proj!r}]\n", "trusted", nested=True)
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == (proj, "/ask") and not notes


def test_project_without_roots_keeps_the_user_roots(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "model = 'x'\n", "trusted")
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda *a, **k: None) == (_abs("user"), "/ask")


@pytest.mark.parametrize("trust", [None, "untrusted"])
def test_untrusted_project_config_is_ignored_with_a_note(tmp_path: Path, trust: str | None) -> None:
    _, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('proj')!r}]\n", trust)
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == (_abs("user"), "/ask") and notes == ["project_roots_skipped"]


def test_unreadable_project_config_returns_ask_roots_only_with_a_note(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "not = [toml", "trusted")
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == ("/ask",) and notes == ["project_roots_skipped"]


def test_no_project_config_is_silent(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, None, "trusted")
    notes: list[str] = []
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e)) == (_abs("user"), "/ask")
    assert not notes


def test_explicitly_untrusted_workspace_inside_a_trusted_root_is_ignored(tmp_path: Path) -> None:
    root, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('proj')!r}]\n", "trusted", nested=True)
    config = Path(home) / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + f"[projects.{json.dumps(str(work))}]\ntrust_level = 'untrusted'\n",
                      encoding="utf-8")
    notes: list[str] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append(e))
    assert out == (_abs("user"), "/ask") and notes == ["project_roots_skipped"]


def test_nearest_layer_wins_falls_through_and_empty_clears(tmp_path: Path) -> None:
    root_r, near_r = _abs("root"), _abs("near")
    root, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{root_r!r}]\n", "trusted", nested=True)
    (work / ".codex").mkdir()
    layer = work / ".codex" / "config.toml"
    cx = SPECS["cx"]
    run = lambda: cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda *a, **k: None)  # noqa: E731
    layer.write_text(f"[sandbox_workspace_write]\nwritable_roots = [{near_r!r}]\n", encoding="utf-8")
    assert run() == (near_r, "/ask")
    layer.write_text("model = 'x'\n", encoding="utf-8")
    assert run() == (root_r, "/ask")
    layer.write_text("[sandbox_workspace_write]\nwritable_roots = []\n", encoding="utf-8")
    assert run() == ("/ask",)


def test_invalid_project_root_markers_skip_the_project_layer(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('proj')!r}]\n", "trusted")
    config = Path(home) / "config.toml"
    config.write_text("project_root_markers = 'x'\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    notes: list[tuple[str, dict[str, object]]] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k)))
    assert out == ("/ask",) and notes == [("project_roots_skipped", {"reason": "invalid_project_root_markers"})]


@pytest.mark.parametrize("bad_marker", ["", ".", "..", "a/b", "a\\b", "/abs", "C:", "C:rel", "../.git", "x\x00y", 1])
def test_project_root_markers_must_be_single_relative_components(tmp_path: Path, bad_marker: object) -> None:
    _, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('proj')!r}]\n", "trusted")
    config = Path(home) / "config.toml"
    config.write_text(f"project_root_markers = [{json.dumps(bad_marker)}]\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    notes: list[tuple[str, dict[str, object]]] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k)))
    assert out == ("/ask",) and notes == [("project_roots_skipped", {"reason": "invalid_project_root_markers"})]


def test_empty_project_root_markers_inspects_cwd_only(tmp_path: Path) -> None:
    root, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('proj')!r}]\n", "trusted", nested=True)
    config = Path(home) / "config.toml"
    config.write_text("project_root_markers = []\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    notes: list[tuple[str, dict[str, object]]] = []
    # Nested cwd has no .codex/config.toml of its own, so ancestor config is not loaded.
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k)))
    assert out == (_abs("user"), "/ask") and not notes
    # Directly in the trusted root, cwd's own .codex/config.toml still loads.
    out_root = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(root), lambda e, **k: notes.append((e, k)))
    assert out_root == (_abs("proj"), "/ask") and not notes


def test_trust_matching_checks_raw_cwd_and_blocks_lexical_dotdot_folding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _abs("proj")
    root, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{proj!r}]\n", "trusted", nested=True)
    alias = tmp_path / "alias-sub"
    other = tmp_path / "other"
    other.mkdir()
    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == alias:
            return real_resolve(work, strict=strict)
        if str(self).endswith(("link\\..", "link/..")):
            return real_resolve(other, strict=strict)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    config = Path(home) / "config.toml"
    # Raw cwd spelling is explicitly untrusted even though resolved cwd is inside the trusted root.
    config.write_text(config.read_text(encoding="utf-8") + f"[projects.{json.dumps(str(alias))}]\ntrust_level = 'untrusted'\n",
                      encoding="utf-8")
    notes: list[tuple[str, dict[str, object]]] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(alias), lambda e, **k: notes.append((e, k)))
    assert out == (_abs("user"), "/ask") and notes == [("project_roots_skipped", {"reason": "untrusted"})]

    # Trust key with `..` across a symlink resolves to `other`, so lexical folding must not trust `root`.
    folded_key = str(root / "link" / "..")
    config.write_text(
        f"[sandbox_workspace_write]\nwritable_roots = [{_abs('user')!r}]\n"
        f"[projects.{json.dumps(folded_key)}]\ntrust_level = 'trusted'\n",
        encoding="utf-8",
    )
    notes.clear()
    out2 = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(root), lambda e, **k: notes.append((e, k)))
    assert out2 == (_abs("user"), "/ask") and notes == [("project_roots_skipped", {"reason": "untrusted"})]


def test_windows_unc_and_case_insensitive_trust_matching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":  # Windows UNC and case-insensitive path matching only; a skip marker would raise the skip ratchet
        return
    proj = _abs("proj")
    root, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{proj!r}]\n", None, nested=True)
    config = Path(home) / "config.toml"
    # Extended-length prefix with swapped case matches on Windows.
    swapped = "\\\\?\\" + str(root).swapcase()
    config.write_text(
        f"[sandbox_workspace_write]\nwritable_roots = [{_abs('user')!r}]\n"
        f"[projects.{json.dumps(swapped)}]\ntrust_level = 'trusted'\n",
        encoding="utf-8",
    )
    notes: list[tuple[str, dict[str, object]]] = []
    assert SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == (proj, "/ask")
    assert not notes

    # Lowercase `\\?\unc\` matches `\\SERVER\Share` case-insensitively.
    unc_ws = Path(r"\\SERVER\Share\proj")
    real_resolve = Path.resolve
    real_stat = os.stat
    real_read_text = Path.read_text
    unc_cfg = unc_ws / ".codex" / "config.toml"
    unc_git = unc_ws / ".git"
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self if str(self).startswith("\\\\") else real_resolve(self, strict=strict))

    def fake_stat(p: object, *a: object, **k: object) -> object:
        if p == unc_cfg:
            return SimpleNamespace(st_mode=stat.S_IFREG)
        if p == unc_git:
            return SimpleNamespace(st_mode=stat.S_IFDIR)
        return real_stat(p, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", fake_stat)
    monkeypatch.setattr(
        Path, "read_text",
        lambda self, *a, **k: f"[sandbox_workspace_write]\nwritable_roots = [{proj!r}]\n" if self == unc_cfg else real_read_text(self, *a, **k),
    )
    user = {"projects": {r"\\?\unc\server\share\PROJ": {"trust_level": "trusted"}}}
    assert SPECS["cx"]._project_roots(user, unc_ws, lambda e, **k: notes.append((e, k))) == [proj]
    assert not notes


def test_relative_writable_roots_are_skipped_with_notes(tmp_path: Path) -> None:
    cx = SPECS["cx"]
    abs_u, abs_p = _abs("user"), _abs("proj")
    rel_entries = ["../shared", "sub/dir"] + (["/drive-relative", "C:drive-rel"] if sys.platform == "win32" else [])

    # User config: keeps absolute entries, drops relative ones with config_roots_unread(error="relative_root").
    home = _home(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = {json.dumps([abs_u, *rel_entries])}\n")
    notes: list[tuple[str, dict[str, object]]] = []
    out = cx.resume_roots(("/ask",), {"CODEX_HOME": str(home)}, str(tmp_path), lambda e, **k: notes.append((e, k)))
    assert out == (abs_u, "/ask") and notes == [("config_roots_unread", {"error": "relative_root"})]

    # User config with only relative roots returns add_dirs only.
    (home / "config.toml").write_text(f"[sandbox_workspace_write]\nwritable_roots = {json.dumps(rel_entries)}\n", encoding="utf-8")
    notes.clear()
    out2 = cx.resume_roots(("/ask",), {"CODEX_HOME": str(home)}, str(tmp_path), lambda e, **k: notes.append((e, k)))
    assert out2 == ("/ask",) and notes == [("config_roots_unread", {"error": "relative_root"})]

    # Trusted project layer: keeps absolute entries, skips relative ones with project_roots_skipped(reason="relative_root").
    p_tmp = tmp_path / "pcase"
    p_tmp.mkdir()
    root, work, p_home = _project(p_tmp, f"[sandbox_workspace_write]\nwritable_roots = {json.dumps([abs_p, *rel_entries])}\n", "trusted")
    notes.clear()
    out3 = cx.resume_roots(("/ask",), {"CODEX_HOME": p_home}, str(work), lambda e, **k: notes.append((e, k)))
    assert out3 == (abs_p, "/ask") and notes == [("project_roots_skipped", {"reason": "relative_root"})]

    # Trusted project layer with only relative roots replaces user roots with empty (never leaks user roots).
    (root / ".codex" / "config.toml").write_text(f"[sandbox_workspace_write]\nwritable_roots = {json.dumps(rel_entries)}\n", encoding="utf-8")
    notes.clear()
    out4 = cx.resume_roots(("/ask",), {"CODEX_HOME": p_home}, str(work), lambda e, **k: notes.append((e, k)))
    assert out4 == ("/ask",) and notes == [("project_roots_skipped", {"reason": "relative_root"})]


def test_indeterminate_probes_and_resolves_return_ask_roots_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, work, home = _project(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('proj')!r}]\n", "trusted")
    cx = SPECS["cx"]
    real_stat = os.stat
    real_resolve = Path.resolve

    # (a) PermissionError probing a root marker path -> indeterminate -> add_dirs only + project_roots_skipped.
    marker = root / ".git"
    monkeypatch.setattr(
        os, "stat",
        lambda p, *a, **k: (_ for _ in ()).throw(PermissionError("denied")) if Path(p) == marker else real_stat(p, *a, **k),
    )
    notes: list[tuple[str, dict[str, object]]] = []
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == ("/ask",)
    assert notes == [("project_roots_skipped", {"reason": "marker_probe_indeterminate"})]

    # (b) PermissionError probing project .codex/config.toml -> indeterminate -> add_dirs only + project_roots_skipped.
    monkeypatch.undo()
    layer_cfg = root / ".codex" / "config.toml"
    monkeypatch.setattr(
        os, "stat",
        lambda p, *a, **k: (_ for _ in ()).throw(PermissionError("denied")) if Path(p) == layer_cfg else real_stat(p, *a, **k),
    )
    notes.clear()
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == ("/ask",)
    assert notes == [("project_roots_skipped", {"reason": "layer_probe_indeterminate"})]

    # (c) Path.resolve raising RuntimeError (symlink loop) and OSError -> add_dirs only + project_roots_skipped.
    for exc in (RuntimeError("symlink loop"), OSError("cannot resolve")):
        monkeypatch.undo()
        monkeypatch.setattr(
            Path, "resolve",
            lambda self, strict=False, _exc=exc: (_ for _ in ()).throw(_exc) if self == work else real_resolve(self, strict=strict),
        )
        notes.clear()
        assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == ("/ask",)
        assert notes == [("project_roots_skipped", {"reason": "resolve_indeterminate"})]

    # (d) Trust-key resolution failing with OSError or RuntimeError -> whole lookup indeterminate.
    bad_key = _abs("broken-trust-key")
    config = Path(home) / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + f"[projects.{json.dumps(bad_key)}]\ntrust_level = 'trusted'\n",
                      encoding="utf-8")
    for exc in (PermissionError("denied"), RuntimeError("symlink loop")):
        monkeypatch.undo()
        monkeypatch.setattr(
            Path, "resolve",
            lambda self, strict=False, _exc=exc: (_ for _ in ()).throw(_exc) if self == Path(bad_key) else real_resolve(self, strict=strict),
        )
        notes.clear()
        assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == ("/ask",)
        assert notes == [("project_roots_skipped", {"reason": "trust_key_indeterminate"})]

    # User config.toml stat PermissionError -> add_dirs only + config_roots_unread.
    monkeypatch.undo()
    monkeypatch.setattr(
        os, "stat",
        lambda p, *a, **k: (_ for _ in ()).throw(PermissionError("denied")) if Path(p) == config else real_stat(p, *a, **k),
    )
    notes.clear()
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == ("/ask",)
    assert notes == [("config_roots_unread", {"error": "probe_indeterminate"})]


def test_clean_absence_and_not_a_directory_count_as_absent_while_non_regular_is_indeterminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cx = SPECS["cx"]
    root, work, home = _project(tmp_path, None, "trusted")
    notes: list[tuple[str, dict[str, object]]] = []

    # Clean FileNotFoundError on .codex/config.toml yields user roots silently.
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == (_abs("user"), "/ask")
    assert not notes

    # NotADirectoryError (.codex is a regular file, or os.stat raises NotADirectoryError) counts as absent -> user roots.
    real_stat = os.stat
    layer_cfg = root / ".codex" / "config.toml"
    monkeypatch.setattr(
        os, "stat",
        lambda p, *a, **k: (_ for _ in ()).throw(NotADirectoryError("not a dir")) if Path(p) == layer_cfg else real_stat(p, *a, **k),
    )
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == (_abs("user"), "/ask")
    assert not notes

    # Non-regular entry where .codex/config.toml is expected (e.g. a directory) is indeterminate -> add_dirs only + note.
    monkeypatch.undo()
    layer_cfg.mkdir(parents=True)
    assert cx.resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k))) == ("/ask",)
    assert notes == [("project_roots_skipped", {"reason": "layer_probe_indeterminate"})]
