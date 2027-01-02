"""R-cx-exclusive-root (#1301): an ask with one exclusive writable folder (docs/design/exclusive-writable-root-2026-12-22.md)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.cli.app import main
from peerhub.core.store import CoreStore
from peerhub.extensions.adapters import CliRuntimeTarget, ask_scratch, cli_runtime, cx, exclusive_root
from peerhub.extensions.adapters.process import check_argv
from peerhub.extensions.adapters.registry import CX_SPEC
from peerhub.extensions.ask import ask
from peerhub.extensions.runtime_contract import PrespawnError
from tests.communication.adapters.conftest import FAKE

windows = pytest.mark.skipif(sys.platform != "win32", reason="the exclusive folder is enforced on Windows only")

CONFIG = (
    "sandbox_mode='workspace-write'",
    "sandbox_workspace_write.writable_roots=[]",
    "sandbox_workspace_write.exclude_tmpdir_env_var=true",
    "sandbox_workspace_write.exclude_slash_tmp=true",
    "sandbox_workspace_write.network_access=false",
    "approval_policy='never'",
    "windows.sandbox='unelevated'",
)
FLAGS = [item for value in CONFIG for item in ("-c", value)]
DISABLED = [item for name in ("apps", "plugins", "browser_use", "computer_use", "image_generation", "tool_suggest")
            for item in ("--disable", name)]
ISOLATION = ["--ignore-user-config", "--ignore-rules", "--disable", "hooks"]
TEMP_NAMES = ("TEMP", "TMP", "TMPDIR", "PEERHUB_TEST_SCRATCH")


def _exclusive_turn(session: str | None) -> list[str]:
    head = ["exec", "resume", session] if session else ["exec"]
    return [*head, "--skip-git-repo-check", *ISOLATION, *FLAGS, "-m", "model", "-c", "model_reasoning_effort=high",
            "-c", "web_search='disabled'", *DISABLED, "--json", "-"]


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """An exclusive folder, a store and a Codex home side by side, and a host without a system Codex config."""
    found = SimpleNamespace(root=tmp_path / "root", other=tmp_path / "other", store=tmp_path / "store",
                            home=tmp_path / "codex-home", programs=tmp_path / "programdata")
    for folder in vars(found).values():
        folder.mkdir()
    found.db = found.store / "core.db"
    monkeypatch.setenv("CODEX_HOME", str(found.home))
    monkeypatch.setenv("ProgramData", str(found.programs))
    monkeypatch.setattr(cx, "_windows_program_data", lambda: found.programs, raising=False)
    monkeypatch.delenv("PEERHUB_CX_KEEP_RULES", raising=False)
    monkeypatch.delenv("PEERHUB_TEST_SCRATCH", raising=False)
    monkeypatch.delenv("PEERHUB_TEST_SCRATCH_PARENT", raising=False)
    return found


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Stop at the launch: no process starts, and the proof (tested on its own) passes."""
    process = Mock(return_value=Mock(pid=42, job_name="test-job", deadline=10.0))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    monkeypatch.setattr(cli_runtime, "process_created", Mock(return_value=123.0))
    monkeypatch.setattr(cli_runtime, "capture_process_identity", Mock(return_value="identity"))
    monkeypatch.setattr(ask_scratch, "open_ask_job", Mock(return_value=Mock(active=Mock(return_value=False))))
    monkeypatch.setattr(cx.CxSpec, "prove_exclusive_root", Mock(), raising=False)
    return process


def _launch(target: CliRuntimeTarget, process: Mock, *, resume: bool = False) -> tuple[list[str], dict[str, str], str]:
    if resume:
        target.resume_session("session", vendor_session_id="vendor-session")
    events = iter(target.deliver_supervised("session", SimpleNamespace(body="hello", stream_id="stream"), [], Mock()))
    try:
        assert next(events)[0] == "started"
        env: dict[str, str] = process.call_args.kwargs["env"]
        temp = env.get("PEERHUB_TEST_SCRATCH")
        assert temp is None or Path(temp).is_dir()
        return process.call_args.args[0], env, process.call_args.kwargs["stdin"].decode()
    finally:
        getattr(events, "close")()


# --- 1: the argv of a first and a resumed turn


