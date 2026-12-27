"""#366 B1: the ag prompt travels over stdin as one stream-json user line (design v4, section 5)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.cli.app import main
from peerhub.core import load_limits
from peerhub.cli.ask_cmd import _outcome_facts, _provider_limit
from peerhub.extensions import ask as ask_module, bridge_ledger
from peerhub.extensions.adapters import CliRuntimeTarget, SPECS, Sanitizer, ag, ag_transport, cli_runtime, common, process
from peerhub.extensions.adapters.ag import AgSpec, encode_user_line, parse_ag_stream_json, terminal_quota, terminal_result
from peerhub.extensions.adapters.common import EXCERPT_CHARS
from peerhub.extensions.adapters.process import BoundedProcess, ProcessResult
from peerhub.extensions.usage_normalization import unknown_usage
from peerhub.extensions.ask import ask
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError
from tests.communication.bridge_helpers import bseed, sql
from tests.communication.helpers import READ_ONLY_HOST
from tests.communication.test_provider_refusal import AG_QUOTA_EXIT_3_OUTPUT as Q_STDERR

PY = sys.executable
FAKE = str(Path(__file__).resolve().parents[1] / "harness" / "fake_cli.py")
FIXTURE = Path(__file__).parents[1] / "fixtures" / "telemetry" / "agy-stream-json-v1.ndjson"
RECORDED = FIXTURE.read_text(encoding="utf-8")
CID = "vendor-session-sentinel-DO-NOT-PERSIST"
QUOTA_LINE = Q_STDERR.splitlines()[0]  # error: Individual quota reached. ... Resets in 20h9m47s.
QUOTA = {"reason": "quota_exhausted", "reset_time": "20h9m47s"}
REAL_DETECT = ag_transport._detect_ag_transport  # captured before the communication conftest forces argv
REAL_WRITABLE_GUARD = ag.require_writable_stream  # captured before the communication conftest lifts it
UNICODE = "漢字 😀 שלום é  |  a\r\nb\rc\x00 end"


@pytest.fixture(autouse=True)
def _real_detection(monkeypatch):
    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_DETECT)
    monkeypatch.setattr(ag, "require_writable_stream", REAL_WRITABLE_GUARD)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 1.0)


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _events() -> list[dict]:
    return [json.loads(line) for line in RECORDED.splitlines()]


def _nd(events: list[dict]) -> str:
    return "".join(json.dumps(event, separators=(",", ":")) + "\n" for event in events)


def _terminal(status: str, **fields) -> dict:
    return {"event": "result", "result": {"conversation_id": CID, "status": status, **fields}}


def _with_status(status: str) -> str:
    events = _events()
    events[-1]["result"]["status"] = status
    return _nd(events)


# Explicitly synthetic: no recorded stream shows where quota appears in stream mode yet (design §8 Q2).
SYNTHETIC_QUOTA_ERROR = _nd([_events()[0], _terminal("ERROR", error=QUOTA_LINE)])


def _quota_step(index: int, step_type: str, state: str = "DONE") -> dict:
    return {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": index, "state": state,
                                                    "step_type": step_type}}


# #503: once a tool step ran, a quota terminal cannot prove that nothing happened, so it stays uncertain.
QUOTA_AFTER_TOOL = _nd([_events()[0], _quota_step(1, "tool"), _terminal("ERROR", error=QUOTA_LINE)])


class Kit:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.ws = root / "agws"
        self.ws.mkdir(exist_ok=True)
        self.msgs, self.launch_log, self.probe_log = root / "msgs.jsonl", root / "launch.jsonl", root / "probes.jsonl"

    def env(self, mode: str = "ok", *, stream: bool = True, **extra: str) -> dict[str, str]:
        return {"FAKE_MODE": mode, "FAKE_KIND": "ag", "FAKE_LOG": str(self.msgs), "FAKE_LAUNCH_LOG": str(self.launch_log),
                "FAKE_HELP_LOG": str(self.probe_log), "FAKE_HELP_STREAM": "1" if stream else "0", **extra}

    def target(self, mode: str = "ok", *, stream: bool = True, env: dict[str, str] | None = None, **kw) -> CliRuntimeTarget:
        kw.setdefault("timeout_s", 60)  # exits early; a roomy deadline keeps loaded-host start-up from deciding (#1237)
        kw.setdefault("writable", True)
        command = kw.pop("command", [PY, FAKE])
        return CliRuntimeTarget("ag", self.ws, command=command, env_extra=self.env(mode, stream=stream, **(env or {})), **kw)

    def replay_env(self, stdout: str | bytes, *, exit_code: int = 0, stderr: str = "") -> dict[str, str]:
        (self.root / "replay.ndjson").write_bytes(stdout.encode("utf-8") if isinstance(stdout, str) else stdout)
        (self.root / "stderr.txt").write_bytes(stderr.encode("utf-8"))
        return {"FAKE_REPLAY": str(self.root / "replay.ndjson"), "FAKE_STDERR_FILE": str(self.root / "stderr.txt"),
                "FAKE_EXIT": str(exit_code)}

    def replay(self, stdout: str | bytes, *, exit_code: int = 0, stderr: str = "", **kw) -> CliRuntimeTarget:
        return self.target("replay", env=self.replay_env(stdout, exit_code=exit_code, stderr=stderr), **kw)

    @property
    def launches(self) -> int:
        return len(_lines(self.launch_log))

    @property
    def messages(self) -> list[dict]:
        return [entry for entry in _lines(self.msgs) if "message" in entry]

    @property
    def probes(self) -> list[str]:
        return [entry["probe"] for entry in _lines(self.probe_log)]


@pytest.fixture
def kit(tmp_path: Path) -> Kit:
    return Kit(tmp_path)


def _drain(target: CliRuntimeTarget, body: str, sid: str = "ext-1") -> list:
    return list(target.deliver(sid, SimpleNamespace(body=body), []))


def _cycle(bridge_h, target):
    bseed(bridge_h)
    return bridge_h.delivery_cycle("b", "s", target)


def _error(result) -> str:
    return result.detail.get("error", "")


def _flat_q() -> str:
    return " ".join(Q_STDERR.split())


# ---- 1-3: framing, Unicode, argv

def test_01_user_line_framing_is_one_ascii_ndjson_message():
    line = encode_user_line('say "hi"\n\tnow')
    assert line == b'{"event":"user","message":{"role":"user","content":"say \\"hi\\"\\n\\tnow"}}\n'
    assert line.isascii() and line.count(b"\n") == 1 and line.endswith(b"\n")
    obj = json.loads(line)
    assert list(obj) == ["event", "message"] and list(obj["message"]) == ["role", "content"]
    assert obj == {"event": "user", "message": {"role": "user", "content": 'say "hi"\n\tnow'}}


def test_02_unicode_round_trips_and_lone_surrogate_is_refused_before_launch(kit):
    assert json.loads(encode_user_line(UNICODE))["message"]["content"] == UNICODE
    events = _drain(kit.target(), UNICODE)
    assert events[-1][0] == "terminal"
    (message,) = kit.messages
    content = message["message"]["message"]["content"]
    assert content == _ag_brief(UNICODE, content)
    assert message["raw_newlines"] == 1 and message["raw_ascii"] is True
    assert kit.launches == 1
    for stream in (True, False):
        with pytest.raises(PrespawnError, match="prompt contains a lone surrogate at index 2"):
            _drain(kit.target(stream=stream), "ab\ud800cd")
    assert kit.launches == 1


def test_03_stream_argv_is_exact_with_prompt_never_in_argv(kit):
    target = kit.replay(RECORDED, model="gemini-4-neon", effort="high")
    assert target.resume_session("ext-1", vendor_session_id=CID) == "ok"
    _drain(target, "-looks like a flag")
    (launch,) = _lines(kit.launch_log)
    settings = launch["argv"][-3:-1]
    assert settings[0] == "--settings" and Path(settings[1]).is_absolute()
    assert launch["argv"] == ["--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands",
                              "--model", "gemini-4-neon", "--effort", "high", "--mode", "accept-edits", "--conversation",
                              CID, *settings, "-p="]
    assert all("looks like" not in arg for arg in launch["argv"])
    argv = AgSpec.turn_argv("m", "high", "-x", True, "c1", options=frozenset(), add_dirs=(), web=False,
                            settings_path=Path(settings[1]))
    assert argv == ["-p", "\n-x", "--output-format", "json", "--disable-slash-commands", "--model", "m",
                    "--effort", "high", "--mode", "accept-edits", "--conversation", "c1", *settings]


# ---- 4-5: recorded stream and fail-closed mutations

def test_04_recorded_stream_gives_response_id_usage_and_one_display(kit):
    shown: list[str] = []
    kind, payload = _drain(kit.replay(RECORDED, on_output=shown.append), "please answer")[-1]
    assert kind == "terminal"
    assert payload["response"] == "answer-fragment-sentinel"
    assert payload["usage"] == {"input_tokens": 10418, "cached_input_tokens": 8113, "output_tokens": 589}
    assert payload["vendor_session"] == {"id": CID, "source": "ag.conversation_id"}
    assert payload["provider_telemetry"]["source"] == "ag.result.usage"
    assert shown == ["answer-fragment-sentinel"]
    assert kit.launches == 1


def _active_step() -> dict:
    return {"event": "step_update", "step_update": {"conversation_id": CID, "step_index": 5, "state": "ACTIVE", "step_type": "tool"}}


# Decision D (#369): an ACTIVE step next to SUCCESS no longer fails closed; it is delivered (test_d_g).
MUTATIONS = {
    "cut_mid_line": (RECORDED[:RECORDED.index('"status"')], "ag stream invalid (malformed_json) (exit 0); stderr: "),
    "no_result": (_nd(_events()[:-1]), "ag stream incomplete (missing_result) (exit 0); stderr: "),
    "event_after_result": (_nd([*_events(), _events()[3]]), "ag stream invalid (event_after_result) (exit 0); stderr: "),
    **{status: (_with_status(status), f"ag stream result {status} (exit 0); stderr: ")
       for status in ("ERROR", "CANCELED", "INTERRUPTED", "INVALID")},
}


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_05_fixture_mutations_fail_closed(kit, bridge_h, name):
    stdout, message = MUTATIONS[name]
    result = _cycle(bridge_h, kit.replay(stdout))
    assert (result.status, _error(result)) == ("uncertain", message)
    assert _provider_limit(_error(result)) is None
    assert kit.launches == 1


# ---- 6-8: transport selection

@pytest.mark.parametrize("env,expected,source,version", [
    ({}, "stream", "help", "9.8.7"),
    ({"FAKE_HELP_STREAM": "0"}, "argv", "help", "9.8.7"),
    ({"FAKE_HELP_EXIT": "3"}, "undetermined", "help", "9.8.7"),
    ({"FAKE_PROBE_HANG": "--help"}, "argv", "timeout_fallback", "9.8.7"),
    ({"FAKE_PROBE_HANG": "--version"}, "stream", "help", None),  # R-ag-transport-version-timeout
    ({"FAKE_VERSION": "no version here"}, "undetermined", "help", None),
], ids=["help-flag", "help-no-flag", "help-exit-3", "help-hang", "version-hang", "no-version"])
def test_06_detection_matrix(kit, monkeypatch, env, expected, source, version):
    # Only the probe that hangs gets a 1 s deadline; the others keep the real one, so a slow start-up never decides.
    real_probe, hang = common.probe_cli, env.get("FAKE_PROBE_HANG")
    monkeypatch.setattr(common, "probe_cli", lambda b, args, **kw: real_probe(b, args, **{
        **kw, "timeout_s": 1.0 if args[0] == hang else kw["timeout_s"]}))
    meta = kit.target(env=env).execution_metadata()
    assert meta == {"launch_options": [], "ag_transport": expected, "ag_transport_source": source, "ag_cli_version": version}


def test_06_missing_binary_is_undetermined_and_never_launches(kit, tmp_path):
    target = kit.target(command=[str(tmp_path / "no-such-agy.exe")])
    assert target.execution_metadata()["ag_transport"] == "undetermined"
    with pytest.raises(PrespawnError, match="cannot determine agy stdin support"):
        _drain(target, "hello there")
    assert kit.launches == 0


def _probe_result(stdout: bytes = b"", returncode: int = 0, **flags: bool) -> ProcessResult:
    fields = {"timed_out": False, **flags}
    return ProcessResult(pid=1, returncode=returncode, stdout=stdout, stderr=b"", output_exceeded=False, duration_s=0.0, **fields)


class Probes:
    def __init__(self, fail: tuple[str, str] | None = None) -> None:
        self.calls: list[str] = []
        self.version = b"agy 1.5.9\n"
        self.help = b"  --input-format string   input format (text, stream-json)\n"
        self.fail = fail

    def __call__(self, base_argv, args, *, env, cwd, timeout_s, max_bytes):
        self.calls.append(args[0])
        out = self.version if args[0] == "--version" else self.help
        if self.fail is not None and self.fail[0] == args[0]:
            return _probe_result(out, **{self.fail[1]: True})
        return _probe_result(out)


def test_06_cache_shares_version_across_callers_and_reprobes_on_mtime_change(monkeypatch, tmp_path):
    from peerhub.cli import update
    from peerhub.extensions import quota_capture, quota_probes

    binary = tmp_path / "agy.exe"
    binary.write_bytes(b"one")
    probes = Probes()
    monkeypatch.setattr(common, "probe_cli", probes)
    command = [str(binary)]
    env = dict(os.environ)
    monkeypatch.setattr(quota_probes, "real_command", lambda *args: command)

    def probe_quota(argv, **kwargs):
        probes.calls.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, probes.version.decode(), "")

    monkeypatch.setattr(quota_probes, "run_text_probe", probe_quota)

    def detect():
        return ag_transport._detect_ag_transport(command, env, str(tmp_path))

    assert quota_capture._probe_cli_version("ag", None) == "1.5.9"
    assert update._local_version(command) == "1.5.9"
    discovery = CliRuntimeTarget("ag", tmp_path, command=command).discover()
    assert discovery["version"] == discovery["version_line"] == "1.5.9"
    assert detect() == detect() == ag_transport.AgTransport("stream", "help", "1.5.9")
    assert probes.calls == ["--version", "--help", "--help"]
    probes.calls.clear()

    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    probes.version = b"agy 1.6.0\n"
    probes.help = b"usage: agy -p PROMPT\n"
    assert detect() == ag_transport.AgTransport("argv", "help", "1.6.0")
    assert quota_capture._probe_cli_version("ag", None) == "1.6.0"
    assert probes.calls == ["--version", "--help"]
    identity = common.command_identity(command, env)
    assert identity is not None
    cache_file = common.probe_cache_path("cli-version-v2", identity, env)
    expired = time.time() - common.VERSION_CACHE_MAX_AGE_SECONDS - 1
    os.utime(cache_file, (expired, expired))
    probes.version = b"agy 1.7.0\n"
    assert detect() == ag_transport.AgTransport("argv", "help", "1.7.0")
    assert probes.calls[2:] == ["--version"]


def test_06_cache_keeps_executables_apart_when_case_folding_merges_their_paths(monkeypatch, tmp_path):
    """#1204: a case-sensitive directory can hold `agy` and `AGY`, which normcase folds to one path. Making such a
    directory needs admin rights on Windows, so two other names fold to one path here, with equal size and mtime."""
    folder = tmp_path / "bin"
    folder.mkdir()
    first, second = folder / "agy-1.exe", folder / "agy-2.exe"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    mtime = first.stat().st_mtime_ns
    os.utime(second, ns=(mtime, mtime))
    real_normcase = os.path.normcase
    monkeypatch.setattr(os.path, "normcase", lambda path: re.sub(r"agy-[12]", "agy", real_normcase(path)))
    env = {"PEERHUB_CONFIG_HOME": str(tmp_path / "cache")}
    first_identity, second_identity = (common.command_identity([str(binary)], env) for binary in (first, second))
    assert first_identity is not None and second_identity is not None
    assert [file[:4] for file in first_identity] == [file[:4] for file in second_identity]  # the pre-#1204 key
    # #1212: the version 2 fingerprint keys saved read-only probe PASS evidence by the file ID too.
    fingerprints = [common.executable_fingerprint([str(binary)], env) for binary in (first, second)]
    assert all(value and value.startswith(common.FINGERPRINT_PREFIX) for value in fingerprints)
    assert fingerprints[0] != fingerprints[1]
    assert not any(common.legacy_fingerprint(value) for value in fingerprints)
    legacy = [[os.path.normcase(str(first)), os.path.normcase(str(first.resolve())), 3, mtime]]
    assert common.legacy_fingerprint(hashlib.sha256(json.dumps(legacy).encode()).hexdigest())

    probed: list[str] = []

    def probe(base, args, *, env, cwd, timeout_s, max_bytes):
        name = Path(base[0]).name
        probed.append(f"{name} {args[0]}")
        if args[0] == "--version":
            return _probe_result(b"agy 1.5.9\n" if name == "agy-1.exe" else b"agy 1.6.0\n")
        return _probe_result(b"--input-format stream-json\n" if name == "agy-1.exe" else b"usage: agy -p PROMPT\n")

    monkeypatch.setattr(common, "probe_cli", probe)
    for binary, version, transport in ((first, "1.5.9", "stream"), (second, "1.6.0", "argv")) * 2:
        assert ag_transport._detect_ag_transport([str(binary)], env, str(tmp_path)) == ag_transport.AgTransport(
            transport, "help", version)
        cached = common.read_cached_cli_version([str(binary)], env)  # diag's read, as ag_version_unmeasured uses it
        assert cached is not None and (cached.version, cached.failure) == (version, None)
    assert probed == [f"{name} {arg}" for name in ("agy-1.exe", "agy-2.exe") for arg in ("--version", "--help")]

    # A filesystem without file IDs reports 0: the command is probed every time and never read from the cache.
    real_identity = common.command_identity
    monkeypatch.setattr(common, "command_identity", lambda *args, **kwargs: tuple(
        (*file[:5], 0) for file in real_identity(*args, **kwargs) or ()) or None)
    probed.clear()
    assert common.executable_fingerprint([str(first)], env) is None  # no file ID, no evidence key
    for binary, version, transport in ((first, "1.5.9", "stream"), (second, "1.6.0", "argv")) * 2:
        assert ag_transport._detect_ag_transport([str(binary)], env, str(tmp_path)) == ag_transport.AgTransport(
            transport, "help", version)
        assert common.read_cached_cli_version([str(binary)], env) is None
    assert probed == [f"{name} {arg}" for name in ("agy-1.exe", "agy-2.exe") * 2 for arg in ("--version", "--help")]


def test_06_wrappers_sharing_executable_and_version_probe_help_independently(monkeypatch):
    calls = []

    def probe(base, args, **kwargs):
        wrapper, arg = base[1], args[0]
        calls.append((wrapper, arg))
        if arg == "--version":
            return _probe_result(b"agy 1.5.9")
        return _probe_result(b"--input-format stream-json" if wrapper == "stream.py" else b"usage: agy -p PROMPT")

    monkeypatch.setattr(common, "probe_cli", probe)
    for wrapper, expected in (("stream.py", "stream"), ("legacy.py", "argv"), ("stream.py", "stream")):
        assert ag_transport._detect_ag_transport([PY, wrapper], {}, ".").transport == expected
    assert calls == [(wrapper, arg) for wrapper in ("stream.py", "legacy.py", "stream.py")
                     for arg in ("--version", "--help")]


def test_06a_busy_help_timeout_retries_once_with_scaled_deadline(monkeypatch):
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: load_limits.BUSY_PROBE_TIMEOUT_FACTOR)
    deadlines = []

    def probe(base, args, *, timeout_s, **options):
        deadlines.append((args[0], timeout_s))
        if len(deadlines) == 2:
            return _probe_result(timed_out=True)
        return _probe_result(b"agy 1.5.17" if args[0] == "--version" else b"--input-format stream-json")

    monkeypatch.setattr(common, "probe_cli", probe)
    result = ag_transport._detect_ag_transport([PY, "-c", "pass"], {}, str(Path.cwd()))
    assert result.transport == "stream"
    assert deadlines == [(arg, ag_transport._AG_PROBE_TIMEOUT_S * load_limits.BUSY_PROBE_TIMEOUT_FACTOR)
                         for arg in ("--version", "--help", "--help")]


def test_06a_warm_detection_skips_the_load_sample(monkeypatch, tmp_path):
    binary = tmp_path / "agy.exe"
    binary.write_bytes(b"first build")
    probes = Probes()
    monkeypatch.setattr(common, "probe_cli", probes)
    args = ([str(binary)], {"PEERHUB_CONFIG_HOME": str(tmp_path)}, str(tmp_path))
    assert ag_transport._detect_ag_transport(*args).transport == "stream"
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: pytest.fail("warm cache sampled CPU"))
    assert ag_transport._detect_ag_transport(*args).version == "1.5.9"
    assert probes.calls == ["--version", "--help"]


AGY_1_5_31_HELP = (Path(__file__).resolve().parents[1] / "fixtures" / "agy-1.5.31-help.txt").read_bytes()


def _cached_detection(monkeypatch, tmp_path, probes: Probes):
    binary = tmp_path / "agy.exe"
    binary.write_bytes(b"agy build")
    monkeypatch.setattr(common, "probe_cli", probes)
    args = ([str(binary)], {"PEERHUB_CONFIG_HOME": str(tmp_path / "cache")}, str(tmp_path))
    return lambda: ag_transport._detect_ag_transport(*args)


def test_06c_recorded_agy_1_5_31_help_selects_stream(monkeypatch, tmp_path):
    """Host capture (lead, 2026-12-16): agy 1.5.31 `--version` prints `1.5.31` and `--help` lists stream-json input."""
    probes = Probes()
    probes.version, probes.help = b"1.5.31\n", AGY_1_5_31_HELP
    detect = _cached_detection(monkeypatch, tmp_path, probes)
    assert detect() == ag_transport.AgTransport("stream", "help", "1.5.31")
    assert probes.calls == ["--version", "--help"]


def test_06c_version_timeout_with_good_help_selects_stream(monkeypatch, tmp_path):
    """R-ag-transport-version-timeout: the cached version-timeout backoff never turns into an argv answer."""
    probes = Probes(fail=("--version", "timed_out"))
    probes.help = AGY_1_5_31_HELP
    detect = _cached_detection(monkeypatch, tmp_path, probes)
    assert detect() == detect() == ag_transport.AgTransport("stream", "help", None)
    assert probes.calls == ["--version", "--help"]  # the backoff skips --version; the stream answer is cached


def test_06c_help_timeout_fallback_is_not_cached(monkeypatch, tmp_path):
    """A help timeout gives argv for this ask only: the next detection probes --help again and finds stream."""
    probes = Probes(fail=("--help", "timed_out"))
    probes.version, probes.help = b"1.5.31\n", AGY_1_5_31_HELP
    detect = _cached_detection(monkeypatch, tmp_path, probes)
    assert detect() == ag_transport.AgTransport("argv", "timeout_fallback", "1.5.31")
    assert probes.calls == ["--version", "--help", "--help"]  # one retry
    probes.fail = None
    assert detect() == ag_transport.AgTransport("stream", "help", "1.5.31")
    assert probes.calls[3:] == ["--help"]


def test_cache_checks_the_launcher_target(monkeypatch):
    from contextlib import nullcontext
    from io import BytesIO

    launcher, executable = (Path.cwd() / name for name in ("agy.cmd", "agy.exe"))
    original_open = Path.open
    build = 1

    def open_script(self, *args, **kwargs):
        if self == launcher:
            return BytesIO(b'@"%~dp0agy.exe" %*\n')
        return original_open(self, *args, **kwargs)

    original_is_file = Path.is_file
    monkeypatch.setattr(Path, "open", open_script)
    monkeypatch.setattr(Path, "is_file", lambda p: True if p == executable else original_is_file(p))
    monkeypatch.setattr(common, "_fingerprint",
                        lambda p: (str(p), str(p), build if p == executable else 0, 0, 1, 1))
    monkeypatch.setattr(common, "probe_cache_path", lambda namespace, identity, env: (namespace, identity))
    monkeypatch.setattr(common, "probe_cache_lock", lambda *args, **kwargs: nullcontext("acquired"))
    cache = {}
    monkeypatch.setattr(common, "read_probe_cache", cache.get)
    monkeypatch.setattr(common, "write_probe_cache", lambda key, data: cache.update({key: (0, data)}))
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 2)
    probes = Probes()
    monkeypatch.setattr(common, "probe_cli", probes)

    def detect():
        return ag_transport._detect_ag_transport([str(launcher)], {}, str(launcher.parent)).transport

    assert detect() == detect() == "stream"
    assert probes.calls == ["--version", "--help"]
    build += 1
    probes.help = b"usage: agy -p PROMPT"
    assert detect() == "argv"  # Same version and launcher, different target fingerprint.
    assert probes.calls[2:] == ["--version", "--help"]


def test_concurrent_cold_detection_runs_one_pair_of_probes(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    probing, waiting, release = (threading.Event() for _ in range(3))
    probes = Probes()
    try_lock = common._try_cache_lock

    def lock(file):
        acquired = try_lock(file)
        if not acquired:
            waiting.set()
        return acquired

    def probe(*args, **options):
        probing.set()
        assert release.wait(5)
        return probes(*args, **options)

    monkeypatch.setattr(common, "_try_cache_lock", lock)
    monkeypatch.setattr(common, "probe_cli", probe)
    args = ([PY], {"PEERHUB_CONFIG_HOME": str(tmp_path)}, str(tmp_path))
    with ThreadPoolExecutor(2) as executor:
        first = executor.submit(ag_transport._detect_ag_transport, *args)
        second = None
        try:
            assert probing.wait(5)
            second = executor.submit(ag_transport._detect_ag_transport, *args)
            assert waiting.wait(5)
        finally:
            release.set()
        assert first.result() == second.result() == ag_transport.AgTransport("stream", "help", "1.5.9")
    assert probes.calls == ["--version", "--help"]


def test_slow_preflight_renews_before_each_probe_and_retry(monkeypatch):
    now = 0.0
    expires = 60.1
    renewals = []

    def renew():
        nonlocal expires
        assert now < expires
        renewals.append(now)
        expires = now + 60.1

    def probe(base, args, **kwargs):
        nonlocal now
        now += 23 if now == 0 else 19
        if len(renewals) == 2:
            return _probe_result(timed_out=True)
        return _probe_result(b"agy 1.5.17" if args[0] == "--version" else b"--input-format stream-json")

    monkeypatch.setattr(common, "probe_cli", probe)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 2)
    target = CliRuntimeTarget("ag", Path.cwd(), writable=True, command=[PY, "-c", "pass"])
    assert target.execution_metadata(renew=renew)["ag_transport"] == "stream"
    assert renewals == [0, 23, 42]
    assert 60.1 < now < expires


@pytest.mark.parametrize("probe", ["--version", "--help"])
@pytest.mark.parametrize("flag", ["stdout_truncated", "output_truncated", "aborted"])
def test_06b_unusable_probe_is_undetermined_without_caching_bad_output(kit, bridge_h, monkeypatch, probe, flag):
    probes = Probes(fail=(probe, flag))
    monkeypatch.setattr(common, "probe_cli", probes)
    target = kit.target()
    bseed(bridge_h)
    for _ in range(2):
        result = bridge_h.delivery_cycle("b", "s", target)
        assert result.status == "failed_not_started"
        assert _error(result).startswith("cannot determine agy stdin support: ")
    times = 2 if probe == "--version" else 1
    assert probes.calls.count("--version") == times
    assert kit.launches == 0


def test_07_detected_argv_cap_fires_before_spawn(kit):
    limit = AgSpec.max_prompt_bytes
    assert limit == (28_000 if sys.platform == "win32" else 120_000)
    with pytest.raises(PrespawnError, match=f"exceeding the ag inline limit of {limit} bytes"):
        _drain(kit.target(stream=False), "x" * (limit + 1))
    assert kit.launches == 0


def test_07a_env_argv_forces_argv_without_probe(kit):
    target = kit.target(env={"PEERHUB_AG_TRANSPORT": "argv"})
    assert target.execution_metadata() == {"launch_options": [], "ag_transport": "argv", "ag_transport_source": "env",
                                           "ag_cli_version": None}
    with pytest.raises(PrespawnError, match="inline limit"):
        _drain(target, "x" * (AgSpec.max_prompt_bytes + 1))
    with pytest.raises(PrespawnError, match="stream-json transport to verify toolPermission=request-review") as refused:
        _drain(target, "short prompt")
    assert str(refused.value).endswith("PEERHUB_AG_TRANSPORT=argv forces argv: unset it.")
    assert kit.launches == 0 and kit.probes == []


def test_07d_writable_discovery_timeout_fallback_refuses_before_spawn(kit, monkeypatch):
    """#1048: writable asks refuse argv even when selected automatically by discovery-timeout fallback."""
    real_probe = common.probe_cli
    monkeypatch.setattr(common, "probe_cli", lambda b, args, **kw: real_probe(b, args, **{
        **kw, "timeout_s": 1.0 if args[0] == "--help" else kw["timeout_s"]}))
    target = kit.target(env={"FAKE_PROBE_HANG": "--help"})
    assert target.execution_metadata() == {"launch_options": [], "ag_transport": "argv",
                                           "ag_transport_source": "timeout_fallback", "ag_cli_version": "9.8.7"}
    with pytest.raises(PrespawnError, match="Writable ag needs the stream-json transport to verify toolPermission=request-review") as refused:
        _drain(target, "hello")
    assert str(refused.value).endswith("agy 9.8.7 --help timed out. Retry the ask.")
    assert "PEERHUB_AG_TRANSPORT" not in str(refused.value)  # the variable is unset: no misleading next action
    assert kit.launches == 0


