"""Pin scratch selection, isolation, cleanup and fresh process access."""
from __future__ import annotations

import json
import tomllib
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import uuid4

import pytest

from peerhub.extensions.adapters import ag, ask_scratch, cli_runtime, cx, gate_snapshot
from peerhub.extensions.adapters.cli_runtime import PEER_ENV
from peerhub.extensions.adapters.process import check_argv
from peerhub.extensions.adapters.cc import CcSpec
from peerhub.extensions.adapters.registry import CC_SPEC, CX_SPEC
from peerhub.extensions.runtime_contract import PrespawnError
from tests import conftest as test_fixtures

_CHECKOUT = Path(__file__).resolve().parents[3]
_SCRATCH_ENV = "PEERHUB_TEST_SCRATCH"
_SCRATCH_PARENT = "PEERHUB_TEST_SCRATCH_PARENT"


@pytest.fixture
def windows_scratch_launch(monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Mock, Mock, Mock]:
    parent = _CHECKOUT.parent.resolve()
    monkeypatch.setenv(_SCRATCH_PARENT, str(parent))
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ask_scratch, "_windows_temp_parent", lambda: parent)
    monkeypatch.setattr(ask_scratch, "_local_windows_drive", lambda _: True)
    monkeypatch.setattr(ask_scratch, "_pin_entry", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(ask_scratch, "_directory_info", Mock(return_value=SimpleNamespace(
        st_dev=1, st_ino=2, st_ctime_ns=3,
    )))
    monkeypatch.setattr(ask_scratch, "_checkout_roots", Mock(return_value={_CHECKOUT}))
    gate_snapshot.gate_script()  # write the cc gate snapshot before Path.mkdir is mocked (order-independent)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # "provider" is not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    mkdir = Mock()
    monkeypatch.setattr(Path, "mkdir", lambda path: mkdir(path))
    verify = Mock(return_value=True)
    monkeypatch.setattr(cx, "_verify_test_scratch", verify)
    monkeypatch.setattr(ask_scratch, "_remove_scratch_entry", Mock())
    monkeypatch.setattr(ask_scratch, "open_ask_job", Mock(return_value=Mock(active=Mock(return_value=False))))
    monkeypatch.setattr(cli_runtime, "process_created", Mock(return_value=123.0))
    monkeypatch.setattr(cli_runtime, "capture_process_identity", Mock(return_value="identity"))
    process = Mock(return_value=Mock(pid=42, job_name="test-job", deadline=10.0))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    return parent, process, mkdir, verify


def _launch(target: cli_runtime.CliRuntimeTarget, *, resume: bool = False) -> dict[str, object]:
    if resume:
        target.resume_session("session", vendor_session_id="vendor-session")
    publish = Mock()
    events = iter(target.deliver_supervised("session", SimpleNamespace(body="hello", stream_id="stream"), [], publish))
    try:
        assert next(events)[0] == "started"
        data: dict[str, object] = publish.call_args.args[0]
        return data
    finally:
        # Stop at the actual launch boundary, before a vendor reply is required.
        close = getattr(events, "close")
        close()


def test_writable_scratch_grant_matches_env_on_fresh_and_resume(
    windows_scratch_launch: tuple[Path, Mock, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, process, mkdir, verify = windows_scratch_launch
    stale = _CHECKOUT / "tests"
    monkeypatch.setenv(_SCRATCH_ENV, str(stale))
    other_grant = str(_CHECKOUT / "docs")
    target = cli_runtime.CliRuntimeTarget(
        CX_SPEC.kind, _CHECKOUT, command=["codex"], writable=True, add_dirs=[other_grant, stale],
        env_extra={"Temp": str(stale), "tmp": str(stale), "TmpDir": str(stale)},
    )
    for resume in (False, True):
        launch = _launch(target, resume=resume)
        argv = process.call_args.args[0]
        env = process.call_args.kwargs["env"]
        child = Path(env[_SCRATCH_ENV])
        assert child.parent == parent and child != stale
        assert {key: value for key, value in env.items() if key.upper() in {"TEMP", "TMP", "TMPDIR"}} == {
            "TEMP": str(child), "TMP": str(child), "TMPDIR": str(child),
        }
        assert _SCRATCH_PARENT not in env
        assert mkdir.call_args.args[0] == child
        assert verify.call_args.args[4] == (other_grant, str(child))
        assert launch["test_scratch"] == {"status": "available", "allocation": child.name}
        assert f"TOOLS: Writable scratch directory: {child}".encode() in process.call_args.kwargs["stdin"]
        roots_prefix = "sandbox_workspace_write.writable_roots="
        resume_roots = [tomllib.loads("v=" + arg.removeprefix(roots_prefix))["v"] for arg in argv if arg.startswith(roots_prefix)]
        fresh_roots = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"]
        if resume:
            assert argv[argv.index("resume") + 1] == "vendor-session"
            assert resume_roots == [[other_grant, str(child)]]
            assert fresh_roots == []
        else:
            assert fresh_roots == [other_grant, str(child)]
            assert resume_roots == []


def test_two_writable_asks_get_disjoint_external_grants(
    windows_scratch_launch: tuple[Path, Mock, Mock, Mock],
) -> None:
    parent, process, mkdir, _ = windows_scratch_launch
    for _ in range(2):
        target = cli_runtime.CliRuntimeTarget(CX_SPEC.kind, _CHECKOUT, command=["codex"], writable=True)
        _launch(target)
    children = [Path(args.kwargs["env"][_SCRATCH_ENV]) for args in process.call_args_list]
    assert children[0] != children[1]
    assert all(child.parent == parent and not child.is_relative_to(_CHECKOUT) for child in children)
    assert mkdir.call_args_list == [call(child) for child in children]


@pytest.mark.parametrize("kind", ["cc", "ag", "cx"])
@pytest.mark.parametrize("writable", [True, False], ids=["write", "read"])
def test_per_ask_scratch_permission(kind, writable, windows_scratch_launch, monkeypatch):
    parent, process, mkdir, _ = windows_scratch_launch
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="linux"))  # Exercise cx's general scratch path.
    monkeypatch.setattr(cli_runtime.CliRuntimeTarget, "_ag_transport_decision",
                        lambda _: cli_runtime.ag_transport.AgTransport("argv", "help", None))
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: ["write_file(blocked)"])
    monkeypatch.setattr(CcSpec, "prepare_instruction_capture", Mock(return_value=Mock(args=[])))
    settings = Mock()

    def settings_file(*args, writable, web, note, scratch):
        settings(json.loads(ag._permission_json(writable=writable, web=web, scratch=scratch)))
        return parent / "settings.json"

    monkeypatch.setattr(ag, "ask_settings_file", settings_file)
    target = cli_runtime.CliRuntimeTarget(kind, _CHECKOUT, command=["provider"], writable=writable)
    launch = _launch(target)
    argv = process.call_args.args[0]
    prompt = argv[argv.index("-p") + 1] if kind == "ag" else process.call_args.kwargs["stdin"].decode()
    allow = settings.call_args.args[0]["permissions"]["allow"] if kind == "ag" else []
    write_rules = [rule for rule in allow if rule.startswith("write_file(")]
    if not writable:
        mkdir.assert_not_called()
        assert "ask_scratch" not in launch and "Writable scratch directory" not in prompt
        added = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"]
        assert added == ([str(parent / "agent-root")] if kind == "ag" else []) and not write_rules  # ag: its agent root (#1209)
        return
    child = mkdir.call_args.args[0]
    assert child.is_absolute() and child.parent == parent and launch["ask_scratch"] == child.name
    assert f"TOOLS: Writable scratch directory: {child}" in prompt
    if kind == "ag":
        (rule,) = write_rules
        user_deny, deny = settings.call_args.args[0]["permissions"]["deny"]
        assert user_deny == "write_file(blocked)"
        match, blocked = (re.compile(item.removeprefix("write_file(regex:")[:-1]) for item in (rule, deny))
        root = child.as_posix()
        assert match.fullmatch(root + "/sub dir/.result.txt")
        assert not match.fullmatch(root + "-other/file")
        for suffix in ("/../outside", "/dir/.. /outside", r"/dir\..\outside", r"\outside", "/file:stream"):
            assert not match.fullmatch(root + suffix)
            assert blocked.fullmatch(root + suffix)
    else:
        assert argv[argv.index("--add-dir") + 1] == str(child)
    ask_scratch._remove_scratch_entry.assert_called_once()  # pyright: ignore[reportPrivateUsage, reportFunctionMemberAccess]


