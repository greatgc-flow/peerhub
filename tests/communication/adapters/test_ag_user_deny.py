"""Pin the user deny rules carried in agy's per-ask settings (#884)."""
import json
from pathlib import Path
from subprocess import list2cmdline
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, ag, ag_transport, cli_runtime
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
        expected["permissions"]["deny"] = [*deny, *expected["permissions"].get("deny", [])]
        assert payload == json.dumps(expected, separators=(",", ":"))


def test_absent_settings_keeps_only_peerhub_denies(settings_path: Path) -> None:
    assert not settings_path.exists()
    absent = _payloads()
    assert json.loads(absent[0])["permissions"]["deny"] == ["write_file(*)"]
    assert json.loads(absent[1])["permissions"].keys() == {"allow"}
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
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission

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
def test_settings_path_argv_budget_boundary(
    monkeypatch: pytest.MonkeyPatch, launcher: str, transport: str, limit: int, over_budget: bool,
) -> None:
    monkeypatch.setattr(ag, "sys", SimpleNamespace(platform="win32"))
    base = [f"C:/Program Files/Antigravity CLI/{launcher}", "🧪"]
    settings = Path("ask state") / "settings.json"

    def turn() -> list[str]:
        return AgSpec.turn_argv(None, None, "question" if transport == "argv" else None, False, None,
                                options=frozenset(), add_dirs=(), web=False, base=base, settings_path=settings)

    argv = turn()
    assert argv[argv.index("--settings") + 1] == str(settings)
    units = len(list2cmdline(argv).encode("utf-16-le")) // 2
    base[1] += "x" * (limit - 64 - units)
    if over_budget:
        base[1] += "x"
        with pytest.raises(PrespawnError, match="command line exceeds the Windows launch limit"):
            turn()
    else:
        assert turn() == [*base, *argv[2:]]


def test_invalid_settings_refuses_stream_before_launch(settings_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_path.write_text('{"permissions":', encoding="utf-8")
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)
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