def test_07e_help_without_stream_input_names_the_version_and_the_check(kit):
    """R-ag-transport-next-action: an agy whose --help omits --input-format is refused with its version and the check
    to run, not the PEERHUB_AG_TRANSPORT hint."""
    target = kit.target(stream=False)
    assert target.execution_metadata()["ag_transport_source"] == "help"
    with pytest.raises(PrespawnError, match="stream-json transport to verify toolPermission=request-review") as refused:
        _drain(target, "hello")
    message = str(refused.value)
    assert message.endswith("agy 9.8.7 --help omits --input-format. Update agy, or report its --help if it shows "
                            "stream-json input.")
    assert "PEERHUB_AG_TRANSPORT" not in message
    assert kit.launches == 0


@pytest.mark.parametrize("writable", [False, True])
def test_ag_child_env_inherits_but_never_adds_gh_tokens(monkeypatch, tmp_path, writable):
    """R-ag-gh-sandbox-gap: PeerHub adds no gh credential or config root; a caller-exported token passes unchanged."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    child = CliRuntimeTarget("ag", tmp_path, writable=writable, command=[PY])._child_env or {}
    assert not {name.upper() for name in child} & {"GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR"}
    monkeypatch.setenv("GH_TOKEN", "synthetic-gh-token")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-github-token")
    child = CliRuntimeTarget("ag", tmp_path, writable=writable, command=[PY])._child_env or {}
    assert (child.get("GH_TOKEN"), child.get("GITHUB_TOKEN")) == ("synthetic-gh-token", "synthetic-github-token")


@pytest.mark.parametrize("value", ["stream", "ARGV", " x"])
def test_07b_env_invalid_names_the_variable_and_never_launches(kit, value):
    target = kit.target(env={"PEERHUB_AG_TRANSPORT": value})
    assert target.execution_metadata()["ag_transport"] == "invalid_config"
    with pytest.raises(PrespawnError, match="PEERHUB_AG_TRANSPORT must be unset, empty or 'argv'"):
        _drain(target, "hello there")
    assert kit.launches == 0 and kit.probes == []


def test_07c_env_empty_runs_detection(kit):
    meta = kit.target(env={"PEERHUB_AG_TRANSPORT": ""}).execution_metadata()
    assert meta == {"launch_options": [], "ag_transport": "stream", "ag_transport_source": "help", "ag_cli_version": "9.8.7"}
    assert kit.probes == ["--version", "--help"]


def test_08_undetermined_is_failed_not_started(kit, bridge_h):
    result = _cycle(bridge_h, kit.target(env={"FAKE_HELP_EXIT": "3"}))
    assert (result.status, result.certainty) == ("failed_not_started", "NOT_STARTED")
    assert _error(result) == "cannot determine agy stdin support: --help exit 3"
    assert kit.launches == 0


# ---- 9: happy path

def _ag_brief(task: str, actual: str) -> str:
    prefix = "TOOLS: Writable scratch directory: "
    delivery, _, brief = actual.partition("\n\n")
    path, separator, _ = brief.removeprefix(prefix).partition(". Shell commands granted")
    assert delivery.startswith("Files the brief asks for ") and path in delivery
    assert brief.startswith(prefix) and separator and Path(path).is_absolute()
    return f"{delivery}\n\n{prefix}{path}. {AgSpec().brief_tools_for(writable=True)}\n\n{task}"


def test_09_happy_path_73kb_unicode_over_stdin(kit, tmp_path, monkeypatch, capsys):
    unit = "Grüße 漢字 😀 שלום   needle-free filler line\n"
    prompt = unit * (73_000 // len(unit.encode("utf-8"))) + "NEEDLE-AT-THE-END"
    assert 72_000 < len(prompt.encode("utf-8")) < 74_000
    query = tmp_path / "query.txt"
    query.write_bytes(prompt.encode("utf-8"))
    db = tmp_path / "store" / "peerhub.db"
    monkeypatch.setattr(ask_module, "CliRuntimeTarget",
                        lambda kind, workspace, **kw: CliRuntimeTarget(kind, workspace, command=[PY, FAKE], env_extra=kit.env(), **kw))
    argv = ["--db", str(db), "ask", "ag", "--query-file", str(query), "--writable", "--json", "-w", str(kit.ws), "--request-id", "r73"]
    assert main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["response"]) == ("delivered", "OK")
    assert (out["ag_transport"], out["ag_transport_source"], out["ag_cli_version"]) == ("stream", "help", "9.8.7")
    (message,) = kit.messages
    content = message["message"]["message"]["content"]
    assert content == _ag_brief(prompt, content)
    assert message["raw_newlines"] == 1 and message["raw_ascii"] is True
    assert _lines(kit.msgs)[-1] == {"eof_seen": True}
    assert kit.launches == 1
    (detail,) = [json.loads(row[0]) for row in sql(SimpleNamespace(db_path=db),
                 "SELECT detail FROM bridge_evidence WHERE kind='execution_metadata'")]
    assert detail["ag_transport"] == "stream"
    # The same request id replays the stored result through the allowlist and launches nothing.
    assert main(argv) == 0
    replay = json.loads(capsys.readouterr().out)
    assert (replay["status"], replay["ag_transport"]) == ("recovered_terminal", "stream")
    assert kit.launches == 1


def test_stream_mode_terminal_evidence_has_no_unknown_event_types(kit):
    """#1154: the key is parser-derived and stays absent on the stream transport."""
    payload = _drain(kit.target(), "hi")[-1][1]
    assert "reply_complete" in payload and "unknown_event_types" not in payload


