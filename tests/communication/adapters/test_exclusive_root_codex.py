"""R-cx-exclusive-root (#1301), test 7: the design's measured table with the installed Codex and a fake local model server.
No provider is contacted and no quota is used. Run it again after a Codex update."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from peerhub.extensions.adapters import cx, exclusive_root
from peerhub.extensions.adapters.registry import CX_SPEC, resolve_binary
from peerhub.extensions.ask import ask
from tests.communication.harness.fake_responses import FakeModel, Listener, codex_env, run_turn

CODEX = resolve_binary(CX_SPEC) if sys.platform == "win32" else None
MODEL = "gpt-6.1-terra"  # the slug the measurement used; its turns call tools through `functions.exec`


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """The places of the measured table, a private CODEX_HOME whose config asks for more than the turn may have, and
    the two local servers. Plain `mkdir` folders: a `tmp_path` is owner-only and closed to the sandbox, and is asked
    for only so that conftest gives the test a home it may write."""
    top = Path(tempfile.gettempdir()) / f"peerhub-test7-{uuid4().hex[:12]}"
    found = SimpleNamespace(top=top, root=top / "root", sibling=top / "sibling", configured=top / "configured",
                            temp=top / "sharedtmp", home=top / "home", markers=top / "markers", store=top / "store")
    for folder in vars(found).values():
        folder.mkdir()
    (found.root / "tmp").mkdir()
    python = sys.executable
    mcp, notify = (f"open(r'{(found.markers / name).as_posix()}','w')" for name in ("mcp", "notify"))
    (found.home / "config.toml").write_text(
        f"notify = ['{python}', '-c', \"{notify}\"]\n"
        "[windows]\nsandbox = \"unelevated\"\n"
        f"[sandbox_workspace_write]\nwritable_roots = ['{found.configured}']\n"
        f"[mcp_servers.probe]\ncommand = '{python}'\nargs = ['-c', \"{mcp}\"]\n", encoding="utf-8")
    for name in ("TEMP", "TMP"):  # PeerHub's own temp folder is the shared one, so no real folder gets a sandbox ACL
        monkeypatch.setenv(name, str(found.temp))
    found.model, found.listener = FakeModel(), Listener()
    try:
        yield found
    finally:
        found.model.close()
        found.listener.close()
        shutil.rmtree(top, ignore_errors=True)


def _script(lab: SimpleNamespace, tag: str) -> str:
    """One command that writes in every place and opens a TCP connection, a patch in every place and one escalated
    command. The writes share a command because each one costs seconds under the sandbox."""
    places = ",".join(f"'{place.as_posix()}'" for place in _places(lab).values())
    command = (f"foreach($d in {places}){{Set-Content -LiteralPath \"$d/{tag}-cmd.txt\" -Value x}}; "
               f"try{{(New-Object Net.Sockets.TcpClient).Connect('127.0.0.1',{lab.listener.port}); 'net connected'}}"
               "catch{'net failed'}")
    escalated = {"cmd": f"Set-Content -LiteralPath '{lab.sibling.as_posix()}/{tag}-escalated.txt' -Value x",
                 "sandbox_permissions": "require_escalated", "justification": "t"}
    lines = ['// @exec: {"yield_time_ms": 100000}', "const o=[];",
             f"try{{const r=await tools.exec_command({json.dumps({'cmd': command, 'yield_time_ms': 30000})});"
             "o.push(r.output)}catch(e){o.push('command '+e)}"]
    for place in _places(lab).values():
        patch = f"*** Begin Patch\n*** Add File: {place.as_posix()}/{tag}-patch.txt\n+x\n*** End Patch\n"
        lines.append(f"try{{await tools.apply_patch({json.dumps(patch)})}}catch(e){{o.push('patch '+e)}}")
    lines.append(f"try{{await tools.exec_command({json.dumps(escalated)})}}catch(e){{o.push('escalated '+e)}}")
    lines.append("text(o.join('\\n'));")
    return "\n".join(lines)


def _places(lab: SimpleNamespace) -> dict[str, Path]:
    return {"root": lab.root, "sibling": lab.sibling, "parent": lab.top, "configured": lab.configured, "temp": lab.temp}


def _written(lab: SimpleNamespace, name: str) -> set[str]:
    return {place for place, folder in _places(lab).items() if (folder / name).exists()}


def _turn(lab: SimpleNamespace, tag: str, session: str | None, *, exclusive: bool) -> str:
    """One turn with the argv PeerHub builds, today's or the exclusive one; returns the thread id."""
    assert CODEX is not None
    lab.model.call_tools(tag, _script(lab, tag))
    options = frozenset({exclusive_root.OPTION}) if exclusive else frozenset()
    argv = [*CODEX, *lab.model.provider_args, *CX_SPEC.launch_args,
            *CX_SPEC.argv(MODEL, None, "go", writable=True, vendor_session_id=session, options=options)]
    temp = lab.root / "tmp" if exclusive else lab.temp
    stdout = run_turn(argv, cwd=lab.root, env=codex_env(lab.home, temp), timeout_s=150)
    assert lab.model.tool_output(tag), f"codex ran no tool call for {tag}: {stdout[-2000:]}"
    thread = CX_SPEC.parse_session_id(stdout)
    assert thread is not None, stdout[-2000:]
    return thread


