"""Parsing and verdict logic of the event-shape probe, from canned ask JSON; nothing is launched."""
import json
import os
import subprocess
import tempfile
import types
from pathlib import Path, PureWindowsPath

import pytest

from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.process import ProcessResult
from tools import event_shape_probe as probe

NONCES = ["aaaa1111", "bbbb2222"]


def test_run_version_retries_a_timeout(monkeypatch):
    calls = []

    def fake_probe(base, args, *, timeout_s, **kwargs):
        assert args == ["--version"]
        calls.append(timeout_s)
        if len(calls) == 1:
            return ProcessResult(1, None, b"", b"", True, False, 0)
        return ProcessResult(1, 0, b"agy 1.2.3", b"", False, False, 0)

    monkeypatch.setattr(common, "probe_cli", fake_probe)
    assert probe.run_version("ag", ["fake"], Path.cwd()) == "1.2.3"
    assert calls == [60, 60]


def _ask(**over):
    base = {"status": "delivered", "reply_complete": True, "usage": {"input_tokens": 3},
            "response": "| file | nonce |\n| a | aaaa1111 |\n| b | bbbb2222 |"}
    return {**base, **over}


def _text(**over):
    return json.dumps(_ask(**over))


def test_pass():
    assert probe.verdict_from_text(_text(), NONCES) is None
    assert probe.verdict_from_text(_text(status="ok"), NONCES) is None


def test_reply_complete_false():
    assert probe.verdict_from_text(_text(reply_complete=False, response=None), NONCES) == "reply_complete=false"


def test_nonce_missing():
    assert probe.verdict_from_text(_text(response="| a | aaaa1111 |"), NONCES) == "nonce_missing"
    assert probe.verdict_from_text(_text(response=None), NONCES) == "nonce_missing"


def test_usage_missing():
    assert probe.verdict_from_text(_text(usage=None), NONCES) == "usage_missing"


def test_non_delivered_status():
    assert probe.verdict_from_text(_text(status="uncertain"), NONCES) == "status=uncertain"


def test_first_failing_check_wins():
    assert probe.verdict_from_text(_text(reply_complete=False, usage=None), NONCES) == "reply_complete=false"


@pytest.mark.parametrize("text", ["", "not json", "[1]", "null"])
def test_malformed_json(text):
    assert probe.verdict_from_text(text, NONCES) == "ask_json_malformed"


def _scope_text(output, **over):
    return _text(**{"usage": {"output_tokens": output}, "effective_mode": "resumed", **over})


@pytest.mark.parametrize("peer, second, expected", [
    ("cc", 5, None), ("cc", 900, "usage_scope: counts the session"), ("cc", 800, "usage_scope: counts the session"),
    ("cx", 900, None), ("cx", 5, "usage_scope: counts the ask"), ("ag", 800, "usage_scope: counts the ask")])
def test_scope_verdict_follows_the_contract_direction(peer, second, expected):
    assert probe.scope_failure(peer, _scope_text(800), _scope_text(second)) == expected


@pytest.mark.parametrize("over, expected", [
    ({"status": "uncertain"}, "ask failed"), ({"effective_mode": "fresh"}, "not resumed"),
    ({"usage": {"input_tokens": 5}}, "no output_tokens")])
def test_scope_verdict_needs_two_comparable_results(over, expected):
    assert probe.scope_failure("cc", _scope_text(800), _scope_text(5, **over)) == f"usage_scope: {expected}"
    assert probe.scope_failure("cc", _scope_text(800), "") == "usage_scope: ask failed"


@pytest.mark.parametrize("peer, first, second", [("cc", 90, 5), ("cx", 90, 130), ("cx", 299, 900)])
def test_scope_verdict_needs_a_first_ask_large_enough_to_prove_the_direction(peer, first, second):
    # The numbers 1 to 300 always take 300 output tokens or more. A shorter first reply proves nothing.
    assert probe.scope_failure(peer, _scope_text(first), _scope_text(second)) == (
        "usage_scope: first ask output too small")


def test_verdict_line_and_summary():
    rows = [{"peer": "cx", "installed": "0.178.0", "tested": "0.177.4", "failure": "reply_complete=false"},
            {"peer": "cc", "installed": "2.1.348", "tested": "2.1.346", "failure": None}]
    summary = probe.summarize(rows)
    assert summary["result"] == "FAIL"
    assert probe.render(summary).splitlines() == [
        "cx 0.178.0 (tested 0.177.4): FAIL reply_complete=false",
        "cc 2.1.348 (tested 2.1.346): PASS",
        "RESULT: FAIL"]
    assert probe.summarize(rows[1:])["result"] == "PASS"
    assert probe.summarize([])["result"] == "FAIL"
    assert probe.verdict_line("ag", "1.5.30", "1.5.30", None, "C:/bin/agy.exe") \
        == "ag 1.5.30 (tested 1.5.30; executable C:/bin/agy.exe): PASS"