def test_09b_stream_cap_is_exactly_1_000_000_bytes(kit):
    assert _drain(kit.target(), "")[-1][0] == "terminal"
    (initial,) = kit.messages
    brief = _ag_brief("", initial["message"]["message"]["content"])
    task_limit = 1_000_000 - len(brief.encode("utf-8"))
    with pytest.raises(PrespawnError, match="prompt exceeds the inline limit with the scratch directory"):
        _drain(kit.target(), "x" * (task_limit + 1))
    assert kit.launches == 1
    assert _drain(kit.target(), "x" * task_limit)[-1][0] == "terminal"
    _, message = kit.messages
    content = message["message"]["message"]["content"]
    assert content == _ag_brief("x" * task_limit, content)
    assert len(content.encode("utf-8")) == 1_000_000
    assert kit.launches == 2


# ---- 10-16: stdin writer, deadlines

class _Stdin:
    def __init__(self, close_error: BaseException | None = None) -> None:
        self.close_error = close_error
        self.closed = False

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _feed(monkeypatch, payload: bytes | None, returns, *, close_error=None, stdin=True):
    seen: list[int] = []
    it = iter(returns)

    def write_some(stream, view):
        seen.append(len(view))
        r = next(it)
        if isinstance(r, BaseException):
            raise r
        return r(len(view)) if callable(r) else r

    monkeypatch.setattr(process, "_write_some", write_some)
    proc = BoundedProcess(["x"], stdin=payload, cwd=".", env={})
    pipe = _Stdin(close_error) if stdin else None
    proc._feed(SimpleNamespace(stdin=pipe))
    assert proc._stdin_done.is_set()
    return proc._stdin_state, proc._stdin_written, seen, pipe


def _forever(fn):
    while True:
        yield fn


def test_10_writer_states(monkeypatch):
    payload = b"y" * 200_000
    state, written, seen, pipe = _feed(monkeypatch, payload, _forever(lambda n: n))
    assert (state, written, pipe.closed) == ("complete", 200_000, True)
    assert seen == [65_536, 65_536, 65_536, 200_000 - 3 * 65_536]
    state, written, seen, _ = _feed(monkeypatch, payload, _forever(lambda n: min(n, 1000)))
    assert (state, written, len(seen)) == ("complete", 200_000, 200)
    for stop in (0, None):
        state, written, _, pipe = _feed(monkeypatch, payload, [lambda n: 7, stop])
        assert (state, written, pipe.closed) == ("short", 7, True)
    state, written, _, pipe = _feed(monkeypatch, payload, [lambda n: n, BrokenPipeError()])
    assert (state, written, pipe.closed) == ("broken", 65_536, True)
    state, written, _, _ = _feed(monkeypatch, payload, [lambda n: n, ValueError("boom")])
    assert (state, written) == ("error", 65_536)
    for close_error in (OSError("close failed"), RuntimeError("close failed")):
        state, written, _, _ = _feed(monkeypatch, b"tiny", _forever(lambda n: n), close_error=close_error)
        assert written == 4 and state != "complete"
    assert _feed(monkeypatch, None, [])[0] == "none"
    assert _feed(monkeypatch, b"payload", [], stdin=False)[0] == "none"


def _short_writer(failure):
    state = {"next": "half"}

    def write_some(stream, view):
        if state["next"] == "half":
            state["next"] = "fail"
            return len(view) // 2
        state["next"] = "half"
        if isinstance(failure, BaseException):
            raise failure
        return failure

    return write_some


@pytest.mark.parametrize("failure,state", [(0, "short"), (None, "short"), (BrokenPipeError(), "broken")])
def test_11_short_parent_write_next_to_a_valid_success_stream(kit, bridge_h, monkeypatch, failure, state):
    short_write = _short_writer(failure)
    attempts = []

    def write_some(stream, view):
        attempts.append(bytes(view))
        return short_write(stream, view)

    monkeypatch.setattr(process, "_write_some", write_some)
    result = _cycle(bridge_h, kit.replay(RECORDED))
    content = json.loads(attempts[0])["message"]["content"]
    frame = encode_user_line(_ag_brief("m0", content))
    assert attempts[0] == frame
    n = len(frame)
    assert result.status == "uncertain"
    assert _error(result) == f"ag stdin write incomplete ({state}, {n // 2}/{n}) (exit 0); stderr: "
    assert _provider_limit(_error(result)) is None
    assert kit.launches == 1


@pytest.mark.parametrize("stdout,expected_error", [
    ("", "ag writable toolPermission not verified (missing, expected request-review); prompt not sent (exit 0); stderr: "),
    (_nd(_events()[:1]), "ag stream incomplete (missing_result) (exit 0); stderr: "),
], ids=["no_output", "missing_result"])
def test_12_eof_without_result_exit_0_is_uncertain(kit, bridge_h, stdout, expected_error):
    result = _cycle(bridge_h, kit.replay(stdout))
    assert (result.status, _error(result)) == ("uncertain", expected_error)


def test_13_interrupted_is_uncertain_without_provider_limit(kit, bridge_h):
    result = _cycle(bridge_h, kit.replay(_with_status("INTERRUPTED")))
    assert (result.status, _error(result)) == ("uncertain", "ag stream result INTERRUPTED (exit 0); stderr: ")
    assert _provider_limit(_error(result)) is None


def test_14_terminate_while_the_writer_is_blocked_is_broken_and_confirmed(kit, monkeypatch):
    real_write = process._write_some
    entered, ready = threading.Event(), threading.Event()

    def write_some(stream, view):
        entered.set()
        return real_write(stream, view)

    monkeypatch.setattr(process, "_write_some", write_some)
    payload = encode_user_line("x" * 900_000)
    proc = BoundedProcess([PY, FAKE, "--input-format", "stream-json", "--output-format", "stream-json", "-p="], stdin=payload,
                          cwd=str(kit.ws), env={**os.environ, **kit.env("noread")}, timeout_s=60,
                          on_stdout=lambda chunk: ready.set()).start()
    assert entered.wait(30)
    assert ready.wait(30)  # the fake has logged its launch and will never read stdin
    proc.terminate()
    res = proc.wait()
    assert res.aborted is True and res.termination_confirmed is True
    assert res.stdin_state == "broken" and res.stdin_bytes_written < len(payload)
    assert kit.launches == 1 and kit.messages == []


# The deadlines also bound the fake's start-up (launch log, then stdin read), so they keep a margin for a loaded host.
@pytest.mark.parametrize("kw", [{"timeout_s": 3.0}, {"timeout_s": 30, "silence_timeout_s": 2.0}], ids=["deadline", "silence"])
def test_15_deadline_and_silence_timeout_are_uncertain_and_bounded(kit, bridge_h, kw):
    t0 = time.monotonic()
    result = _cycle(bridge_h, kit.target("hang", **kw))
    assert result.status == "uncertain"
    assert time.monotonic() - t0 < min(kw["timeout_s"], kw.get("silence_timeout_s", 99)) + 10 + 5 + 2
    assert kit.launches == 1 and len(kit.messages) == 1


# ---- 17-19: quota cases, truncation, S3 negatives

# An empty stdout (no conversation at all) is a not_executed refusal since 2026-12-02: test_recorded_error_classes.py.
@pytest.mark.parametrize("stdout", [_nd(_events()[:1])], ids=["init_only"])
def test_17a_absent_terminal_with_nonzero_exit_classifies_stderr(kit, bridge_h, stdout):
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=3, stderr=Q_STDERR))
    assert result.status == "uncertain"
    assert _error(result).startswith("ag exited 3: error: Individual quota reached.")
    assert _provider_limit(_error(result)) == QUOTA
    assert result.detail["provider_limit"] == QUOTA
    assert _record_ag_limit(bridge_h, result) == "quota:ag:G-7D"


@pytest.mark.parametrize("exit_code,stderr", [(0, ""), (3, "Resets in 1h\n")])
def test_17b_quota_in_a_terminal_error_is_classified_from_the_terminal_only(kit, bridge_h, tree_exited, exit_code, stderr):
    # #1226: the limit ended the turn after a tool step: settled as incomplete with the limit class, never not_executed
    result = _cycle(bridge_h, kit.replay(QUOTA_AFTER_TOOL, exit_code=exit_code, stderr=stderr))
    assert result.status == "incomplete"
    assert result.detail["message"] == "\n".join(["Individual quota reached (Resets in 20h9m47s)", QUOTA_LINE,
                                                  f"ag stream result ERROR (exit {exit_code})"])
    assert (result.detail["refusal_reason"], result.detail["reset_time"]) == ("quota_exhausted", "20h9m47s")
    assert _provider_limit(result.detail["message"]) == QUOTA


# #1226: shape of the 2026-12-19 ag.opus turn (agy logs cli-20261219_143710/143742): tool steps ran, then agy ended the
# turn with "5-hour third-party usage limit reached" and exit 3. Identifiers, paths and token counts are scrubbed; the
# recorded terminal carries no error string, so the limit comes from the first stderr line.
QUOTA_STOP = FIXTURE.with_name("agy-stream-quota-after-tools-v1.ndjson").read_text(encoding="utf-8")
LIMIT_3P_5H = ("5-hour third-party usage limit reached. Switch to Gemini models or wait for your limit to reset. "
               "Resets in 2h53m9s.")
STDERR_3P_5H = (f"error: {LIMIT_3P_5H}\n"
                f'AGY_ERROR: {{"short_error":"RESOURCE_EXHAUSTED (code 429): {LIMIT_3P_5H}"}}\n')