@pytest.mark.parametrize("kind", ["cc", "ag", "cx"])
def test_delivery_line_names_both_folders_only_with_a_temp_folder(kind, windows_scratch_launch, monkeypatch,
                                                                  tmp_path_factory):
    outside = str(tmp_path_factory.getbasetemp())  # an existing folder outside the workspace, for --add-dir
    parent, process, mkdir, _ = windows_scratch_launch
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="linux"))  # cx's general scratch path, as for cc and ag
    monkeypatch.setattr(cli_runtime.CliRuntimeTarget, "_ag_transport_decision",
                        lambda _: cli_runtime.ag_transport.AgTransport("argv", "help", None))
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: [])
    monkeypatch.setattr(ag, "ask_settings_file", lambda *a, **kw: parent / "settings.json")
    monkeypatch.setattr(CcSpec, "prepare_instruction_capture", Mock(return_value=Mock(args=[])))

    def prompt(target, *, resume=False) -> str:
        _launch(target, resume=resume)
        argv = process.call_args.args[0]
        return argv[argv.index("-p") + 1] if kind == "ag" else process.call_args.kwargs["stdin"].decode()

    for add_dirs in ((), (outside,)):  # one wording: the brief may name a path outside the workspace
        writable = cli_runtime.CliRuntimeTarget(kind, _CHECKOUT, command=["provider"], writable=True, add_dirs=add_dirs)
        for resume in (False, True):
            sent = prompt(writable, resume=resume)
            child = mkdir.call_args.args[0]
            line = (f"Files the brief asks for are delivered where it says, otherwise in {_CHECKOUT}; the scratch "
                    f"directory {child} is only for disposable files, deleted after this ask.")
            assert sent.splitlines().count(line) == 1
    reader = cli_runtime.CliRuntimeTarget(kind, _CHECKOUT, command=["provider"])
    assert "Files the brief asks for" not in prompt(reader)
    monkeypatch.setattr(writable, "_allow_add_dir", False)  # a writable ask that gets no temp folder
    without = prompt(writable)
    assert "Files the brief asks for" not in without and "scratch directory" not in without


