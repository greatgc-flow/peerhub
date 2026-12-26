"""B24 batch 0: native delivery tape. Frozen observations of CliRuntimeTarget.deliver (cc/cx/ag) before extraction."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, cli_runtime, common
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.cx_rules import KEEP_RULES_ENV
from peerhub.extensions.adapters.process import ProcessResult, SpawnFailure
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError, reply_evidence
from tests.communication.adapters.test_native_resume_adapters import (
    cc_settings,
)

pytestmark = [pytest.mark.unit, pytest.mark.platform_sensitive]

CC = '{"type":"result","subtype":"success","is_error":false,"result":"OK","session_id":"s1"}\n'
CX = ('{"type":"thread.started","thread_id":"s1"}\n'
      '{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}\n'
      '{"type":"turn.completed","usage":{"input_tokens":200,"cached_input_tokens":150,"output_tokens":10}}\n')
AG = '{"response":"OK","conversation_id":"s1","usage":{"input_tokens":200,"cache_read_tokens":150,"output_tokens":10}}'
USAGE = {"input_tokens": 200, "cached_input_tokens": 150, "output_tokens": 10}
SCRATCH = Path(__file__).resolve().parents[4] / "peerhub-ask-test"
ARGV = {
    "cc": [
        "fake.exe", "-p", "-", "--output-format", "stream-json", "--verbose",
        "--setting-sources=", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome", "--append-system-prompt",
        "This is a headless run: nothing wakes you after your turn ends. Run every command in the foreground, "
        "never use run_in_background or wait for a background-task notification, and finish the work in this turn. "
        "The working directory is already the workspace. Use one plain command per call, "
        "without `cd`, chaining, pipes or redirection. Pass plain unquoted arguments without quotes, "
        "backslashes, braces, tildes, dollar or percent signs or backticks, "
        "and write short options separately (-q -x, not -qx). "
        "No approval is possible: when a command is denied, do not ask for approval, continue with other tools "
        "and report what was denied.",
    ],
    "cx": [
        "fake.exe", "-c", "check_for_update_on_startup=false", "-c", "analytics.enabled=false",
        "exec", "--skip-git-repo-check", "-s", "read-only", "--ignore-rules", "-c", "approval_policy='never'",
        "-c", "web_search='disabled'",
        "--disable", "apps", "--disable", "plugins", "--disable", "browser_use", "--disable", "computer_use",
        "--disable", "image_generation", "--disable", "tool_suggest", "--json", "-",
    ],
    "ag": ["fake.exe", "-p", "Files the brief asks for are delivered where it says, otherwise in "
           f"{Path(__file__).resolve().parent}; the scratch directory {SCRATCH} is only for disposable files, "
           "deleted after this ask.\n\n"
           f"TOOLS: Writable scratch directory: {SCRATCH}. "
           f"{AgSpec().brief_tools_for(writable=True)}\n\nquestion",
           "--output-format", "json", "--disable-slash-commands", "--mode", "accept-edits"],
}


class Tape:
    """BoundedProcess double (start/feed/wait): records ordered calls, feeds fixed chunks, returns a typed ProcessResult."""

    def __init__(self, stdout: bytes, chunks: list[bytes] | None = None, **result: object) -> None:
        self.stdout, self.chunks, self.result, self.calls, self.launches = stdout, chunks, result, [], []
        self.settings: list[tuple[Path, object]] = []

    def __call__(self, argv, **kw):
        self.launches.append((list(argv), kw["stdin"]))
        if argv[1] == "--settings":  # #786: read the per-ask settings file while the launch still owns it
            path = Path(argv[2])
            self.settings.append((path, json.loads(path.read_text(encoding="ascii"))))
        self.calls.append("construct")
        feed = kw["on_stdout"]

        def start(*, suspended=False):
            self.calls.append("start")

        def wait(**_):
            self.calls.append("wait")
            for chunk in self.chunks if self.chunks is not None else [self.stdout]:
                self.calls.append(f"feed:{len(chunk)}")
                if feed is not None:
                    feed(chunk)
            stdin = kw["stdin"]
            fields = dict(stdin_state="none" if stdin is None else "complete", stdin_bytes_written=len(stdin or b""))
            return ProcessResult(**{"pid": 123, "returncode": 0, "stdout": self.stdout, "stderr": b"", "timed_out": False,
                                    "output_exceeded": False, "duration_s": 0.1, **fields, **self.result})

        return SimpleNamespace(pid=123, job_name="fixture", start=start, release_launch=lambda: None,
                               cancel_launch=lambda: self.calls.append("cancel_launch"), wait=wait,
                               abort=lambda: self.calls.append("abort"))


def deliver(kind, tape, monkeypatch, **runtime_options):
    monkeypatch.setattr(cli_runtime, "BoundedProcess", tape)
    monkeypatch.setattr(cli_runtime, "allocate_ask_scratch", Mock(return_value=Mock(path=SCRATCH)))
    adapter = CliRuntimeTarget(kind, Path(__file__).parent, command=["fake.exe"], writable=(kind == "ag"), **runtime_options)
    return adapter.deliver("session", SimpleNamespace(body="question"), [])


def run(kind, tape, monkeypatch, **options):
    return list(deliver(kind, tape, monkeypatch, **options))


def test_cc_read_only_excludes_user_write_grant(monkeypatch):
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda *args: frozenset({"setting_sources"}))
    tape = Tape(CC.encode())
    run("cc", tape, monkeypatch)
    (argv, _), = tape.launches
    (_, settings), = tape.settings
    assert settings == cc_settings(writable=False, workspace=Path(__file__).parent)
    (source_arg,) = [arg for arg in argv if arg.split("=", 1)[0] == "--setting-sources"]
    _, separator, sources = source_arg.partition("=")
    if not separator:
        sources = argv[argv.index(source_arg) + 1]
    grants_by_source = {"user": ["Write"], "project": ["Write"], "local": ["Write"]}
    assert not [grant for source in sources.split(",") for grant in grants_by_source.get(source, [])]
    assert sources == ""


def test_cx_read_only_refuses_keep_rules(monkeypatch):
    tape = Tape(CX.encode())
    with pytest.raises(PrespawnError, match=f"{KEEP_RULES_ENV}=1 requires a writable cx ask"):
        run("cx", tape, monkeypatch, env_extra={KEEP_RULES_ENV: "1"})
    assert tape.launches == []


@pytest.mark.parametrize("version", ["2.1.294", "1.0.0", None])
def test_cc_refuses_to_launch_the_gate_on_claude_code_without_hook_on_failure(version, monkeypatch):
    """#676: an older or unknown Claude Code would let a failed gate fall through, so the launch fails closed."""
    monkeypatch.setattr(CliRuntimeTarget, "_settings_cli_version", lambda self, base, env, san: version)
    tape = Tape(CC.encode())
    with pytest.raises(PrespawnError, match="onFailure"):
        run("cc", tape, monkeypatch)
    assert tape.launches == []


