"""Provider surface scans use help/version only, with no installed CLI dependency."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from peerhub.core.load_limits import ResourceSample
from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.process import ProcessResult
from tools import cli_surface as scan, provider_probe


def test_cli_surface_normalizes_help_and_parses_clap_and_commander() -> None:
    plain = """Usage: codex [COMMAND]

Commands:
  exec  Run a command [aliases: e]
  mcp|servers [options]  Manage servers
        with CODEX_HOME and env: PATH

Options:
  -c, --config <key=value>  Override the configuration
  --file [file...]  Select files
  --model=<MODEL>  Select the model
  --verbose  Emit logs
"""
    wrapped = plain.replace("Override the configuration", "Override the  \n     configuration")
    wrapped = wrapped.replace("command [aliases:", "command\n        [aliases:")
    wrapped = wrapped.replace("Commands:", "\x1b[1mCommands:\x1b[0m  ").replace("\n", "\r\n")
    surface, children = scan._help_surface(plain, "codex")
    assert scan._help_surface(wrapped, "codex") == (surface, children)
    assert children == ["e", "exec", "mcp", "servers"]
    assert surface["flags"] == {"-c": "<key=value>", "--config": "<key=value>", "--file": "[file...]",
                                "--model": "<MODEL>", "--verbose": None}
    assert surface["env_vars"] == ["CODEX_HOME", "PATH"]


def test_cli_surface_parses_yargs_nested_commands_and_types() -> None:
    surface, children = scan._help_surface("""Commands:
  agy mcp add <name>  Add a server
  agy mcp list        List servers

Options:
  -m, --model  Select model
                                            [string] [default: "auto"]
  -j, --json   Emit JSON                    [boolean]
""", "agy", ("mcp",))
    assert children == ["add", "list"]
    assert surface["flags"] == {"-m": "[string]", "--model": "[string]", "-j": None, "--json": None}


def test_cli_surface_parses_go_flag_usage_and_subcommands() -> None:
    surface, children = scan._help_surface("""Usage of agy.exe:
  --add-dir                       Add a directory (repeatable) (default [])
  -c                              Short alias for --continue
  --mode                          Set the agent execution mode (accept-edits, auto, plan)

Available subcommands:
  acp             Start the ACP stdio server
  help            Show help for subcommands
""", "agy")
    assert surface["flags"] == {"--add-dir": None, "-c": None, "--mode": None}
    assert children == ["acp", "help"]


def test_cli_surface_diff_used_by_matches_whole_tokens() -> None:
    def surface(help_text: str) -> scan.Surface:
        root, _ = scan._help_surface(help_text, "codex")
        return {"version": "1.0.0", "commands": {"": root}}

    no_help = surface("Usage: provider")
    before = {"ag": no_help, "cc": no_help, "cx": surface("""Options:
  --model <MODEL>  Reads CODEX_HOME and CODEX_PATH.
  -p  Parse input
  --stale  Old mode
""")}
    after = {"ag": no_help, "cc": no_help, "cx": surface("""Options:
  --model <NAME>  Select the model
  --fast  Fast mode
