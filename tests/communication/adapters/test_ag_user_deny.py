"""Pin the user deny rules carried in agy's per-ask settings (#884)."""
import json
from pathlib import Path
from subprocess import list2cmdline
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, ag, ag_transport, cli_runtime, common, process
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.runtime_contract import PrespawnError


@pytest.fixture
def settings_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("GEMINI_DIR", str(tmp_path / "ignored"))
    path = tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
    path.parent.mkdir(parents=True)
    return path


def _payloads() -> list[str]:
    return [argv[argv.index("--settings") + 1] for argv in (
        AgSpec().argv(None, None, "question"),
        AgSpec.stream_argv(None, None, writable=True, web=True),
    )]


def test_user_deny_is_carried_and_user_allow_is_ignored(settings_path: Path) -> None:
    baseline = _payloads()
    deny = [r"read_file(private\résumé.txt)", "command(regex:^gh --version$)", r"read_file(private\résumé.txt)"]
    settings_path.write_text(json.dumps({"permissions": {"allow": ["command(*)"], "deny": deny}}), encoding="utf-8")

    for original, payload in zip(baseline, _payloads(), strict=True):
        expected = json.loads(original)
        expected["permissions"]["deny"] = deny
        assert payload == json.dumps(expected, separators=(",", ":"))


def test_absent_settings_adds_no_deny(settings_path: Path) -> None:
    assert not settings_path.exists()
    absent = _payloads()
    assert all(json.loads(payload)["permissions"].keys() == {"allow"} for payload in absent)
    for settings in ({}, {"permissions": {"allow": ["command(*)"], "deny": []}}):
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        assert _payloads() == absent


@pytest.mark.parametrize(("content", "reason"), [
    ('{"permissions":', "invalid JSON"),
    ('{"unrelated":NaN}', "invalid JSON"),
    ('{"permissions":{"deny":["command(*)"],"deny":[]}}', "invalid JSON"),
    ('[]', "must contain a JSON object"),
    ('{"permissions":null}', "must be an object"),
    ('{"permissions":{"deny":"command(*)"}}', "must be an array of strings"),
    ('{"permissions":{"deny":[null]}}', "must be an array of strings"),
    (None, "cannot read"),
], ids=["json", "non-json-constant", "duplicate-deny", "root-type", "permissions-type", "deny-type", "rule-type",
        "unreadable"])
def test_invalid_settings_refuses_before_launch(
    settings_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None, reason: str,
) -> None:
    if content is None:
        settings_path.mkdir()
    else:
        settings_path.write_text(content, encoding="utf-8")
    monkeypatch.setenv("PEERHUB_AG_TRANSPORT", "argv")

    def unexpected_launch(*args: object, **kwargs: object) -> None:
        pytest.fail("agy was launched with invalid user settings")

    monkeypatch.setattr(cli_runtime, "BoundedProcess", unexpected_launch)
    target = CliRuntimeTarget("ag", settings_path.parent, command=["fake-agy"])
    with pytest.raises(PrespawnError) as error:
        list(target.deliver("session", SimpleNamespace(body="question"), []))
    assert str(settings_path) in str(error.value)
    assert reason in str(error.value)