@pytest.mark.parametrize("component", ["wild[card]", "a%b", "..", "trailing "])
def test_ag_scratch_requires_literal_root(monkeypatch, component):
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: [])
    with pytest.raises(PrespawnError, match="literal permission root"):
        ag._permission_json(writable=True, web=False, scratch=_CHECKOUT / component / "scratch")


def test_per_ask_scratch_rejects_checkout_parent(monkeypatch):
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="linux"))
    mkdir = Mock()
    monkeypatch.setattr(ask_scratch, "_pin_posix_parent", mkdir)
    with ExitStack() as stack, pytest.raises(ValueError, match="inside a checkout"):
        ask_scratch.allocate_ask_scratch(stack, _CHECKOUT, (), Mock(), parent=_CHECKOUT)
    mkdir.assert_not_called()


def test_checkout_roots_accept_a_worktree_path_that_is_not_utf8(monkeypatch, tmp_path):
    """A linked worktree whose path holds non-UTF-8 bytes does not stop scratch allocation."""
    workspace = tmp_path / "repo"
    (workspace / ".git").mkdir(parents=True)
    listing = (b"worktree " + os.fsencode(workspace) + b"\0\0worktree " + os.fsencode(tmp_path / "wt")
               + b"-\xff\0\0")
    monkeypatch.setattr(ask_scratch, "git_program", lambda *args: "git")
    monkeypatch.setattr(ask_scratch, "run_trusted_git",
                        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, listing, b""))
    assert workspace.resolve() in ask_scratch._checkout_roots(workspace)  # pyright: ignore[reportPrivateUsage]