def test_never_pass_next_to_unknown():
    assert probe.verdict_line("ag", None, "1.5.30", None) == "ag UNKNOWN (tested 1.5.30): FAIL version_unknown"
    row = {"peer": "ag", "installed": None, "executable": None, "tested": "1.5.30", "failure": None}
    summary = probe.summarize([row])
    assert summary["result"] == "FAIL" and "PASS" not in probe.render(summary)


def test_refuses_without_yes_and_in_ci():
    assert "--yes" in probe.refusal({}, False)
    assert "CI" in probe.refusal({"CI": "true"}, True)
    assert probe.refusal({"CI": "true"}, False) is not None
    assert probe.refusal({}, True) is None


def _no_launch(*_args, **_kwargs):
    pytest.fail("a refused run must not launch a live ask")


def test_main_refuses_without_yes(capsys, monkeypatch):
    monkeypatch.setattr(probe, "probe_family", _no_launch)
    monkeypatch.delenv("CI", raising=False)
    assert probe.main([]) == 2
    assert "--yes" in capsys.readouterr().err


def test_main_refuses_in_ci(capsys, monkeypatch):
    monkeypatch.setattr(probe, "probe_family", _no_launch)
    monkeypatch.setenv("CI", "1")
    assert probe.main(["--yes"]) == 2
    assert "CI" in capsys.readouterr().err


def test_failure_for_names_launch_exception_not_malformed_json():
    assert probe.failure_for("<ask did not complete: TimeoutExpired>", subprocess.TimeoutExpired("x", 1), NONCES) \
        == "ask_error=TimeoutExpired"
    assert probe.failure_for("", FileNotFoundError(), NONCES) == "ask_error=FileNotFoundError"
    assert probe.failure_for("", None, NONCES) == "ask_json_malformed"
    assert probe.failure_for(_text(), None, NONCES) is None


OVERRIDE_KEYS = ("PEERHUB_CC_BINARY", "PEERHUB_CX_BINARY", "PEERHUB_AG_BINARY", "PEERHUB_NPM_GLOBAL_DIR")


def _clear_overrides(monkeypatch):
    for key in OVERRIDE_KEYS:
        monkeypatch.delenv(key, raising=False)


def _fake_cli(tmp_path, name="cli.exe", content=b"v1"):
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.mark.parametrize("os_name, peer, plain_mkdir", [
    ("nt", "cx", True), ("nt", "cc", False), ("nt", "ag", False),
    ("posix", "cx", False), ("posix", "cc", False), ("posix", "ag", False)])
def test_probe_family_scratch_privacy_and_cleanup(monkeypatch, tmp_path, os_name, peer, plain_mkdir):
    # #1154: Python 3.13+ gives mkdtemp an owner-only ACL on Windows that the cx sandbox identity cannot enter, so
    # only Windows cx gets a plain mkdir (inherited ACL); every other case keeps the owner-only mkdtemp
    real_mkdtemp = tempfile.mkdtemp
    mkdtemp_calls = []

    def recording_mkdtemp(*args, **kwargs):
        if plain_mkdir:
            raise AssertionError("Windows cx must not use tempfile.mkdtemp")
        mkdtemp_calls.append(kwargs)
        return real_mkdtemp(*args, **kwargs)

    _clear_overrides(monkeypatch)
    monkeypatch.setattr(probe, "os", types.SimpleNamespace(name=os_name, environ=os.environ))
    monkeypatch.setattr(probe.tempfile, "mkdtemp", recording_mkdtemp)
    cli = _fake_cli(tmp_path)
    monkeypatch.setattr(probe, "resolve_binary", lambda _peer: [str(cli)])
    monkeypatch.setattr(probe, "run_version", lambda *_args: "1.2.3")
    real_mkdir = Path.mkdir
    scratch_calls = []

    def recording_mkdir(self, *args, **kwargs):
        if self.name.startswith("peerhub-shape-"):
            scratch_calls.append((args, kwargs))
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", recording_mkdir)
    seen = []

    def fake_peerhub(*args, cwd):
        workspace = Path(args[args.index("-w") + 1])
        seen.append((workspace, cwd, workspace.is_dir(), sorted(p.name for p in workspace.iterdir())))
        return subprocess.CompletedProcess(args, 0, stdout=_text(), stderr="")

    monkeypatch.setattr(probe, "_peerhub", fake_peerhub)
    row = probe.probe_family(peer, None)
    assert row["peer"] == peer and row["installed"] == "1.2.3"
    assert row["failure"] == "nonce_missing"  # the canned reply cannot know the random nonces; the ask still ran
    if plain_mkdir:
        assert scratch_calls == [((), {})] and mkdtemp_calls == []
    else:
        assert scratch_calls == [] and mkdtemp_calls == [{"prefix": f"peerhub-shape-{peer}-"}]
    ((workspace, cwd, existed, names),) = seen
    temp = Path(tempfile.gettempdir()).resolve()
    assert existed and names == ["shape-a.txt", "shape-b.txt"]
    assert workspace.parent == cwd and cwd.parent == temp and cwd.name.startswith(f"peerhub-shape-{peer}-")
    assert not cwd.exists()