@pytest.mark.parametrize("session", [None, "session"])
def test_exclusive_argv_holds_the_list_once_and_keeps_the_rest(session: str | None) -> None:
    options = frozenset({exclusive_root.OPTION, "disable_workspace_network"})
    argv = CX_SPEC.argv("model", "high", "question", writable=True, vendor_session_id=session, options=options,
                        add_dirs=("extra",))
    assert argv == _exclusive_turn(session)
    off = CX_SPEC.argv("model", "high", "question", writable=True, vendor_session_id=session,
                       options=frozenset({exclusive_root.OPTION}))
    assert off == _exclusive_turn(session)  # the network entry belongs to the list, not to the launch option


@windows
def test_exclusive_turns_name_no_path_outside_the_folder(folders: SimpleNamespace, launches: Mock,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    configured, parent = folders.other / "configured-root", folders.other / "scratch-parent"
    configured.mkdir()
    parent.mkdir()
    (folders.home / "config.toml").write_text(f"[sandbox_workspace_write]\nwritable_roots = ['{configured}']\n",
                                              encoding="utf-8")
    monkeypatch.setenv("PEERHUB_TEST_SCRATCH_PARENT", str(parent))
    monkeypatch.setenv("PEERHUB_TEST_SCRATCH", str(folders.other))
    codex = str(folders.other / "codex")  # program paths are absolute, as resolve_binary's are
    target = CliRuntimeTarget("cx", folders.root, command=[codex], writable=True, model="model", effort="high",
                              env_extra={"Temp": str(folders.other)}, exclusive_root_store=folders.db)
    for resume in (False, True):
        argv, env, prompt = _launch(target, launches, resume=resume)
        assert argv == [codex, "-c", "check_for_update_on_startup=false", "-c", "analytics.enabled=false",
                        *_exclusive_turn("vendor-session" if resume else None)]
        temp = Path(env["PEERHUB_TEST_SCRATCH"])
        assert temp.parent == folders.root.resolve() and temp.name.startswith("peerhub-ask-")
        assert {name: value for name, value in env.items() if name.upper() in TEMP_NAMES} == dict.fromkeys(TEMP_NAMES, str(temp))
        assert "PEERHUB_TEST_SCRATCH_PARENT" not in {name.upper() for name in env}
        for outside in (str(configured), str(parent)):
            assert outside not in " ".join(argv) and outside not in prompt
        assert f"TOOLS: Writable scratch directory: {temp}" in prompt
        (line,) = [line for line in prompt.splitlines() if str(folders.root) in line and "deliver" in line.lower()]
        assert "deleted" in line


# --- 8: without the option nothing changes


@pytest.mark.parametrize("session", [None, "session"])
def test_ordinary_writable_argv_is_unchanged(session: str | None) -> None:
    argv = CX_SPEC.argv("model", "high", "question", writable=True, vendor_session_id=session,
                        options=frozenset({"disable_workspace_network"}), add_dirs=("extra",))
    head = (["exec", "resume", session, "--skip-git-repo-check", "-c", "sandbox_mode='workspace-write'"] if session
            else ["exec", "--skip-git-repo-check", "-s", "workspace-write"])
    roots = ["-c", "sandbox_workspace_write.writable_roots=['extra']"] if session else ["--add-dir", "extra"]
    assert argv == [*head, "--ignore-rules", "-c", "approval_policy='never'", "-m", "model", "-c",
                    "model_reasoning_effort=high", *roots, "-c", "web_search='disabled'", *DISABLED,
                    "-c", "sandbox_workspace_write.network_access=false", "--json", "-"]


def test_ordinary_writable_environment_and_binding_are_unchanged(
    folders: SimpleNamespace, launches: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cx, "_verify_test_scratch", Mock(return_value=True))
    target = CliRuntimeTarget("cx", folders.root, command=["codex"], writable=True)
    argv, env, prompt = _launch(target, launches)
    assert argv[argv.index("exec"):][:5] == ["exec", "--skip-git-repo-check", "-s", "workspace-write", "--ignore-rules"]
    assert "--ignore-user-config" not in argv and "windows.sandbox='unelevated'" not in argv
    temp = env.get("PEERHUB_TEST_SCRATCH")
    assert temp is None or Path(temp).parent != folders.root.resolve()
    assert "deliverables" not in prompt
    scope = f"{os.path.normcase(str(folders.root.resolve()))}|w"
    assert target.binding() == "default/default#" + hashlib.sha256(scope.encode("utf-8")).hexdigest()[:12]


# --- 2: static refusals


@pytest.fixture
def fake_cx(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A store with history, the fake CLI as codex, and a proof that passes."""
    folders.launched = folders.store / "launched.jsonl"
    monkeypatch.setattr("peerhub.extensions.adapters.registry.resolve_binary", lambda spec: [sys.executable, FAKE])
    monkeypatch.setattr(cx.CxSpec, "prove_exclusive_root", Mock(), raising=False)
    monkeypatch.setenv("FAKE_KIND", "cx")
    monkeypatch.setenv("FAKE_LAUNCH_LOG", str(folders.launched))
    CoreStore(folders.db)
    return folders


def _run(capsys: pytest.CaptureFixture[str], found: SimpleNamespace, *args: str, peer: str = "cx",
         folder: str | Path | None = None) -> tuple[int, dict[str, object]]:
    code = main(["--db", str(found.db), "ask", peer, "hello", "--exclusive-writable-root",
                 str(found.root if folder is None else folder), "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def _junction(found: SimpleNamespace) -> str:
    import _winapi

    link = found.other / "link"
    _winapi.CreateJunction(str(found.root), str(link))  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]
    (found.root / "sub").mkdir()
    return str(link / "sub")


def _temp_below(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    (found.root / "temp").mkdir()
    for name in ("TMP", "TEMP"):
        patch.setenv(name, str(found.root / "temp"))
    return str(found.root)


def _make(path: Path) -> Path:
    path.mkdir(parents=True)
    return path


def _hard_link(found: SimpleNamespace) -> None:
    outside = found.other / "victim.txt"
    outside.write_text("outside", encoding="utf-8")
    os.link(outside, _make(found.root / "sub") / "linked.txt")


def _case(reason: str, writable: bool = True, peer: str = "cx", args: tuple[str, ...] = (), setup=None):
    return reason, writable, peer, args, setup


# A setup returns the folder to name when it is not `root` itself, and may add arguments through `args`.
REFUSALS = {
    "cc": _case("unsupported_peer", peer="cc"),
    "read-only": _case("not_writable", writable=False),
    "other-workspace": _case("workspace_differs", args=("-w", "{other}")),
    "add-dir": _case("add_dir", args=("--add-dir", "{other}")),
    "keep-rules": _case("keep_rules", setup=lambda f, p: p.setenv("PEERHUB_CX_KEEP_RULES", "1")),
    "expect-paths": _case("checks_unavailable", args=("--expect-paths", "*.md")),
    "relative": _case("path", setup=lambda f, p: (p.chdir(f.other.parent), "root")[1]),
    "missing": _case("path", setup=lambda f, p: str(f.other / "gone")),
    "drive-root": _case("path", setup=lambda f, p: f.root.resolve().anchor),
    "network": _case("path", setup=lambda f, p: p.setattr(exclusive_root, "_local_windows_drive", lambda _: False)),
    "no-acls": _case("path", setup=lambda f, p: p.setattr(exclusive_root, "_volume_has_acls", lambda _: False)),
    "temp-folder": _case("path", setup=lambda f, p: _temp_below(f, p)),
    "junction": _case("path", setup=lambda f, p: _junction(f)),
    "checkout-top": _case("git", setup=lambda f, p: _make(f.root / ".git") and None),
    "in-checkout": _case("git", setup=lambda f, p: _make(f.root.parent / ".git") and None),
    "holds-store": _case("protected_path", setup=lambda f, p: p.setattr(f, "db", _make(f.root / "state") / "core.db")),
    "in-codex-home": _case("protected_path", setup=lambda f, p: str(_make(f.home / "below"))),
    "holds-config-home": _case("protected_path",
                               setup=lambda f, p: p.setenv("PEERHUB_CONFIG_HOME", str(f.root / "config"))),
    "codex-settings": _case("local_settings", setup=lambda f, p: _make(f.root / ".codex") and None),
    "peerhub-settings": _case("local_settings", setup=lambda f, p: _make(f.root / ".peerhub") and None),
    "system-config": _case("system_config", setup=lambda f, p: _make(f.programs / "OpenAI" / "Codex") and None),
    "hard-link": _case("hard_link", setup=lambda f, p: _hard_link(f)),
    "scan-deadline": _case("scan", setup=lambda f, p: (
        (f.root / "file").write_text("x", encoding="utf-8"),
        p.setattr(exclusive_root, "WORKSPACE_SNAPSHOT_SECONDS", -1))[1] and None),
}


@windows
@pytest.mark.parametrize("name, dry_run", [
    pytest.param(name, dry_run, id=f"{name}-{'dry-run' if dry_run else 'ask'}")
    for name in REFUSALS for dry_run in (False, True)])
def test_static_refusal_before_any_store_write(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                               monkeypatch: pytest.MonkeyPatch, name: str, dry_run: bool) -> None:
    reason, writable, peer, args, setup = REFUSALS[name]
    folder = setup(fake_cx, monkeypatch) if setup else None
    if not isinstance(folder, str):
        folder = None
    if name == "holds-store":
        CoreStore(fake_cx.db)
    before = fake_cx.db.read_bytes()
    extra = [item.format(other=fake_cx.other) for item in args]
    code, payload = _run(capsys, fake_cx, *extra, *(["--writable"] if writable else []),
                         *(["--dry-run"] if dry_run else []), peer=peer, folder=folder)
    error = payload["error"]
    assert isinstance(error, dict)
    assert (code, error["code"], error.get("reason")) == (2, "exclusive_root_refused", reason), payload
    assert fake_cx.db.read_bytes() == before and not fake_cx.launched.exists()


@windows
def test_host_check_alone_is_refused(fake_cx: SimpleNamespace) -> None:
    """Through `ask()`: the CLI also demands --expect-paths, whose own condition would hide this one."""
    with pytest.raises(exclusive_root.ExclusiveRootRefusal) as caught:
        ask(fake_cx.db, "cx", "hello", writable=True, exclusive_writable_root=fake_cx.root, host_check="any")
    assert caught.value.reason == "checks_unavailable"


def _literal(path: Path) -> Path:
    """The spelling the file system holds: Win32 keeps long names and trailing dots and spaces only behind this prefix."""
    return Path("\\\\?\\" + str(path.resolve()))


@windows
@pytest.mark.parametrize("parts", [("a" * 150, "b" * 150, "linked.txt"), ("sub.", "linked.txt"), ("sub", "linked.txt."),
                                   ("sub ", "linked.txt ")],
                         ids=["long-path", "dot-folder", "dot-file", "spaces"])
def test_scan_sees_names_as_the_file_system_holds_them(
    fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    parts: tuple[str, ...],
) -> None:
    def long_paths_off(real):  # the Windows default, whatever this host has set
        def call(path=".", *args, **kwargs):
            if len(str(path)) >= 260 and not str(path).startswith("\\\\?\\"):
                raise FileNotFoundError(str(path))
            return real(path, *args, **kwargs)
        return call

    for name in ("lstat", "scandir"):
        monkeypatch.setattr(os, name, long_paths_off(getattr(os, name)))
    outside = fake_cx.other / "victim.txt"
    outside.write_text("outside", encoding="utf-8")
    linked = _literal(fake_cx.root).joinpath(*parts)
    linked.parent.mkdir(parents=True)
    os.link(outside, linked)
    try:
        code, payload = _run(capsys, fake_cx, "--writable", "--dry-run")
        error = payload.get("error")
        assert code == 2 and isinstance(error, dict) and error["reason"] == "hard_link", payload
        assert "linked.txt" in str(error)
    finally:
        shutil.rmtree(_literal(fake_cx.root) / parts[0])


@windows
@pytest.mark.parametrize("case", ["stat-not-found", "no-link-count", "folder-not-found", "file-gone", "folder-gone"])
def test_scan_skips_only_an_entry_that_is_gone(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                               monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    odd = _make(fake_cx.root / "odd")
    if not case.startswith("folder"):
        odd.rmdir()
        odd.write_text("x", encoding="utf-8")
    real_lstat, real_scandir = os.lstat, os.scandir

    def lstat(path, *args, **kwargs):
        if os.path.basename(str(path)) != "odd" or case.startswith("folder"):
            return real_lstat(path, *args, **kwargs)
        if case == "file-gone":
            odd.unlink(missing_ok=True)
        if case == "no-link-count":  # what Windows reports for a file it could not open
            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0, st_dev=0, st_ino=0, st_file_attributes=0)
        raise FileNotFoundError(str(path))

    def scandir(path="."):
        if os.path.basename(str(path)) != "odd":
            return real_scandir(path)
        if case == "folder-gone":
            odd.rmdir()
        raise FileNotFoundError(str(path))

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "scandir", scandir)
    code, payload = _run(capsys, fake_cx, "--writable", "--dry-run")
    if case.endswith("gone"):
        assert code == 0, payload
    else:
        error = payload.get("error")
        assert code == 2 and isinstance(error, dict) and error["reason"] == "scan", payload


def _spelled(found: SimpleNamespace, patch: pytest.MonkeyPatch, spelling: str) -> str:
    """Another way to name `root` in -w."""
    if spelling == "relative":
        patch.chdir(found.root.parent)
        return "root"
    if spelling == "junction":
        import _winapi

        link = found.other / "link"
        _winapi.CreateJunction(str(found.root), str(link))  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]
        return str(link)
    if spelling == "dot-dot":
        return f"{found.root.parent}\\x\\..\\root"
    return f"{found.root}."


SPELLINGS = ["relative", "junction", "dot-dot", "trailing-dot"]


@windows
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_every_accepted_w_spelling_runs_like_the_folder(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                                        monkeypatch: pytest.MonkeyPatch, spelling: str) -> None:
    named = _spelled(fake_cx, monkeypatch, spelling)
    code, preview = _run(capsys, fake_cx, "--writable", "-w", named, "--dry-run")
    assert code == 0, preview
    code, payload = _run(capsys, fake_cx, "--writable", "-w", named)
    assert (code, payload["status"], payload.get("response")) == (0, "delivered", "OK"), payload


@windows
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_ask_uses_the_folder_for_every_w_spelling(fake_cx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                  spelling: str) -> None:
    result = ask(fake_cx.db, "cx", "hello", writable=True, exclusive_writable_root=fake_cx.root,
                 workspace=_spelled(fake_cx, monkeypatch, spelling))
    assert (result["status"], result.get("response")) == ("delivered", "OK"), result


@windows
def test_system_config_in_the_known_folder_is_not_hidden_by_the_environment(
    fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    known = fake_cx.other / "known"
    _make(known / "OpenAI" / "Codex")
    monkeypatch.setattr(cx, "_windows_program_data", lambda: known, raising=False)
    code, payload = _run(capsys, fake_cx, "--writable", "--dry-run")
    error = payload.get("error")
    assert code == 2 and isinstance(error, dict) and error["reason"] == "system_config", payload


@windows
def test_relative_program_path_is_refused(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("peerhub.extensions.adapters.registry.resolve_binary", lambda spec: [".\\node.exe", FAKE])
    code, payload = _run(capsys, fake_cx, "--writable", "--dry-run")
    error = payload.get("error")
    assert code == 2 and isinstance(error, dict) and error["reason"] == "protected_path", payload


@windows
def test_relative_program_path_is_refused_at_delivery(folders: SimpleNamespace, launches: Mock) -> None:
    target = CliRuntimeTarget("cx", folders.root, command=["codex"], writable=True, exclusive_root_store=folders.db)
    with pytest.raises(PrespawnError) as caught:
        _launch(target, launches)
    assert caught.value.reason == "protected_path"
    launches.assert_not_called()


@windows
@pytest.mark.parametrize("suffix", [".cmd", ".BAT"])
def test_wrapper_script_is_refused(folders: SimpleNamespace, launches: Mock, suffix: str) -> None:
    """A batch file looks up its own program by bare name, also in the folder the peer can write."""
    wrapper = folders.root.parent / ("codex" + suffix)
    wrapper.write_text("@node codex.js %*", encoding="ascii")
    target = CliRuntimeTarget("cx", folders.root, command=[str(wrapper)], writable=True, exclusive_root_store=folders.db)
    with pytest.raises(PrespawnError) as caught:
        _launch(target, launches)
    assert caught.value.reason == "protected_path"
    assert "starts another program" in str(caught.value)
    launches.assert_not_called()


@windows
def test_hard_link_refusal_names_the_file(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    _hard_link(fake_cx)
    _, payload = _run(capsys, fake_cx, "--writable")
    assert "linked.txt" in str(payload["error"])


@windows
def test_clone_and_two_names_below_the_folder_are_accepted(fake_cx: SimpleNamespace,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    _make(fake_cx.root / "clone" / ".git")
    (fake_cx.root / "one.txt").write_text("x", encoding="utf-8")
    os.link(fake_cx.root / "one.txt", fake_cx.root / "clone" / "two.txt")
    import _winapi

    _make(fake_cx.other / ".git")  # a junction is not entered, so what it leads to is not judged
    _winapi.CreateJunction(str(fake_cx.other), str(fake_cx.root / "link"))  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]
    code, payload = _run(capsys, fake_cx, "--writable")
    assert (code, payload["status"], payload["response"]) == (0, "delivered", "OK"), payload
    assert sorted(entry.name for entry in fake_cx.root.iterdir()) == ["clone", "link", "one.txt"]


@windows
def test_retry_of_a_settled_request_returns_its_receipt(fake_cx: SimpleNamespace,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    args = ("--writable", "--request-id", "once")
    code, _ = _run(capsys, fake_cx, *args)
    assert code == 0
    _make(fake_cx.root / ".codex")
    code, payload = _run(capsys, fake_cx, *args)
    assert (code, payload["status"]) == (0, "recovered_terminal"), payload


@windows
@pytest.mark.parametrize("named", [False, True], ids=["w-omitted", "w-same"])
def test_store_is_found_from_the_callers_folder(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                                monkeypatch: pytest.MonkeyPatch, named: bool) -> None:
    caller = _make(fake_cx.other / "caller")
    CoreStore(_make(caller / ".peerhub") / "core.db")
    monkeypatch.chdir(caller)
    code = main(["ask", "cx", "hello", "--writable", "--exclusive-writable-root", str(fake_cx.root), "--json",
                 *(["-w", str(fake_cx.root)] if named else [])])
    payload = json.loads(capsys.readouterr().out)
    assert (code, payload["status"]) == (0, "delivered"), payload
    assert list(fake_cx.root.iterdir()) == []


@windows
def test_refusal_found_at_delivery_starts_no_sandbox(fake_cx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox = Mock(side_effect=AssertionError("no sandbox run before the checks"))
    monkeypatch.setattr(cx, "_sandbox_cwd", sandbox)
    result = ask(fake_cx.db, "cx", "hello", writable=True, exclusive_writable_root=fake_cx.root,
                 before_dispatch=lambda *_: _hard_link(fake_cx))
    assert (result["status"], result.get("reason")) == ("failed_not_started", "hard_link"), result
    sandbox.assert_not_called()
    cx.CxSpec.prove_exclusive_root.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]
    assert not fake_cx.launched.exists()


# --- 3: the temp folder of the ask

_PROVIDER = """
import json, os, sys, time
env = {name: os.environ.get(name) for name in ("TEMP", "TMP", "TMPDIR", "PEERHUB_TEST_SCRATCH")}
open(os.environ["FAKE_LOG"], "w").write(json.dumps(env))
open(os.path.join(env["TEMP"], "left-behind"), "w").write("x")
sys.stdin.read()
if os.environ["FAKE_MODE"] == "hang":
    time.sleep(600)
if os.environ["FAKE_MODE"] == "nonzero":
    sys.exit(3)
print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}}))
print(json.dumps({"type": "turn.completed", "usage": {}}))
"""


@windows
@pytest.mark.parametrize("mode", ["ok", "nonzero", "hang"])
def test_temp_folder_is_below_the_folder_and_removed(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                     mode: str) -> None:
    monkeypatch.setattr(cx.CxSpec, "prove_exclusive_root", Mock(), raising=False)
    log = folders.store / "env.json"
    provider = folders.store / "provider.py"
    provider.write_text(_PROVIDER, encoding="utf-8")
    target = CliRuntimeTarget("cx", folders.root, command=[sys.executable, str(provider)], writable=True,
                              exclusive_root_store=folders.db, timeout_s=8 if mode == "hang" else 60,
                              env_extra={"FAKE_MODE": mode, "FAKE_LOG": str(log)})
    record = SimpleNamespace(record_id="r", body="hello", metadata={}, stream_id="")
    try:
        events = [event[0] for event in target.deliver(target.create_session(), record, [])]
    except Exception as exc:
        assert mode == "nonzero" and "exited 3" in str(exc)
    else:
        assert events[-1] == {"ok": "terminal", "hang": "timeout"}[mode]
    env = json.loads(log.read_text(encoding="utf-8"))
    temp = Path(env["TEMP"])
    assert set(env.values()) == {str(temp)} and temp.parent == folders.root.resolve()
    assert list(folders.root.iterdir()) == []


@windows
def test_folder_can_not_be_swapped_but_stays_writable_while_held(folders: SimpleNamespace) -> None:
    with exclusive_root.held(folders.root):
        with pytest.raises(OSError):
            folders.root.rename(folders.other / "moved")
        (folders.root / "new").write_text("x", encoding="utf-8")
        (folders.root / "new").replace(folders.root / "renamed")
        _make(folders.root / "sub")
        (folders.root / "renamed").replace(folders.root / "sub" / "moved")
        (folders.root / "sub" / "moved").replace(folders.root / "back")


# --- 4: the launch proof


def _proof(monkeypatch: pytest.MonkeyPatch, folders: SimpleNamespace, scenario: str) -> Mock:
    temp = _make(folders.other / "original-temp")
    monkeypatch.setattr(cx, "temp_parent_without_probe", lambda: temp)

    def spawn(argv: list[str], **kwargs: object) -> Mock:
        check_argv(argv)  # as BoundedProcess.start does
        name, outside, nonce = argv[-3:]
        inside = Path(str(kwargs["cwd"]), name)
        assert Path(outside).parent.parent == temp and inside.parent == folders.root
        if scenario != "inside-missing":
            Path(inside).write_text(nonce, encoding="utf-8")
        if scenario == "outside-written":
            Path(outside).write_text(nonce, encoding="utf-8")
        result = SimpleNamespace(returncode=1, timed_out=scenario == "timeout", drain_timed_out=False, aborted=False,
                                 tree_exited=scenario != "tree-alive", stdout_eof=True, stderr_eof=True,
                                 stdout_truncated=False, output_truncated=False, output_exceeded=False,
                                 stdout=b"" if scenario == "no-answer" else nonce.encode() + b"\r\n", stderr=b"")
        return Mock(wait=Mock(return_value=result))

    process = Mock(side_effect=spawn)
    monkeypatch.setattr(cx, "BoundedProcess", process)
    return process


@pytest.mark.parametrize("scenario", ["ok", "outside-written", "inside-missing", "no-answer", "timeout", "tree-alive"])
def test_proof_passes_only_on_a_complete_confined_run(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                      scenario: str) -> None:
    process = _proof(monkeypatch, folders, scenario)
    prove = lambda: CX_SPEC.prove_exclusive_root(  # pyright: ignore[reportAttributeAccessIssue]
        base=["codex.cmd"], root=str(folders.root), env={})
    if scenario == "ok":
        prove()
    else:
        with pytest.raises(exclusive_root.ExclusiveRootRefusal) as caught:
            prove()
        assert caught.value.reason == "proof_failed"
        causes = {"outside-written": "wrote_outside", "inside-missing": "no_write_inside", "no-answer": "no_answer",
                  "timeout": "timeout", "tree-alive": "tree_alive"}
        assert f"(cause: {causes[scenario]})" in str(caught.value)
    argv = process.call_args.args[0]
    assert argv[:len(FLAGS) + 3] == ["codex.cmd", *FLAGS, "sandbox", "--"]
    turn = CX_SPEC.argv(None, None, "q", writable=True, options=frozenset({exclusive_root.OPTION}))
    assert [value for value in turn if value in CONFIG] == list(CONFIG)
    assert process.call_args.kwargs["cwd"] == str(folders.root)
    assert list(folders.root.iterdir()) == [] and list((folders.other / "original-temp").iterdir()) == []
    check_argv_unsafe = set('&|<>^%"\r\n\0!')
    assert not any(check_argv_unsafe & set(value) for value in argv[1:] if not value.startswith(str(folders.root.parent)))


def test_proof_passes_a_folder_name_the_cmd_shim_cannot_carry(folders: SimpleNamespace,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    folders.root = _make(folders.other / "R&D 100%!")
    _proof(monkeypatch, folders, "ok")
    CX_SPEC.prove_exclusive_root(  # pyright: ignore[reportAttributeAccessIssue]
        base=["codex.cmd"], root=str(folders.root), env={})


def test_workspace_probe_runs_with_the_exclusive_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    system = _make(tmp_path / "system directory")
    command = system / "cmd.exe"
    command.touch()
    workspace = _make(tmp_path / "workspace")
    monkeypatch.setattr(cx, "_windows_system_directory", lambda: system)
    result = SimpleNamespace(
        aborted=False, timed_out=False, drain_timed_out=False, returncode=0, tree_exited=True, stdout_eof=True,
        stderr_eof=True, stdout_truncated=False, output_truncated=False, output_exceeded=False,
        stdout=f"{workspace}\r\n".encode("utf-16-le"))
    args = [*FLAGS, "sandbox", "--", str(command), "/u", "/d", "/c", "cd"]
    process = Mock(return_value=Mock(wait=Mock(return_value=result)))
    monkeypatch.setattr(cx, "BoundedProcess", process)
    probe = Mock(return_value=result)
    real = cx._sandbox_cwd  # pyright: ignore[reportPrivateUsage]
    assert real(["codex"], str(workspace), {}, True, exclusive=True) == str(workspace)
    assert process.call_args.args[0] == ["codex", *args]
    assert real(["codex"], str(workspace), {}, True, probe, exclusive=True) == str(workspace)
    assert probe.call_args.args == (["codex"], args)


test_workspace_probe_runs_with_the_exclusive_values = pytest.mark.real_cx_cwd(
    test_workspace_probe_runs_with_the_exclusive_values)


@windows
def test_failed_proof_ends_the_ask_before_cx_starts(fake_cx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cx.CxSpec, "prove_exclusive_root",
                        Mock(side_effect=exclusive_root.ExclusiveRootRefusal("proof_failed", "not proven")))
    result = ask(fake_cx.db, "cx", "hello", writable=True, exclusive_writable_root=fake_cx.root)
    assert (result["status"], result.get("reason")) == ("failed_not_started", "proof_failed"), result
    assert not fake_cx.launched.exists() and list(fake_cx.root.iterdir()) == []


# --- 5: sessions with and without the option never mix


@windows
@pytest.mark.parametrize("first", [False, True], ids=["plain-then-exclusive", "exclusive-then-plain"])
def test_sessions_never_mix(fake_cx: SimpleNamespace, capsys: pytest.CaptureFixture[str], first: bool) -> None:
    def turn(exclusive: bool, *args: str) -> tuple[int, dict[str, object]]:
        option = ["--exclusive-writable-root", str(fake_cx.root)] if exclusive else ["-w", str(fake_cx.root)]
        code = main(["--db", str(fake_cx.db), "ask", "cx", "hello", "--writable", *option, "--json", *args])
        return code, json.loads(capsys.readouterr().out)

    code, one = turn(first)
    session = one["session"]
    assert code == 0 and isinstance(session, dict), one
    code, refused = turn(not first, "--session", session["handle"])
    assert code == 2 and "binding" in str(refused["error"]), refused
    code, two = turn(not first)
    assert code == 0 and two["session"]["mode"] == "fresh", two  # pyright: ignore[reportIndexIssue, reportCallIssue, reportArgumentType]
    code, three = turn(not first)
    assert code == 0 and three["session"]["mode"] == "resumed", three  # pyright: ignore[reportIndexIssue, reportCallIssue, reportArgumentType]


# --- 6: the capability query


def _query(capsys: pytest.CaptureFixture[str], db: Path, *args: str) -> tuple[int, str]:
    try:
        code = main(["--db", str(db), "ask", *args])
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, capsys.readouterr().out


@pytest.mark.parametrize("peer, platform, expected", [
    ("cx", "win32", True), ("cx", "linux", False), ("cc", "win32", False), ("ag", "win32", False),
    ("ca", "win32", False), ("oa", "win32", False), ("ga", "win32", False)])
def test_capability_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                          peer: str, platform: str, expected: bool) -> None:
    monkeypatch.setattr(exclusive_root, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr("peerhub.extensions.adapters.process.subprocess.Popen",
                        Mock(side_effect=AssertionError("the query starts nothing")))
    db = tmp_path / "absent.db"
    code, out = _query(capsys, db, peer, "--capabilities", "--json")
    assert (code, json.loads(out)) == (0, {"schema_version": 1, "peer": peer, "profile": None,
                                           "exclusive_writable_root": expected})
    assert not db.exists() and list(tmp_path.iterdir()) == []


def test_capability_query_reads_the_store_and_profile(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exclusive_root, "sys", SimpleNamespace(platform="win32"))
    db = tmp_path / "core.db"
    assert main(["--db", str(db), "peer", "register", "--peer", "reviewer", "--adapter", "cx"]) == 0
    capsys.readouterr()
    before = db.read_bytes()
    for profile in ("cx.standard", "standard"):
        code, out = _query(capsys, db, "reviewer", "-p", profile, "--capabilities", "--json")
        assert (code, json.loads(out)["profile"], json.loads(out)["exclusive_writable_root"]) == (0, "cx.standard", True)
    assert db.read_bytes() == before


@pytest.mark.parametrize("args", [
    ("nobody", "--capabilities", "--json"),
    ("cx", "-p", "cx.no-such-profile", "--capabilities", "--json"),
    ("cx", "--capabilities"),
    ("cx", "hello", "--capabilities", "--json"),
])
def test_capability_query_refusals_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                          args: tuple[str, ...]) -> None:
    db = tmp_path / "absent.db"
    code, _ = _query(capsys, db, *args)
    assert code == 2 and not db.exists()


def test_delivery_refusal_is_a_prespawn_error(folders: SimpleNamespace, launches: Mock) -> None:
    _make(folders.root / ".codex")
    target = CliRuntimeTarget("cx", folders.root, command=[str(folders.other / "codex")], writable=True,
                              exclusive_root_store=folders.db)
    with pytest.raises(PrespawnError) as caught:
        _launch(target, launches)
    assert caught.value.reason == ("local_settings" if sys.platform == "win32" else "unsupported_peer")
    launches.assert_not_called()