def test_scratch_selection_writes_no_probe_file_into_a_checkout(monkeypatch, tmp_path):
    """A temp directory inside the checkout is refused without a writability probe file being created in it."""
    workspace = tmp_path / "repo"
    temp = workspace / "tmp"
    temp.mkdir(parents=True)
    monkeypatch.setattr(ask_scratch, "_checkout_roots", lambda *args: {workspace.resolve()})
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    written: list[str] = []
    real_open = os.open

    def recording_open(path, flags, *args, **kwargs):
        if flags & os.O_CREAT and Path(str(path)).is_relative_to(workspace):
            written.append(str(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    with ExitStack() as stack, pytest.raises(ValueError, match="inside a checkout"):
        ask_scratch.allocate_ask_scratch(stack, workspace, (), Mock())
    assert written == []


def test_posix_cleanup_requires_no_follow(monkeypatch):
    open_directory = Mock()
    monkeypatch.setattr(ask_scratch, "os", SimpleNamespace(O_DIRECTORY=1, open=open_directory))
    monkeypatch.setattr(ask_scratch.shutil.rmtree, "avoids_symlink_attacks", True)
    with pytest.raises(OSError, match="safe scratch removal is unavailable"):
        ask_scratch._remove_posix_scratch(8, "peerhub-ask-test", (1, 2, 3))  # pyright: ignore[reportPrivateUsage]
    open_directory.assert_not_called()


@pytest.mark.parametrize("replaced", [None, "before_open", "before_rmdir"])
def test_posix_cleanup_uses_pinned_identity(monkeypatch, replaced):
    directory = SimpleNamespace(st_dev=1, st_ino=2)
    replacement = SimpleNamespace(st_dev=1, st_ino=3)
    file = Mock()
    file.name = "file"
    file.is_dir.return_value = False
    subdir = Mock()
    subdir.name = "nested"
    subdir.is_dir.return_value = True
    api = Mock()
    api.fstat.return_value = replacement if replaced == "before_open" else directory
    api.stat.return_value = replacement if replaced == "before_rmdir" else directory
    api.scandir.return_value = nullcontext([file, subdir])
    monkeypatch.setattr(ask_scratch, "os", api)
    monkeypatch.setattr(ask_scratch, "_posix_directory_flags", lambda: 7)
    rmtree = Mock()
    monkeypatch.setattr(ask_scratch.shutil, "rmtree", rmtree)
    if replaced:
        with pytest.raises(ValueError, match="replaced"):
            ask_scratch._remove_posix_scratch(8, "child", (1, 2, 3))
        api.rmdir.assert_not_called()
    else:
        ask_scratch._remove_posix_scratch(8, "child", (1, 2, 3))
        api.rmdir.assert_called_once_with("child", dir_fd=8)
    if replaced == "before_open":
        api.scandir.assert_not_called()
        rmtree.assert_not_called()
    else:
        api.scandir.assert_called_once_with(api.open.return_value)
        api.unlink.assert_called_once_with("file", dir_fd=api.open.return_value)
        rmtree.assert_called_once_with("nested", dir_fd=api.open.return_value)
    api.open.assert_called_once_with("child", 7, dir_fd=8)
    api.close.assert_called_once_with(api.open.return_value)


@pytest.mark.parametrize("root", ["..", "alias", "missing-root"])
def test_scratch_resolves_added_roots_against_workspace(monkeypatch, root):
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="linux"))
    pin = Mock()
    monkeypatch.setattr(ask_scratch, "_pin_posix_parent", pin)
    resolve = Path.resolve

    def resolve_alias(path, *, strict=False):
        if path == _CHECKOUT / "alias":
            assert strict
            return _CHECKOUT.parent
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_alias)
    with ExitStack() as stack, pytest.raises(FileNotFoundError if root == "missing-root" else ValueError):
        ask_scratch.allocate_ask_scratch(stack, _CHECKOUT, (root,), Mock(), parent=_CHECKOUT.parent)
    pin.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path parsing")
@pytest.mark.parametrize("parent", [r"\\server\share", r"Z:\scratch"])
def test_windows_scratch_rejects_network_parent_before_filesystem_access(monkeypatch, parent):
    def temp_path(_size, buffer):
        buffer.value = parent
        return len(parent)

    kernel = Mock(GetTempPathW=Mock(side_effect=temp_path), GetDriveTypeW=Mock(return_value=4))
    monkeypatch.setattr(ask_scratch.ctypes, "WinDLL", Mock(return_value=kernel))
    pin, probe = Mock(), Mock(side_effect=AssertionError("tempfile must not probe for scratch"))
    monkeypatch.setattr(ask_scratch, "_pin_entry", pin)
    monkeypatch.setattr(tempfile, "gettempdir", probe)
    with ExitStack() as stack, pytest.raises(ValueError, match="local"):
        ask_scratch.allocate_ask_scratch(stack, _CHECKOUT, (), Mock())
    pin.assert_not_called()
    probe.assert_not_called()


