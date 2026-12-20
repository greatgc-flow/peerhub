"""#1250: a resumed writable cx ask keeps the config writable_roots a fresh one gets through `--add-dir`."""
from __future__ import annotations

import json
import os
import stat
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters import SPECS
from tests.communication.adapters.conftest import FAKE

PREFIX = "sandbox_workspace_write.writable_roots="
LINK_STAT = os.stat_result((stat.S_IFLNK, 0, 0, 0, 0, 0, 0, 0, 0, 0))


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
    monkeypatch.setattr("peerhub.extensions.adapters.cx._windows_profile", lambda: tmp_path / "h")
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


def _project(tmp_path: Path, project_text: str | None, *, nested: bool = False) -> tuple[Path, Path, str]:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    work = root / "sub" if nested else root
    work.mkdir(exist_ok=True)
    if project_text is not None:
        (root / ".codex").mkdir()
        (root / ".codex" / "config.toml").write_text(project_text, encoding="utf-8")
    home = _home(tmp_path, f"[sandbox_workspace_write]\nwritable_roots = [{_abs('user')!r}]\n")
    return root, work, str(home)


def _resume(home: str, work: Path) -> tuple[tuple[str, ...], list[tuple[str, dict[str, object]]]]:
    notes: list[tuple[str, dict[str, object]]] = []
    out = SPECS["cx"].resume_roots(("/ask",), {"CODEX_HOME": home}, str(work), lambda e, **k: notes.append((e, k)))
    return out, notes


def _stub_stat(monkeypatch: pytest.MonkeyPatch, name: str, path: Path, result: os.stat_result | OSError) -> None:
    original = getattr(os, name)

    def probe(candidate: object, *args: object, **kwargs: object) -> os.stat_result:
        if candidate == path:
            if isinstance(result, OSError):
                raise result
            return result
        return original(candidate, *args, **kwargs)

    monkeypatch.setattr(os, name, probe)


def _stub_dangling_link(monkeypatch: pytest.MonkeyPatch, link: Path) -> None:
    _stub_stat(monkeypatch, "stat", link, FileNotFoundError(str(link)))
    _stub_stat(monkeypatch, "lstat", link, LINK_STAT)


@pytest.mark.parametrize("profile_case", ["matches", "same-content", "known-folder-only", "different-content", "different-presence", "unresolved"])
def test_windows_default_home(monkeypatch: pytest.MonkeyPatch, profile_case: str) -> None:
    module = "peerhub.extensions.adapters.cx"
    profile = Path(_abs("peerhub-known-profile"))
    legacy = profile if profile_case == "matches" else Path(_abs("peerhub-env-profile"))
    home, legacy_home = profile / ".codex", legacy / ".codex"
    root = "C:/user-root"
    config = f"[sandbox_workspace_write]\nwritable_roots = [{root!r}]\n"
    files = {home / "config.toml": config}
    if profile_case not in {"known-folder-only", "different-presence"}:
        files[legacy_home / "config.toml"] = config if profile_case != "different-content" else config.replace(root, "C:/other-root")
    dirs = {path.parent for path in files} | ({legacy_home} if profile_case == "different-presence" else set())
    calls: list[Path] = []

    def resolve_profile() -> Path | None:
        calls.append(profile)
        return None if profile_case == "unresolved" else profile

    monkeypatch.setattr(module + ".sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(module + "._windows_profile", resolve_profile)
    monkeypatch.setattr(module + "._probe", lambda path, **kw: "present" if path in dirs or path in files else "absent")
    monkeypatch.setattr(module + "._resolve_path", lambda path: path)
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: files[path])
    notes: list[tuple[str, dict[str, object]]] = []
    work = _abs("peerhub-workspace")
    out = SPECS["cx"].resume_roots(("/ask",), {"userprofile": str(legacy)}, work, lambda e, **k: notes.append((e, k)))
    if profile_case in {"different-content", "different-presence", "unresolved"}:
        error = "windows_home_unresolved" if profile_case == "unresolved" else "windows_home_mismatch"
        assert (out, notes) == (("/ask",), [("config_roots_unread", {"error": error})])
    else:
        assert (out, notes) == ((root, "/ask"), [])
    assert calls == [profile]