@pytest.fixture
def tree_exited(monkeypatch):
    """#1226: the harness runs no containment job, so no process proves its tree gone; a real ask's job does."""
    from dataclasses import replace
    wait = process.BoundedProcess.wait
    monkeypatch.setattr(process.BoundedProcess, "wait", lambda self, **kw: replace(wait(self, **kw), tree_exited=True))


def _acked(bridge_h, result) -> int:
    return sql(bridge_h, "SELECT acked FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,))[0][0]


def _record_ag_limit(bridge_h, result):
    from dataclasses import asdict
    from peerhub.extensions.quota_refusal import record_refusal
    return record_refusal(bridge_h.db_path, "ag", ["G-5H", "G-7D", "3P-5H"], asdict(result), now=1000)


@pytest.mark.parametrize("terminal_error", [False, True], ids=["stderr_only", "terminal_error"])
def test_17j_a_limit_after_tool_steps_settles_incomplete_with_the_limit_class(kit, bridge_h, tree_exited, terminal_error):
    assert [step["step_type"] for step in parse_ag_stream_json(QUOTA_STOP)["steps"]].count("tool") == 3
    stdout = QUOTA_STOP
    if terminal_error:
        events = [json.loads(line) for line in QUOTA_STOP.splitlines()]
        events[-1]["result"]["error"] = LIMIT_3P_5H
        stdout = _nd(events)
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=3, stderr=STDERR_3P_5H))
    assert (result.status, result.certainty) == ("incomplete", "STARTED")
    assert (result.detail["reason"], result.detail["refusal_reason"]) == ("incomplete", "usage_limit")
    assert (result.detail["reset_time"], result.detail["resets_at"]) == ("2h53m9s", "2h53m9s")
    assert result.detail["message"].splitlines()[0] == "usage limit reached (Resets in 2h53m9s)"
    assert result.detail["partial_response"] is None  # agy gives no reply on a non-success terminal: withheld
    assert "termination_confirmed" in result.detail and result.detail["worker_exit"]["exit_code"] == 3
    assert _acked(bridge_h, result) == 1  # settled: the stream is not blocked
    stored = json.loads(sql(bridge_h, "SELECT result_json FROM bridge_deliveries WHERE delivery_id=?",
                            (result.delivery_id,))[0][0])
    assert stored["response"] is None and stored["error"]["code"] == "incomplete"
    assert CID not in json.dumps(stored) and "ag-vendor-session-sentinel" not in json.dumps(stored)
    assert bridge_h.delivery_cycle("b", "s", kit.replay(stdout, exit_code=3, stderr=STDERR_3P_5H)).status == "idle"
    assert kit.launches == 1


@pytest.mark.parametrize("pools,expected", [(["3P-7D", "3P-5H"], "quota:ag:3P-5H"),
                                            (["G-5H", "G-7D", "3P-5H", "3P-7D"], "quota:ag:3P-5H"),
                                            (["G-7D", "G-5H"], "quota:ag:G-5H")],
                         ids=["opus_pools", "mixed_pools_third_party_marker", "gemini_pools"])
def test_17k_a_limit_after_tool_steps_records_the_provider_refusal_for_the_profile_pool(kit, bridge_h, tmp_path, tree_exited,
                                                                                        pools, expected):
    from dataclasses import asdict
    from peerhub.extensions.quota_refusal import REFUSAL_SOURCE, record_refusal
    result = _cycle(bridge_h, kit.replay(QUOTA_STOP, exit_code=3, stderr=STDERR_3P_5H))
    db = tmp_path / "pools.db"
    assert record_refusal(db, "ag", pools, {**asdict(result), "requested_record_id": result.record_id},
                          now=1000.0) == expected
    with closing(sqlite3.connect(db)) as conn:
        source, payload = conn.execute("SELECT source,payload_json FROM observations WHERE resource_pool_ref=?",
                                       (expected,)).fetchone()
    assert source == REFUSAL_SOURCE and json.loads(payload)["remaining_fraction"] == 0
    assert json.loads(payload)["resets_at"] == 1000 + 2 * 3600 + 53 * 60 + 9


@pytest.mark.parametrize("case", ["unfinished_tool", "unknown_step", "truncated", "no_limit", "gap", "limit_on_a_later_line",
                                  "session_mismatch"])
def test_17l_a_limit_after_tool_steps_without_full_proof_stays_uncertain(kit, bridge_h, tree_exited, monkeypatch, case):
    # The replay uses no additional writable directory.
    launch_options = cli_runtime.enabled_launch_options
    monkeypatch.setattr(cli_runtime, "enabled_launch_options", lambda peer, root: launch_options(peer, root) - {"add_dir"})
    events = [json.loads(line) for line in QUOTA_STOP.splitlines()]
    kw: dict = {}
    stderr = STDERR_3P_5H
    if case == "unfinished_tool":
        events.insert(-1, _quota_step(7, "tool", "ACTIVE"))
    elif case == "unknown_step":
        events.insert(-1, _quota_step(7, "error_message"))
    elif case == "truncated":
        kw["max_bytes"] = 512
    elif case == "no_limit":
        stderr = "error: transport closed\n"
    elif case == "gap":
        del events[5]  # step 3 goes missing: a gap after the first tool step
    elif case == "limit_on_a_later_line":  # a later line of the error could carry tool text (#1226 review)
        events[-1]["result"]["error"] = "tool failed\n" + LIMIT_3P_5H
        stderr = "error: tool failed\n" + STDERR_3P_5H
    elif case == "session_mismatch":
        events[-1]["result"]["conversation_id"] = "another-conversation-sentinel"
    result = _cycle(bridge_h, kit.replay(_nd(events), exit_code=3, stderr=stderr, **kw))
    assert result.status == "uncertain"
    assert _acked(bridge_h, result) == 0
    if case in ("no_limit", "limit_on_a_later_line"):
        assert result.detail.get("provider_limit") is None
        assert _record_ag_limit(bridge_h, result) is None
    else:
        assert result.detail["provider_limit"] == {"reason": "usage_limit", "reset_time": "2h53m9s", "third_party": True}
        assert _record_ag_limit(bridge_h, result) == "quota:ag:3P-5H"


def test_a_quoted_limit_in_the_terminal_error_after_tools_is_ignored():
    events = [json.loads(line) for line in QUOTA_STOP.splitlines()]
    events[-1]["result"]["error"] = "tool failed\n" + LIMIT_3P_5H
    result = process.ProcessResult(pid=1, returncode=3, stdout=_nd(events).encode(), stderr=b"error: tool failed",
                                   timed_out=False, output_exceeded=False, duration_s=0)
    assert ag.exit_limit_evidence(result, ag.Sanitizer(), stream=True) == {"provider_limit": None}


def test_17m_a_limit_after_tool_steps_needs_the_whole_tree_to_have_exited():
    from types import SimpleNamespace
    from peerhub.extensions.adapters.ag import quota_stop_after_work
    from peerhub.extensions.adapters.sanitize import Sanitizer
    res = SimpleNamespace(stdout=QUOTA_STOP.encode(), stderr=STDERR_3P_5H.encode(), stdout_truncated=False,
                          stdin_state="complete", returncode=3, tree_exited=True)
    assert quota_stop_after_work(res, Sanitizer())["refusal_reason"] == "usage_limit"
    res.tree_exited = False  # a background child may still change the workspace
    assert quota_stop_after_work(res, Sanitizer()) is None


@pytest.mark.parametrize("steps", [[], [_quota_step(1, "user_input"), _quota_step(2, "agent_response")]], ids=["no_steps", "no_tool_step"])
def test_17d_quota_before_any_tool_step_is_not_executed_and_acked(kit, bridge_h, steps):
    # #503: a validated stream with no tool step proves that no tool ran; settle like a cx or cc refusal.
    stdout = _nd([_events()[0], *steps, _terminal("ERROR", error=QUOTA_LINE)])
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=3, stderr=Q_STDERR))
    assert result.status == "not_executed"
    assert (result.detail["reason"], result.detail["reset_time"]) == ("quota_exhausted", "20h9m47s")
    assert sql(bridge_h, "SELECT acked FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,))[0][0] == 1
    assert bridge_h.delivery_cycle("b", "s", kit.replay(stdout, exit_code=3, stderr=Q_STDERR)).status == "idle"
    assert kit.launches == 1


def test_17e_quota_while_a_tool_step_is_unfinished_stays_uncertain(kit, bridge_h):
    stdout = _nd([_events()[0], _quota_step(1, "tool", "ACTIVE"), _terminal("ERROR", error=QUOTA_LINE)])
    assert terminal_result(stdout.encode())["validation"]["reason"] == "step_unfinished"  # the tool step is read
    assert _cycle(bridge_h, kit.replay(stdout, exit_code=3, stderr=Q_STDERR)).status == "uncertain"


def test_17f_a_finished_tool_step_is_read_as_a_tool():
    stdout = QUOTA_AFTER_TOOL.encode()
    assert terminal_result(stdout)["validation"] is None
    assert [step["step_type"] for step in parse_ag_stream_json(stdout.decode())["steps"]] == ["tool"]


@pytest.mark.parametrize("case", ["gap_between_steps", "quota_only_in_response"])
def test_17g_unproven_quota_refusals_stay_uncertain(kit, bridge_h, case):
    # #503 review: a gap between streamed steps could hide a tool (or an unfinished step, #1226); model text is never
    # refusal evidence.
    if case == "gap_between_steps":
        stdout = _nd([_events()[0], _quota_step(0, "user_input"), _quota_step(2, "checkpoint"),
                      _terminal("ERROR", error=QUOTA_LINE)])
    else:
        stdout = _nd([_events()[0], _terminal("ERROR", error="unrelated failure", response=QUOTA_LINE)])
    assert _cycle(bridge_h, kit.replay(stdout, exit_code=3)).status == "uncertain"


@pytest.mark.parametrize("fields", [
    {"error": "unrelated failure", QUOTA_LINE: True},
    {"error": "unrelated failure", "detail": {"message": QUOTA_LINE}},
    {"error": "unrelated failure", "response": QUOTA_LINE},
    {"error": {"message": QUOTA_LINE}},
], ids=["metadata-key", "nested-detail", "response", "non-string-error"])
def test_quota_metadata_cannot_ack_delivery(kit, bridge_h, fields):
    stdout = _nd([_events()[0], _quota_step(1, "user_input"), _terminal("ERROR", **fields)])
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=3))
    assert result.status == "uncertain"
    assert result.detail.get("reason") != "quota_exhausted"
    assert _provider_limit(_error(result)) is None
    assert sql(bridge_h, "SELECT acked FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,)) == [(0,)]


def test_error_message_step_requires_no_work_proof(kit, bridge_h):
    # Synthetic step shape. The recorded event's fields have yet to be verified.
    terminal = _terminal("ERROR", error="Third-party quota reached. Resets in 1h4m55s.")
    terminal["result"]["usage"] = {key: 0 for key in _events()[-1]["result"]["usage"]}
    stdout = _nd([_events()[0], _quota_step(1, "user_input"), _quota_step(2, "error_message"), terminal])
    assert terminal_result(stdout.encode())["validation"]["reason"] == "unknown_step_type"
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=3))
    assert result.status == "uncertain"
    assert _error(result).splitlines()[0] == "Individual quota reached (Resets in 1h4m55s)"
    assert sql(bridge_h, "SELECT acked FROM bridge_deliveries WHERE delivery_id=?", (result.delivery_id,)) == [(0,)]


@pytest.mark.parametrize(("phrase", "recorded"), [
    ("2026-11-15T00:00Z/PRIVATE_SENTINEL", None), ("2026-11-15T00:00Z/" + "PRIVATE-SENTINEL" * 3, None),
    ("2026-11-15T00:00Z", "2026-11-15T00:00Z"),
])
def test_17h_only_a_well_formed_reset_phrase_is_recorded(kit, bridge_h, phrase, recorded):
    line = f"Individual quota reached. Resets at {phrase}"
    result = _cycle(bridge_h, kit.replay(_nd([_events()[0], _terminal("ERROR", error=line)]), exit_code=3))
    assert (result.status, result.detail["reason"], result.detail.get("reset_time")) == ("not_executed", "quota_exhausted", recorded)


def test_17i_far_apart_step_indices_are_a_gap_without_a_large_allocation():
    from types import SimpleNamespace
    from peerhub.extensions.adapters.ag import quota_refusal_before_work
    from peerhub.extensions.adapters.sanitize import Sanitizer
    stdout = _nd([_events()[0], _quota_step(0, "user_input"), _quota_step(10**18, "checkpoint"),
                  _terminal("ERROR", error=QUOTA_LINE)]).encode()
    assert quota_refusal_before_work(SimpleNamespace(stdout=stdout, stdout_truncated=False), Sanitizer()) is None


@pytest.mark.parametrize("exit_code", [1, 3])
def test_17c_success_with_nonzero_exit_never_claims_quota(kit, bridge_h, exit_code):
    result = _cycle(bridge_h, kit.replay(RECORDED, exit_code=exit_code, stderr=Q_STDERR))
    assert (result.status, _error(result)) == ("uncertain", f"ag stream SUCCESS but exited {exit_code}; stderr: {_flat_q()}")
    assert _provider_limit(_error(result)) is None


def _over_one_mib() -> str:
    init = _events()[0]
    steps = [{"event": "step_update", "step_update": {"conversation_id": CID, "step_index": i, "state": "DONE",
                                                      "step_type": "agent_response", "text_delta": "z" * 230_000}} for i in range(5)]
    return _nd([init, *steps, _terminal("SUCCESS", response="ok")])


@pytest.mark.parametrize("stdout,max_bytes", [(RECORDED, 512), (_over_one_mib(), 1_048_576)], ids=["recorded", "over_1mib"])
def test_18a_truncated_capture_is_uncertain(kit, bridge_h, stdout, max_bytes):
    result = _cycle(bridge_h, kit.replay(stdout, max_bytes=max_bytes))
    assert (result.status, _error(result)) == ("uncertain", "ag stream incomplete (stdout_truncated) (exit 0); stderr: ")


def test_18b_truncated_stdout_with_quota_stderr_never_claims_quota():
    payload = encode_user_line("prompt")
    result = ProcessResult(
        pid=1, returncode=3, stdout=_nd(_events()[:1]).encode("utf-8"), stderr=Q_STDERR.encode("utf-8"),
        timed_out=False, output_exceeded=True, duration_s=0.0, output_truncated=True, stdout_truncated=True,
        stdin_state="complete", stdin_bytes_written=len(payload),
    )
    with pytest.raises(RuntimeTargetError) as failure:
        ag.stream_stdout(result, Sanitizer(), len(payload))
    error = str(failure.value)
    assert error == f"ag stream incomplete (stdout_truncated) (exit 3); stderr: {_flat_q()}"
    assert _provider_limit(error) is None