def test_posix_scratch_retains_after_worker_launch(monkeypatch):
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="linux"))
    remove = Mock()
    monkeypatch.setattr(ask_scratch, "_remove_posix_scratch", remove)
    child = _CHECKOUT.parent / "peerhub-ask-test"
    scratch = ask_scratch.AskScratch(child, (1, 2, 3), parent_fd=8)
    scratch.track_worker(None)
    note = Mock()
    scratch.cleanup(note)
    note.assert_called_once_with("scratch_retained", allocation=child.name, reason="worker_liveness")
    remove.assert_not_called()


def test_per_ask_scratch_real_allocation_and_cleanup(tmp_path):
    with ExitStack() as stack:
        first = ask_scratch.allocate_ask_scratch(stack, _CHECKOUT, (), Mock(), parent=tmp_path.resolve()).path
        second = ask_scratch.allocate_ask_scratch(stack, _CHECKOUT, (), Mock(), parent=tmp_path.resolve()).path
        assert first != second and first.parent == second.parent == tmp_path.resolve()
        (first / "file").write_text("scratch", encoding="utf-8")
    assert not first.exists() and not second.exists()


def test_readonly_ask_gets_no_scratch(
    windows_scratch_launch: tuple[Path, Mock, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, process, mkdir, verify = windows_scratch_launch
    monkeypatch.setenv(_SCRATCH_ENV, str(parent))
    target = cli_runtime.CliRuntimeTarget(CX_SPEC.kind, _CHECKOUT, command=["codex"])
    for resume in (False, True):
        assert "test_scratch" not in _launch(target, resume=resume)
        argv = process.call_args.args[0]
        env = process.call_args.kwargs["env"]
        assert _SCRATCH_ENV not in env and _SCRATCH_PARENT not in env
        assert "--add-dir" not in argv and not any(arg.startswith("sandbox_workspace_write.writable_roots=") for arg in argv)
    mkdir.assert_not_called()
    verify.assert_not_called()


def test_cleanup_rechecks_windows_job_accounting_after_worker_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    child = _CHECKOUT.parent / "synthetic-scratch-child"
    job = Mock(active=Mock(side_effect=[True, False]))
    remove = Mock()
    sleep = Mock()
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ask_scratch, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=sleep))
    monkeypatch.setattr(ask_scratch, "open_ask_job", Mock(return_value=job))
    monkeypatch.setattr(ask_scratch, "_remove_scratch_entry", remove)
    scratch = ask_scratch.AskScratch(child, (1, 2, 3))  # pyright: ignore[reportPrivateUsage]
    note = Mock()

    with ExitStack() as stack:
        stack.callback(scratch.cleanup, note)
        scratch.track_worker("job")

    remove.assert_called_once_with(child, (1, 2, 3))
    note.assert_called_once_with("scratch_removed", allocation=child.name)
    sleep.assert_called_once_with(ask_scratch.NATIVE_POLL_SECONDS)
    job.close.assert_called_once()


def test_cleanup_holds_live_or_replaced_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ask_scratch, "time", SimpleNamespace(monotonic=Mock(side_effect=range(4))))
    child = _CHECKOUT.parent / "synthetic-scratch-child"
    directory = SimpleNamespace(st_dev=1, st_ino=3, st_ctime_ns=4, st_mode=stat.S_IFDIR)
    kernel = Mock()
    job = Mock(active=Mock(side_effect=[True, OSError("unknown"), False]))
    monkeypatch.setattr(ask_scratch, "open_ask_job", Mock(return_value=job))
    monkeypatch.setattr(ask_scratch, "_pin_entry", Mock(return_value=nullcontext((kernel, 1))))
    monkeypatch.setattr(ask_scratch, "_entry_attributes", Mock(return_value=stat.FILE_ATTRIBUTE_DIRECTORY))
    monkeypatch.setattr(Path, "lstat", Mock(return_value=directory))
    for reason in ("worker_liveness", "worker_liveness", "identity_or_cleanup"):
        scratch = ask_scratch.AskScratch(child, (1, 2, 4))  # pyright: ignore[reportPrivateUsage]
        note = Mock()
        scratch.track_worker("job")
        scratch.cleanup(note)
        note.assert_called_once_with("scratch_retained", allocation=child.name, reason=reason)
    kernel.SetFileInformationByHandle.assert_not_called()
    assert job.close.call_count == 3


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file paths and sharing flags")
def test_cleanup_opens_literal_entries_and_pin_denies_write_and_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    child = _CHECKOUT.parent / "synthetic-scratch-child. "
    kernel = Mock(CreateFileW=Mock(return_value=1), SetFileInformationByHandle=Mock(return_value=True))
    monkeypatch.setattr(ask_scratch.ctypes, "WinDLL", Mock(return_value=kernel))
    monkeypatch.setattr(Path, "lstat", Mock(return_value=SimpleNamespace(st_mode=stat.S_IFREG)))
    with ask_scratch._pin_entry(child):  # pyright: ignore[reportPrivateUsage]
        assert kernel.CreateFileW.call_args.args[1:3] == (0x81, 1)
    ask_scratch._remove_scratch_entry(child)  # pyright: ignore[reportPrivateUsage]
    assert kernel.CreateFileW.call_args.args[0] == "\\\\?\\" + str(child)
    kernel.SetFileInformationByHandle.assert_called_once()