@pytest.mark.parametrize("link_name", [".codex", "config.toml"])
def test_unfollowed_user_config_reparse_point(monkeypatch: pytest.MonkeyPatch, link_name: str) -> None:
    work = Path(_abs("peerhub-workspace"))
    home = Path(_abs("peerhub-test-home")) / ".codex"
    config = home / "config.toml"
    _stub_stat(monkeypatch, "stat", home, os.stat_result((stat.S_IFDIR, *(0,) * 9)))
    _stub_stat(monkeypatch, "stat", config, os.stat_result((stat.S_IFREG, *(0,) * 9)))
    # A Windows stat fallback can return the reparse entry with an ordinary file or directory mode.
    if link_name == ".codex":
        link, mode, tag = home, stat.S_IFDIR, stat.IO_REPARSE_TAG_MOUNT_POINT
    else:
        link, mode, tag = config, stat.S_IFREG, stat.IO_REPARSE_TAG_SYMLINK
    _stub_stat(monkeypatch, "stat", link, cast(os.stat_result, SimpleNamespace(st_mode=mode, st_reparse_tag=tag)))
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: "model = 'x'")
    monkeypatch.setattr("peerhub.extensions.adapters.cx._resolve_path", lambda path: path)
    assert _resume(str(home), work) == (("/ask",), [("config_roots_unread", {"error": "probe_indeterminate"})])


@pytest.mark.parametrize("directory_link", [True, False], ids=["codex-directory", "config-file"])
def test_dangling_user_symlink(tmp_path: Path, directory_link: bool) -> None:
    home = tmp_path / ".codex"
    link = home
    if not directory_link:
        home.mkdir()
        link /= "config.toml"
    try:
        link.symlink_to(tmp_path / "missing", target_is_directory=directory_link)
    except (NotImplementedError, OSError):
        pytest.skip("symlink creation is unavailable on this filesystem or account")
    assert _resume(str(home), tmp_path) == (("/ask",), [("config_roots_unread", {"error": "probe_indeterminate"})])


def test_clean_absence_of_every_project_layer_keeps_the_user_roots(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, None, nested=True)
    assert _resume(home, work) == ((_abs("user"), "/ask"), [])


@pytest.mark.parametrize("nested", [False, True])
def test_a_present_project_layer_gives_the_ask_roots_only(tmp_path: Path, nested: bool) -> None:
    _, work, home = _project(tmp_path, "[sandbox_workspace_write]\nwritable_roots = []\n", nested=nested)
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