def _fixed(obj: dict, width: int) -> str:
    obj = {**obj, "pad": ""}
    obj["pad"] = "p" * (width - 1 - len(json.dumps(obj, separators=(",", ":"))))
    line = json.dumps(obj, separators=(",", ":")) + "\n"
    assert len(line) == width
    return line


SPLICE_WIDTH, SPLICE_KEEP = 400, 100  # max_bytes = 2 * keep * width = 80_000 splices the capture on line boundaries


def _spliced_lines() -> list[str]:
    lines = [_fixed(_events()[0], SPLICE_WIDTH)]
    lines += [_fixed({"event": "step_update", "step_update": {"conversation_id": CID, "step_index": i, "state": "DONE",
                                                              "step_type": "tool"}}, SPLICE_WIDTH) for i in range(600)]
    lines.append(_fixed(_terminal("ERROR", error=QUOTA_LINE), SPLICE_WIDTH))
    return lines


def test_18c_a_spliced_capture_that_validates_is_still_truncated(kit, bridge_h):
    width, keep = SPLICE_WIDTH, SPLICE_KEEP
    lines = _spliced_lines()
    spliced = "".join(lines[:keep] + lines[-keep:])
    assert parse_ag_stream_json(spliced)["complete"] is True
    assert terminal_quota(lines[-1]) is not None  # without row 4 this splice would claim quota
    result = _cycle(bridge_h, kit.replay("".join(lines), exit_code=3, stderr=Q_STDERR, max_bytes=2 * keep * width))
    assert result.status == "uncertain"
    assert _error(result).startswith("ag stream incomplete (stdout_truncated) (exit 3); stderr: ")
    assert _provider_limit(_error(result)) is None


def _success_quoting_quota() -> str:
    events = _events()
    events[-1]["result"]["response"] = QUOTA_LINE
    return _nd(events)


def _quota_in_step_only() -> str:
    events = _events()
    events[1]["step_update"]["text_delta"] = QUOTA_LINE
    events[2]["step_update"]["text_delta"] = QUOTA_LINE
    events[-1]["result"]["status"] = "ERROR"
    return _nd(events)


NEGATIVES = {
    "a_success_quotes_quota": (_success_quoting_quota(), 0, Q_STDERR, None),
    "b_error_without_quota": (_with_status("ERROR"), 0, "", "ag stream result ERROR (exit 0); stderr: "),
    # c (quota only in a step) and d (ERROR without a quota, limit on stderr) are not_executed since 2026-12-02: the first
    # stderr line states the limit and no tool step ran (test_recorded_error_classes.py).
    "e_event_after_result": (_nd([*_events(), _events()[3]]), 3, Q_STDERR,
                             f"ag stream invalid (event_after_result) (exit 3); stderr: {_flat_q()}"),
    "g_cut_mid_json": (_nd(_events()[:1]) + '{"event":"step_update","step_up\n', 3, Q_STDERR,
                       f"ag stream invalid (malformed_json) (exit 3); stderr: {_flat_q()}"),
    "h_invalid_usage": (_nd([_events()[0], _terminal("ERROR", error=QUOTA_LINE, usage={"input_tokens": -1})]), 3, Q_STDERR,
                        f"ag stream invalid (invalid_usage) (exit 3); stderr: {_flat_q()}"),
}


@pytest.mark.parametrize("name", list(NEGATIVES))
def test_19_s3_negatives_never_set_provider_limit(kit, bridge_h, name):
    stdout, exit_code, stderr, message = NEGATIVES[name]
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=exit_code, stderr=stderr))
    if message is None:
        assert result.status == "delivered"
    else:
        assert (result.status, _error(result)) == ("uncertain", message)
        assert _provider_limit(_error(result)) is None
    assert kit.launches == 1


STEP_UNFINISHED_QUOTA_ERROR = _nd([_events()[0], _active_step(), _terminal("ERROR", error=QUOTA_LINE)])


def test_19f_an_unfinished_step_never_hides_a_quota_terminal(kit, bridge_h):
    # Decision D2 (#369) replaces v4's "invalid (step_unfinished)": steps never change the decision, so case (i) applies.
    result = _cycle(bridge_h, kit.replay(STEP_UNFINISHED_QUOTA_ERROR, exit_code=3, stderr=Q_STDERR))
    assert result.status == "uncertain"
    assert _error(result) == "\n".join(["Individual quota reached (Resets in 20h9m47s)", QUOTA_LINE,
                                        "ag stream result ERROR (exit 3)"])
    assert _provider_limit(_error(result)) == QUOTA
    assert kit.launches == 1


# ---- 20: no relaunch

def _replayed(stdout, exit_code=0, stderr="", **kw):
    return lambda kit, monkeypatch: kit.replay(stdout, exit_code=exit_code, stderr=stderr, **kw)


def _short_write_scenario(kit, monkeypatch):
    monkeypatch.setattr(process, "_write_some", _short_writer(0))
    return kit.replay(RECORDED)


def _missing_response() -> str:
    events = _events()
    del events[-1]["result"]["response"]
    return _nd(events)


SCENARIOS = {
    "11_short_write": _short_write_scenario,
    "12_missing_result": _replayed(_nd(_events()[:1])),
    "13_interrupted": _replayed(_with_status("INTERRUPTED")),
    "15_deadline": lambda kit, monkeypatch: kit.target("hang", timeout_s=15.0),  # hang runs to its deadline; 15 s outlasts loaded start-up (#1237)
    "17b_terminal_quota": _replayed(QUOTA_AFTER_TOOL, 3, Q_STDERR),
    "17c_success_exit_1": _replayed(RECORDED, 1, Q_STDERR),
    "18a_recorded": _replayed(RECORDED, max_bytes=512),
    "18a_over_1mib": _replayed(_over_one_mib(), max_bytes=1_048_576),
    "18b_truncated": _replayed(SYNTHETIC_QUOTA_ERROR, 3, Q_STDERR, max_bytes=128),
    "18c_spliced": _replayed("".join(_spliced_lines()), 3, Q_STDERR, max_bytes=80_000),
    **{f"19{name[0]}": _replayed(stdout, exit_code, stderr) for name, (stdout, exit_code, stderr, _m) in NEGATIVES.items()},
    "19f": _replayed(STEP_UNFINISHED_QUOTA_ERROR, 3, Q_STDERR),
    "22_missing_response": _replayed(_missing_response()),
}


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_20_no_relaunch_after_one_launch(kit, bridge_h, monkeypatch, tmp_path, name):
    target = SCENARIOS[name](kit, monkeypatch)
    first = _cycle(bridge_h, target)
    assert first.status in ("uncertain", "delivered", "incomplete")  # incomplete: a limit after a tool step (#1226)
    assert kit.launches == 1
    assert bridge_h.delivery_cycle("b", "s", target).status in ("blocked_uncertain", "idle")
    assert kit.launches == 1
    db = tmp_path / "askdb" / "peerhub.db"
    once = ask(db, "ag", "relaunch probe", stream_id="r", request_id="r1", runtime=target, writable=True)
    assert once["status"] in ("uncertain", "delivered", "incomplete"), once
    assert kit.launches == 2, once
    ask(db, "ag", "relaunch probe", stream_id="r", request_id="r1", runtime=target, writable=True)
    assert kit.launches == 2


# ---- 22: SUCCESS response shape

@pytest.mark.parametrize("value", ["missing", None, 42, ["a"]], ids=["missing", "null", "int", "list"])
def test_22_success_without_string_response_is_uncertain(kit, bridge_h, value):
    # Decision D1 (#369, test h): a non-string SUCCESS response is an invalid terminal field (row 5), not v4's row 11.
    events = _events()
    if value == "missing":
        del events[-1]["result"]["response"]
    else:
        events[-1]["result"]["response"] = value
    result = _cycle(bridge_h, kit.replay(_nd(events)))
    assert (result.status, _error(result)) == ("uncertain", "ag stream invalid (invalid_response) (exit 0); stderr: ")
    assert terminal_result(_nd(events).encode())["observation"] == "invalid"


def test_22_empty_string_response_is_passed_on(kit):
    events = _events()
    events[-1]["result"]["response"] = ""
    kind, payload = _drain(kit.replay(_nd(events)), "please answer")[-1]
    assert kind == "terminal"
    assert payload["response"] == "" and payload["empty_response"] is True


# ---- 23: classifier boundaries

def _result_line(error: str) -> str:
    return json.dumps(_terminal("ERROR", error=error))


def _nested(depth: int) -> object:
    node: object = QUOTA_LINE
    for _ in range(depth):
        node = {"inner": node}
    return node


@pytest.mark.parametrize("detail", [
    [f"filler {i}" for i in range(199)] + [QUOTA_LINE],
    _nested(40),
    {"pad": "x" * 10_000, "message": QUOTA_LINE},
    "first line of the failure\n" + QUOTA_LINE,
    ["context", [QUOTA_LINE]],
], ids=["200th-string", "depth-40", "after-10k", "second-line", "in-list"])
def test_23a_e_quota_in_terminal_detail_is_ignored(detail):
    assert terminal_quota(json.dumps(_terminal("ERROR", detail=detail))) is None


def test_terminal_quota_requires_direct_error_string():
    for fields in ({}, {"error": None}, {"error": False}, {"error": ""}, {"error": [QUOTA_LINE]},
                   {"detail": {"pad": "x" * 10_000, "message": QUOTA_LINE}}):
        terminal = _terminal("ERROR", **fields)
        stdout = _nd([_events()[0], _quota_step(1, "user_input"), terminal])
        assert ag.quota_refusal_before_work(_probe_result(stdout.encode(), returncode=3), Sanitizer()) is None
        assert terminal_quota(json.dumps(terminal)) is None
    assert terminal_quota(json.dumps(_terminal("SUCCESS", error=QUOTA_LINE))) is None

    match = terminal_quota(_result_line("unrelated context, Resets in 2h\n" + QUOTA_LINE + "\n" +
                                       "Third-party quota reached. Resets in 3h."))
    assert match is not None
    assert (match.reason, match.reset_time, match.reset_phrase, match.line) == (
        "quota_exhausted", "20h9m47s", "Resets in 20h9m47s", QUOTA_LINE)


def _quota_error(line: str) -> str:
    match = terminal_quota(_result_line(line))
    assert match is not None
    return ag._ag_quota_error(match, "ERROR", 0, Sanitizer())


def test_23f_long_line_keeps_the_reset_in_the_summary_within_the_bound():
    error = _quota_error("Individual quota reached. " + "x" * 400 + " Resets in 20h9m47s.")
    line1, line2, line3 = error.split("\n")
    assert line1 == "Individual quota reached (Resets in 20h9m47s)"
    assert line2.endswith("...[truncated]") and "20h9m47s" not in line2
    assert len(line1) + 1 + len(line2) <= EXCERPT_CHARS
    assert line3 == "ag stream result ERROR (exit 0)"
    assert _provider_limit(error) == QUOTA


def test_23g_usage_limit_long_line():
    error = _quota_error("You've hit your usage limit." + "x" * 400 + " Try again at 5:00 PM.")
    line1, line2, _line3 = error.split("\n")
    assert line1 == "usage limit reached (Try again at 5:00 PM)"
    assert len(line1) + 1 + len(line2) <= EXCERPT_CHARS
    assert _provider_limit(error) == {"reason": "usage_limit", "reset_time": "5:00 PM"}


def test_23h_a_cut_that_creates_a_higher_priority_reset_drops_line_2():
    iso = "2026-11-15T08:00:00Z"
    line1 = f"Individual quota reached (resets at {iso})"
    limit = EXCERPT_CHARS - len(line1) - 1 - 14
    head = "Individual quota reached. "
    line = head + "x" * (limit - len(head) - len(" resets 5:30")) + " resets 5:300 later; " + "y" * 100 + f" resets at {iso}."
    assert line.index(iso) > EXCERPT_CHARS
    assert Sanitizer().clean(line, limit).endswith(" resets 5:30...[truncated]")
    assert common.extract_reset_time(line) == iso
    error = _quota_error(line)
    assert error.split("\n") == [line1, "ag stream result ERROR (exit 0)"]
    assert _provider_limit(error) == {"reason": "quota_exhausted", "reset_time": iso}


def test_23i_a_reset_phrase_over_100_characters_is_dropped():
    error = _quota_error("Individual quota reached. " + "x" * 400 + " resets at 2026-11-15T" + "0" * 100)
    assert error.split("\n")[0] == "Individual quota reached"
    assert _provider_limit(error) == {"reason": "quota_exhausted", "reset_time": None}


def test_23_delivery_with_exit_0_uses_the_bounded_summary(kit, bridge_h, tree_exited):
    line = "Individual quota reached. " + "x" * 400 + " Resets in 20h9m47s."
    result = _cycle(bridge_h, kit.replay(_nd([_events()[0], _quota_step(1, "tool"), _terminal("ERROR", error=line)])))
    assert result.status == "incomplete"  # #1226: a limit after a tool step
    assert result.detail["message"].split("\n")[0] == "Individual quota reached (Resets in 20h9m47s)"
    assert _provider_limit(result.detail["message"]) == QUOTA


@pytest.mark.parametrize("kind", ["cc", "cx"])
def test_cc_cx_stdin_bytes_argv_and_metadata_are_unchanged(kit, monkeypatch, kind):
    real_write = process._write_some
    written = bytearray()

    def write_some(stream, view):
        written.extend(view)
        return real_write(stream, view)

    monkeypatch.setattr(process, "_write_some", write_some)
    prompt = "-dash first\r\n" + UNICODE.replace("\x00", "") + "x" * 70_000
    env = {**kit.env(), "FAKE_KIND": kind}
    target = CliRuntimeTarget(kind, kit.ws, command=[PY, FAKE], env_extra=env, timeout_s=20)
    meta = target.execution_metadata()
    assert list(meta) == ["launch_options"]  # no ag transport keys for cc/cx
    assert _drain(target, prompt)[-1][1]["response"] == "OK"
    # #676: cc and cx prompts now lead with the read-only TOOLS line; the body bytes follow unchanged.
    delivered = f"TOOLS: {SPECS[kind].brief_tools_for(writable=False)}\n\n" + prompt
    assert bytes(written) == delivered.encode("utf-8")
    (launch,) = _lines(kit.launch_log)
    argv = launch["argv"]
    if kind == "cc":
        assert argv[0] == "--settings"
        assert Path(argv[1]).name == "settings.json"
        argv = argv[2:]
    assert argv == SPECS[kind].argv(None, None, delivered, False, None, options=set(meta["launch_options"]))
    assert kit.probes == []


def test_terminal_result_observations():
    assert terminal_result(b"")["observation"] == "absent"
    assert terminal_result(b" \n")["reason"] == "no_output"
    assert terminal_result(_nd(_events()[:1]).encode())["observation"] == "absent"
    assert terminal_result(b"\xff\xfe")["reason"] == "invalid_encoding"
    observed = terminal_result(RECORDED.encode())
    assert observed["observation"] == "complete" and observed["status"] == "SUCCESS"
    assert observed["response"] == "answer-fragment-sentinel" and observed["conversation_id"] == CID
    assert observed["terminal_line"] == RECORDED.splitlines()[-1]
    assert observed["validation"] is None
    assert terminal_result(_with_status("ERROR").encode())["response"] is None