@pytest.mark.parametrize("has_tmpdir", [False, True], ids=["tmpdir-unset", "tmpdir-inherited"])
def test_failed_restricted_token_probe_reports_tmp_path_not_run(
    windows_scratch_launch: tuple[Path, Mock, Mock, Mock], monkeypatch: pytest.MonkeyPatch, has_tmpdir: bool,
) -> None:
    _, process, mkdir, verify = windows_scratch_launch
    verify.return_value = False
    monkeypatch.setenv("TEMP", str(_CHECKOUT.parent / "original-temp"))
    monkeypatch.setenv("TMP", str(_CHECKOUT.parent / "original-tmp"))
    if has_tmpdir:
        monkeypatch.setenv("TMPDIR", str(_CHECKOUT.parent / "original-tmpdir"))
    else:
        monkeypatch.delenv("TMPDIR", raising=False)
    target = cli_runtime.CliRuntimeTarget(CX_SPEC.kind, _CHECKOUT, command=["codex"], writable=True)
    launch = _launch(target)
    assert launch["test_scratch"] == {
        "status": "unavailable", "reason": "restricted_token_access", "affected_tmp_path": "NOT RUN",
        "allocation": mkdir.call_args.args[0].name,
    }
    env = process.call_args.kwargs["env"]
    assert _SCRATCH_ENV not in env
    assert (env["TEMP"], env["TMP"]) == (os.environ["TEMP"], os.environ["TMP"])
    assert env.get("TMPDIR") == os.environ.get("TMPDIR")
    assert b"scratch is unavailable (restricted_token_access). " in process.call_args.kwargs["stdin"]
    assert b"tmp_path tests as NOT RUN" in process.call_args.kwargs["stdin"]
    assert "--add-dir" not in process.call_args.args[0]


@pytest.mark.parametrize("returncode, echoed_nonce, available", [
    (0, True, True),
    (0, False, False),
    (2, True, False),
])
def test_scratch_probe_argv_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch, returncode: int, echoed_nonce: bool, available: bool,
) -> None:
    workspace = str(_CHECKOUT)
    child = _CHECKOUT.parent / "synthetic-scratch-child"
    roots = (str(child),)
    env: dict[str, str] = {}
    monkeypatch.setattr(ask_scratch, "sys", SimpleNamespace(platform="win32"))
    nonce = "ab" * 16
    monkeypatch.setattr(cx, "uuid4", lambda: SimpleNamespace(bytes=bytes.fromhex(nonce)))
    monkeypatch.setattr(cx, "isolated_base_interpreter", lambda: "base-python")  # #1188 chooser; tested on its own
    worker = Mock(job_name="probe-job", wait=Mock(return_value=SimpleNamespace(
        returncode=returncode, timed_out=False, drain_timed_out=False,
        stdout=nonce.encode("ascii") + b"\n" if echoed_nonce else b"",
    )))
    spawn = Mock(return_value=worker)
    monkeypatch.setattr(cx, "BoundedProcess", spawn)
    monkeypatch.setattr(ask_scratch, "open_ask_job", Mock())
    scratch = ask_scratch.AskScratch(child, (1, 2, 3))  # pyright: ignore[reportPrivateUsage]
    probe_script = cx._SCRATCH_PROBE  # pyright: ignore[reportPrivateUsage]

    assert cx._verify_test_scratch(scratch, ["codex.cmd"], workspace, env, roots) is available

    argv = [
        "codex.cmd", "-c", "sandbox_mode='workspace-write'",
        "-c", f"sandbox_workspace_write.writable_roots=['{child}']",
        "sandbox", "--", "base-python", "-B", "-I", "-S", "-c", probe_script, str(child), nonce,
    ]
    spawn.assert_called_once_with(argv, stdin=None, cwd=workspace, env=env, timeout_s=15, max_bytes=8192)
    worker.start.assert_called_once_with(suspended=True)
    # #983: the npm codex.cmd shim runs through cmd.exe, so the real start refuses `"`; TOML literal strings avoid it.
    monkeypatch.setattr("peerhub.extensions.adapters.process.sys", SimpleNamespace(platform="win32"))
    check_argv(argv)