""")}
    sources = {"cx.py": '"--model=small", "CODEX_HOME", "--print", "--stale-version", "OLD_CODEX_PATH"',
               "defaults.toml": 'flags = ["--fast"]'}
    changes = scan._diff(before, after, sources)
    assert "cx (root): help changed" in changes
    assert "cx (root): - flag -p" in changes
    assert "cx (root): - env CODEX_PATH" in changes
    assert changes[changes.index("USED-BY") + 1:] == [
        "cx (root): + flag --fast (defaults.toml)",
        "cx (root): ~ flag --model: <MODEL> -> <NAME> (cx.py)",
        "cx (root): - env CODEX_HOME (cx.py)",
    ]
    assert scan._diff(before, before, sources) == []


def test_cli_surface_probe_timeout_names_only_the_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(base: list[str], args: list[str], **kwargs: object) -> ProcessResult:
        assert base == ["fake", "-c", "check_for_update_on_startup=false"]
        assert args == ["debug", "--help"]
        calls.append(kwargs["timeout_s"])
        return ProcessResult(1, None, b"excluded from diagnostics", b"", True, False, 0)

    calls: list[object] = []
    monkeypatch.setattr(common, "probe_cli", timeout)
    monkeypatch.setattr(provider_probe, "read_resources", ResourceSample)
    with pytest.raises(scan.ScanError, match=r"^cx debug --help: timed_out \(60s per attempt\)$"):
        scan._probe("cx", ["fake"], ("debug", "--help"))
    assert calls == [60, 60]


def test_claude_subcommand_help_uses_flag_form_not_help_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def probe(peer: str, base: list[str], args: tuple[str, ...]) -> str:
        calls.append(args)
        return "Usage: claude"

    monkeypatch.setattr(scan, "_resolve", lambda peer: ["claude"])
    monkeypatch.setattr(scan, "_version", lambda peer, base: "1.0.0")
    monkeypatch.setattr(scan, "_probe", probe)
    scan._capture_peer("cc")
    assert calls == [("--help",)]
    assert all(not (args and args[0] == "help") for args in calls)


def test_cli_surface_used_by_is_sorted_posix_and_uncapped() -> None:
    sources = {
        "z\\cx.py": '"--model"',
        "peerhub/extensions/adapters/cx.py": '"--model"',
        "a.py": '"--model"',
    }
    paths = scan._references("--model", sources)
    assert paths == ["a.py", "peerhub/extensions/adapters/cx.py", "z/cx.py"]


def test_cli_surface_check_reports_complete_sorted_used_by(monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    empty, _ = scan._help_surface("Usage: provider", "provider")
    changed, _ = scan._help_surface("Options:\n  --model <NAME>  Select model", "provider")
    surface: scan.Surface = {"version": "1.0.0", "commands": {"": empty}}
    updated: scan.Surface = {"version": "1.0.0", "commands": {"": changed}}
    original_diff = scan._diff
    monkeypatch.setattr(scan, "_load", lambda path: {peer: surface for peer in scan.PEERS})
    monkeypatch.setattr(scan, "_capture", lambda path: None)
    monkeypatch.setattr(scan, "_load", lambda path: {peer: surface for peer in scan.PEERS})
    monkeypatch.setattr(scan, "_diff", lambda before, after, sources: original_diff(
        {peer: surface for peer in scan.PEERS}, {**{peer: surface for peer in scan.PEERS}, "cx": updated}, sources))
    monkeypatch.setattr(scan, "_source_text", lambda: {
        "peerhub/extensions/adapters/cx.py": '"--model"',
        **{f"peerhub/extensions/adapters/a{i:02}.py": '"--model"' for i in range(20)},
    })
    assert scan.main(["check"]) == 1
    used_by = capsys.readouterr().out.split("USED-BY\n", 1)[1]
    assert "peerhub/extensions/adapters/cx.py" in used_by
    assert used_by.index("adapters/a00.py") < used_by.index("adapters/cx.py")
    assert "adapters/a19.py" in used_by


def test_cli_surface_fake_executables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    fake = tmp_path / "fake_provider.py"
    fake.write_text("""import os
import sys

peer, *args = sys.argv[1:]
assert peer != 'agy' or os.environ['AGY_CLI_DISABLE_AUTO_UPDATE'] == '1'
if peer == 'codex':
    assert args[:2] == ['-c', 'check_for_update_on_startup=false']
    args = args[2:]
if args == ['--version']:
    print(peer, '1.0.1' if os.getenv('SCAN_CHANGED') else '1.0.0')
else:
    assert not os.getenv('SCAN_VERSION_ONLY')
    assert args.pop() == '--help'
    path = ' '.join(args)
    children = {
        '': 'inspect' if os.getenv('SCAN_CHANGED') else 'debug',
        'debug': 'tools', 'debug tools': 'list', 'debug tools list': 'all',
        'debug tools list all': 'beyond_limit', 'inspect': None,
    }
    print('Usage:', peer, path, file=sys.stderr)
    if children[path]:
        print('Commands:\\n  ' + children[path] + '  Next command', file=sys.stderr)
    print('Options:\\n  --model <NAME>  Choose the model', file=sys.stderr)
""", encoding="utf-8")
    baseline = tmp_path / "baseline"
    monkeypatch.setattr(scan, "BASELINE", baseline)
    monkeypatch.setattr(scan, "resolve_binary", lambda spec: [sys.executable, str(fake), spec.binary])
    monkeypatch.setenv("AGY_CLI_DISABLE_AUTO_UPDATE", "0")
    assert scan.main(["capture", "--out", str(tmp_path / "capture")]) == 0
    assert scan.main(["update"]) == 0
    for peer in scan.PEERS:
        path = baseline / f"{peer}.json"
        assert path.read_bytes() == (tmp_path / "capture" / path.name).read_bytes()
        data = json.loads(path.read_bytes())
        assert data["version"] == "1.0.0"
        assert set(data["commands"]) == {"", "debug", "debug tools", "debug tools list", "debug tools list all"}
    assert scan.main(["check"]) == 0
    monkeypatch.setenv("SCAN_VERSION_ONLY", "1")
    assert scan.main(["status"]) == 0
    monkeypatch.setenv("SCAN_CHANGED", "1")
    assert scan.main(["status"]) == 1
    assert "ag: version 1.0.0 -> 1.0.1" in capsys.readouterr().out
    monkeypatch.delenv("SCAN_VERSION_ONLY")
    assert scan.main(["check"]) == 1
    output = capsys.readouterr().out
    assert "cx debug: - command" in output and "cx inspect: + command" in output
    assert "USED-BY" in output
    used_by = output.split("USED-BY\n", 1)[1]
    assert "peerhub/extensions/adapters/cc.py" in used_by
    assert used_by.index("peerhub/extensions/adapters/ag.py") < used_by.index(
        "peerhub/extensions/adapters/cc.py")
    assert scan.main(["update"]) == 0
    assert scan.main(["check"]) == 0
