"""R-cc-read-dir (#997): a writable cc ask with read-only input folders, `--read-dir DIR` (docs/adapters/cc.md)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unicodedata
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from peerhub.cli.app import main
from peerhub.core.store import CoreStore, IdempotencyConflictError
from peerhub.extensions import accounts
from peerhub.extensions import ask as ask_module
from peerhub.extensions.adapters import CliRuntimeTarget, ask_scratch, cli_runtime, common, exclusive_root
from peerhub.extensions.adapters.registry import CC_SPEC
from peerhub.extensions.bridge_errors import SessionBindingMismatchError
from peerhub.extensions.runtime_contract import PrespawnError
from tests.communication.adapters.conftest import FAKE
from tests.communication.fakes.runtime import FakeRuntimeTarget

windows = pytest.mark.skipif(sys.platform != "win32", reason="--read-dir is measured on Windows only")


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A workspace, an input folder, a store, settings and temp folders side by side, and the fake CLI as cc."""
    found = SimpleNamespace(ws=tmp_path / "ws", input=tmp_path / "in put", store=tmp_path / "store",
                            temp=tmp_path / "temp", config=tmp_path / "config", settings=tmp_path / "claude-settings",
                            other=tmp_path / "other")
    for folder in vars(found).values():
        folder.mkdir()
    found.db = found.store / "core.db"
    found.launched = found.store / "launched.jsonl"
    found.tmp = tmp_path
    for name in ("TMP", "TEMP"):
        monkeypatch.setenv(name, str(found.temp))
    monkeypatch.delenv("PEERHUB_TEST_SCRATCH", raising=False)
    monkeypatch.delenv("PEERHUB_TEST_SCRATCH_PARENT", raising=False)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(found.config))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(found.settings))
    monkeypatch.setenv("FAKE_KIND", "cc")
    monkeypatch.setenv("FAKE_LAUNCH_LOG", str(found.launched))
    monkeypatch.setattr("peerhub.extensions.adapters.registry.resolve_binary", lambda spec: [sys.executable, FAKE])
    CoreStore(found.db)
    found.version = "2.1.357"  # the suite's fake CLIs report an older one (conftest), too old for --read-dir
    monkeypatch.setattr(CliRuntimeTarget, "_settings_cli_version", lambda self, base, env, san: found.version)
    return found


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Stop at the launch: no turn process starts."""
    process = Mock(return_value=Mock(pid=42, job_name="test-job", deadline=10.0))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    monkeypatch.setattr(cli_runtime, "process_created", Mock(return_value=123.0))
    monkeypatch.setattr(cli_runtime, "capture_process_identity", Mock(return_value="identity"))
    monkeypatch.setattr(ask_scratch, "open_ask_job", Mock(return_value=Mock(active=Mock(return_value=False))))
    return process


def _target(found: SimpleNamespace, **options: Any) -> CliRuntimeTarget:
    options.setdefault("writable", True)
    if options.get("read_dirs"):
        options.setdefault("read_dir_store", found.db)
    return CliRuntimeTarget("cc", found.ws, command=[sys.executable, FAKE], **options)


def _launch(target: CliRuntimeTarget, process: Mock, *, resume: bool = False) -> SimpleNamespace:
    if resume:
        target.resume_session("session", vendor_session_id="vendor-session")
    events = iter(target.deliver_supervised("session", SimpleNamespace(body="hello", stream_id="stream"), [], Mock()))
    try:
        assert next(events)[0] == "started"
        argv = process.call_args.args[0]
        path = Path(argv[argv.index("--settings") + 1])
        return SimpleNamespace(argv=argv, env=process.call_args.kwargs["env"], settings=json.loads(path.read_text(encoding="ascii")), settings_path=path,
                               prompt=process.call_args.kwargs["stdin"].decode())
    finally:
        getattr(events, "close")()


def _note(*folders_: Path) -> str:
    listed = json.dumps([folder.resolve().as_posix() for folder in folders_], ensure_ascii=False)
    return (f"Input directories to read and never change: {listed}. Pass these paths to Read, Grep or Glob. Claude Code "
            "has a rule that allows this and one that refuses edits there; other rules can block the reads or switch "
            "both off, so report a refused read and change nothing there, also not with a script, a test or Git.\n\n")


def _values(argv: list[str], flag: str) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv) if item == flag]


def _ask(found: SimpleNamespace, prompt: str = "hello", **options: Any) -> dict[str, Any]:
    options.setdefault("writable", True)
    options.setdefault("workspace", found.ws)
    options.setdefault("read_dirs", [str(found.input)])
    return ask_module.ask(found.db, options.pop("peer", "cc"), prompt, **options)


def _run(capsys: pytest.CaptureFixture[str], found: SimpleNamespace, *args: str, peer: str = "cc",
         folder: str | Path | None = None, writable: bool = True) -> tuple[int, dict[str, Any]]:
    code = main(["--db", str(found.db), "ask", peer, "hello", "-w", str(found.ws),
                 *(["--writable"] if writable else []), "--read-dir", str(found.input if folder is None else folder),
                 "--json", *args])
    return code, json.loads(capsys.readouterr().out)


@windows
def test_the_outside_paths_warning_counts_a_read_dir_as_granted(folders: SimpleNamespace,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    inside, outside = folders.input / "notes.md", folders.other / "x.md"
    for named, expected in ((f'"{inside}"', None), (f'"{inside}" and "{outside}"', str(outside))):
        assert main(["--db", str(folders.db), "ask", "cc", f"Read {named}", "-w", str(folders.ws), "--writable",
                     "--read-dir", str(folders.input), "--dry-run", "--json"]) == 0
        stderr = json.loads(capsys.readouterr().out)["stderr"]
        if expected is None:
            assert "absolute path" not in stderr
        else:
            assert ("names 1 absolute path(s) outside the workspace, --add-dir and --read-dir roots: "
                    f"{expected}.") in stderr


def _prompts(db: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db)) as conn:
        return [json.loads(row[0]) for row in conn.execute("SELECT metadata_json FROM records WHERE kind='prompt'")]


def _launches(found: SimpleNamespace) -> list[list[str]]:
    if not found.launched.exists():
        return []
    return [json.loads(line)["argv"] for line in found.launched.read_text(encoding="utf-8").splitlines()]


def _refused(found: SimpleNamespace, capsys: pytest.CaptureFixture[str], reason: str, message: str,
             *args: str, **options: Any) -> None:
    for dry_run in ((), ("--dry-run",)):
        code, payload = _run(capsys, found, *args, *dry_run, **options)
        error = payload["error"]
        assert (code, error["code"], error.get("reason")) == (2, "read_dir_refused", reason), payload
        assert f"read_dir_refused {reason}: " in error["message"] and message in error["message"], error["message"]
        assert not _prompts(found.db) and not _launches(found)


def _junction(link: Path, to: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(to), str(link))  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]


# --- 1


@windows
def test_launch_carries_both_rules_and_no_native_add_dir(folders: SimpleNamespace, launches: Mock) -> None:
    second = folders.tmp / "r&d, kim's (a)_1.x-y 자료"
    second.mkdir()
    target = _target(folders, read_dirs=[str(second) + "\\", str(folders.input)])
    base = str(folders.tmp.resolve())
    prefix = f"//{base[0].lower()}{base[2:]}".replace("\\", "/")
    rules = [f"{prefix}/in put/**", f"{prefix}/r&d, kim's (a)_1.x-y 자료/**"]
    for resume in (False, True):
        turn = _launch(target, launches, resume=resume)
        assert ("--resume" in turn.argv) is resume
        permissions = turn.settings["permissions"]
        assert permissions["allow"] == [f"Read({rule})" for rule in rules]
        assert permissions["deny"][-2:] == [f"Edit({rule})" for rule in rules]
        assert not [rule for rule in permissions["deny"][:-2] if not rule.startswith("Bash(")]
        assert "blockWritesOutsideWorkingDirectories" not in json.dumps(turn.settings)
        (added,) = _values(turn.argv, "--add-dir")  # the ask's scratch only
        assert Path(added).name.startswith("peerhub-ask-")
        assert _note(folders.input, second) in turn.prompt
        assert turn.prompt.index(_note(folders.input, second)) < turn.prompt.index("hello")


# --- 2 (passes without the feature): the values below were taken at af95b9ff, with the run's paths replaced

_GIT_PINS = (("core.fsmonitor", "false"), ("diff.autoRefreshIndex", "false"), ("log.showSignature", "false"),
             ("status.showUntrackedFiles", "normal"))
FROZEN: dict[str, Any] = {
    "argv": ["PYTHON", "FAKE", "--settings", "SETTINGS", "-p", "-", "--output-format", "stream-json", "--verbose",
             "--setting-sources", "user", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome",
             "--permission-mode", "acceptEdits", "--add-dir", "SCRATCH", "--append-system-prompt"],
    "digests": {"note": "434fef511dc76a8250ed07c65b1ebd436c349b75f51ffe2d7358303f4e08fc01",
                "settings": "f6815bbb74eceef59adf8d76d094d8b6e3708991e1d628b1d3d4c788817ee9bb",
                "prompt": "3f0cbdcd4b7f6467d07b93610081b11db84c4e9f1042223a8de62776389abf96"},
    "environment": {
        "DISABLE_AUTOUPDATER": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "GIT_CONFIG_PARAMETERS": "",
        "GIT_CONFIG_COUNT": "8", **{f"GIT_CONFIG_{part}_{index}": pin[position] for index, pin in enumerate(_GIT_PINS * 2)
                                    for position, part in enumerate(("KEY", "VALUE"))},
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "RIPGREP_CONFIG_PATH": "",
        "PEERHUB_PEER": "cc", "PEERHUB_STREAM": "stream"},
    "record": {"runtime_kind": "cc", "session_selector": "latest", "web": False, "ask_workspace": "WS",
               "adapter_fingerprint": "adapter:cc:v2"},
}
_ADAPTER_ENV = ("DISABLE_AUTOUPDATER", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
                "RIPGREP_CONFIG_PATH", "PEERHUB_PEER", "PEERHUB_STREAM")


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _normalized(value: Any, paths: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _normalized(item, paths) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalized(item, paths) for item in value]
    if isinstance(value, str):
        for path, name in paths.items():
            value = value.replace(path, name)
    return value


@windows  # the values were taken there; paths and hook spellings differ elsewhere
def test_without_read_dir_nothing_changes(folders: SimpleNamespace, launches: Mock,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda *_: frozenset({"add_dir", "no_chrome"}))
    for name in list(os.environ):
        if name.startswith("GIT_") or name in _ADAPTER_ENV:
            monkeypatch.delenv(name)
    parent = dict(os.environ)
    target = _target(folders)
    turn = _launch(target, launches)
    (scratch,) = _values(turn.argv, "--add-dir")
    (hook,) = turn.settings["hooks"]["PreToolUse"]
    paths = {str(turn.settings_path): "SETTINGS", str(turn.settings_path.parent): "SPOOL",
             str(Path(cli_runtime.__file__).with_name("cc_instruction_hook.py")): "HOOK", scratch: "SCRATCH", str(folders.ws.resolve()): "WS",
             hook["hooks"][0]["args"][2]: "GATE", sys.executable: "PYTHON", FAKE: "FAKE"}
    assert Path(hook["hooks"][0]["args"][2]).name == "cc_bash_gate.py"  # the replaced path still names its script
    argv = _normalized(turn.argv, paths)
    assert argv[:-1] == FROZEN["argv"]
    settings = _normalized(turn.settings, paths)
    observed = {"note": _digest(argv[-1]), "settings": _digest(settings),
                "prompt": _digest(_normalized(turn.prompt, paths))}
    assert observed == FROZEN["digests"]
    assert {name: value for name, value in turn.env.items() if parent.get(name) != value} == FROZEN["environment"]
    assert not set(parent) - set(turn.env)
    scope = f"{os.path.normcase(str(folders.ws.resolve()))}|w"
    assert target.binding() == f"default/default#{hashlib.sha256(scope.encode('utf-8')).hexdigest()[:12]}"


def test_without_read_dir_the_record_and_resume_are_unchanged(folders: SimpleNamespace) -> None:
    for request in ("first", "second"):
        result = ask_module.ask(folders.db, "cc", "hello", writable=True, workspace=folders.ws, stream_id="s",
                                request_id=request)
        assert result["status"] == "delivered", result
    first, second = _prompts(folders.db)
    scope = f"{os.path.normcase(str(folders.ws.resolve()))}|w"
    assert first == second
    assert len(first.pop("workspace_generation")) == 32
    assert _normalized(first, {str(folders.ws.resolve()): "WS"}) == {
        **FROZEN["record"], "binding": f"default/default#{hashlib.sha256(scope.encode('utf-8')).hexdigest()[:12]}"}
    assert [_values(argv, "--resume") for argv in _launches(folders)] == [[], ["s1"]]


# --- 3


def _text(value: str):
    return lambda found, patch: value


def _missing(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    return str(found.tmp / "gone")


def _file(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    (found.tmp / "file").write_text("x", encoding="utf-8")
    return str(found.tmp / "file")


def _linked(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    (found.input / "sub").mkdir()
    _junction(found.tmp / "link", found.input)
    return str(found.tmp / "link" / "sub")


def _network_drive(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    patch.setattr(exclusive_root, "_local_windows_drive", lambda _: False)
    return str(found.input)


def _other_name(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    from peerhub.extensions.adapters import read_dirs

    patch.setattr(read_dirs, "_real_path", lambda _: str(found.other))
    return str(found.input)


def _case_sensitive(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    from peerhub.extensions.adapters import read_dirs

    patch.setattr(read_dirs, "_case_sensitive", lambda folder: folder == found.tmp.resolve())
    return str(found.input)


def _query_fails(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    from peerhub.extensions.adapters import read_dirs

    patch.setattr(read_dirs, "_case_sensitive", Mock(side_effect=OSError("denied")))
    return str(found.input)


def _not_listable(found: SimpleNamespace, patch: pytest.MonkeyPatch) -> str:
    from peerhub.extensions.adapters import read_dirs

    patch.setattr(read_dirs, "_list", Mock(side_effect=PermissionError("denied")))
    return str(found.input)


PLAIN = "is not a plain local path"
PATH_REFUSALS = {
    "relative": (_text("in put"), PLAIN),
    "network": (_text("\\\\server\\share\\x"), PLAIN),
    "device": (_text("\\\\.\\C:\\x"), PLAIN),
    "extended": (_text("\\\\?\\C:\\x"), PLAIN),
    "drive-root": (_text("C:\\"), PLAIN),
    "stream": (_text("C:\\x:y"), PLAIN),
    "short-name": (_text("C:\\PROGRA~1"), PLAIN),
    "dot-dot": (_text("C:\\a\\..\\b"), PLAIN),
    "reserved": (_text("C:\\a\\CON"), PLAIN),
    "trailing-dot": (_text("C:\\a\\b."), PLAIN),
    "too-long": (_text("C:\\" + "a" * 245), PLAIN),
    "bracket": (_text("C:\\x[ab]"), PLAIN),
    "semicolon": (_text("C:\\a;b"), PLAIN),
    "decomposed": (_text("C:\\" + unicodedata.normalize("NFD", "자료")), PLAIN),
    "other-script": (_text("C:\\caf\u00e9"), PLAIN),
    "network-drive": (_network_drive, "is not on a local drive"),
    "missing": (_missing, "does not exist or cannot be opened"),
    "not-listable": (_not_listable, "does not exist or cannot be opened"),
    "junction": (_linked, "has a link or junction in it"),
    "file": (_file, "is not a folder"),
    "other-name": (_other_name, "is another name for "),
    "case-sensitive": (_case_sensitive, "is below a folder where names differ by letter case"),
    "case-query": (_query_fails, "is below a folder where names differ by letter case"),
}


@windows
@pytest.mark.parametrize("name", PATH_REFUSALS)
def test_path_refusals(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
                       name: str) -> None:
    setup, message = PATH_REFUSALS[name]
    folder = setup(folders, monkeypatch)
    _refused(folders, capsys, "path", f"{folder} {message}", folder=folder)


@windows
def test_path_refusals_leave_an_allowed_name_alone(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    sibling = folders.tmp / "Ab9 . _ - ( ) & , ' 한글"
    sibling.mkdir()
    code, payload = _run(capsys, folders, folder=sibling)
    assert (code, payload["status"]) == (0, "delivered"), payload
    assert _prompts(folders.db)[0]["read_dirs"] == [os.path.normcase(str(sibling))]


@windows
def test_path_refusal_order_touches_no_disk_for_bad_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.adapters import read_dirs

    drive = Mock(side_effect=AssertionError("no disk access"))
    monkeypatch.setattr(exclusive_root, "_local_windows_drive", drive)
    with pytest.raises(read_dirs.ReadDirRefusal, match=PLAIN):
        read_dirs.plain_folder("\\\\server\\share\\x")
    drive.assert_not_called()


# --- 4


def _holder(found: SimpleNamespace, name: str) -> Path:
    path = found.tmp / f"holds-{name}" / name
    path.mkdir(parents=True)
    return path


def _protected(found: SimpleNamespace, patch: pytest.MonkeyPatch, name: str) -> tuple[Path, list[str], str]:
    """A protected folder of kind `name` alone below a folder of its own, the extra options, and its name."""
    folder = _holder(found, name)
    args: list[str] = []
    label = {"workspace": "the workspace", "add-dir": "an --add-dir folder", "temp": "the temp folder",
             "store": "the store folder", "config": "the PeerHub config folder",
             "settings": "the settings folder"}[name]
    if name == "workspace":
        found.ws = folder
    elif name == "add-dir":
        args = ["--add-dir", str(folder)]
    elif name == "temp":
        for variable in ("TMP", "TEMP"):
            patch.setenv(variable, str(folder))
    elif name == "store":
        found.db = folder / "core.db"
        CoreStore(found.db)
    elif name == "config":
        patch.setenv("PEERHUB_CONFIG_HOME", str(folder))
    else:
        patch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    return folder, args, label


KINDS = ("workspace", "add-dir", "temp", "store", "config", "settings")


@windows
@pytest.mark.parametrize("name", KINDS)
def test_overlap_refusals(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                          monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    folder, args, label = _protected(folders, monkeypatch, name)
    _refused(folders, capsys, "overlap", f"{folder.parent} contains {label} (", *args, folder=folder.parent)
    inner = folder / "sub"
    inner.mkdir()
    _refused(folders, capsys, "overlap", f"{inner} is inside {label} (", *args, folder=inner)


@windows
def test_overlap_refusals_cover_the_store_scratch(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.core.workspace import store_scratch_dir

    inner = store_scratch_dir(folders.db) / "sub"
    inner.mkdir(parents=True)
    _refused(folders, capsys, "overlap", f"{inner} is inside the store folder (", folder=inner)


@windows
@pytest.mark.parametrize("which", ["recorded", "validated"])
def test_overlap_refusals_of_an_account_root(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                             which: str) -> None:
    from peerhub.extensions.adapters.read_dirs import ReadDirRefusal

    monkeypatch.setenv("HOME", str(folders.other))
    monkeypatch.setenv("USERPROFILE", str(folders.other))
    root = _holder(folders, "account")
    accounts.bind_account(folders.db, peer_id="worker", provider="cc", alias="a", root=root)
    folder = root.parent
    if which == "validated":
        moved = _holder(folders, "moved")
        monkeypatch.setattr(accounts, "validate_launch", lambda db, binding, workspace, **_: accounts.AccountSnapshot(
            binding.slot_id, binding.provider, moved))
        folder = moved.parent
    with pytest.raises(ReadDirRefusal, match="contains the settings folder") as refused:
        _ask(folders, peer="worker", read_dirs=[str(folder)])
    assert refused.value.reason == "overlap"
    assert not _prompts(folders.db) and not _launches(folders)


@windows
@pytest.mark.parametrize("given", ["elsewhere", "elsewhere/inner", "elsewhere/inner/sub"])
def test_overlap_refusals_follow_a_linked_store_scratch(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                                        given: str) -> None:
    from peerhub.core.workspace import store_scratch_dir

    (folders.tmp / "elsewhere" / "inner" / "sub").mkdir(parents=True)
    scratch = store_scratch_dir(folders.db)
    scratch.parent.mkdir(exist_ok=True)
    _junction(scratch, folders.tmp / "elsewhere" / "inner")
    folder = folders.tmp / given
    words = "is inside" if given.endswith("sub") else "contains"
    _refused(folders, capsys, "overlap", f"{folder} {words} the store folder (", folder=folder)


# --- point 2 of the code review: the folders around DIR can change during the wait


@windows
def test_overlap_found_after_the_wait(folders: SimpleNamespace) -> None:
    def redirect(*_: object) -> None:
        folders.settings.rmdir()
        _junction(folders.settings, folders.input)

    result = _ask(folders, request_id="wait", before_dispatch=redirect)
    assert (result["status"], result.get("reason")) == ("failed_not_started", "overlap"), result
    assert "contains the settings folder" in json.dumps(result), result
    assert not _launches(folders)
    os.rmdir(folders.settings)
    folders.settings.mkdir()
    assert _ask(folders, request_id="wait")["status"] == "delivered"
    assert len(_launches(folders)) == 1 and len(_prompts(folders.db)) == 1


@windows
def test_overlap_found_after_the_version_probe(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    probes: list[int] = []

    def probe(*_: object) -> str:  # it can wait 30 seconds; the folders are redirected during the first one
        if not probes:
            folders.settings.rmdir()
            _junction(folders.settings, folders.input)
        probes.append(1)
        return "2.1.357"

    monkeypatch.setattr(CliRuntimeTarget, "_settings_cli_version", probe)
    result = _ask(folders, request_id="probe")
    assert probes and (result["status"], result.get("reason")) == ("failed_not_started", "overlap"), result
    assert not _launches(folders)
    os.rmdir(folders.settings)
    folders.settings.mkdir()
    assert _ask(folders, request_id="probe")["status"] == "delivered"
    assert len(_launches(folders)) == 1 and len(_prompts(folders.db)) == 1


@windows
def test_overlap_found_when_temp_is_redirected_during_the_wait(folders: SimpleNamespace) -> None:
    def redirect(*_: object) -> None:  # the scratch allocation would refuse the link first, with its own error
        folders.temp.rename(folders.tmp / "temp-moved")
        _junction(folders.temp, folders.input)

    result = _ask(folders, request_id="temp", before_dispatch=redirect)
    assert (result["status"], result.get("reason")) == ("failed_not_started", "overlap"), result
    assert not _launches(folders)
    os.rmdir(folders.temp)
    folders.temp.mkdir()
    assert _ask(folders, request_id="temp")["status"] == "delivered"
    assert len(_launches(folders)) == 1 and len(_prompts(folders.db)) == 1


# --- the flag decides what the record holds, not the runtime


def test_an_injected_runtime_cannot_add_read_dirs_to_the_record(folders: SimpleNamespace) -> None:
    runtime, plain = FakeRuntimeTarget(), FakeRuntimeTarget()
    runtime.read_dirs = ("x",)  # pyright: ignore[reportAttributeAccessIssue]
    runtime.script_deliver(("started", "i"), ("terminal", {"response": "OK"}))
    result = ask_module.ask(folders.db, "cc", "hello", request_id="same", runtime=runtime)
    assert result["status"] == "delivered", result
    (metadata,) = _prompts(folders.db)
    assert "read_dirs" not in metadata
    again = ask_module.ask(folders.db, "cc", "hello", request_id="same", runtime=plain)
    assert again["status"] == "recovered_terminal", again


# --- links are followed no further than the first one


@windows
@pytest.mark.parametrize("check", ["read-dir", "exclusive-root"])
def test_no_entry_is_read_on_another_drive_or_below_a_link(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                                           check: str) -> None:
    from peerhub.extensions.adapters import read_dirs

    judge = read_dirs.plain_folder if check == "read-dir" else exclusive_root._usable_folder  # pyright: ignore[reportPrivateUsage]
    (folders.input / "sub" / "deeper").mkdir(parents=True)
    link = folders.tmp / "link"
    _junction(link, folders.input)
    read: list[Path] = []
    lstat = Path.lstat
    monkeypatch.setattr(Path, "lstat", lambda self: read.append(self) or lstat(self))
    with pytest.raises(ValueError, match="has a link or junction in it"):
        judge(str(link / "sub" / "deeper"))
    assert link in read and not [path for path in read if link in path.parents]
    read.clear()
    monkeypatch.setattr(exclusive_root, "_local_windows_drive", lambda _: False)
    with pytest.raises(ValueError, match="is not on a local drive"):
        judge(str(folders.input / "sub"))
    assert not read


# --- 5


@windows
def test_scratch_and_settings_share_the_checked_temp_parent(folders: SimpleNamespace, launches: Mock,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(folders.other))
    turn = _launch(_target(folders, read_dirs=[str(folders.input)]), launches)
    (scratch,) = _values(turn.argv, "--add-dir")
    assert Path(scratch).parent == folders.temp.resolve()
    assert turn.settings_path.parent.parent == folders.temp.resolve()


# --- 6


@windows
@pytest.mark.parametrize("peer, platform, writable, reason", [
    ("cx", "win32", True, "unsupported_peer"), ("ag", "win32", True, "unsupported_peer"),
    ("oa", "win32", True, "unsupported_peer"), ("cc", "linux", True, "unsupported_peer"),
    ("cc", "win32", False, "not_writable")])
def test_unsupported_peers_and_platform(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                        monkeypatch: pytest.MonkeyPatch, peer: str, platform: str, writable: bool,
                                        reason: str) -> None:
    from peerhub.extensions.adapters import read_dirs

    monkeypatch.setattr(read_dirs, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(ask_module, "build_ask_target", Mock(side_effect=AssertionError("refused before the target")))
    message = {"unsupported_peer": "only cc on Windows can take --read-dir",
               "not_writable": "a read-only ask reads other folders with --add-dir DIR"}[reason]
    _refused(folders, capsys, reason, message, peer=peer, writable=writable)


@windows
def test_unsupported_peers_and_platform_accept_a_cc_alias(folders: SimpleNamespace,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = _run(capsys, folders, "--dry-run", peer="claude")
    assert code == 0, payload


# --- 7


@windows
def test_changed_set(folders: SimpleNamespace) -> None:
    second = folders.tmp / "second"
    second.mkdir()
    one, two = [str(folders.input)], [str(folders.input), str(second)]
    first = _ask(folders, read_dirs=two, stream_id="s", request_id="r1")
    assert first["status"] == "delivered", first
    assert _ask(folders, read_dirs=two[::-1] + one, stream_id="s", request_id="r2")["status"] == "delivered"
    assert _ask(folders, read_dirs=one, stream_id="s", request_id="r3")["status"] == "delivered"
    argvs = _launches(folders)
    assert ["--resume" in argv for argv in argvs] == [False, True, False]
    assert [metadata["read_dirs"] for metadata in _prompts(folders.db)] == [
        sorted(os.path.normcase(folder) for folder in folders_) for folders_ in (two, two, one)]
    with closing(sqlite3.connect(folders.db)) as conn:
        (handle,) = conn.execute("SELECT session_handle FROM bridge_deliveries ORDER BY seq LIMIT 1").fetchone()
    with pytest.raises(SessionBindingMismatchError):
        _ask(folders, read_dirs=one, stream_id="s", request_id="r4", session=handle)
    with pytest.raises(IdempotencyConflictError):
        _ask(folders, read_dirs=one, stream_id="s", request_id="r2")
    assert len(_launches(folders)) == 3


# --- 8


@windows
@pytest.mark.parametrize("change", ["deleted", "junction"])
def test_settled_replay_ignores_the_folder(folders: SimpleNamespace, change: str) -> None:
    assert _ask(folders, request_id="once")["status"] == "delivered"
    folders.input.rmdir()
    if change == "junction":
        _junction(folders.input, folders.other)
    replay = _ask(folders, request_id="once")
    assert replay["status"] == "recovered_terminal", replay
    preview = _ask(folders, request_id="once", dry_run=True)
    assert preview["replay"] is True, preview
    assert len(_launches(folders)) == 1


def _replace(found: SimpleNamespace) -> None:
    found.input.rmdir()
    _junction(found.input, found.other)


# --- 9, and the unsettled half of 8


@windows
def test_folder_replaced_during_the_wait(folders: SimpleNamespace) -> None:
    result = _ask(folders, request_id="wait", before_dispatch=lambda *_: _replace(folders))
    assert (result["status"], result.get("reason")) == ("failed_not_started", "path"), result
    assert not _launches(folders)
    os.rmdir(folders.input)
    folders.input.mkdir()
    again = _ask(folders, request_id="wait")
    assert again["status"] == "delivered", again
    assert len(_launches(folders)) == 1 and len(_prompts(folders.db)) == 1


@windows
def test_unsettled_retry_refuses_a_replaced_folder(folders: SimpleNamespace) -> None:
    from peerhub.extensions.adapters.read_dirs import ReadDirRefusal

    result = _ask(folders, request_id="wait", before_dispatch=lambda *_: _replace(folders))
    assert result["status"] == "failed_not_started", result
    with pytest.raises(ReadDirRefusal, match="has a link or junction in it"):
        _ask(folders, request_id="wait")
    assert not _launches(folders)


# --- 10

OLD = "is older than 2.1.357, which --read-dir needs; update it"
UNKNOWN = "cannot confirm Claude Code 2.1.357+, which --read-dir needs: installed version unknown"


@windows
@pytest.mark.parametrize("version, message", [
    ("2.1.356", f"Claude Code 2.1.356 {OLD}"), ("2.1.357-rc.1", f"Claude Code 2.1.357-rc.1 {OLD}"), (None, UNKNOWN)])
def test_old_or_unknown_version_does_not_start(folders: SimpleNamespace, capsys: pytest.CaptureFixture[str],
                                               version: str | None, message: str) -> None:
    folders.version = version
    code, payload = _run(capsys, folders, "--dry-run")
    assert code == 0, payload  # a dry run checks the options; the version is checked at delivery
    code, payload = _run(capsys, folders)
    assert (code, payload["status"]) == (1, "failed_not_started"), payload
    assert payload["reason"] == "version", payload
    assert f"read_dir_refused version: {message}" in json.dumps(payload), payload
    assert payload["guidance"]["explain_cmd"] == "peerhub explain read_dir_refused", payload
    assert not _launches(folders)


@windows
@pytest.mark.parametrize("version", ["2.1.357", "2.1.357+build.1", "2.1.358-rc.1", "2.2.0"])
def test_old_or_unknown_version_leaves_the_floor_and_later_alone(folders: SimpleNamespace, version: str) -> None:
    folders.version = version
    assert _ask(folders)["status"] == "delivered"


def test_old_or_unknown_version_is_asked_for_whenever_the_rules_are_there() -> None:
    settings = CC_SPEC.launch_settings(writable=True, read_dirs=("D:\\in",))
    assert settings is not None and CC_SPEC.launch_settings_need_version(settings)


# --- 11


@windows
def test_prompt_line_and_size_limit(folders: SimpleNamespace, launches: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    plain = _launch(_target(folders), launches)
    flagged = _launch(_target(folders, read_dirs=[str(folders.input)]), launches)
    note = _note(folders.input)
    assert flagged.prompt.count(note) == 1 and note not in plain.prompt
    monkeypatch.setattr(common, "MAX_PROMPT_BYTES", len(plain.prompt.encode()) + 10)
    _launch(_target(folders), launches)
    with pytest.raises(PrespawnError, match="exceed"):
        _launch(_target(folders, read_dirs=[str(folders.input)]), launches)


@windows
def test_prompt_line_and_size_limit_store_the_prompt_without_it(folders: SimpleNamespace) -> None:
    assert _ask(folders)["status"] == "delivered"
    with closing(sqlite3.connect(folders.db)) as conn:
        (body,) = conn.execute("SELECT body_json FROM records WHERE kind='prompt'").fetchone()
    assert json.loads(body) == "hello"


# --- 12


@windows
def test_add_dir_off_refuses_read_dir(folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda *_: frozenset())
    with pytest.raises(PrespawnError, match=r"--read-dir is disabled by launch_options\.cc\.add_dir"):
        _ask(folders)
    assert not _prompts(folders.db) and not _launches(folders)


@windows
def test_add_dir_off_keeps_the_outside_paths_warning(folders: SimpleNamespace,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    (folders.config / "models.toml").write_text('[launch_options.cc]\nadd_dir = "off"\n', encoding="utf-8")
    inside = folders.input / "notes.md"
    main(["--db", str(folders.db), "ask", "cc", f'Read "{inside}"', "-w", str(folders.ws), "--writable",
          "--read-dir", str(folders.input), "--json"])
    captured = capsys.readouterr()
    assert (f"Warning: the prompt names 1 absolute path(s) outside the workspace and --add-dir roots: {inside}. "
            "The peer may be denied them; inline the content.") in captured.err.splitlines()
    assert "--read-dir is disabled by launch_options.cc.add_dir" in json.loads(captured.out)["error"]["message"]
    assert not _prompts(folders.db) and not _launches(folders)


# --- 13


@windows
def test_gate_ignores_read_dir(folders: SimpleNamespace, launches: Mock) -> None:
    plain = _launch(_target(folders), launches)
    flagged = _launch(_target(folders, read_dirs=[str(folders.input)]), launches)

    def gate(turn: SimpleNamespace) -> list[str]:
        (hook,) = turn.settings["hooks"]["PreToolUse"]
        (scratch,) = _values(turn.argv, "--add-dir")
        return [item.replace(scratch, "SCRATCH") for item in hook["hooks"][0]["args"]]

    assert gate(flagged) == gate(plain)
    assert not any(str(folders.input.name) in item for item in gate(flagged))