# ---- decision D (#369): delivery from the framing and the terminal only; step events are telemetry

RESUMED = FIXTURE.with_name("agy-stream-json-resume-v1.ndjson").read_text(encoding="utf-8")


def _step(step_type, index: int, state: str = "DONE", cid: str = CID) -> dict:
    return {"event": "step_update", "step_update": {"conversation_id": cid, "step_index": index, "state": state,
                                                    "step_type": step_type}}


def _with_steps(*steps: dict, status: str = "SUCCESS") -> str:
    events = _events()
    events[-1]["result"]["status"] = status
    return _nd([*events[:-1], *steps, events[-1]])


def _evidence(bridge_h, kind: str) -> list[dict]:
    return [json.loads(row[0]) for row in sql(bridge_h, "SELECT detail FROM bridge_evidence WHERE kind=?", (kind,))]


def test_d_a_recorded_resume_is_delivered_with_the_session_cumulative_result_usage(kit, bridge_h):
    assert parse_ag_stream_json(RESUMED)["complete"] is True  # system_message is a known step type
    result_usage = json.loads(RESUMED.splitlines()[-1])["result"]["usage"]
    kind, payload = _drain(kit.replay(RESUMED), "resume please")[-1]
    assert kind == "terminal" and payload["response"].strip() == "answer-fragment-sentinel"
    assert payload["usage"] == {"input_tokens": 11311, "cached_input_tokens": 7001, "output_tokens": 24}
    telemetry = payload["provider_telemetry"]
    assert (telemetry["scope"], telemetry["source"], telemetry["reported"]) == ("session_cumulative", "ag.result.usage", result_usage)
    assert telemetry["coverage"]["state"] == "MEASURED"
    assert "ag_stream_validation" not in payload
    result = _cycle(bridge_h, kit.replay(RESUMED))
    assert result.status == "delivered"
    (terminal,) = _evidence(bridge_h, "terminal")
    assert (terminal["usage"], terminal["usage_scope"]) == (payload["usage"], "session_cumulative")
    assert "ag_stream_validation" not in terminal
    (telemetry,) = _evidence(bridge_h, "session_telemetry")
    assert (telemetry["usage"]["scope"], telemetry["usage"]["reported"]) == ("session_cumulative", result_usage)


def test_d_b_unknown_step_type_with_success_is_delivered_and_named_in_the_evidence(kit, bridge_h, tmp_path):
    stream = _with_steps(_step("future.step", 5))
    expected = {"reason": "unknown_step_type", "unknown_step_types": ["future_step"], "unknown_step_type_count": 1}
    kind, payload = _drain(kit.replay(stream), "please answer")[-1]
    assert kind == "terminal" and payload["response"] == "answer-fragment-sentinel"
    assert payload["ag_stream_validation"] == expected
    assert "usage" not in payload
    assert payload["provider_telemetry"] == unknown_usage("unknown_step_type")
    assert payload["vendor_session"] == {"id": CID, "source": "ag.conversation_id"}
    result = _cycle(bridge_h, kit.replay(stream))
    assert result.status == "delivered"
    (terminal,) = _evidence(bridge_h, "terminal")
    assert terminal["ag_stream_validation"] == expected and terminal.get("usage") is None
    (telemetry,) = _evidence(bridge_h, "session_telemetry")
    assert telemetry["usage"]["coverage"] == {"state": "UNKNOWN", "reason": "unknown_step_type"}
    assert bridge_h.bridge.delivery_details(result.delivery_id)["ag_stream_validation"] == expected
    db = tmp_path / "askdb" / "peerhub.db"
    first = ask(db, "ag", "unknown step", stream_id="r", request_id="r1", runtime=kit.replay(stream), writable=True)
    assert (first["status"], first["ag_stream_validation"]) == ("delivered", expected)
    again = ask(db, "ag", "unknown step", stream_id="r", request_id="r1", runtime=kit.replay(stream), writable=True)
    assert (again["status"], again["ag_stream_validation"]) == ("recovered_terminal", expected)
    assert kit.launches == 3


def test_d_c_unknown_type_names_are_bounded_deduplicated_and_sanitized():
    # a-b / a.b and x*60 / x*41 are distinct types that display alike: shown once, counted twice.
    names = ["alpha", "alpha", "a-b", "a.b", "Beta-Type", "x" * 60, "x" * 41, "émoji😀", "five", "six", "seven"]
    observed = terminal_result(_with_steps(*[_step(name, 5 + i) for i, name in enumerate(names)]).encode())
    assert (observed["observation"], observed["status"]) == ("complete", "SUCCESS")
    assert observed["validation"] == {"reason": "unknown_step_type",
                                      "unknown_step_types": ["alpha", "a_b", "_eta__ype", "x" * 40, "_moji_"],
                                      "unknown_step_type_count": 10}


def test_d_d_unknown_step_type_with_a_non_success_result_is_uncertain(kit, bridge_h):
    result = _cycle(bridge_h, kit.replay(_with_steps(_step("future_step", 5), status="ERROR")))
    assert (result.status, _error(result)) == ("uncertain", "ag stream result ERROR (exit 0); stderr: ")
    assert _provider_limit(_error(result)) is None
    assert kit.launches == 1


def _cid_mismatch_in_result() -> str:
    events = _events()
    events[-1]["result"]["conversation_id"] = "another-conversation"
    return _nd(events)


FRAMING = {
    "second_init_cid_mismatch": (_nd([_events()[0], {**_events()[0], "conversation_id": "another-conversation"},
                                      *_events()[1:]]), "session_mismatch"),
    "event_after_result": (_nd([*_events(), _step("tool", 9)]), "event_after_result"),
    "second_result": (_nd([*_events(), _events()[-1]]), "event_after_result"),
    "step_cid_mismatch": (_with_steps(_step("future_step", 5, cid="another-conversation")), "session_mismatch"),
    "result_cid_mismatch": (_cid_mismatch_in_result(), "session_mismatch"),
}


@pytest.mark.parametrize("name", list(FRAMING))
def test_d_e_a_framing_violation_is_invalid(kit, bridge_h, name):
    stdout, reason = FRAMING[name]
    result = _cycle(bridge_h, kit.replay(stdout))
    assert (result.status, _error(result)) == ("uncertain", f"ag stream invalid ({reason}) (exit 0); stderr: ")
    assert terminal_result(stdout.encode())["observation"] == "invalid"
    assert kit.launches == 1


def test_d_f_no_result_is_absent_even_after_an_unknown_step(kit, bridge_h):
    stdout = _nd([_events()[0], _step("future_step", 5)])
    assert terminal_result(stdout.encode())["observation"] == "absent"
    result = _cycle(bridge_h, kit.replay(stdout, exit_code=3, stderr=Q_STDERR))
    assert result.status == "uncertain"
    assert _error(result).startswith("ag exited 3: error: Individual quota reached.")
    assert _provider_limit(_error(result)) == QUOTA


def test_d_g_an_unfinished_known_step_with_success_is_delivered(kit, bridge_h):
    stream = _with_steps(_active_step())
    kind, payload = _drain(kit.replay(stream), "please answer")[-1]
    assert kind == "terminal" and payload["response"] == "answer-fragment-sentinel"
    assert payload["ag_stream_validation"] == {"reason": "step_unfinished", "unknown_step_types": [],
                                               "unknown_step_type_count": 0}
    assert payload["provider_telemetry"] == unknown_usage("step_unfinished") and "usage" not in payload
    assert _cycle(bridge_h, kit.replay(stream)).status == "delivered"


@pytest.mark.parametrize("extra", [{"event": "future_event", "payload": {"secret": "sentinel"}}],
                         ids=["unknown_event_type"])
def test_d_i_unknown_top_level_event_is_delivered_with_unknown_usage(kit, bridge_h, extra):
    # Decision D1 judges only the framing and the terminal; the validator's `unknown_event` is telemetry only (D3).
    stream = _with_steps(extra)
    expected = {"reason": "unknown_event", "unknown_step_types": [], "unknown_step_type_count": 0}
    kind, payload = _drain(kit.replay(stream), "please answer")[-1]
    assert kind == "terminal" and payload["response"] == "answer-fragment-sentinel"
    assert payload["ag_stream_validation"] == expected
    assert payload["provider_telemetry"] == unknown_usage("unknown_event") and "usage" not in payload
    result = _cycle(bridge_h, kit.replay(stream))
    assert result.status == "delivered"
    (terminal,) = _evidence(bridge_h, "terminal")
    assert terminal["ag_stream_validation"] == expected and terminal.get("usage") is None
    (telemetry,) = _evidence(bridge_h, "session_telemetry")
    assert telemetry["usage"]["coverage"] == {"state": "UNKNOWN", "reason": "unknown_event"}
    assert kit.launches == 2


# ---- #371: auto-denied tool actions on both transports (agy 1.5.9 capture)

DENIED = FIXTURE.with_name("agy-stream-json-denied-v1.ndjson").read_text(encoding="utf-8")
TRANSPORTS = pytest.mark.parametrize("stream", [False, True], ids=["argv", "stream"])


def _denied_events() -> list[dict]:
    return [json.loads(line) for line in DENIED.splitlines()]


def _command_denial_events(command: str) -> list[dict]:
    events = _denied_events()
    for event in events[3:5]:
        event["step_update"]["tool_info"]["parameters"]["CommandLine"] = command
    return events


@pytest.mark.parametrize(("state", "tool", "error", "reported", "expected"), [
    ("ERROR", "write_to_file", None, False, []),  # a deny notice in the reply alone never counts (any failure)
    ("ERROR", "write_to_file", None, True, ["write_file"]),  # agy's own denied_actions still count
    ("ERROR", "write_file", "configured", False, ["write_file"]),
    ("ERROR", "write_file", "native", False, ["write_file"]),  # the agy 1.5.x tool-step error text
    ("ERROR", "edit_file", "native", False, ["edit_file"]),  # edits are checked against the write_file rule
    ("ERROR", "run_command", "native", False, []),  # a write_file rule never names a command denial
    ("DONE", "write_to_file", None, False, []),
    ("ERROR", "view_file", None, False, []),
    ("ERROR", "write_to_file", "failed to open file", False, []),
    (None, "write_to_file", None, False, []),
    (None, "write_to_file", None, True, []),
])
def test_ag_stream_configured_denials_require_a_matching_tool_error(state, tool, error, reported, expected):
    notice = "Permission denied for `write_file(denied.txt)`. Matches user-configured deny rule."
    events = [{"event": "init", "conversation_id": CID, "init": {"permission_mode": "request-review"}}]
    if state:
        info = {"name": tool}
        if error is not None:
            native = ('permission check failed for write_file "D:\\\\w\\\\denied.txt": '
                      "Permission denied for write_file(D:\\w\\denied.txt). Matches user-configured deny rule.")
            info["error"] = {"type": "TOOL_ERROR",
                             "message": {"configured": notice, "native": native}.get(error, error)}
        step = _quota_step(1, "tool", state)
        step["step_update"].update(tool_name=tool, tool_info=info)
        events.append(step)
    terminal = _terminal("SUCCESS", duration_seconds=0.1, num_turns=1, usage={"input_tokens": 12},
                         response="" if error in ("configured", "native") else notice)
    if reported:
        terminal["result"]["denied_actions"] = [{"action": "write_file"}]
    stdout = _nd([*events, terminal]).encode()
    parsed = terminal_result(stdout)
    assert parsed["tool_step_denials"] == expected
    flat, _ = ag.stream_stdout(ProcessResult(1, 0, stdout, b"", False, False, 0.1, stdin_state="complete"), Sanitizer(), 1)
    assert ag.denied_action_names(flat) == (["write_file"] if reported else expected)


@pytest.mark.parametrize(("rule", "tool", "expected"), [
    ("unsandboxed", "run_command", ["command"]),  # agy 1.6.0 live (2026-12-18, #1199)
    ("command", "run_command", ["command"]),
    ("unsandboxed", "write_file", []),  # the command rule never names a write denial
])
def test_ag_stream_reads_the_agy_1_6_0_unsandboxed_configured_command_denial(rule, tool, expected):
    """agy 1.6.0 reports a configured command deny without `denied_actions`; only the step error names it."""
    native = (f'permission check failed for {rule} "rm peerhub-nothing.txt": '
              f"Permission denied for {rule}(rm peerhub-nothing.txt). Matches user-configured deny rule.")
    step = _quota_step(1, "tool", "ERROR")
    step["step_update"].update(tool_name=tool, tool_info={"name": tool, "error": {"type": "TOOL_ERROR", "message": native}})
    events = [{"event": "init", "conversation_id": CID, "init": {"permission_mode": "request-review"}}, step,
              _terminal("SUCCESS", duration_seconds=0.1, num_turns=1, usage={"input_tokens": 12}, response="")]
    assert terminal_result(_nd(events).encode())["tool_step_denials"] == expected


@pytest.mark.parametrize(("command", "writable", "reason"), [
    ("gh pr create", True, "outside the writable grant"),
    ("gh issue view 1", True, "user deny rule or unknown"),  # #676: gh read is granted
    ("gh issue view 1", False, "user deny rule or unknown"),
    ('rg -n "pre-pr|ci_local" .', True, "user deny rule or unknown"),
    ("  git diff --no-ext-diff --no-textconv HEAD  ", True, "user deny rule or unknown"),
    ("  rg -n pattern .  ", False, "user deny rule or unknown"),
    ("rg -n pattern", False, "outside the read-only grant"),  # #875: a pathless rg reads stdin
    ("python -I -B -m pytest --version", False, "user deny rule or unknown"),  # #676: pytest is granted read-only
    ("python -I -B -m pyright", False, "outside the read-only grant"),
    ("rg -n 'def_truncated_display' .", False, "user deny rule or unknown"),  # #807
    ("rg -n 'def truncated_display' 07_TOOLS", False, "outside the read-only grant"),  # #787: a path operand
    ("rg 'a ../x' .", False, "outside the read-only grant"),
    ("rg --pre=helper pattern", True, "outside the writable grant"),
])
def test_ag_stream_classifies_denied_command(command, writable, reason):
    observed = terminal_result(_nd(_command_denial_events(command)).encode(),
                               denial_sanitizer=Sanitizer(), writable=writable)
    assert observed["ag_command_denial"] == f"{command.strip()} ({reason})"


GUARD = "--no-ext-diff --no-textconv"
OPERANDS = " a" * 40  # `a` is both a relative path and a revision path