@pytest.mark.parametrize(("launcher", "transport", "limit"), [
    ("agy.exe", "argv", 32_767),
    ("agy.cmd", "argv", 8191),
    ("agy.BAT", "argv", 8191),
    ("agy.exe", "stream", 32_767),
    ("agy.cmd", "stream", 8191),
    ("agy.BAT", "stream", 8191),
], ids=["exe-argv", "cmd-argv", "bat-argv", "exe-stream", "cmd-stream", "bat-stream"])
@pytest.mark.parametrize("over_budget", [False, True], ids=["at-limit", "over-limit"])
def test_deny_argv_budget_boundary(
    monkeypatch: pytest.MonkeyPatch, launcher: str, transport: str, limit: int, over_budget: bool,
) -> None:
    windows_sys = SimpleNamespace(platform="win32")
    monkeypatch.setattr(ag, "sys", windows_sys)
    decision = ag_transport.AgTransport(transport, "help", "1.5.27")
    monkeypatch.setattr(CliRuntimeTarget, "_ag_transport_decision", Mock(return_value=decision))
    settings_path = Path("test-home") / ".gemini" / "antigravity-cli" / "settings.json"
    monkeypatch.setattr(ag, "_user_settings_path", lambda: settings_path)
    deny = ["read_file(\U0001f9ea)"]
    monkeypatch.setattr(ag, "_user_deny_rules", lambda path: deny)
    is_wrapper = launcher.lower().endswith((".cmd", ".bat"))
    if is_wrapper and over_budget:
        monkeypatch.setattr(cli_runtime, "check_argv", Mock(side_effect=AssertionError("size cap must run first")))
    elif is_wrapper:
        monkeypatch.setattr(process, "sys", windows_sys)
    command = [rf"C:\Program Files\Antigravity CLI\{launcher}"]
    target = CliRuntimeTarget("ag", Path.cwd(), command=command)
    # JSON escapes the astral character in the deny rule. The same character in the inline prompt consumes two units.
    record = SimpleNamespace(body="question \U0001f9ea")
    spec = AgSpec()
    prompt = common.render_prompt(record, [], tools=spec.brief_tools_for(writable=False))

    def full_argv() -> list[str]:
        options = target._launch_options
        turn = (spec.stream_argv(None, None, options=options) if transport == "stream"
                else spec.argv(None, None, prompt, options=options))
        return [*command, *spec.launch_prefix(options=options), *turn]

    initial_units = len(list2cmdline(full_argv()).encode("utf-16-le")) // 2
    expected_units = limit - 64 + int(over_budget)
    deny[0] = f"read_file(\U0001f9ea{'x' * (expected_units - initial_units)})"
    argv = full_argv()
    assert len(list2cmdline(argv).encode("utf-16-le")) // 2 == expected_units

    class LaunchReached(Exception):
        pass

    bounded_process = Mock()
    bounded_process.return_value.start.side_effect = LaunchReached
    monkeypatch.setattr(cli_runtime, "BoundedProcess", bounded_process)
    if over_budget:
        with pytest.raises(PrespawnError, match="deny list or prompt is too large") as error:
            list(target.deliver("session", record, []))
        assert str(settings_path) in str(error.value)
        bounded_process.assert_not_called()
    elif is_wrapper:
        with pytest.raises(PrespawnError, match=r"argument contains characters unsafe for a \.cmd wrapper"):
            list(target.deliver("session", record, []))
        bounded_process.assert_not_called()
    else:
        with pytest.raises(LaunchReached):
            list(target.deliver("session", record, []))
        assert bounded_process.call_args.args[0] == argv
        assert bounded_process.call_args.kwargs["stdin"] == (ag.encode_user_line(prompt) if transport == "stream" else None)
        bounded_process.return_value.start.assert_called_once_with(suspended=False)


def test_invalid_settings_refuses_stream_before_launch(settings_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_path.write_text('{"permissions":', encoding="utf-8")
    monkeypatch.setattr(CliRuntimeTarget, "_ag_transport_decision",
                        lambda self: ag_transport.AgTransport("stream", "help", "1.5.27"))

    def unexpected_launch(*args: object, **kwargs: object) -> None:
        pytest.fail("agy stream was launched with invalid user settings")

    monkeypatch.setattr(cli_runtime, "BoundedProcess", unexpected_launch)
    target = CliRuntimeTarget("ag", settings_path.parent, command=["fake-agy"])
    with pytest.raises(PrespawnError, match="invalid JSON") as error:
        list(target.deliver("session", SimpleNamespace(body="question"), []))
    assert str(settings_path) in str(error.value)


def test_invalid_settings_refuses_read_only_chain_binding(settings_path: Path) -> None:
    settings_path.write_text('{"permissions":', encoding="utf-8")
    target = CliRuntimeTarget("ag", settings_path.parent, command=["fake-agy"])
    with pytest.raises(PrespawnError, match="invalid JSON") as error:
        target.read_only_chain_binding()
    assert str(settings_path) in str(error.value)
