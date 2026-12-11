import json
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
    workspace, extra = (root / "primary", (str(root),)) if extra_root else (root, ())
    with ExitStack() as invocation, pytest.raises(PrespawnError, match="outside the ask workspace"):
        ag.ask_settings_file(invocation, workspace, extra, writable=False, web=False)


@pytest.mark.parametrize("transport", ["argv", "stream"])
def test_settings_file_argv_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(ag.tempfile, "gettempdir", lambda: str(tmp_path))
    user_settings = tmp_path / "user.json"
    deny = ["read_file(private.txt)", "command(" + "x" * 33_000 + ")"]
    user_settings.write_text(json.dumps({"permissions": {"allow": ["command(*)"], "deny": deny}}), encoding="ascii")
    monkeypatch.setattr(ag, "_user_settings_path", lambda: user_settings)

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
        permissions = json.loads(path.read_text(encoding="ascii"))["permissions"]
        assert permissions["deny"] == deny
        assert ("search_web(*)" in permissions["allow"]) == web
        assert "command(*)" not in permissions["allow"]
        assert all(not arg.startswith('{"permissions":') and deny[0] not in arg for arg in argv)
        raise SpawnFailure("fixture launch refused")

    monkeypatch.setattr(cli_runtime, "BoundedProcess", inspect_launch)
    with pytest.raises(PrespawnError, match="fixture launch refused"):
        list(target.deliver("session", SimpleNamespace(body="question", metadata={"web": web}), []))
    [path] = paths
    assert not path.parent.exists()
