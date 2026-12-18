import json
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

import pytest

from peerhub.cli import main
from peerhub.extensions import diag_instructions as diag
from peerhub.extensions.adapters import cc_instruction_hook


HOME = Path.home() / "fixture-home"
ROOT = HOME / "outer" / "repo"
CWD = ROOT / "sub"
CLAUDE = ROOT / "CLAUDE.md"
AGENTS = ROOT / "AGENTS.md"


def evidence(peer, paths, coverage="complete", confidence="exact"):
    return diag.Evidence(peer, "test method", confidence, coverage, 100,
                         tuple(diag.Source(path) for path in paths))


@pytest.mark.parametrize(("cc", "cx", "ag", "result", "detail"), [
    ([CLAUDE], [AGENTS], [AGENTS], "yes", "cc loaded <repo>/CLAUDE.md; cx did not"),
    ([AGENTS, AGENTS], [AGENTS], [CLAUDE], "unknown", "cc and cx agree; ag unverified"),
    ([], [AGENTS], [CLAUDE], "unknown", "cc partial"),
])
def test_instruction_comparison_uses_only_exact_presence_and_complete_absence(cc, cx, ag, result, detail):
    report = diag.instruction_report(CWD, ROOT, HOME, (
        evidence("cc", cc, "partial" if result != "unknown" or not cc else "complete"),
        evidence("cx", cx), evidence("ag", ag, confidence="unverified"),
    ))
    assert report["comparison"]["result"] == result
    assert detail in diag.format_instructions(report)


def test_instruction_equality_requires_all_complete_exact_sets():
    report = diag.instruction_report(ROOT, ROOT, HOME, (
        evidence("cc", [AGENTS, CLAUDE]), evidence("cx", [CLAUDE, AGENTS]),
        evidence("ag", [AGENTS, CLAUDE]),
    ))
    assert report["comparison"]["result"] == "no"
    assert [row["display_path"] for row in report["peers"][1]["files"]] == [
        "<repo>/CLAUDE.md", "<repo>/AGENTS.md",
    ]
    assert report["peers"][1]["files"][0]["level"] == "repo"


def test_instruction_diag_text_and_json_without_a_store(monkeypatch, capsys):
    monkeypatch.setattr(diag, "collect_instruction_report",
                        lambda cwd, **kwargs: diag.instruction_report(cwd, ROOT, HOME, (
                            evidence("cc", [CLAUDE]), evidence("cx", [AGENTS]),
                            evidence("ag", [], confidence="unverified"),
                        )))
    assert main(["--db", str(ROOT / "missing.db"), "diag", "--instructions",
                 "--workspace", str(CWD), "--json"]) == 0
    section = json.loads(capsys.readouterr().out)["instruction_files"]
    assert section["cwd"] == str(CWD) and section["scope"] == "startup"
    assert section["comparison"]["path"] == str(CLAUDE)
    assert section["peers"][0]["collected_at"] == "1970-01-01T00:01:40Z"
    assert main(["diag", "--instructions", "--workspace", str(CWD)]) == 0
    assert f"Instruction files   cwd={CWD}   scope=startup" in capsys.readouterr().out