def test_scratch_probe_start_failure_fails_closed_with_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    child = _CHECKOUT.parent / "synthetic-scratch-child"
    monkeypatch.setattr(cx, "sys", SimpleNamespace(platform="win32", executable="python"))
    monkeypatch.setattr(cx, "allocate_ask_scratch", Mock(return_value=SimpleNamespace(path=child)))
    monkeypatch.setattr(cx, "BoundedProcess", Mock(return_value=Mock(start=Mock(side_effect=ValueError("unsafe")))))
    note = Mock()

    result = CX_SPEC.prepare_test_scratch(  # pyright: ignore[reportAttributeAccessIssue]
        ExitStack(), base=["codex.cmd"], workspace=str(_CHECKOUT), env={}, roots=("it's",),
        writable=True, allow_add_dir=True, note=note,
    )

    assert result == (("it's",), None, "restricted_token_access", child.name)
    note.assert_called_once_with("scratch_error", reason="restricted_token_access", error="ValueError")
    # A root a TOML literal string cannot hold falls back to a basic string (#983).
    assert cx._toml_list(("a", "it's")) == """['a',"it's"]"""  # pyright: ignore[reportPrivateUsage]


def _assert_no_scratch_allocations(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> Path | None:
    with monkeypatch.context() as patch:
        mkdir = Mock()
        patch.setattr(os, "mkdir", mkdir)
        scratch = request.getfixturevalue("_scratch_parent")
        mkdir.assert_not_called()
    return scratch


def _assert_standard_factory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _assert_no_scratch_allocations(request, monkeypatch) is None
    path: Path = request.getfixturevalue("tmp_path")
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    assert path.is_dir() and path.parent == factory.getbasetemp()


def test_root_inside_repo_refused(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(_CHECKOUT / "tests"))
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_in_repo")
    assert _assert_no_scratch_allocations(request, monkeypatch) is None


@pytest.mark.parametrize(
    ("mode", "attributes"),
    [(stat.S_IFLNK, 0), (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT)],
    ids=["symlink", "junction"],
)
def test_reparse_parent_refused(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, mode: int, attributes: int,
) -> None:
    parent = _CHECKOUT / "tests" / "synthetic-reparse"
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(parent / "descendant"))
    lstat = Path.lstat

    def inspect_component(path: Path, *args, **kwargs):
        if path == parent:
            return SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", inspect_component)
        assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_reparse")
        assert _assert_no_scratch_allocations(request, monkeypatch) is None


def test_unset_env_uses_standard_factory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.delenv(_SCRATCH_ENV, raising=False)
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_unset")
    _assert_standard_factory(request, monkeypatch)


def test_stale_scratch_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(_CHECKOUT.parent / f"missing-{uuid4().hex}"))
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_missing")
    _assert_standard_factory(request, monkeypatch)


def test_other_peer_uses_standard_factory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CC_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(_CHECKOUT.parent))
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_inapplicable")
    _assert_standard_factory(request, monkeypatch)