@pytest.mark.parametrize(("head", "tail"), [
    ("git log --format=short", " -- --date=iso"), (f"git show {GUARD} --format=short", " -- --date=iso"),
    ("git log --date=iso", " -- --pretty=short"), ("git status", " --bogus"), ("git ls-files", " --bogus"),
    (f"git diff {GUARD}", " --bogus"),
])
@pytest.mark.parametrize("writable", [False, True])
def test_ag_git_denial_settles_in_linear_time(head, tail, writable):
    """S5: the denial diagnostic matches a long denied Git command without exponential backtracking, and the same
    command without its denied tail stays granted."""
    patterns = ag._WRITABLE_COMMAND_PATTERNS if writable else ag._READ_ONLY_COMMAND_PATTERNS
    mode = "writable" if writable else "read-only"
    for command, reason in ((head + OPERANDS + tail, f"outside the {mode} grant"),
                            (head + OPERANDS + " -- docs", "user deny rule or unknown")):
        start = time.perf_counter()
        matched = any(pattern.fullmatch(command) for pattern in patterns)
        assert time.perf_counter() - start < 0.1, command
        assert matched is (reason == "user deny rule or unknown")
        start = time.perf_counter()
        observed = terminal_result(_nd(_command_denial_events(command)).encode(),
                                   denial_sanitizer=Sanitizer(), writable=writable)
        assert time.perf_counter() - start < 0.5, command
        assert observed["ag_command_denial"].endswith(f" ({reason})")


def test_ag_git_rule_diagnostic_copy_accepts_what_agy_accepts():
    """S5: the linear-time diagnostic copy of the Git rule accepts exactly what the rule sent to agy accepts."""
    plain = re.compile(ag._GIT_RULE.removeprefix("command(regex:")[:-1])
    atomic = re.compile(ag._git_rule(atomic=True).removeprefix("command(regex:")[:-1])
    commands = [f"git {verb}{args}" for verb in ("status", "ls-files", "log", f"diff {GUARD}", f"show {GUARD}")
                for args in ("", " -s", "  --stat  a", " a -- b", " -- --", " HEAD~1:docs/a.md", " -- --format=short",
                             " --format=short a", " --date=iso --pretty=raw -- a", " --pretty=raw a --date=iso -- b",
                             " --format=x --format=y", " con", " a/./", " -5 --oneline", " --bogus", " a b ", " --")]
    for command in commands:
        assert (plain.fullmatch(command) is None) is (atomic.fullmatch(command) is None), command


def test_ag_stream_names_denied_command_with_unknown_step_type():
    events = _command_denial_events("rg -n pattern .")
    events[2]["step_update"]["step_type"] = "future_step"
    observed = terminal_result(_nd(events).encode(), denial_sanitizer=Sanitizer())
    assert observed["validation"]["unknown_step_types"] == ["future_step"]
    assert observed["ag_command_denial"] == "rg -n pattern . (user deny rule or unknown)"


def test_ag_stream_redacts_and_bounds_denied_command():
    secret = "secret-value-" + "x" * 250
    events = _command_denial_events(f"rg {secret} -" + "n" * 250 + " .")
    observed = terminal_result(_nd(events).encode(), denial_sanitizer=Sanitizer([secret]), writable=True)
    command, reason = observed["ag_command_denial"].rsplit(" (", 1)
    assert reason == "user deny rule or unknown)"
    assert command.startswith("rg [REDACTED] ") and command.endswith("...[truncated]") and len(command) == 200
    events[4]["step_update"]["tool_info"]["error"]["message"] = "command exited 1"
    observed = terminal_result(_nd(events).encode(), denial_sanitizer=Sanitizer([secret]), writable=True)
    assert observed["ag_command_denial"] == "command text unavailable (user deny rule or unknown)"


def _stdout(events: list[dict], stream: bool) -> str:
    """The stream as captured, or the argv transport's one flat object with the same fields at the top level."""
    result = events[-1]["result"]
    return _nd(events) if stream else json.dumps({key: result[key] for key in ("response", "conversation_id", "denied_actions")
                                                  if key in result}) + "\n"


def _ask_ag(kit, tmp_path, monkeypatch, capsys, stdout: str, stream: bool, *args: str) -> tuple[int, dict]:
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, stdout, stream)
    code = main([*argv, "--writable", "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def _ag_cli_args(kit, tmp_path, monkeypatch, stdout: str, stream: bool) -> list[str]:
    env = kit.replay_env(stdout)
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the replay fake is not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    monkeypatch.setattr(ag, "require_writable_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, workspace, **kw: CliRuntimeTarget(
        kind, workspace, command=[PY, FAKE], env_extra=kit.env("replay", stream=stream, **env), **kw))
    return ["--db", str(tmp_path / "store" / "peerhub.db"), "ask", "ag", "Implement the change",
            "-w", str(kit.ws)]


@TRANSPORTS
def test_ag_empty_after_denial_continuation_reports_partial(kit, tmp_path, monkeypatch, capsys, stream):
    subprocess.run(["git", "init", "-q"], cwd=kit.ws, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=PeerHub", "-c", "user.email=test@example.invalid",
                    "commit", "--allow-empty", "-qm", "base"], cwd=kit.ws, check=True, capture_output=True)
    monkeypatch.setenv("FAKE_WRITE", str(kit.ws / "work.txt"))
    stdout = _stdout(_command_denial_events("gh pr create"), stream)
    code, out = _ask_ag(kit, tmp_path, monkeypatch, capsys, stdout, stream)
    replay_code, replay = _ask_ag(kit, tmp_path, monkeypatch, capsys, stdout, stream, "--request-id", out["request_id"])
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, stdout, stream)
    assert main([*argv, "--writable", "--receipt-only", "--request-id", out["request_id"]]) == 1
    receipt = json.loads(capsys.readouterr().out)["rows"][0]
    detail = ("gh pr create (outside the writable grant)" if stream
              else "command text unavailable (user deny rule or unknown)")
    assert receipt["ag_command_denial"] == detail
    assert kit.launches == 2
    assert replay["delivery_id"] == out["delivery_id"]
    assert out["workspace_changes"]["files"] == [{"path": "work.txt", "change": "added"}]
    assert replay["workspace_changes"] == {"status": "unavailable", "reason": "replay"}
    for exit_code, result in ((code, out), (replay_code, replay)):
        assert (result["status"], result["class"], result["certainty"], exit_code) == ("denied_partial", "denied_partial", "TERMINAL", 1)
        assert (result["response"], result["denied_actions"]) == ("", ["command"])
        assert (result["empty_response"], result["task_effects"]) == (True, "unverified")
        assert result["ag_transport"] == ("stream" if stream else "argv")
        assert result["error"]["code"] == "denied_partial"
        assert result["ag_command_denial"] == detail and detail in result["error"]["message"]
        guidance = result["guidance"]
        assert guidance["code"] == "ask_denied_empty"
        assert guidance["explain_cmd"] == "peerhub explain ask_denied_empty"
        step = guidance["recover"][0]
        assert "NEW_STREAM_ID" in step["argv"] and "--query-file" in step["argv"]
        for message in (step["purpose"], guidance["summary"]):
            assert "accept-edits mode does not approve shell commands" in message
            assert "agy allow rule" in message
            assert "edits may already have landed" in message.lower()
            assert "workspace_changes" in message and "scope_breach" in message
            assert "Read-only asks run in plan mode with search and Git display rules" in message
            assert "only if the brief grants WRITE" in message


def test_e_b_a_failed_tool_step_validates_and_keeps_measured_usage():
    checked = parse_ag_stream_json(DENIED)
    assert (checked["complete"], checked["reason"]) == (True, None)
    assert [step["step_index"] for step in checked["steps"]] == [0, 1, 2]
    observed = terminal_result(DENIED.encode())
    assert (observed["observation"], observed["status"], observed["response"]) == ("complete", "SUCCESS", "")
    assert observed["validation"] is None
    assert observed["usage"]["input_tokens"] == 9044


@pytest.mark.parametrize("stream", [True], ids=["stream"])  # writable argv is refused before spawn (#1048)
@pytest.mark.parametrize(("answer", "scratch_available"), [("", True), ("continued answer", True), ("", False)])
def test_ag_denial_continues_once_with_the_same_session_and_grant(monkeypatch, stream, answer, scratch_available):
    denied = _command_denial_events("gh issue view 1")
    continued = _denied_events()
    continued[-1]["result"].update(response=answer, denied_actions=[{"action": "read_file"}])
    outputs = iter([_stdout(denied, stream), _stdout(continued, stream)])
    launches = []
    lifecycle = []
    scratch_path = Path(__file__).parent / "scratch"
    deadline = time.monotonic() + 20

    def settings(*args, scratch, **kwargs):
        assert scratch == scratch_path
        lifecycle.append("settings")
        return Path("settings.json")

    def validate_scratch():
        lifecycle.append("verify")
        if not scratch_available:
            raise FileNotFoundError(scratch_path)

    def allocate_scratch(stack, *args):
        lifecycle.append("allocate")
        stack.callback(lifecycle.append, "cleanup")
        return SimpleNamespace(path=scratch_path, validate_for_reuse=validate_scratch,
                               track_worker=lambda job: lifecycle.append(job))

    monkeypatch.setattr(ag, "ask_settings_file", settings)
    transport = ag_transport.AgTransport("stream" if stream else "argv", "help", None)
    monkeypatch.setattr(CliRuntimeTarget, "_ag_transport_decision", lambda self: transport)

    def worker(argv, *, stdin, on_stdout, timeout_s, **kwargs):
        stdout = next(outputs).encode()
        prompt = json.loads(stdin)["message"]["content"] if stdin else argv[argv.index("-p") + 1]
        launches.append((argv, prompt, timeout_s))
        if on_stdout is not None:
            on_stdout(stdout)
        result = ProcessResult(123, 0, stdout, b"", False, False, 0.1,
                               stdin_state="complete" if stdin else "none", stdin_bytes_written=len(stdin or b""))
        return SimpleNamespace(pid=123, job_name=f"job-{len(launches)}", deadline=deadline, start=lambda **kwargs: None,
                               cancel_launch=lambda: None, release_launch=lambda: None, wait=lambda: result)

    monkeypatch.setattr(cli_runtime, "BoundedProcess", worker)
    monkeypatch.setattr(cli_runtime, "allocate_ask_scratch", allocate_scratch)
    target = CliRuntimeTarget("ag", Path(__file__).parent, command=["fake.exe"], timeout_s=20, writable=True)
    events = _drain(target, "original task")
    if not scratch_available:
        assert [event[0] for event in events] == ["started", "terminal"]
        assert lifecycle == ["allocate", "settings", "job-1", "verify", "cleanup"]
        assert events[-1][1]["denied_actions"] == ["command"]
        return
    assert [event[0] for event in events] == ["started", "started", "terminal"]
    assert lifecycle == ["allocate", "settings", "job-1", "verify", "job-2", "cleanup"]
    (initial, initial_prompt, _), (resumed, prompt, remaining) = launches
    assert "--conversation" not in initial
    assert resumed[resumed.index("--conversation") + 1] == denied[-1]["result"]["conversation_id"]
    for flag in ("--mode", "--settings"):
        assert resumed[resumed.index(flag) + 1] == initial[initial.index(flag) + 1]
    assert 0 < remaining < 20
    scratch_prefix = f"TOOLS: Writable scratch directory: {scratch_path}."
    for sent in (initial_prompt, prompt):  # #1304: the first and the follow-up turn both name the two folders
        delivery, _, brief = sent.partition("\n\n")
        assert delivery.startswith("Files the brief asks for ") and str(scratch_path) in delivery
        assert brief.startswith(scratch_prefix)
    assert initial_prompt.endswith("original task") and not prompt.endswith("original task")
    assert "Approval is unavailable" in prompt and "python -I -B -m pytest" in prompt and "git status" in prompt
    assert ("gh issue view 1" if stream else ag.COMMAND_DENIAL_UNKNOWN) in prompt
    payload = events[-1][1]
    assert (payload["response"], payload["denied_actions"]) == (answer, ["command", "read_file"])
    receipt = {**payload, "status": "delivered", "certainty": "TERMINAL"}
    ask_module._mark_empty_denial(receipt, "ag", "ag")
    assert _outcome_facts(receipt, None) == {"class": "ok" if answer else "denied_partial"}
    if not answer:
        assert receipt["workspace_changes"] == {"status": "unavailable"}


@pytest.mark.parametrize("output", ["json", "text"])
@TRANSPORTS
def test_ag_nonempty_denied_action_receipt(kit, tmp_path, monkeypatch, capsys, stream, output):
    events = _denied_events()
    events[-1]["result"].update(response="done", denied_actions=[{"action": "command"}])
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, _stdout(events, stream), stream)
    argv += ["--writable", "--request-id", "r1"]
    argv.append("--json" if output == "json" else "--verbose")
    for status in ("delivered", "recovered_terminal"):
        assert main(argv) == 0
        captured = capsys.readouterr()
        if output == "json":
            out = json.loads(captured.out)
            assert (out["status"], out["response"], out["denied_actions"]) == (status, "done", ["command"])
            assert "empty_response" not in out
        else:
            assert "done" in captured.out.splitlines()
            assert [line for line in captured.err.splitlines() if "denied" in line] == ["denied: command"]
    assert kit.launches == 1
    (launch,) = _lines(kit.launch_log)
    assert launch["argv"][launch["argv"].index("--mode") + 1] == "accept-edits"


def _read_only_ws(kit) -> None:
    """Set up a Git workspace for read-only stream tests."""
    subprocess.run(["git", "init", "-q", "--template="], cwd=kit.ws, check=True, capture_output=True)


@READ_ONLY_HOST
def test_ag_read_only_first_turn_edit_blocks_continuation(kit, tmp_path, monkeypatch, capsys):
    _read_only_ws(kit)
    monkeypatch.setenv("FAKE_WRITE", str(kit.ws / "work.txt"))
    stdout = _stdout(_command_denial_events("gh issue view 1"), True)
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, stdout, True)

    assert main([*argv, "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert kit.launches == 1
    assert (result["status"], result["response"]) == ("workspace_changed", None)
    assert result["workspace_changes"]["files"] == [{"path": "work.txt", "change": "added"}]


@TRANSPORTS
def test_ag_read_only_implement_stays_in_plan_mode(kit, tmp_path, monkeypatch, capsys, stream):
    events = _denied_events()
    events[-1]["result"].update(response="I can't edit", denied_actions=[])
    _read_only_ws(kit)
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, _stdout(events, stream), stream)
    argv += ["--class", "implement", "--json", "--stream", "work"]
    for request, status in (("r1", "delivered"), ("r1", "recovered_terminal"), ("r2", "delivered")):
        assert main([*argv, "--request-id", request]) == 0
        result = json.loads(capsys.readouterr().out)
        assert (result["status"], result["response"]) == (status, "I can't edit")
        if request == "r2":
            assert result["effective_mode"] == "resumed"
    assert kit.launches == 2
    for launch in _lines(kit.launch_log):
        args = launch["argv"]
        assert args[args.index("--mode") + 1] == "plan"
        assert "--dangerously-skip-permissions" not in args


@TRANSPORTS
def test_ag_unknown_denied_action_uses_neutral_guidance(kit, tmp_path, monkeypatch, capsys, stream):
    events = _denied_events()
    events[-1]["result"]["denied_actions"] = [
        {"action": "future_tool"}, {"action": "private/path"}, {"action": "another\nline"}, {"action": "x" * 65},
    ]
    _read_only_ws(kit)
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, _stdout(events, stream), stream)
    code = main([*argv, "--json", "--class", "implement"])
    result = json.loads(capsys.readouterr().out)
    assert (code, result["status"], result["denied_actions"]) == (1, "denied_partial", ["future_tool", "<other>"])
    assert _stored_denied_actions(tmp_path, result) == ["future_tool", "<other>"]
    purpose = result["guidance"]["recover"][0]["purpose"]
    assert "Denied tool actions: future_tool, <other>" in purpose
    assert "trustedWorkspaces" not in purpose and "was in plan mode" not in purpose
    assert 'say "no tools"' not in purpose


