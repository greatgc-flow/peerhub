import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, ag, ag_transport, cli_runtime
from peerhub.extensions.adapters.process import SpawnFailure
from peerhub.extensions.runtime_contract import PrespawnError


@pytest.mark.parametrize("extra_root", [False, True])
def test_refuses_temp_parent_inside_workspace(monkeypatch: pytest.MonkeyPatch, extra_root: bool) -> None:
    root = Path.cwd()
    monkeypatch.setattr(ag.tempfile, "gettempdir", lambda: str(root / "nested"))
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(root / "config"))
    workspace, extra = (root / "primary", (str(root),)) if extra_root else (root, ())
    with ExitStack() as invocation, pytest.raises(PrespawnError, match="set TEMP/TMP .*outside the ask workspace"):
        ag.ask_settings_file(invocation, workspace, extra, writable=False, web=False, note=pytest.fail)


@pytest.mark.parametrize("location", ["workspace", "add-dir", "unusable"])
def test_settings_fall_back_to_config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str) -> None:
    workspace, extra = tmp_path / "workspace", tmp_path / "extra"
    workspace.mkdir()
    extra.mkdir()
    unusable = tmp_path / "file"
    unusable.touch()
    temp = {"workspace": workspace, "add-dir": extra, "unusable": unusable}[location]
    monkeypatch.setattr(ag.tempfile, "gettempdir", lambda: str(temp))
    state = tmp_path / "config"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(state))
    with ExitStack() as invocation:
        path = ag.ask_settings_file(invocation, workspace, (str(extra),), writable=False, web=False, note=pytest.fail)
        assert path.parent.parent == state and path.parent.name.startswith("peerhub-ag-")
        assert json.loads(path.read_text(encoding="ascii"))["permissions"]["allow"]
    assert not path.parent.exists()


@pytest.mark.parametrize("transport", ["argv", "stream"])
def test_settings_file_argv_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(ag.tempfile, "gettempdir", lambda: str(tmp_path))
    user_settings = tmp_path / "user.json"
    deny = ["read_file(private.txt)", "command(" + "x" * 33_000 + ")"]
    user_settings.write_text(json.dumps({"permissions": {"allow": ["command(*)"], "deny": deny}}), encoding="ascii")
    monkeypatch.setattr(ag, "_user_settings_path", lambda: user_settings)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission

    monkeypatch.setattr(CliRuntimeTarget, "_ag_transport_decision",
                        lambda self: ag_transport.AgTransport(transport, "help", "1.5.27"))
    target = CliRuntimeTarget("ag", workspace, command=["fake-agy"], web=True)
    web = transport == "stream"
    paths: list[Path] = []

    def inspect_launch(argv: list[str], **kwargs: object) -> None:
        assert argv.count("--settings") == 1 and ("-p=" in argv) == (transport == "stream")
        path = Path(argv[argv.index("--settings") + 1])
        paths.append(path)
        assert path.is_absolute() and not path.is_relative_to(workspace) and path != user_settings
        assert path.parent.parent == tmp_path and path.parent.name.startswith("peerhub-ag-")
        permissions = json.loads(path.read_text(encoding="ascii"))["permissions"]
        assert permissions["deny"] == [*deny, "write_file(*)"]
        assert ("search_web(*)" in permissions["allow"]) == web
        assert "command(*)" not in permissions["allow"]
        assert all(not arg.startswith('{"permissions":') and deny[0] not in arg for arg in argv)
        raise SpawnFailure("fixture launch refused")

    monkeypatch.setattr(cli_runtime, "BoundedProcess", inspect_launch)
    with pytest.raises(PrespawnError, match="fixture launch refused"):
        list(target.deliver("session", SimpleNamespace(body="question", metadata={"web": web}), []))
    [path] = paths
    assert not path.parent.exists()


def test_settings_cleanup_failure_preserves_finished_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.communication.adapters.test_native_delivery_characterization import AG, Tape

    cleanup = tempfile.TemporaryDirectory.cleanup
    allocations: list[str] = []

    def failed_cleanup(directory: tempfile.TemporaryDirectory[str]) -> None:
        cleanup(directory)
        if not Path(directory.name).name.startswith("peerhub-ag-"):
            return  # #1025: the read-only pytest basetemp is a separate allocation
        allocations.append(Path(directory.name).name)
        raise PermissionError("settings directory is busy")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", failed_cleanup)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    monkeypatch.setattr(cli_runtime, "BoundedProcess", Tape(AG.encode()))
    target = CliRuntimeTarget("ag", Path(__file__).parent, command=["fake-agy"])
    events = list(target.deliver("session", SimpleNamespace(body="question"), []))
    kind, result = events[-1]
    assert kind == "terminal" and result["response"] == "OK"
    [allocation] = allocations
    assert allocation.startswith("peerhub-ag-")
    assert [e["allocation"] for e in target.evidence if e["event"] == "ag_settings_cleanup_failed"] == [allocation]