@pytest.mark.native_tmp_path
def test_native_tmp_path_keeps_standard_factory(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(test_fixtures, "_test_scratch_parent", Mock(return_value=(_CHECKOUT.parent, None)))
    _assert_standard_factory(request, monkeypatch)


def test_worker_paths_disjoint(monkeypatch: pytest.MonkeyPatch) -> None:
    parent = _CHECKOUT.parent
    children: dict[Path, bytes] = {}
    cleanups: list[Callable[[], None]] = []

    def mkdir(child: Path) -> None:
        assert child.parent == parent
        assert child not in children
        children[child] = b""

    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(test_fixtures, "_remove_scratch_child", children.pop)
    first_worker = Mock(spec=pytest.FixtureRequest, addfinalizer=cleanups.append)
    second_worker = Mock(spec=pytest.FixtureRequest, addfinalizer=cleanups.append)
    first = test_fixtures._make_scratch_child(parent, first_worker)
    second = test_fixtures._make_scratch_child(parent, second_worker)
    children[first], children[second] = b"first", b"second"
    cleanups[0]()
    assert children == {second: b"second"}
    cleanups[1]()
    assert children == {}


def test_basetemp_is_under_scratch_child(pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = _CHECKOUT.parent
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(parent))
    factory = pytest.TempPathFactory.from_config(pytestconfig, _ispytest=True)
    config = Mock(spec=pytest.Config, _tmp_path_factory=factory)
    mkdir = Mock()
    monkeypatch.setattr(os, "mkdir", mkdir)

    test_fixtures.pytest_configure(config)

    basetemp = factory.getbasetemp()
    child = basetemp.parent
    assert child.parent == parent.resolve()
    assert mkdir.call_args_list == [call(child), call(basetemp)]


@pytest.fixture
def external_scratch_parent(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    parent = test_fixtures._make_scratch_child(tmp_path_factory.getbasetemp(), request, "scratch-parent")
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(parent))
    return parent


def test_isolation_paths_are_siblings(request: pytest.FixtureRequest, external_scratch_parent: Path) -> None:
    parent = external_scratch_parent
    scratch: Path = request.getfixturevalue("tmp_path")
    probes = test_fixtures._make_fixture_temp_dir(request, "provider-probes")
    leads = test_fixtures._make_fixture_temp_dir(request, "lead-dirs")
    home = test_fixtures._make_scratch_child(parent, request, "config-home", create=False)
    assert {path.parent for path in (scratch, probes, leads, home)} == {parent}
    assert len({scratch, probes, leads, home}) == 4
    assert list(scratch.iterdir()) == []
    assert not home.exists()


def test_cleanup_preserves_junction_target_and_removes_readonly_file(tmp_path: Path) -> None:
    child = tmp_path / "scratch"
    child.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"outside")
    junction = child / "junction"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(junction))  # pyright: ignore[reportUnknownMemberType]
    else:
        junction.symlink_to(outside, target_is_directory=True)
    readonly = child / "readonly"
    readonly.write_bytes(b"scratch")
    readonly.chmod(stat.S_IREAD)
    try:
        test_fixtures._remove_scratch_child(child)
        assert not child.exists()
        assert sentinel.read_bytes() == b"outside"
    finally:
        if readonly.exists():
            readonly.chmod(stat.S_IREAD | stat.S_IWRITE)
        if junction.is_junction():
            junction.rmdir()
        elif junction.is_symlink():
            junction.unlink()


def test_fixture_uses_scratch_child(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory,
) -> None:
    if os.environ.get(_SCRATCH_ENV):
        parent, reason = test_fixtures._test_scratch_parent(os.environ)
        assert parent is not None, reason
        assert tmp_path_factory.getbasetemp().parent.parent == parent
    else:
        parent = request.getfixturevalue("external_scratch_parent")
    existing = test_fixtures._make_scratch_child(parent, request, "existing")
    sentinel = existing / "sentinel"
    sentinel.write_bytes(b"existing child")
    tmp_path: Path = request.getfixturevalue("tmp_path")
    assert tmp_path.parent == parent
    assert tmp_path != existing
    assert list(tmp_path.iterdir()) == []
    nonce = os.urandom(32)
    path = tmp_path / "nonce"
    with path.open("xb") as stream:
        stream.write(nonce)
    result = subprocess.run(
        [sys.executable, "-c", "from pathlib import Path; import sys; "
         "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())", str(path)],
        capture_output=True, check=True, timeout=15,
    )
    assert result.stdout == nonce
    assert sentinel.read_bytes() == b"existing child"


def test_scratch_child_removal_steps_out_of_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # #759: the finalizer can run while a test's chdir still points inside the child (WinError 32 on Windows).
    child = tmp_path / "child"
    (child / "nested").mkdir(parents=True)
    monkeypatch.chdir(child / "nested")
    test_fixtures._leave_and_remove_scratch_child(child)
    assert not child.exists()
    assert Path.cwd().resolve() == tmp_path.resolve()