class _Identity:
    """Fakes for resolve_binary, the version runner and _peerhub that log the order of calls."""

    def __init__(self, monkeypatch, tmp_path, peer, versions, *, replace_during_ask=False, resolved=None):
        self.events = []
        self.cli = _fake_cli(tmp_path)
        self.versions = list(versions)
        self.resolved = resolved
        self.replace = replace_during_ask
        _clear_overrides(monkeypatch)
        monkeypatch.setattr(probe, "resolve_binary", self.resolve_binary)
        monkeypatch.setattr(probe, "run_version", self.run_version)
        monkeypatch.setattr(probe, "_peerhub", self.peerhub)
        monkeypatch.setattr(probe.subprocess, "run", _no_launch)
        nonces = iter(["aaaa1111", "bbbb2222"])
        monkeypatch.setattr(probe.secrets, "token_hex", lambda _n: next(nonces))
        self.peer = peer

    def resolve_binary(self, peer):
        assert peer == self.peer
        self.events.append("resolve")
        return (self.resolved.pop(0) if self.resolved else None) or ["node", str(self.cli)]

    def run_version(self, peer, argv, _cwd):
        assert peer == self.peer and argv[-1] == str(self.cli)
        self.events.append("version")
        return self.versions.pop(0)

    def peerhub(self, *args, cwd):
        assert args[args.index("ask") + 1] == self.peer
        self.events.append("ask")
        if self.replace:
            self.cli.write_bytes(b"v2-replaced")
        if "--fresh" in args:
            self.stream = args[args.index("--stream") + 1]
            return subprocess.CompletedProcess(args, 0, stdout=_scope_text(800), stderr="")
        assert args[args.index("--stream") + 1] == self.stream and args[-1] == "OK"
        return subprocess.CompletedProcess(args, 0, stdout=_scope_text(5 if self.peer == "cc" else 900), stderr="")


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_happy_path_reports_resolver_version_and_reads_before_ask(monkeypatch, tmp_path, peer):
    fake = _Identity(monkeypatch, tmp_path, peer, ["1.2.3", "1.2.3"])
    row = probe.probe_family(peer, None)
    assert row["failure"] is None and row["installed"] == "1.2.3" and row["executable"] == str(fake.cli)
    assert fake.events == ["resolve", "version", "ask", "ask", "resolve", "version"]
    assert probe.render(probe.summarize([row])).splitlines()[0] \
        == f"{peer} 1.2.3 (tested {row['tested']}; executable {fake.cli}): PASS"


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_version_missing_before_skips_the_ask(monkeypatch, tmp_path, peer):
    fake = _Identity(monkeypatch, tmp_path, peer, [None])
    row = probe.probe_family(peer, None)
    assert row["failure"] == "version_unknown" and row["installed"] is None
    assert fake.events == ["resolve", "version"]
    assert "PASS" not in probe.render(probe.summarize([row])).splitlines()[0]


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_unresolved_executable_is_version_unknown(monkeypatch, tmp_path, peer):
    fake = _Identity(monkeypatch, tmp_path, peer, [])
    monkeypatch.setattr(probe, "resolve_binary", lambda _peer: None)
    row = probe.probe_family(peer, None)
    assert row["failure"] == "version_unknown" and fake.events == []


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_version_missing_after_is_version_unknown(monkeypatch, tmp_path, peer):
    fake = _Identity(monkeypatch, tmp_path, peer, ["1.2.3", None])
    row = probe.probe_family(peer, None)
    assert row["failure"] == "version_unknown"
    assert fake.events == ["resolve", "version", "ask", "ask", "resolve", "version"]


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_version_changed_is_executable_changed(monkeypatch, tmp_path, peer):
    fake = _Identity(monkeypatch, tmp_path, peer, ["1.2.3", "1.2.4"])
    row = probe.probe_family(peer, None)
    assert row["failure"] == "executable_changed" and row["installed"] == "1.2.3"
    assert fake.events == ["resolve", "version", "ask", "ask", "resolve", "version"]


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_fingerprint_changed_is_executable_changed(monkeypatch, tmp_path, peer):
    fake = _Identity(monkeypatch, tmp_path, peer, ["1.2.3", "1.2.3"], replace_during_ask=True)
    row = probe.probe_family(peer, None)
    assert row["failure"] == "executable_changed"
    assert fake.events == ["resolve", "version", "ask", "ask", "resolve", "version"]