def _stored_denied_actions(tmp_path, result: dict) -> list[str]:
    db = tmp_path / "store" / "peerhub.db"
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute("SELECT result_json FROM bridge_deliveries WHERE delivery_id=?",
                           (result["delivery_id"],)).fetchone()
    return json.loads(row[0])["denied_actions"]


def test_ag_replay_sanitizes_legacy_denied_names(kit, tmp_path, monkeypatch, capsys):
    events = _denied_events()
    session_id = events[-1]["result"].pop("conversation_id")
    # A legacy terminal result without a confirmed session can be seeded in one launch.
    legacy_names = ["command", "read_file", "private/path", "private detail", "x" * 41]
    with monkeypatch.context() as legacy:
        legacy.setattr(ag, "denied_action_names", lambda _: legacy_names)
        code, first = _ask_ag(kit, tmp_path, monkeypatch, capsys, _stdout(events, False), False)
    assert code == 1
    assert kit.launches == 1
    assert _stored_denied_actions(tmp_path, first) == legacy_names
    events[-1]["result"]["conversation_id"] = session_id
    code, replay = _ask_ag(kit, tmp_path, monkeypatch, capsys, _stdout(events, False), False,
                           "--request-id", first["request_id"])
    assert (code, replay["status"], replay["denied_actions"]) == (1, "denied_partial", ["command", "read_file", "<other>"])
    assert replay["delivery_id"] == first["delivery_id"]
    assert "command, read_file, <other>" in replay["error"]["message"]
    assert "A file read was denied" in replay["guidance"]["summary"]
    assert all(raw not in json.dumps(replay) for raw in ("private/path", "private detail", "x" * 41))
    assert kit.launches == 1


def _denied_only_mentioned() -> str:
    events = _denied_events()
    listed = events[-1]["result"].pop("denied_actions")
    events[3]["step_update"]["tool_info"]["denied_actions"] = listed
    events[4]["step_update"]["denied_actions"] = listed
    events[4]["denied_actions"] = listed
    events[0]["denied_actions"] = listed
    events[2]["step_update"]["text_delta"] = json.dumps({"denied_actions": listed})
    return _nd(events)


def test_e_d_mentions_outside_the_terminal_result_never_produce_names(kit, tmp_path, monkeypatch, capsys):
    mention = _denied_only_mentioned()
    assert ag.denied_action_names(mention) == []
    events = _denied_events()
    events[-1]["result"]["response"] = json.dumps({"denied_actions": [{"action": "command"}]})
    del events[-1]["result"]["denied_actions"]
    assert ag.denied_action_names(_nd(events)) == []
    code, out = _ask_ag(kit, tmp_path, monkeypatch, capsys, mention, True)
    assert (out["status"], out["response"], out["empty_response"], code) == ("delivered", "", True, 0)
    assert "denied_actions" not in out


def test_e_e_names_come_from_a_flat_object_only():
    # The stream transport hands over the validated terminal's `result.denied_actions` as one flat object (#371).
    flat = '{"response":"","denied_actions":[{"action":"command"},{"action":"edit"}]}'
    assert ag.denied_action_names(flat) == ["command", "edit"]
    assert ag.denied_action_names(json.dumps(json.loads(flat), indent=2)) == ["command", "edit"]
    listed = [{"action": "command"}]
    for event in ({"event": "step_update", "denied_actions": listed}, {"event": "init", "denied_actions": listed},
                  {"event": "result", "result": {"denied_actions": listed}}):
        assert ag.denied_action_names(json.dumps(event)) == []


def test_e_f_a_line_separator_in_the_terminal_event_keeps_the_names(kit):
    events = _denied_events()
    events[-1]["result"]["denied_actions"][0]["display_name"] = "Ba sh \x85"
    stdout = "".join(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n" for event in events)
    assert len(stdout.splitlines()) == len(events) + 3  # str.splitlines would cut the terminal line three times
    kind, payload = _drain(kit.replay(stdout), "run the probe")[-1]
    assert kind == "terminal" and payload["response"] == "" and payload["denied_actions"] == ["command"]
    assert "ag_stream_validation" not in payload


@pytest.mark.parametrize("value", ["1w2d", "20h9m47s", "17:30:05", "5pm", "2026-11-15T17:30:05.250+09:00",
                                   "2026-11-15T17:30:05,250+09:00"])
def test_refusal_reset_formats_the_extractor_emits_are_trusted(value):
    from peerhub.extensions.adapters.ag import _RESET_VALUE
    assert _RESET_VALUE.fullmatch(value)


@pytest.mark.parametrize("writable", [False, True])
def test_ag_argv_with_a_max_prompt_fits_the_windows_command_line(writable):
    """Leave space for the settings path alongside a prompt at the Windows inline limit."""
    import subprocess
    argv = AgSpec.turn_argv(None, None, "x" * 28_000, writable, None, options=frozenset(), add_dirs=(), web=False,
                            base=["agy.exe"], settings_path=Path("ask state") / "settings.json")
    assert len(subprocess.list2cmdline(argv)) < 32_767 - 256


@pytest.mark.parametrize("session", [None, "c1"], ids=["fresh", "resumed"])
@pytest.mark.parametrize("writable", [False, True], ids=["read_only", "writable"])
@pytest.mark.parametrize("mode", ["always-proceed", "none", "request-review"])
def test_prompt_is_sent_only_after_the_pinned_init(kit, monkeypatch, writable, session, mode):
    """#1043/#1048: agy prints init before it reads stdin, so prompts wait for the pinned mode; a wrong or
    missing mode means the prompt (and any tool call it could cause) is never sent."""
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the fake CLI is not a probed agy
    target = kit.target(writable=writable, env={"FAKE_AG_PERMISSION_MODE": mode})
    if session is not None:
        assert target.resume_session("ext-1", vendor_session_id=session) == "ok"
    if mode == "request-review":
        _drain(target, "hello")
        assert [line["message"]["message"]["content"] for line in _lines(kit.msgs) if "message" in line][-1].endswith("hello")
        return
    shown = "missing" if mode == "none" else mode
    with pytest.raises(RuntimeTargetError, match=rf"not verified \({shown}, expected request-review\); prompt not sent"):
        _drain(target, "hello")
    assert [line for line in _lines(kit.msgs) if "message" in line] == [] and {"eof_seen": True} in _lines(kit.msgs)


@pytest.mark.parametrize("writable", [False, True], ids=["read_only", "writable"])
def test_resumed_prompt_is_withheld_on_init_session_mismatch(kit, monkeypatch, writable):
    """#1049: a pinned init for a different conversation must not release a resumed prompt."""
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    target = kit.target(writable=writable)  # the fake prints a request-review init for conversation c1
    assert target.resume_session("ext-1", vendor_session_id="c2") == "ok"
    with pytest.raises(RuntimeTargetError, match=r"init session mismatch; prompt not sent"):
        _drain(target, "hello")
    assert [line for line in _lines(kit.msgs) if "message" in line] == [] and {"eof_seen": True} in _lines(kit.msgs)


def test_ag_granted_pytest_ignores_workspace_namesake(tmp_path):
    """#1080: ag grants `python -I -B -m pytest` and `python -I -B -m pyright` (isolated mode, no bytecode), so a
    workspace namesake created after settings generation is never imported and no `__pycache__` is written."""
    workspace = tmp_path / "ws"
    workspace.mkdir()

    # Settings are generated before any namesake exists in the workspace.
    rules = json.loads(ag._permission_json(writable=True, web=False))["permissions"]["allow"]
    patterns = [re.compile(rule[len("command(regex:"):-1]) for rule in rules if rule.startswith("command(regex:")]
    for ungranted in ("python -m pytest --version", "python -P -m pytest --version", "python -P -m pyright --version",
                      "python -I -m pytest --version", "python -I -m pyright --version"):
        assert not any(pattern.fullmatch(ungranted) for pattern in patterns), ungranted

    parent_env = {**os.environ, "PYTHONPATH": str(workspace)}
    child_env = {**parent_env, **ag.AgSpec().launch_env_for(parent_env)}

    for operand in ("pytest", "pyright"):
        assert any(pattern.fullmatch(f"python -I -B -m {operand} --version") for pattern in patterns), operand
        marker = workspace / f"imported_{operand}.txt"
        (workspace / f"{operand}.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('shadowed', encoding='utf-8')\n"
            f"raise RuntimeError('workspace {operand}.py imported')\n",
            encoding="utf-8",
        )

        # Positive control: `-I` ignores cwd and PYTHONPATH, so it runs the installed module.
        granted = subprocess.run([sys.executable, "-I", "-B", "-m", operand, "--version"],
                                 cwd=workspace, env=child_env, capture_output=True, text=True)
        assert granted.returncode == 0, granted.stderr
        assert not marker.exists()

        # Negative control: `-P` still honors PYTHONPATH, so it would import the workspace namesake.
        if operand == "pytest":
            with_p = subprocess.run([sys.executable, "-P", "-m", operand, "--version"],
                                    cwd=workspace, env=child_env, capture_output=True, text=True)
            assert with_p.returncode != 0
            assert marker.exists()

    # Bytecode check: `-I` ignores PYTHONDONTWRITEBYTECODE=1, so `-B` is required to write no __pycache__.
    cache_ws = tmp_path / "cache_ws"
    cache_ws.mkdir()
    (cache_ws / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (cache_ws / "test_sample.py").write_text("import helper\ndef test_ok():\n    assert helper.VALUE == 1\n",
                                            encoding="utf-8")
    ro_env = {**child_env, **ag.common.read_only_check_env(child_env, str(tmp_path / "bt"), (), ())}
    no_cache = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=cache_ws, env=ro_env, capture_output=True, text=True,
    )
    assert no_cache.returncode == 0, no_cache.stdout + no_cache.stderr
    assert not (cache_ws / "__pycache__").exists()

    without_b = subprocess.run(
        [sys.executable, "-I", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=cache_ws, env=ro_env, capture_output=True, text=True,
    )
    assert without_b.returncode == 0, without_b.stdout + without_b.stderr
    assert (cache_ws / "__pycache__").exists()

    # Project import check: `python -I -B -m pytest` still imports peerhub via pyproject.toml pythonpath.
    repo_root = Path(__file__).resolve().parents[3]
    project = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "pytest", "-q", "tests/communication/package/test_tool_routing.py"],
        cwd=repo_root, capture_output=True, text=True,
    )
    assert project.returncode == 0, project.stdout + project.stderr


@pytest.mark.parametrize("web", [True, False], ids=["web", "no_web"])
def test_resumed_read_only_stream_turn_carries_the_web_note_only_with_the_grant(kit, monkeypatch, web):
    """#1347: a resumed conversation reads its stdin line, so ag's `WEB:` line must be on that path too."""
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the fake CLI is not a probed agy
    target = kit.target(writable=False, web=web)
    assert target.resume_session("ext-1", vendor_session_id="c1") == "ok"
    list(target.deliver("ext-1", SimpleNamespace(body="hello", metadata={"web": web}), []))
    (message,) = kit.messages
    content = message["message"]["message"]["content"]
    (launch,) = _lines(kit.launch_log)
    assert launch["argv"][launch["argv"].index("--conversation") + 1] == "c1"
    assert content.startswith("WEB: this ask grants the CLI's web search tool only. ") is web
    assert ("WEB:" in content) is web and ("no page reader" in content) is web
    assert "read_url_content" not in content


@pytest.mark.parametrize("session", [None, "c1"], ids=["fresh", "resumed"])
@pytest.mark.parametrize("agent", ["none", "peerhub-read-only-0000000000000000"], ids=["missing", "other"])
def test_read_only_prompt_waits_for_the_per_ask_agent(kit, monkeypatch, session, agent):
    """#1209: a read-only init that names no agent, or another one, never gets the prompt; a writable turn names none."""
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    target = kit.target(writable=False, env={"FAKE_AG_AGENT": agent})
    if session is not None:
        assert target.resume_session("ext-1", vendor_session_id=session) == "ok"
    shown = "missing" if agent == "none" else "other"
    with pytest.raises(RuntimeTargetError, match=rf"agent not verified \({shown}, expected peerhub-read-only-[0-9a-f]{{16}}\); "
                                                 "prompt not sent"):
        _drain(target, "hello")
    assert [line for line in _lines(kit.msgs) if "message" in line] == [] and {"eof_seen": True} in _lines(kit.msgs)
    (launch,) = _lines(kit.launch_log)
    args = launch["argv"]
    assert args[args.index("--agent") - 2] == "--add-dir" and args[args.index("--agent") + 1].startswith("peerhub-read-only-")
    _drain(kit.target(writable=True, env={"FAKE_AG_AGENT": agent}), "hello")  # writable: no agent expected
    assert "--agent" not in _lines(kit.launch_log)[-1]["argv"]


@READ_ONLY_HOST
def test_ag_read_only_continuation_rewrites_the_agent(kit, tmp_path, monkeypatch, capsys):
    """#1209: the denial follow-up turn of a read-only ask rewrites its agent file and expects the same agent."""
    _read_only_ws(kit)
    calls: list[tuple[str | None, bool]] = []
    real = ag.turn_agent

    def spy(settings_path, *, writable, web, workspace, rewrite):
        assert workspace == kit.ws.resolve()
        name = real(settings_path, writable=writable, web=web, workspace=workspace, rewrite=rewrite)
        calls.append((name, rewrite))
        return name

    monkeypatch.setattr(ag, "turn_agent", spy)
    argv = _ag_cli_args(kit, tmp_path, monkeypatch, _stdout(_command_denial_events("gh issue view 1"), True), True)
    main([*argv, "--json"])
    capsys.readouterr()
    assert kit.launches == 2
    (first, fresh), (second, continued) = calls
    assert first == second and first is not None and (fresh, continued) == (False, True)
    agents = [launch["argv"][launch["argv"].index("--agent") + 1] for launch in _lines(kit.launch_log)]
    assert agents == [first, first]
