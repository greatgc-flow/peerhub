"""Receipt facts (#1289, #997): a receipt states when the call started, why test scratch is missing, and which
denied file paths lie outside the granted roots."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.cli import ask_cmd
from peerhub.cli.app import main
from peerhub.extensions import ask as ask_module, batch
from peerhub.extensions.adapters import CliRuntimeTarget, cc
from peerhub.extensions.ask import ask
from peerhub.extensions.runtime_contract import reply_evidence
from tests.communication.bridge_helpers import FAKE_CLI_DELIVERY_TIMEOUT_S
from tests.communication.fakes import FakeRuntimeTarget
from tests.communication.helpers import drain_stdin

pytestmark = [pytest.mark.integration, pytest.mark.sqlite]

STARTED_AT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
SCRATCH = {"status": "unavailable", "reason": "restricted_token_access", "affected_tmp_path": "NOT RUN"}


def delivered(**extra):
    return dict(status="delivered", certainty="TERMINAL", record_id="ask-id", requested_record_id="ask-id",
                stream_id="review", response_position=4, response="done", **reply_evidence(terminal=True, answer_loss=False),
                **extra)


def fake_ask(monkeypatch, **extra):
    """An ask that takes 1.25 seconds by the CLI's clock."""
    clock = [10.0]
    monkeypatch.setattr(ask_cmd, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def deliver(*_args, **_options):
        clock[0] += 1.25
        return delivered(**extra)

    monkeypatch.setattr(ask_module, "ask", deliver)


def run(capsys, tmp_path, *flags):
    code = main(["--db", str(tmp_path / "unused.db"), "ask", "cx", "brief", *flags])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("mode", ["--quiet", "--response-out"])
def test_the_full_line_says_when_the_call_started(monkeypatch, capsys, tmp_path, mode):
    fake_ask(monkeypatch)
    clock = iter(["2026-12-23T01:00:00Z", *["2026-12-23T01:59:59Z"] * 9])
    monkeypatch.setattr("peerhub.cli.ask_cmd._utc_now", lambda: next(clock))  # the start, not the time of printing
    flags = [mode] if mode == "--quiet" else [mode, str(tmp_path / "reply.txt")]
    code, out = run(capsys, tmp_path, *flags)
    line = out.splitlines()[0]
    assert code == 0 and " started_at=2026-12-23T01:00:00Z ms=1250 " in line, line
    assert "scratch_unavailable" not in line and "denied_outside_roots" not in line


def test_the_json_result_says_when_the_call_started_and_how_long_it_took(monkeypatch, capsys, tmp_path):
    fake_ask(monkeypatch)
    code, out = run(capsys, tmp_path, "--json")
    report = json.loads(out)
    assert code == 0 and STARTED_AT.fullmatch(report["started_at"]) and report["ms"] == 1250


def test_the_full_line_and_json_show_the_new_facts(monkeypatch, capsys, tmp_path):
    fake_ask(monkeypatch, denied_actions=["Read: x.md", "Bash: ls"], denied_outside_roots=["Read: x.md"],
             test_scratch=SCRATCH)
    code, out = run(capsys, tmp_path, "--quiet")
    assert code == 0
    assert ' denied="Read: x.md,Bash: ls" denied_outside_roots="Read: x.md" ' in out
    assert " scratch_unavailable=restricted_token_access " in out
    report = json.loads(run(capsys, tmp_path, "--json")[1])
    assert report["denied_outside_roots"] == ["Read: x.md"] and report["test_scratch"] == SCRATCH


def test_available_scratch_is_not_on_the_line(monkeypatch, capsys, tmp_path):
    fake_ask(monkeypatch, test_scratch={"status": "available", "allocation": "a1"})
    assert "scratch_unavailable" not in run(capsys, tmp_path, "--quiet")[1]


def test_the_scratch_and_denial_facts_are_returned_and_replayed(tmp_path):
    db, runtime = tmp_path / "core.db", FakeRuntimeTarget()
    runtime.script_deliver(("started", "exec"), ("terminal", {
        "response": "done", "denied_actions": ["Read: x.md"], "denied_outside_roots": ["Read: x.md"],
        "test_scratch": SCRATCH}))
    first = ask(db, "cx", "run it", runtime=runtime)
    replay = ask(db, "cx", "run it", request_id=first["request_id"], runtime=runtime)
    for result in (first, replay):
        assert result.get("test_scratch") == SCRATCH
        assert result.get("denied_outside_roots") == ["Read: x.md"]


def test_a_batch_row_carries_test_scratch_and_no_paths(tmp_path, monkeypatch):
    result = {"status": "delivered", "certainty": "TERMINAL", "response": "reply", "test_scratch": SCRATCH,
              "denied_outside_roots": ["Read: /x"], **reply_evidence(terminal=True, answer_loss=False)}

    def build(t, *, stream, request_id, **_kwargs):
        identity = {"peer_id": t.peer, "stream_id": stream, "request_id": request_id, "record_id": "r",
                    "requested_record_id": "r"}
        return [sys.executable, "-c", "import sys; print(sys.argv[1])", json.dumps({**identity, **result})]

    task = batch.Task("a", "cx", "prompt", None, None, False, batch.DEFAULT_TIMEOUT_S)
    report = batch.run_batch([task], batch_id="facts", max_parallel=1, db=str(tmp_path / "x.db"), argv_builder=build,
                             resource_reader=batch.load_limits.ResourceSample)
    (row,) = report["tasks"]
    assert row["status"] == "COMPLETED" and row.get("test_scratch") == SCRATCH
    assert "denied_outside_roots" not in row


# --- cc: which denied file paths lie outside the granted roots

def _denial(tool, **tool_input):
    return {"tool_name": tool, "tool_input": tool_input}


def test_cc_lists_the_denied_paths_outside_the_granted_roots_and_replays_them(tmp_path, monkeypatch):
    # the cut must fall inside the long name below, however long the temporary folder is
    monkeypatch.setattr(cc, "CC_DENIAL_CHARS", len(str(tmp_path)) + 60)
    ws, extra, outside = (tmp_path / name for name in ("ws", "extra", "outside"))
    for folder in (ws, extra, outside):
        folder.mkdir()
    long_path = str(outside / ("n" * 150 + ".txt"))
    denials = [
        _denial("Read", file_path=str(outside / "a.md")),
        _denial("Read", file_path=str(ws / "inside.md")),
        _denial("Read", file_path=str(extra / "inside.md")),
        _denial("Glob", path=str(outside), pattern="*.py"),
        _denial("Glob", pattern=str(outside / "*.py")),  # a pattern is never classified
        _denial("NotebookEdit", notebook_path=str(outside / "n.ipynb")),
        _denial("Bash", command=f"cat {outside / 'a.md'}"),
        _denial("Read", file_path=long_path),
    ]
    script = textwrap.dedent(f"""
        import json, os, sys
        denials = json.loads({json.dumps(json.dumps(denials))})
        roots = [sys.argv[i + 1] for i, arg in enumerate(sys.argv) if arg == "--add-dir"]
        scratch = [root for root in roots if os.path.basename(root) != "extra"][-1]
        denials.append({{"tool_name": "Write", "tool_input": {{"file_path": os.path.join(scratch, "s.txt")}}}})
        print(json.dumps({{"type": "system", "subtype": "init"}}))
        print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "partly",
                          "session_id": "sess-1", "permission_denials": denials}}))
    """)
    target = CliRuntimeTarget("cc", ws, command=[sys.executable, "-c", drain_stdin(script)], writable=True,
                              add_dirs=[extra], timeout_s=FAKE_CLI_DELIVERY_TIMEOUT_S)
    db = tmp_path / "store" / "core.db"
    first = ask(db, "cc", "run it", runtime=target, workspace=ws, writable=True)
    replay = ask(db, "cc", "run it", request_id=first["request_id"], runtime=target, workspace=ws, writable=True)

    listed = first["denied_actions"]
    assert len(listed) == 9
    notebook = next(entry for entry in listed if entry.startswith("NotebookEdit"))
    assert notebook.startswith("NotebookEdit: ")  # the entry now names its path
    cut = next(entry for entry in listed if "nnnn" in entry)
    assert cut.endswith("...[truncated]")
    expected = [listed[0], listed[3], notebook, cut]
    assert listed[0].startswith("Read: ") and listed[3].startswith("Glob: ")
    assert first["denied_outside_roots"] == expected
    assert replay["denied_outside_roots"] == expected


def outside_of(workspace, *denials, roots=(), limit=120):
    result = {"permission_denials": list(denials)}
    return cc.cc_denials_outside_roots(result, lambda text: text[:limit], str(workspace), [str(r) for r in roots])


def test_cc_leaves_out_a_path_on_any_doubt(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "outside" / "a.md"
    doubtful = ["~/a.md", "$HOME/a.md", "%TEMP%/a.md", "../outside/a.md",
                "\\\\server\\share\\a.md", "//server/share/a.md", str(ws / "a.md").swapcase(), str(ws / "x" / ".." / "a.md")]
    if os.name == "nt":
        doubtful += ["\\rooted\\a.md", "/c/msys/a.md", "C:drive-relative.md"]
    assert outside_of(ws, *[_denial("Read", file_path=path) for path in doubtful]) == []
    assert outside_of(ws, _denial("Read", file_path="sub/a.md")) == []  # relative paths resolve against -w
    assert outside_of(ws, _denial("mcp__x__get", path=str(out))) == []  # not known to be a file path
    assert outside_of(ws, _denial("Read", command="ls", file_path=str(out))) == []
    assert outside_of("", _denial("Read", file_path=str(out)), roots=["\\\\server\\share"]) == []
    assert outside_of(ws, _denial("Read", file_path=str(out))) == [f"Read: {out}"[:120]]


def test_cc_checks_only_the_listed_denials_on_disk(tmp_path, monkeypatch):
    checked = []
    real = cc._lies_outside
    monkeypatch.setattr(cc, "_lies_outside", lambda path, roots: checked.append(path) or real(path, roots))
    denials = [_denial("Read", file_path=str(tmp_path / "other" / f"{n}.md")) for n in range(500)]
    assert len(outside_of(tmp_path / "ws", *denials, limit=999)) == len(checked) == cc.MAX_CC_DENIALS


def test_cc_leaves_out_an_entry_whose_cut_text_also_names_an_inside_path(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside, inside = str(tmp_path / "other" / "a.md"), str(ws / "a.md")
    limit = len("Read: " + str(tmp_path))  # both entries cut to the same text
    assert outside_of(ws, _denial("Read", file_path=outside), _denial("Read", file_path=inside), limit=limit) == []


def test_cc_follows_links(tmp_path):
    ws, target = tmp_path / "ws", tmp_path / "target"
    ws.mkdir()
    target.mkdir()
    out_link, in_link = ws / "out", tmp_path / "into"
    for link, to in ((out_link, target), (in_link, ws)):
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)], check=True, capture_output=True)
        else:
            link.symlink_to(to, target_is_directory=True)
    through = str(out_link / "a.md")
    assert outside_of(ws, _denial("Read", file_path=through)) == [f"Read: {through}"[:120]]
    assert outside_of(ws, _denial("Read", file_path=str(in_link / "a.md"))) == []
    assert outside_of(ws, _denial("Read", file_path=str(Path(through).parent)), roots=[target]) == []


# --- a held invocation says whether the request's own prompt is stored