def test_cc_launch_is_refused_when_temp_is_inside_the_workspace(tmp_path, monkeypatch):
    """#676 round 3: no gate snapshot inside a writable root, and no launch without the gate (or its version check)."""
    from peerhub.extensions.adapters import gate_snapshot

    workspace = tmp_path / "ws"
    (workspace / "tmp").mkdir(parents=True)
    monkeypatch.setattr(__import__("tempfile"), "tempdir", str(workspace / "tmp"))
    monkeypatch.setattr(gate_snapshot, "_directory", None)
    monkeypatch.setattr(CliRuntimeTarget, "_settings_cli_version",
                        lambda self, base, env, san: pytest.fail("the version check must not be reached"))
    tape = Tape(CC.encode())
    monkeypatch.setattr(cli_runtime, "BoundedProcess", tape)
    adapter = CliRuntimeTarget("cc", workspace, command=["fake.exe"], writable=True)
    with pytest.raises(PrespawnError, match="TEMP"):
        list(adapter.deliver("session", SimpleNamespace(body="question"), []))
    assert tape.launches == []


@pytest.mark.parametrize(("probe", "expected"), [
    (lambda *a, **k: common.CliVersion("2.1.300", "2.1.300"), "2.1.300"),
    (lambda *a, **k: common.CliVersion(failure="timeout"), None),
    (lambda *a, **k: (_ for _ in ()).throw(SpawnFailure("not found")), None),
])
@pytest.mark.real_cli_version
def test_cc_gate_version_probe_is_unknown_on_failure(probe, expected, monkeypatch):
    monkeypatch.setattr(common, "cached_cli_version", probe)
    adapter = CliRuntimeTarget("cc", Path(__file__).parent, command=["fake.exe"], writable=True)
    assert adapter._settings_cli_version(["fake.exe"], {}, adapter._san) == expected