def test_dashboard_includes_instruction_section_in_json_and_text(monkeypatch, capsys):
    from peerhub.extensions.diag import DiagnosticReport, ReadonlyDiag

    report = diag.instruction_report(CWD, ROOT, HOME, (
        evidence("cc", [CLAUDE]), evidence("cx", [AGENTS]), evidence("ag", [], confidence="unverified"),
    ))
    monkeypatch.setattr(diag, "collect_instruction_report", lambda cwd, **kwargs: report)
    # A timestamp near the Unix epoch can underflow Windows local-time conversion.
    monkeypatch.setattr(ReadonlyDiag, "render", lambda *args, **kwargs: DiagnosticReport("OK", 1_800_000_000, {}, {}))
    code = main(["--db", __file__, "diag", "--json"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    data = json.loads(captured.out)
    assert data["sections"] == {} and data["instruction_files"]["comparison"]["result"] == "yes"
    code = main(["--db", __file__, "diag"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert f"Instruction files   cwd={CWD}   scope=startup" in captured.out
    assert "Differs across peers: yes" in captured.out


class FakeAppServer:
    def __init__(self, reply, stalled=False):
        import threading

        self.requests = []
        self.replies = iter([{"id": 1, "result": {}}, {"method": "thread/started"}, {"id": 2, **reply}])
        self.stalled = stalled
        self.release = threading.Event()
        self.stdin = self
        self.stdout = self

    def write(self, line):
        self.requests.append(json.loads(line))

    def flush(self):
        pass

    def close(self):
        pass

    def readline(self, size):
        if self.stalled:
            self.release.wait(2)
            return ""
        return json.dumps(next(self.replies)) + "\n"


@pytest.mark.parametrize(("reply", "state", "reason"), [
    ({"result": {"instructionSources": []}}, "exact", None),
    ({"result": {}}, "unknown", "omitted instructionSources"),
    ({"result": {"instructionSources": ["relative.md"]}}, "unknown", "absolute paths"),
    ({"result": {"instructionSources": "invalid"}}, "unknown", "absolute paths"),
    ({"error": {"code": -1, "message": "private"}}, "unknown", "thread/start RPC error"),
])
def test_cx_handshake_and_wire_failures(monkeypatch, reply, state, reason):
    server = FakeAppServer(reply)
    launches = []
    monkeypatch.setattr(diag, "_spawn_cx", lambda *args: (launches.append(args), server)[1])
    monkeypatch.setattr(diag, "_finish_cx", lambda proc: proc.release.set())
    row = diag.collect_cx(["fake-codex"], CWD, {"CODEX_HOME": str(HOME)}, clock=lambda: 100)
    assert row.confidence == state
    assert row.reason is None if reason is None else reason in row.reason
    assert server.requests == [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"clientInfo": {"name": "peerhub", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "thread/start",
         "params": {"cwd": str(CWD), "ephemeral": True}},
    ]
    assert launches == [(["fake-codex"], CWD, {"CODEX_HOME": str(HOME)})]
    assert server.release.is_set()


def test_cx_discovery_never_starts_a_turn_or_command(monkeypatch):
    # #978: execpolicy rules gate command execution inside a turn; discovery must never reach one.
    server = FakeAppServer({"result": {"instructionSources": [str(AGENTS)]}})
    monkeypatch.setattr(diag, "_spawn_cx", lambda *args: server)
    monkeypatch.setattr(diag, "_finish_cx", lambda proc: proc.release.set())
    assert diag.collect_cx(["fake-codex"], CWD, {"CODEX_HOME": str(HOME)}, clock=lambda: 100).confidence == "exact"
    methods = [request["method"] for request in server.requests]
    assert methods == ["initialize", "initialized", "thread/start"]
    assert not any(method.startswith(("turn/", "command/")) or "exec" in method.lower() for method in methods)


def test_cx_preserves_wire_order_and_timeout_releases_transport(monkeypatch):
    paths = [HOME / ".codex" / "AGENTS.md", AGENTS, CWD / "AGENTS.md"]
    server = FakeAppServer({"result": {"instructionSources": list(map(str, paths))}})
    stalled = FakeAppServer({}, stalled=True)
    servers = iter([server, stalled])
    monkeypatch.setattr(diag, "_spawn_cx", lambda *args: next(servers))
    monkeypatch.setattr(diag, "_finish_cx", lambda proc: proc.release.set())
    row = diag.collect_cx(["fake"], CWD, {}, clock=lambda: 100)
    assert [source.path for source in row.files] == paths
    report = diag.instruction_report(CWD, ROOT, HOME, (row,))
    assert [source["level"] for source in report["peers"][0]["files"]] == ["user", "repo", "cwd"]
    timeout = diag.collect_cx(["fake"], CWD, {}, clock=lambda: 101, timeout=0.01)
    assert timeout.confidence == "unknown" and timeout.reason == "app-server timed out"
    assert stalled.release.is_set()


def test_cx_cache_matches_scope_and_invalidates(monkeypatch):
    from peerhub.extensions import instruction_evidence as cache

    store = {}
    monkeypatch.setattr(cache, "_read", lambda path: store.get(path))
    monkeypatch.setattr(cache, "_write", lambda path, data: store.__setitem__(path, data))
    stamps = {}
    monkeypatch.setattr(cache, "_stamp", lambda path: stamps.get(path))
    monkeypatch.setattr(diag, "executable_fingerprint", lambda command, env: command[0])
    calls = []
    now = 100

    def collect(command, cwd, env, *, clock):
        calls.append((command, cwd, env))
        return diag.Evidence("cx", diag.CX_METHOD, "exact", "complete", clock(), (diag.Source(AGENTS),))

    monkeypatch.setattr(diag, "collect_cx", collect)
    env = {"CODEX_HOME": str(HOME / ".codex")}

    def read(*, cwd=CWD, root=ROOT, settings=(), version="v1", environment=env):
        return diag.cached_cx([version], list(settings), cwd, root, HOME, environment, clock=lambda: now)

    assert read().collected_at == 100
    now = 101
    assert read().collected_at == 100
    assert read(cwd=ROOT).collected_at == 101
    assert read(root=ROOT.parent).collected_at == 101
    assert read(settings=("-c", "setting=true")).collected_at == 101
    assert read(version="v2").collected_at == 101
    assert read(environment={"CODEX_HOME": str(HOME / "other")}).collected_at == 101
    stamps[AGENTS] = (1, 1)
    assert read().collected_at == 101
    now = 401
    assert read().collected_at == 401
    assert len(calls) == 8


def test_cc_uses_startup_imports_and_keeps_later_trigger_metadata():
    startup_import = ROOT / "rules" / "AGENTS.md"
    lazy = CWD / "CLAUDE.md"
    nested_import = CWD / "nested.md"
    glob = CWD / "glob.md"
    glob_import = CWD / "extra.md"
    triggered = CWD / "src" / "x.py"

    def event(path, reason, **fields):
        return {"file_path": str(path), "memory_type": "Project", "load_reason": reason, **fields}

    rows = [
        event(CLAUDE, "session_start"),
        event(startup_import, "include", parent_file_path=str(CLAUDE)),
        event(lazy, "nested_traversal", trigger_file_path=str(triggered)),
        event(nested_import, "include", parent_file_path=str(lazy)),
        event(glob, "path_glob_match", globs=["src/**"], trigger_file_path=str(triggered)),
        event(glob_import, "include", parent_file_path=str(glob)),
        event(CLAUDE, "compact"),
        event(CWD / "orphan.md", "include", parent_file_path=str(CWD / "missing.md")),
    ]
    row = diag.claude_evidence(rows, 100)
    assert row.confidence == "exact" and row.coverage == "partial"
    assert [source.path for source in row.files] == [CLAUDE, startup_import]
    assert row.files[1].parent_file_path == CLAUDE
    assert [source.path for source in row.later_files] == [lazy, nested_import, glob, glob_import, CLAUDE]
    assert row.later_files[2].trigger_file_path == triggered
    assert row.later_files[2].globs == ("src/**",)
    assert "ambiguous" in row.reason
    assert diag.claude_evidence([], 100).confidence == "unknown"


def test_cc_sdk_snapshot_requires_same_session_and_startup_phase():
    sdk = diag.SdkMemory("s", "startup", 100, (diag.Source(AGENTS, "Project"),))
    row = diag.claude_evidence([], 100, session="s", sdk=sdk)
    assert row.method == "Agent SDK getContextUsage" and row.files[0].path == AGENTS
    hooks = [{"file_path": str(CLAUDE), "memory_type": "Project", "load_reason": "session_start"}]
    combined = diag.claude_evidence(hooks, 100, session="s", sdk=sdk)
    assert [source.path for source in combined.files] == [CLAUDE, AGENTS]
    assert combined.files[1].method == "Agent SDK getContextUsage"
    for session, phase in (("different", "startup"), ("s", "later")):
        mismatched = diag.SdkMemory(session, phase, 100, sdk.files)
        assert diag.claude_evidence([], 100, session="s", sdk=mismatched).confidence == "unknown"


def test_cc_import_before_its_parent_is_placed_in_startup():
    row = diag.claude_evidence([
        {"file_path": str(AGENTS), "memory_type": "Project", "load_reason": "include",
         "parent_file_path": str(CLAUDE)},
        {"file_path": str(CLAUDE), "memory_type": "Project", "load_reason": "session_start"},
    ], 100)
    assert [source.path for source in row.files] == [AGENTS, CLAUDE]


def test_cc_normal_delivery_attaches_hook_and_binds_it_to_terminal_session(monkeypatch):
    from types import SimpleNamespace

    from peerhub.extensions.adapters import cli_runtime
    from peerhub.extensions.adapters.process import ProcessResult

    finished = []
    attempts = []
    invocations = []
    args = ["--settings", str(ROOT / "fixture-settings.json")]

    def capture(*_args, resumed, settings, writable):
        assert writable is False  # #1034: the capture keys on the read-only setting sources
        attempts.append(resumed)
        # #786/#676: the Bash gate hook, the only grant, shares the hook file; there is no allow rule.
        assert settings is not None and settings["hooks"]["PreToolUse"] and settings["permissions"]["allow"] == []
        return SimpleNamespace(args=args, finish=finished.append)

    def process(argv, **kwargs):
        invocations.append(argv)
        stdout = b'{"type":"result","subtype":"success","is_error":false,"result":"OK","session_id":"fixture"}\n'
        kwargs["on_stdout"](stdout)
        result = ProcessResult(123, 0, stdout, b"", False, False, 0.1, stdin_state="complete")
        return SimpleNamespace(pid=123, start=lambda **kw: None, cancel_launch=lambda: None, wait=lambda: result)

    monkeypatch.setattr(cli_runtime.cc, "prepare_capture", capture)
    monkeypatch.setattr(cli_runtime, "BoundedProcess", process)
    monkeypatch.setattr(cli_runtime, "capture_process_identity", lambda pid: None)
    monkeypatch.setattr(cli_runtime, "process_created", lambda pid: None)
    adapter = cli_runtime.CliRuntimeTarget("cc", Path(__file__).parent, command=["fake-claude"])
    record = SimpleNamespace(body="question")
    assert list(adapter.deliver("fresh", record, []))[-1][1]["response"] == "OK"
    assert adapter.resume_session("resume", vendor_session_id="fixture") == "ok"
    assert list(adapter.deliver("resume", record, []))[-1][1]["response"] == "OK"
    assert invocations[0][1:3] == invocations[1][1:3] == args
    assert "--resume" not in invocations[0] and "--resume" in invocations[1]
    assert attempts == [False, True] and finished == ["fixture", "fixture"]


def test_cc_ask_hook_preserves_launch_arguments_and_separates_resume(monkeypatch):
    from peerhub.extensions.adapters import cc_instructions as hooks
    from peerhub.extensions import instruction_evidence as cache

    class FakeDirectory:
        name = str(CWD / "in-memory-spool")

        def cleanup(self):
            cleaned.append(True)

    written = {}
    cleaned = []
    stored = {}
    stamps = {}
    monkeypatch.setattr(hooks.tempfile, "TemporaryDirectory", FakeDirectory)
    monkeypatch.setattr(Path, "write_text", lambda self, data, **kw: written.__setitem__(self, json.loads(data)))
    monkeypatch.setattr(cache, "_write", lambda path, data: stored.__setitem__(path, data))
    monkeypatch.setattr(cache, "_read", lambda path: stored.get(path))
    monkeypatch.setattr(cache, "_stamp", lambda path: stamps.get(path))
    monkeypatch.setattr(cache, "worktree_root", lambda cwd: ROOT)
    monkeypatch.setattr(cache, "user_home", lambda env: HOME)
    monkeypatch.setattr(hooks, "executable_fingerprint", lambda base, env: base[0])

    raw = {"file_path": str(CLAUDE), "memory_type": "Project", "load_reason": "session_start",
           "session_id": "actual", "hook_event_name": "InstructionsLoaded", "transcript_path": "excluded"}
    event = hooks.hook_payload(raw)
    assert "transcript_path" not in event
    monkeypatch.setattr(hooks, "_events", lambda folder: [event, {**event, "session_id": "unrelated"}])

    env = {"CLAUDE_CONFIG_DIR": str(HOME / ".claude")}
    opts = frozenset({"setting_sources"})
    capture = hooks.prepare_capture(["fake-claude"], CWD, env, opts, (), resumed=True, clock=lambda: 100)
    assert capture is not None
    assert capture.args == ["--settings", str(CWD / "in-memory-spool" / "settings.json")]
    setting = next(iter(written.values()))
    command = setting["hooks"]["InstructionsLoaded"][0]["hooks"][0]
    assert command["type"] == "command" and command["args"][-1] == str(CWD / "in-memory-spool")
    assert command["command"] == sys.executable and command["args"][:3] == ["-I", "-S", "-B"]
    capture.finish("actual")
    assert hooks.read_capture(["fake-claude"], CWD, env, opts, clock=lambda: 101)[2] == "no matching capture"

    capture = hooks.prepare_capture(["fake-claude"], CWD, env, opts, (), resumed=False, clock=lambda: 100)
    assert capture is not None
    capture.finish("actual")
    stamp, events, reason = hooks.read_capture(["fake-claude"], CWD, env, opts, clock=lambda: 101)
    assert reason is None and stamp == 100 and len(events) == 1 and "session_id" not in events[0]
    assert hooks.read_capture(["fake-claude"], CWD, env, frozenset(), clock=lambda: 101)[2] == "no matching capture"
    other_env = {"CLAUDE_CONFIG_DIR": str(HOME / "other-claude")}
    assert hooks.read_capture(["fake-claude"], CWD, other_env, opts, clock=lambda: 101)[2] == "no matching capture"
    assert hooks.read_capture(["fake-claude"], CWD, env, opts, clock=lambda: 400)[2] == "stale capture"
    stamps[CLAUDE] = (1, 1)
    assert hooks.read_capture(["fake-claude"], CWD, env, opts, clock=lambda: 101)[2] == "rule or discovery settings changed"
    assert cleaned == [True, True]


def test_cc_instruction_hook_runs_under_isolated_launch_flags(tmp_path):
    """The hook is launched as `python -I -S -B hook.py <folder>`: it must run with no site and no bytecode writes."""
    payload = {"hook_event_name": "InstructionsLoaded", "file_path": str(CLAUDE), "memory_type": "Project",
               "load_reason": "session_start", "session_id": "actual", "transcript_path": "excluded"}
    script = Path(cc_instruction_hook.__file__).resolve()
    run = subprocess.run([sys.executable, "-I", "-S", "-B", str(script), str(tmp_path)],
                         input=json.dumps(payload).encode("ascii"), capture_output=True, timeout=60, check=False)
    assert run.returncode == 0, run.stderr
    events = sorted(tmp_path.glob("*.event"))
    assert len(events) == 1
    event = json.loads(events[0].read_text(encoding="ascii"))
    assert event["session_id"] == "actual" and event["file_path"] == str(CLAUDE)
    assert "transcript_path" not in event


def test_cc_writable_capture_does_not_answer_read_only_diagnostics(monkeypatch):
    """#1034: a writable ask loads user settings only, so its evidence is keyed apart from the read-only sources."""
    from peerhub.extensions.adapters import cc_instructions as hooks
    from peerhub.extensions import instruction_evidence as cache

    class FakeDirectory:
        name = str(CWD / "in-memory-spool")

        def cleanup(self):
            pass

    stored = {}
    monkeypatch.setattr(hooks.tempfile, "TemporaryDirectory", FakeDirectory)
    monkeypatch.setattr(Path, "write_text", lambda self, data, **kw: None)
    monkeypatch.setattr(cache, "_write", lambda path, data: stored.__setitem__(path, data))
    monkeypatch.setattr(cache, "_read", lambda path: stored.get(path))
    monkeypatch.setattr(cache, "_stamp", lambda path: None)
    monkeypatch.setattr(cache, "worktree_root", lambda cwd: ROOT)
    monkeypatch.setattr(cache, "user_home", lambda env: HOME)
    monkeypatch.setattr(hooks, "executable_fingerprint", lambda base, env: base[0])
    event = {"file_path": str(CLAUDE), "memory_type": "User", "load_reason": "session_start", "session_id": "s"}
    monkeypatch.setattr(hooks, "_events", lambda folder: [event])
    env = {"CLAUDE_CONFIG_DIR": str(HOME / ".claude")}
    opts = frozenset({"setting_sources"})

    capture = hooks.prepare_capture(["fake-claude"], CWD, env, opts, (), resumed=False, writable=True,
                                    clock=lambda: 100)
    assert capture is not None
    capture.finish("s")
    assert hooks.read_capture(["fake-claude"], CWD, env, opts, clock=lambda: 101)[2] == "no matching capture"
    capture = hooks.prepare_capture(["fake-claude"], CWD, env, opts, (), resumed=False, clock=lambda: 100)
    assert capture is not None
    capture.finish("s")
    assert hooks.read_capture(["fake-claude"], CWD, env, opts, clock=lambda: 101)[2] is None


def test_ag_only_lists_documented_candidates_with_levels_and_rescans(monkeypatch):
    mid = ROOT / "a"
    cwd = mid / "b"
    gemini = HOME / ".gemini"
    config = gemini / "config"
    plugin = config / "plugins" / "example"
    expected = {
        ROOT / "AGENTS.md": "repo",
        ROOT / ".agents" / "rules" / "wide.md": "repo",
        mid / "GEMINI.md": "nested",
        cwd / "GEMINI.md": "cwd",
        gemini / "GEMINI.md": "user",
        config / "AGENTS.md": "user",
        config / "rules" / "global.md": "user",
        plugin / "rules" / "plugin.md": "plugin",
    }
    files = set(expected) | {ROOT.parent / "AGENTS.md", cwd / "below" / "AGENTS.md",
                             ROOT / ".agents" / "rules" / "nested" / "nested.md",
                             plugin / "rules" / "ignore.txt"}
    denied = set()

    def kind(path):
        if path in denied:
            raise PermissionError
        if path in files:
            return "file"
        return "directory" if any(path in p.parents for p in files) else None

    def children(path):
        return tuple({p.parents[list(p.parents).index(path) - 1] if p.parent != path else p
                      for p in files if path in p.parents})

    monkeypatch.setattr(diag, "_path_kind", kind)
    monkeypatch.setattr(Path, "iterdir", children)
    row = diag.collect_ag(cwd, ROOT, HOME, clock=lambda: 100)
    report = diag.instruction_report(cwd, ROOT, HOME, (row,))
    assert row.confidence == "unverified" and row.coverage == "complete"
    assert {Path(source["path"]): source["level"] for source in report["peers"][0]["files"]} == expected
    assert "unverified (no CLI method)" in diag.format_instructions(report)
    assert report["comparison"]["result"] == "unknown"

    denied.add(config / "rules")
    partial = diag.collect_ag(cwd, ROOT, HOME, clock=lambda: 101)
    assert partial.coverage == "partial" and partial.collected_at == 101
    assert config / "rules" / "global.md" not in {source.path for source in partial.files}
    files.clear()
    denied.clear()
    assert "no candidates found" in diag.collect_ag(cwd, ROOT, HOME).reason

    def inaccessible(path):
        raise PermissionError

    monkeypatch.setattr(diag, "_path_kind", inaccessible)
    assert diag.collect_ag(cwd, ROOT, HOME).confidence == "unknown"


def test_instruction_report_uses_bound_account_and_isolates_a_bad_binding(monkeypatch, capsys):
    from types import SimpleNamespace

    from peerhub.extensions import accounts

    root = HOME / "codex-slot"
    monkeypatch.setattr(accounts, "get_binding", lambda db, peer: SimpleNamespace(provider="cx") if peer == "cx-slot" else None)
    monkeypatch.setattr(accounts, "validate_launch", lambda db, binding, cwd: SimpleNamespace(root_realpath=root))
    monkeypatch.setenv("CODEX_HOME", str(HOME / "ambient"))
    monkeypatch.setenv("CODEX_CONFIG_FIXTURE", "excluded")
    monkeypatch.setattr(diag, "real_command", lambda peer: ["fake"])
    monkeypatch.setattr(diag, "collect_ag", lambda *args: evidence("ag", [], confidence="unverified"))
    calls = []

    def codex(command, settings, cwd, repo, home, env):
        calls.append(env)
        return evidence("cx", [AGENTS])

    monkeypatch.setattr(diag, "cached_cx", codex)
    assert main(["diag", "--instructions", "--workspace", str(CWD), "--cx-account", "cx-slot",
                 "--cc-account", "missing", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["instruction_files"]["peers"]
    assert rows[0]["confidence"] == "unknown" and "binding" in rows[0]["reason"]
    assert rows[1]["confidence"] == "exact"
    assert calls[0]["CODEX_HOME"] == str(root) and "CODEX_CONFIG_FIXTURE" not in calls[0]


@pytest.mark.parametrize("cwd_exists", [False, True])
def test_ag_version_falls_back_if_probe_cannot_start(monkeypatch, cwd_exists):
    monkeypatch.setattr(diag, "resolve_binary", lambda spec: ["agy"])
    monkeypatch.setattr(diag, "read_cached_cli_version", lambda command, env: None)
    monkeypatch.setattr(diag, "cached_cli_version", lambda command, env, probe, **kwargs: probe())
    monkeypatch.setattr(Path, "is_dir", lambda path: cwd_exists)
    calls = []

    def fail_probe(command, *, cwd, **kwargs):
        calls.append(cwd)
        raise NotADirectoryError

    monkeypatch.setattr(diag, "run_version_probe", fail_probe)
    version = diag._ag_version(CWD, {})
    assert version is None
    assert calls == ([str(CWD)] if cwd_exists else [])
    assert diag.collect_ag(CWD, ROOT, HOME, version).method == diag.AG_METHOD


def test_ag_method_follows_evidence_for_installed_version(monkeypatch):
    files = {
        ROOT.parent / "AGENTS.md",
        ROOT / "AGENTS.md",
        ROOT / ".agents" / "rules" / "wide.md",
        CWD / "GEMINI.md",
        HOME / ".gemini" / "GEMINI.md",
    }

    def kind(path):
        if path in files:
            return "file"
        return "directory" if any(path in p.parents for p in files) else None

    def children(path):
        return tuple({p.parents[list(p.parents).index(path) - 1] if p.parent != path else p
                      for p in files if path in p.parents})

    monkeypatch.setattr(diag, "_path_kind", kind)
    monkeypatch.setattr(Path, "iterdir", children)

    observed = diag.collect_ag(CWD, ROOT, HOME, "1.5.25", clock=lambda: 100)
    assert observed.method == diag.AG_OBSERVED_METHOD == "sentinel echo"
    assert observed.confidence == "unverified"
    assert {source.path for source in observed.files} == {
        ROOT / "AGENTS.md",
        CWD / "GEMINI.md",
        HOME / ".gemini" / "GEMINI.md",
    }
    formatted = diag.format_instructions(diag.instruction_report(CWD, ROOT, HOME, (observed,)))
    assert "scanned 1970-01-01T00:01:40Z" in formatted
    assert "fixture probe: sentinel echo on agy 1.5.25 (2026-12-07T15:20:00+09:00)" in formatted
    assert "    candidates\n" in formatted

    fallback = diag.collect_ag(CWD, ROOT, HOME, "1.5.26", clock=lambda: 100)
    assert fallback.method == diag.AG_METHOD == "documented discovery"
    assert fallback.confidence == "unverified"
    missing = diag.collect_ag(CWD, ROOT, HOME, "1.5.25", evidence_dir=CWD)
    assert missing.method == diag.AG_METHOD and missing.confidence == "unverified"

    def inaccessible(_path):
        raise PermissionError

    monkeypatch.setattr(diag, "_path_kind", inaccessible)
    unavailable = diag.collect_ag(CWD, ROOT, HOME, "1.5.26", clock=lambda: 100)
    assert unavailable.method == diag.AG_METHOD
    assert unavailable.confidence == "unknown"


def test_ag_evidence_resolves_from_package_resources():
    evidence_path = files("peerhub.extensions") / "instruction_probes" / "ag-1.5.25.json"
    loaded = diag.load_ag_evidence("1.5.25")
    assert loaded is not None
    assert loaded.observed_at == json.loads(evidence_path.read_text(encoding="utf-8"))["observed_at"]


def test_evidence_stores_no_global_file_text():
    evidence_path = files("peerhub.extensions") / "instruction_probes" / "ag-1.5.25.json"
    data = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert data["method"] == diag.AG_OBSERVED_METHOD
    assert data["confidence"] == "unverified"
    assert data["global_path"] == "~/.gemini/GEMINI.md"
    assert isinstance(data["global_line_match"], bool) and data["global_line_match"] is True
    probe_root = "<ws>/_inbox/tmp/phase-d/probe-ag/outer/repo"
    assert data["cwd"] == f"{probe_root}/sub"
    assert data["observed_files"] == [
        f"{folder}/{name}"
        for folder in (probe_root, f"{probe_root}/sub")
        for name in ("AGENTS.md", "GEMINI.md")
    ]
    assert data["sentinel_echo_runs"] == 2
    assert data["tokens_seen"] == ["SENT-REPO-A", "SENT-REPO-G", "SENT-SUB-A", "SENT-SUB-G"]
    assert data["tokens_not_seen"] == ["SENT-OUTER-A", "SENT-OUTER-G"]
    assert data["log_field_present"] is data["stream_field_present"] is False
    assert set(data) == {
        "schema_version", "peer", "version", "method", "confidence", "observed_at", "model", "args",
        "cwd", "sentinel_echo_runs", "tokens_seen", "tokens_not_seen", "observed_files", "global_path",
        "global_line_match", "log_field_present", "stream_field_present",
    }
    loaded = diag.load_ag_evidence("1.5.25")
    assert loaded is not None and loaded.method == "sentinel echo" and loaded.global_line_match is True