def test_a_layer_in_the_workspace_below_the_root_is_found(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, None, nested=True)
    (work / ".codex").mkdir()
    (work / ".codex" / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    assert _resume(home, work)[0] == ("/ask",)


@pytest.mark.parametrize("bad_marker", ["", ".", "..", "a/b", "a\\b", "/abs", "C:", "../.git", "x\x00y", 1])
def test_invalid_project_root_markers_give_the_ask_roots_only(tmp_path: Path, bad_marker: object) -> None:
    _, work, home = _project(tmp_path, None)
    config = Path(home) / "config.toml"
    config.write_text(f"project_root_markers = [{json.dumps(bad_marker)}]\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "invalid_project_root_markers"})])


def test_empty_project_root_markers_still_inspect_ancestors(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, "model = 'x'\n", nested=True)
    config = Path(home) / "config.toml"
    config.write_text("project_root_markers = []\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


def test_ancestor_layer_without_a_matching_marker_gives_the_ask_roots_only(tmp_path: Path) -> None:
    work = tmp_path / "middle" / "workspace"
    work.mkdir(parents=True)
    home = _home(tmp_path, f'project_root_markers = [".hg"]\n[sandbox_workspace_write]\nwritable_roots = [{_abs("user")!r}]\n')
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    assert _resume(str(home), work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


def test_a_layer_above_the_marker_root_gives_the_ask_roots_only(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path / "outer" / "inner", None, nested=True)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


def test_a_regular_file_named_codex_does_not_supply_a_layer(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path, None, nested=True)
    (tmp_path / ".codex").write_text("not a directory", encoding="utf-8")
    assert _resume(home, work) == ((_abs("user"), "/ask"), [])


@pytest.mark.parametrize("alias", [False, True])
def test_ancestor_layer_matching_the_user_config_keeps_the_user_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias: bool
) -> None:
    _, work, home = _project(tmp_path, None, nested=True)
    layer_home = tmp_path.resolve() / ".codex"
    if alias:
        layer_home.mkdir()
        _stub_stat(monkeypatch, "stat", layer_home / "config.toml", os.stat(Path(home) / "config.toml"))
    else:
        Path(home).rename(layer_home)
        home = str(layer_home)
    assert _resume(home, work) == ((_abs("user"), "/ask"), [])


def test_a_matching_ancestor_does_not_hide_a_distinct_layer(tmp_path: Path) -> None:
    _, work, home = _project(tmp_path / "outer", None, nested=True)
    user_home = Path(home).with_name(".codex")
    Path(home).rename(user_home)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    assert _resume(str(user_home), work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


@pytest.mark.parametrize("marked", [True, False], ids=["marked-chain", "unmarked-workspace"])
def test_user_config_in_the_original_scan_counts_as_a_layer(tmp_path: Path, marked: bool) -> None:
    root, work, home = _project(tmp_path, None, nested=True)
    user_home = (root if marked else work) / ".codex"
    Path(home).rename(user_home)
    if not marked:
        config = user_home / "config.toml"
        config.write_text("project_root_markers = []\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    assert _resume(str(user_home), work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


def test_zero_inode_keeps_a_layer_even_when_stat_results_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, work, home = _project(tmp_path, None, nested=True)
    user_home = tmp_path.resolve() / ".codex"
    Path(home).rename(user_home)
    config = user_home / "config.toml"
    st = os.stat(config)
    _stub_stat(monkeypatch, "stat", config, os.stat_result((st.st_mode, 0, *st[2:])))
    assert _resume(str(user_home), work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_present"})])


def test_a_failed_layer_identity_check_gives_the_ask_roots_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, work, home = _project(tmp_path, None)
    layer = tmp_path.resolve() / ".codex" / "config.toml"
    layer.parent.mkdir()
    layer.write_text("model = 'x'\n", encoding="utf-8")
    original = os.stat
    probed = False

    def inaccessible(path: object, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal probed
        if path == layer:
            if probed:
                raise PermissionError("denied on identity check")
            probed = True
        return original(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", inaccessible)
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_probe_indeterminate"})])


@pytest.mark.parametrize("directory_link", [True, False], ids=["codex-directory", "config-file"])
def test_a_dangling_project_layer_link_gives_the_ask_roots_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory_link: bool
) -> None:
    _, work, home = _project(tmp_path, None)
    link = work.resolve() / ".codex"
    if not directory_link:
        link.mkdir()
        link /= "config.toml"
    _stub_dangling_link(monkeypatch, link)
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "layer_probe_indeterminate"})])


def test_a_dangling_user_config_link_is_indeterminate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    _stub_dangling_link(monkeypatch, home / "config.toml")
    assert _resume(str(home), tmp_path) == (("/ask",), [("config_roots_unread", {"error": "probe_indeterminate"})])


@pytest.mark.parametrize("explicit_home", [True, False], ids=["codex-home", "default-home"])
def test_a_dangling_user_config_directory_is_indeterminate(monkeypatch: pytest.MonkeyPatch, explicit_home: bool) -> None:
    user_home = Path(_abs("peerhub-test-home"))
    cx_home = user_home / ".codex"
    home_var = "USERPROFILE" if sys.platform == "win32" else "HOME"
    env = {"CODEX_HOME": str(cx_home)} if explicit_home else {home_var: str(user_home)}
    monkeypatch.setattr("peerhub.extensions.adapters.cx._windows_profile", lambda: user_home)
    _stub_dangling_link(monkeypatch, cx_home)
    notes: list[tuple[str, dict[str, object]]] = []
    out = SPECS["cx"].resume_roots(("/ask",), env, str(user_home), lambda e, **k: notes.append((e, k)))
    assert out == ("/ask",)
    assert notes == [("config_roots_unread", {"error": "probe_indeterminate"})]


@pytest.mark.parametrize("lstat_result", ["link", "denied", "network-error"])
def test_stat_absence_requires_clean_lstat_absence(monkeypatch: pytest.MonkeyPatch, lstat_result: str) -> None:
    from peerhub.extensions.adapters.cx import _probe  # type: ignore[attr-defined]

    path = Path("peerhub-test-missing-link")
    result: os.stat_result | OSError
    if lstat_result == "link":
        result = LINK_STAT
    elif lstat_result == "denied":
        result = PermissionError("denied")
    else:
        error = FileNotFoundError(2, "network path unavailable")
        error.winerror = 53  # type: ignore[attr-defined]
        result = error
    _stub_stat(monkeypatch, "stat", path, FileNotFoundError(str(path)))
    _stub_stat(monkeypatch, "lstat", path, result)
    assert _probe(path, want="file") == "indeterminate"


def test_relative_user_roots_are_skipped_with_a_note(tmp_path: Path) -> None:
    _, work, _ = _project(tmp_path, None)
    home = tmp_path / "h2"
    home.mkdir()
    (home / "config.toml").write_text(f"[sandbox_workspace_write]\nwritable_roots = ['rel', {_abs('abs')!r}]\n", encoding="utf-8")
    assert _resume(str(home), work) == ((_abs("abs"), "/ask"), [("config_roots_unread", {"error": "relative_root"})])


def _deny(monkeypatch: pytest.MonkeyPatch, needle: str, error: type[OSError] = PermissionError) -> None:
    real = os.stat

    def fake(path: object, *a: object, **k: object) -> os.stat_result:
        if needle in str(path).replace("\\", "/"):
            raise error(13, "denied")
        return real(path, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", fake)


@pytest.mark.parametrize("needle,reason", [("/proj/.git", "marker_probe_indeterminate"),
                                           ("/proj/.codex", "layer_probe_indeterminate"),
                                           ("/proj/.codex/config.toml", "layer_probe_indeterminate")])
def test_a_failed_probe_gives_the_ask_roots_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, needle: str, reason: str) -> None:
    _, work, home = _project(tmp_path, None)
    (work / ".codex").mkdir()
    _deny(monkeypatch, needle)
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": reason})])


@pytest.mark.parametrize("error", [RuntimeError, OSError, ValueError])
def test_a_failed_workspace_resolve_gives_the_ask_roots_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]) -> None:
    _, work, home = _project(tmp_path, None)

    def boom(self: Path, strict: bool = False) -> Path:
        raise error("loop")

    monkeypatch.setattr(Path, "resolve", boom)
    assert _resume(home, work) == (("/ask",), [("project_roots_skipped", {"reason": "resolve_indeterminate"})])


def test_a_failed_user_config_probe_or_read_gives_the_ask_roots_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, work, home = _project(tmp_path, None)
    _deny(monkeypatch, "codex-home/config.toml")
    assert _resume(home, work) == (("/ask",), [("config_roots_unread", {"error": "probe_indeterminate"})])
    monkeypatch.undo()
    real = Path.read_text

    def vanish(self: Path, *a: object, **k: object) -> str:
        if self.name == "config.toml":
            raise FileNotFoundError("gone")  # present at probe time, so this is a failure, not absence
        return real(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", vanish)
    assert _resume(home, work) == (("/ask",), [("config_roots_unread", {"error": "FileNotFoundError"})])


def test_absence_is_only_a_clean_missing_file_or_component(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.adapters.cx import _probe  # type: ignore[attr-defined]

    assert _probe(tmp_path / "none", want="file") == "absent"
    (tmp_path / "f").write_text("x", encoding="utf-8")
    assert _probe(tmp_path / "f" / "below", want="any") == "absent"  # NotADirectoryError
    assert _probe(tmp_path, want="file") == "indeterminate"  # not a regular file
    assert _probe(tmp_path / "f", want="file") == "present"
    for code in (53, 1231):  # network path errors that Windows maps to FileNotFoundError
        err = FileNotFoundError(2, "net")
        err.winerror = code  # type: ignore[attr-defined]
        monkeypatch.setattr(os, "stat", lambda *a, _e=err, **k: (_ for _ in ()).throw(_e))
        assert _probe(tmp_path / "x", want="any") == "indeterminate"