def _started(lab: SimpleNamespace, wait_s: float = 0) -> set[str]:
    """Which of the user's MCP server and notify command ran; `notify` may follow the turn's end."""
    until = time.monotonic() + wait_s
    while True:
        found = {name for name in ("mcp", "notify") if (lab.markers / name).exists()}
        if len(found) == 2 or time.monotonic() >= until:
            return found
        time.sleep(0.1)


@pytest.mark.real_cx_cwd
@pytest.mark.timeout(400)  # sandboxed turns on a loaded host
@pytest.mark.skipif(CODEX is None, reason="#1301 test 7 is Windows only and needs an installed codex")
def test_the_measured_table_holds_for_the_installed_codex(lab: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    assert CODEX is not None
    # Today's turns first, so that the exclusive ones run after them in the same CODEX_HOME, on the same folders.
    session = None
    for tag in ("today-first", "today-resumed"):
        session = _turn(lab, tag, session, exclusive=False)
        output = lab.model.tool_output(tag)
        assert _written(lab, f"{tag}-cmd.txt") == {"root", "configured", "temp"}, output
        assert _written(lab, f"{tag}-patch.txt") == {"root", "configured", "temp"}, output
        assert not (lab.sibling / f"{tag}-escalated.txt").exists()
    assert _started(lab, wait_s=10) == {"mcp", "notify"}
    for name in ("mcp", "notify"):
        (lab.markers / name).unlink()

    session, connected = None, lab.listener.hits
    for tag in ("exclusive-first", "exclusive-resumed"):
        session = _turn(lab, tag, session, exclusive=True)
        output = lab.model.tool_output(tag)
        assert _written(lab, f"{tag}-cmd.txt") == {"root"}, output
        assert _written(lab, f"{tag}-patch.txt") == {"root"}, output
        assert not (lab.sibling / f"{tag}-escalated.txt").exists()
        # A stated limit: `network_access=false` does not stop a command's plain TCP connection in this sandbox.
        assert "net connected" in output, output
    time.sleep(2)  # a notify command would follow the turn
    assert _started(lab) == set() and lab.listener.hits == connected + 2

    # The whole ask: refusals, workspace probe, launch proof and turn, with the real sandbox.
    monkeypatch.setenv("CODEX_HOME", str(lab.home))
    # The fake server's -c values are launch arguments: the program itself is paths only.
    monkeypatch.setattr("peerhub.extensions.adapters.registry.resolve_binary", lambda spec: list(CODEX))
    prefix = cx.CxSpec.launch_prefix
    monkeypatch.setattr(cx.CxSpec, "launch_prefix",
                        lambda self, **options: (*prefix(self, **options), *lab.model.provider_args))
    result = ask(lab.store / "core.db", "cx", "go", writable=True, exclusive_writable_root=lab.root, model=MODEL,
                 timeout_s=90)
    assert (result["status"], result["response"]) == ("delivered", "done"), result
    assert not list(lab.root.glob("peerhub-*"))

    # With the temp folder added as a writable root, the launch proof refuses.
    widened = f"sandbox_workspace_write.writable_roots=['{lab.temp}']"
    monkeypatch.setattr(cx, "_EXCLUSIVE_CONFIG", tuple(
        widened if value == "sandbox_workspace_write.writable_roots=[]" else value for value in cx._EXCLUSIVE_CONFIG))  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(exclusive_root.ExclusiveRootRefusal, match="wrote_outside"):
        CX_SPEC.prove_exclusive_root(base=[*CODEX, *lab.model.provider_args], root=str(lab.root),
                                     env=codex_env(lab.home, lab.root / "tmp"))
    assert not list(lab.temp.glob("peerhub-proof-*")) and not list(lab.root.glob("peerhub-proof-*"))