@pytest.mark.parametrize("peer", probe.FAMILIES)
def test_identity_other_executable_after_is_executable_changed(monkeypatch, tmp_path, peer):
    other = _fake_cli(tmp_path, "other.exe")
    fake = _Identity(monkeypatch, tmp_path, peer, ["1.2.3", "1.2.3"])
    fake.run_version = lambda _peer, _argv, _cwd: fake.versions.pop(0)
    monkeypatch.setattr(probe, "run_version", fake.run_version)
    fake.resolved = [None, [str(other)]]
    row = probe.probe_family(peer, None)
    assert row["failure"] == "executable_changed"


def test_identity_failure_rules():
    same = {"argv": ["x"], "executable": "x", "fingerprint": {"size": 1}, "version": "1.0.0"}
    assert probe.identity_failure(same, dict(same)) is None
    assert probe.identity_failure(same, None) == "version_unknown"
    assert probe.identity_failure({**same, "version": None}, same) == "version_unknown"
    assert probe.identity_failure(same, {**same, "fingerprint": None}) == "executable_unknown"
    assert probe.identity_failure(same, {**same, "fingerprint": {"size": 2}}) == "executable_changed"


def test_fingerprint_uses_last_existing_file(tmp_path):
    cli = _fake_cli(tmp_path, content=b"abc")
    path, print_ = probe.fingerprint([str(_fake_cli(tmp_path, "node.exe")), str(cli), "--not-a-file"])
    assert path == str(cli)
    assert print_["size"] == 3 and print_["sha256"] == \
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert probe.fingerprint(["--nothing"]) == (None, None)


@pytest.mark.parametrize("peer, key", [
    ("cx", "PEERHUB_CX_BINARY"), ("cc", "PEERHUB_CC_BINARY"), ("ag", "PEERHUB_AG_BINARY"),
    ("cx", "PEERHUB_NPM_GLOBAL_DIR"), ("cc", "PEERHUB_NPM_GLOBAL_DIR")])
@pytest.mark.parametrize("value", ["", "C:/somewhere/else"])
def test_probe_family_refuses_binary_override_without_launching(monkeypatch, peer, key, value):
    _clear_overrides(monkeypatch)
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(probe, "_peerhub", _no_launch)
    monkeypatch.setattr(probe, "resolve_binary", _no_launch)
    monkeypatch.setattr(probe, "run_version", _no_launch)
    monkeypatch.setattr(probe.subprocess, "run", _no_launch)
    row = probe.probe_family(peer, None)
    assert row["peer"] == peer and row["installed"] is None
    assert row["failure"] == f"binary_override_set:{key}"
    assert probe.summarize([row])["result"] == "FAIL"


def test_binary_override_scope():
    assert probe.binary_override("ag", {"PEERHUB_NPM_GLOBAL_DIR": "x"}) is None
    assert probe.binary_override("cx", {"PEERHUB_CC_BINARY": "x"}) is None
    assert probe.binary_override("cx", {}) is None
    assert probe.binary_override("cx", {"PEERHUB_NPM_GLOBAL_DIR": "", "PEERHUB_CX_BINARY": "x"}) == "PEERHUB_CX_BINARY"


def test_sanitize_replaces_paths_in_every_form_and_masks_secrets(monkeypatch):
    scratch = PureWindowsPath("C:/Temp/peerhub-shape-cx-ab12")
    home = PureWindowsPath("C:/Users/Someone")
    monkeypatch.setattr(probe.Path, "home", classmethod(lambda cls: home))
    data = {
        "raw": f"opened {scratch}\\ws\\a.txt and {home}\\.codex",
        "slash": "opened c:/temp/peerhub-shape-cx-ab12/ws/a.txt and C:/USERS/someone/.codex",
        "note": "header Bearer abcdef123456 end",
    }
    out = json.dumps(probe.sanitize(data, scratch))
    for leak in ("peerhub-shape-cx-ab12", "Someone", "someone", "abcdef123456"):
        assert leak not in out
    # backslash form (JSON-escaped on dump) and forward-slash form, for each path
    assert out.count("<SCRATCH>") == 2 and out.count("<HOME>") == 2
    assert "***MASKED***" in out