@pytest.mark.parametrize("kind,sample,usage", [("cc", CC, None), ("cx", CX, USAGE), ("ag", AG, USAGE)])
def test_golden_sequence_and_argv(kind, sample, usage, monkeypatch):
    tape = Tape(sample.encode())
    events = run(kind, tape, monkeypatch)
    assert [e[0] for e in events] == ["started", "terminal"]
    assert events[0][1].startswith(f"{kind}:123:")
    payload = events[1][1]
    assert payload.pop("provider_telemetry")["schema_version"] == 1
    sources = {"cc": "cc.result.session_id", "cx": "cx.thread.started", "ag": "ag.conversation_id"}
    assert payload == {"response": "OK", **reply_evidence(terminal=True, answer_loss=False), **({"usage": usage} if usage else {}),
                       "worker_exit": {"exit_code": 0, "stdout_truncated": False,
                                       "output_truncated": False, "display_truncated": False},
                       "vendor_session": {"id": "s1", "source": sources[kind]}}
    assert len(tape.launches) == 1
    argv, stdin = tape.launches[0]
    if kind == "ag":
        assert argv[-2] == "--settings"
        argv = argv[:-2]
    if kind == "cc":
        path, settings = tape.settings[0]
        assert argv[1:3] == ["--settings", str(path)] and settings == cc_settings(writable=False, workspace=Path(__file__).parent)
        assert not path.exists()  # removed with the ask
        argv = [argv[0], *argv[3:]]
    tools = SPECS[kind].brief_tools_for(writable=False)  # #676: cc and cx see their grant in the prompt too
    assert (argv, stdin) == (ARGV[kind], None if kind == "ag" else f"TOOLS: {tools}\n\nquestion".encode())
    assert tape.calls == ["construct", "start", "wait", f"feed:{len(sample)}", "cancel_launch"]


def test_cx_startup_error_items_do_not_withhold_reply_or_metadata(monkeypatch):
    raw = (b'{"type":"thread.started","thread_id":"s1"}\n'
           b'{"type":"item.completed","item":{"id":"item_0","type":"error","message":"startup notice"}}\n'
           b'{"type":"turn.started","turn_id":"t1"}\n'
           b'{"type":"item.completed","item":{"id":"item_1","type":"agent_message","phase":"final_answer","text":"pong"}}\n'
           b'{"type":"turn.completed","turn_id":"t1","usage":{"input_tokens":5,"output_tokens":3}}\n')
    payload = run("cx", Tape(raw), monkeypatch)[-1][1]
    assert payload["response"] == "pong"
    assert payload["reply_complete"] is True
    assert payload["usage"] == {"input_tokens": 5, "output_tokens": 3}
    assert payload["vendor_session"] == {"id": "s1", "source": "cx.thread.started"}
    assert "error" not in payload


def test_terminal_before_eof(monkeypatch):
    """Terminal event seen but the pipe never closed: no terminal payload is yielded; the drain failure is raised."""
    events = []
    with pytest.raises(RuntimeTargetError, match="output drain timed out; outcome indeterminate"):
        for event in deliver("cx", Tape(CX.encode(), stdout_eof=False), monkeypatch):
            events.append(event[0])
    assert events == ["started"]


@pytest.mark.parametrize("kind,template", [("cc", CC), ("cx", CX)])
def test_utf8_split(kind, template, monkeypatch):
    raw = template.replace("OK", "é").encode()
    cut = raw.index("é".encode()) + 1  # inside the two-byte sequence
    payload = run(kind, Tape(raw, [raw[:cut], raw[cut:]]), monkeypatch)[-1][1]
    assert payload["response"] == "é"
    assert payload["reply_complete"] is True


@pytest.mark.parametrize("kind,sample", [("cc", CC), ("cx", CX)])
def test_chunk_invariance(kind, sample, monkeypatch):
    raw = sample.encode()
    whole = run(kind, Tape(raw), monkeypatch)[-1][1]
    pieces = run(kind, Tape(raw, [raw[i:i + 7] for i in range(0, len(raw), 7)]), monkeypatch)[-1][1]
    assert whole == pieces


def test_transport_error(monkeypatch):
    starts = []

    def refuse(argv, **kw):
        def start(*, suspended=False):
            starts.append(argv)
            raise SpawnFailure("refused")
        return SimpleNamespace(pid=0, start=start, cancel_launch=lambda: None)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", refuse)
    adapter = CliRuntimeTarget("cx", Path(__file__).parent, command=["fake.exe"])
    with pytest.raises(PrespawnError, match="cannot spawn"):  # PrespawnError is the NOT_STARTED class
        list(adapter.deliver("session", SimpleNamespace(body="question"), []))
    assert len(starts) == 1
    assert not adapter._active


def test_timeout_event_tuple(monkeypatch):
    tape = Tape(b"", timed_out=True, returncode=None, termination_confirmed=True)
    events = list(deliver("cx", tape, monkeypatch, timeout_s=5.0))
    assert [event[0] for event in events] == ["started", "timeout"]
    assert events[-1] == ("timeout", 5.0, True, {"kind": "total", "error": "cx timed out after 5.0 seconds"})


def test_nonzero_exit_and_parser_failure(monkeypatch):
    with pytest.raises(RuntimeTargetError, match="cx exited 3"):
        run("cx", Tape(b"", returncode=3), monkeypatch)
    with pytest.raises(RuntimeTargetError, match="parser failed"):
        run("cx", Tape(CX.encode(), parser_failed=True), monkeypatch)
