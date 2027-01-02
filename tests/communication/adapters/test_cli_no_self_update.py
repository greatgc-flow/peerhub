"""R-cli-no-self-update: every provider CLI that PeerHub launches runs with its self-update switched off, on every
launch path (ask, discover and transport probes, version and catalog reads, quota and account probes), and
`peerhub update` (the manual path) launches the CLIs untouched. Nothing is written to the user's own config, except agy's own update-check stamp (#1201)."""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import SPECS, CliRuntimeTarget
from peerhub.extensions.adapters.common import launch_environment
from peerhub.extensions.ask import ask
from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_probes import agy, claude, codex, common
from tests.communication.adapters.conftest import FAKE

ENV_NAMES = ("DISABLE_AUTOUPDATER", "AGY_CLI_DISABLE_AUTO_UPDATE")
CC_TURN_ENV_NAMES = ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "CLAUDE_CODE_DISABLE_AUTO_MEMORY")
CX_LEAD = ["-c", "check_for_update_on_startup=false"]
CX_PREFIX = [*CX_LEAD, "-c", "analytics.enabled=false"]
# kind -> (leading launch arguments, environment the CLI must see)
EXPECTED = {
    "cc": ([], {"DISABLE_AUTOUPDATER": "1", "AGY_CLI_DISABLE_AUTO_UPDATE": None}),
    "cx": (CX_PREFIX, {"DISABLE_AUTOUPDATER": None, "AGY_CLI_DISABLE_AUTO_UPDATE": None}),
    "ag": ([], {"DISABLE_AUTOUPDATER": None, "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}),
}


OWN_VAR = {"cc": "DISABLE_AUTOUPDATER", "ag": "AGY_CLI_DISABLE_AUTO_UPDATE"}  # the variable a kind's adapter sets


@pytest.fixture(autouse=True)
def clean_parent_env(monkeypatch):
    for name in (*ENV_NAMES, *CC_TURN_ENV_NAMES):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)  # no models.toml beneath a file


def test_each_adapter_owns_its_switch_and_shared_code_names_none():
    # #832: cc also carries the shared Git display pins, which are not a self-update switch.
    assert {name: value for name, value in SPECS["cc"].launch_env.items() if not name.startswith("GIT_")} == {
        "DISABLE_AUTOUPDATER": "1"} and SPECS["cc"].launch_args == ()
    assert SPECS["ag"].launch_env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1" and SPECS["ag"].launch_args == ()
    assert SPECS["cx"].launch_env == {} and SPECS["cx"].launch_args == tuple(CX_LEAD)


def test_launch_environment_overrides_whatever_the_parent_says_in_any_case():
    out = launch_environment(SPECS["cc"], {"disable_autoupdater": "0", "KEEP": "1"})
    assert {name: value for name, value in out.items() if not name.startswith("GIT_")} == {"KEEP": "1", "DISABLE_AUTOUPDATER": "1"}
    assert launch_environment(SPECS["cx"], {"KEEP": "1"}) == {"KEEP": "1"}


def _switch_log(tmp_path: Path) -> list[dict]:
    path = tmp_path / "switch.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@pytest.mark.parametrize("kind", ["cc", "cx", "ag"])
def test_ask_and_discover_launch_with_the_switch(tmp_path, monkeypatch, kind):
    if kind in OWN_VAR:  # the owner's own shell says the opposite; the switch is not negotiable
        monkeypatch.setenv(OWN_VAR[kind], "0")
    log = tmp_path / "switch.jsonl"
    runtime = CliRuntimeTarget(kind, tmp_path, command=[sys.executable, FAKE], timeout_s=120, writable=True,  # the workspace holds the logs
                               env_extra={"FAKE_KIND": kind, "FAKE_SWITCH_LOG": str(log)})
    assert runtime.discover()["available"] is True  # --version and --help
    assert ask(tmp_path / "core.db", kind, "question", stream_id="lane-1", request_id="r1", writable=True, runtime=runtime)["status"] == "delivered"
    entries = _switch_log(tmp_path)
    lead, env = EXPECTED[kind]
    assert len(entries) >= 3  # the two probes and the ask itself (an ag transport probe adds more)
    for entry in entries:
        assert entry["lead"] == lead and entry["env"] == env, entry
    assert {entry["args"][0] for entry in entries if entry["args"]} >= {"--version", "--help"}


@pytest.mark.parametrize("kind", ["cc", "cx"])
def test_an_account_environment_keeps_the_switch(tmp_path, kind):
    from peerhub.extensions.accounts import ROOT_VARS

    log = tmp_path / "switch.jsonl"
    account = SimpleNamespace(slot_id="slot-1")
    runtime = CliRuntimeTarget(kind, tmp_path, command=[sys.executable, FAKE], account=account,  # pyright: ignore[reportArgumentType]
                               env_extra={"FAKE_KIND": kind, "FAKE_SWITCH_LOG": str(log), **({OWN_VAR[kind]: "0"} if kind in OWN_VAR else {})})
    runtime.bind_account_env(SimpleNamespace(slot_id="slot-1", provider=kind, root_realpath=tmp_path))  # pyright: ignore[reportArgumentType]
    assert runtime._env[ROOT_VARS[kind]] == str(tmp_path)  # pyright: ignore[reportPrivateUsage]
    assert runtime.discover()["available"] is True
    lead, env = EXPECTED[kind]
    entries = _switch_log(tmp_path)
    assert entries and all(entry["lead"] == lead and entry["env"] == env for entry in entries)


def test_every_launch_starts_from_the_binary_plus_its_launch_arguments():
    cwd = Path(__file__).parent
    runtime = CliRuntimeTarget("ag", cwd, command=["agy-binary"], writable=True)
    assert runtime._launch_base() == ["agy-binary", *SPECS["ag"].launch_args]  # pyright: ignore[reportPrivateUsage]
    cx = CliRuntimeTarget("cx", cwd, command=["codex-binary"])
    assert cx._launch_base() == ["codex-binary", *CX_PREFIX]  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def spawned(monkeypatch):
    """Records every probe launch (command and env) and fails it before anything runs."""
    seen: list[tuple[list[str], dict[str, str] | None]] = []

    def record(*args, **options):
        command = args[0] if isinstance(args[0], list) else args[1]
        seen.append((list(command), options.get("env")))
        raise OSError("recorded, not launched")

    monkeypatch.setattr(common, "real_command", lambda peer, _sys=None: [f"{peer}-bin"])
    monkeypatch.setattr(common, "spawn_probe", record)
    monkeypatch.setattr(common, "run_text_probe", record)
    monkeypatch.setattr(agy, "_agy_cwd_refusal", lambda cwd: None)
    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    for var in OWN_VAR.values():  # the owner's own shell says the opposite; the switch is not negotiable
        monkeypatch.setenv(var, "0")
    return seen


class _Ids:
    def new_id(self, prefix: str) -> str:
        return f"{prefix}-1"


def _poll_all(sys_dir: Path) -> None:
    claude.poll_claude_usage(_Ids(), "i", "p", sys_dir=sys_dir)
    claude.poll_claude_account(sys_dir=sys_dir)
    codex.poll_codex_usage(_Ids(), "i", "p", sys_dir=sys_dir)
    codex.poll_codex_account(sys_dir=sys_dir)
    agy.poll_agy_usage(_Ids(), "i", "p", sys_dir=sys_dir)
    agy.poll_agy_account(sys_dir=sys_dir)


def test_every_quota_and_account_probe_launches_with_the_switch(spawned):
    _poll_all(Path(__file__).parent / "_sys")
    by_peer: dict[str, list[tuple[list[str], dict[str, str] | None]]] = {"cc": [], "cx": [], "ag": []}
    for command, env in spawned:
        by_peer[command[0].removesuffix("-bin")].append((command, env))
    assert {peer: len(rows) for peer, rows in by_peer.items()} == {"cc": 2, "cx": 2, "ag": 2}  # every probe of every peer
    for peer, rows in by_peer.items():
        lead, env = EXPECTED[peer]
        for command, probe_env in rows:
            assert command[1:1 + len(lead)] == lead, command
            assert probe_env is not None, command
            for name in ENV_NAMES:  # the parent says "0" for both (the fixture): forced where the adapter owns the name
                assert probe_env.get(name) == SPECS[peer].launch_env.get(name, "0"), command


def test_a_missing_cli_still_fails_closed_without_a_launch(monkeypatch):
    monkeypatch.setattr(common, "real_command", lambda peer, _sys=None: None)
    sys_dir = Path(__file__).parent / "_sys"
    assert common.launch_command("cx", sys_dir) is None
    rows = codex.poll_codex_usage(_Ids(), "i", "p", sys_dir=sys_dir)
    assert rows and all(row.evidence.state is EvidenceState.ABSENT for row in rows)


def test_the_version_probe_and_the_catalog_read_launch_with_the_switch(monkeypatch):
    from peerhub.extensions import profile_stats, quota_capture, quota_probes
    from peerhub.extensions.adapters.common import CliVersion

    cwd = Path(__file__).parent
    isolated_cwd = str(cwd / "isolated-probe-fixture")
    for module in (common, quota_probes):
        monkeypatch.setattr(module, "real_command", lambda peer, _sys=None: [f"{peer}-bin"])
    runs: list[tuple[list[str], dict[str, str]]] = []

    def version_probe(command, **options):
        runs.append((list(command), options["env"]))
        return subprocess.CompletedProcess(command, 0, "tool 1.2.3", "")

    monkeypatch.setattr(quota_probes, "run_text_probe", version_probe)
    monkeypatch.setattr(claude.ClaudeProbeLauncher, "_cwd", lambda *_: nullcontext(isolated_cwd))
    monkeypatch.setattr(common, "finish_probe", lambda *_: True)

    def spawn_version(_cancellation, command, **options):
        assert options["cwd"] == isolated_cwd and options["require_tree"] is True
        result = version_probe(command, **options)
        return SimpleNamespace(returncode=result.returncode, communicate=lambda **_: (result.stdout, result.stderr))

    monkeypatch.setattr(common, "spawn_probe", spawn_version)
    for kind in ("cc", "cx", "ag"):
        assert quota_capture._probe_cli_version(kind, None) == "1.2.3"  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(profile_stats, "real_command", lambda peer, _sys=None: [f"{peer}-bin"])

    def profile_version(command, **options):
        runs.append(([*command, "--version"], options["env"]))
        return CliVersion("1.2.3")

    monkeypatch.setattr(profile_stats, "run_version_probe", profile_version)
    for kind in ("cc", "cx", "ag"):
        assert profile_stats._installed_version(kind, cwd) == ("1.2.3", None)  # pyright: ignore[reportPrivateUsage]

    def catalog(command, **options):
        runs.append((list(command), options["env"]))
        out = '{"models": [{"slug": "m1"}]}' if command[0] == "cx-bin" else "m1\tModel One\n"
        return subprocess.CompletedProcess(command, 0, out, "")

    monkeypatch.setattr(profile_stats, "run_text_probe", catalog)
    assert profile_stats.installed_models("cx", cwd) == {"m1"} and profile_stats.installed_models("ag", cwd) == {"m1"}
    version_commands = [
        ["cc-bin", "--version"], ["cx-bin", *CX_PREFIX, "--version"], ["ag-bin", "--version"],
    ]
    assert [command for command, _ in runs] == [
        ["cc-bin", "--setting-sources=", "--version"], *version_commands[1:], *version_commands,
        ["cx-bin", *CX_PREFIX, "debug", "models"], ["ag-bin", "models"]]
    for (command, env), peer in zip(runs, ("cc", "cx", "ag", "cc", "cx", "ag", "cx", "ag"), strict=True):
        assert {name: env.get(name) for name in ENV_NAMES} == EXPECTED[peer][1], command
        assert all(name not in env for name in CC_TURN_ENV_NAMES), command


def test_the_model_ping_tool_launches_with_the_switch(monkeypatch):
    from peerhub.extensions.adapters.profiles import enabled_launch_options
    from peerhub.extensions.adapters.process import ProcessResult
    from tools import model_ping

    seen: list[tuple[list[str], dict[str, str]]] = []

    def run(command, **options):
        seen.append((list(command), options["env"]))
        return ProcessResult(pid=1, returncode=0, stdout=b"{}", stderr=b"", timed_out=False,
                             output_exceeded=False, duration_s=0)

    monkeypatch.setattr(model_ping, "run_bounded", run)
    cwd = Path(__file__).parent
    for peer in ("cc", "cx", "ag"):
        model_ping.PINGS[peer]("m-test", None, cwd, [SPECS[peer].binary], enabled_launch_options(peer, cwd))
    ((cc, cc_env), (cx, _), (ag, _)) = seen
    assert cc[-3:] == ["--strict-mcp-config", "--disable-slash-commands", "--no-chrome"]
    assert {name: cc_env.get(name) for name in CC_TURN_ENV_NAMES} == dict.fromkeys(CC_TURN_ENV_NAMES, "1")
    assert cx[:6] == ["codex", *CX_PREFIX, "exec"]
    assert cx[-12:] == [
        "--disable", "apps", "--disable", "plugins", "--disable", "browser_use", "--disable", "computer_use",
        "--disable", "image_generation", "--disable", "tool_suggest",
    ]
    assert ag[-1] == "--disable-slash-commands"
    for (_, env), peer in zip(seen, ("cc", "cx", "ag")):
        assert {name: env.get(name) for name in ENV_NAMES} == EXPECTED[peer][1]


def test_peerhub_update_launches_the_clis_untouched(monkeypatch, capsys):
    from peerhub.cli import update
    from peerhub.cli.app import main
    from peerhub.extensions.adapters import common as adapter_common, process

    launched: list[tuple[tuple[str, ...], Mapping[str, str]]] = []
    monkeypatch.setattr(common, "real_command", lambda peer: [{"cx": "codex", "cc": "claude", "ag": "agy"}[peer]])
    monkeypatch.setattr(update.shutil, "which", lambda exe: None)
    monkeypatch.setattr(update, "urlopen", lambda request, *, timeout: (_ for _ in ()).throw(TimeoutError("offline")))

    def run(argv, **kwargs):
        launched.append((tuple(argv), kwargs["env"]))
        return process.ProcessResult(pid=1, returncode=1, stdout=b"", stderr=b"", timed_out=False,
                                     output_exceeded=False, duration_s=0)

    monkeypatch.setattr(adapter_common, "run_bounded", run)
    monkeypatch.setattr(process, "run_bounded", run)
    assert main(["update", "--check", "--json"]) == 0
    capsys.readouterr()
    assert [argv for argv, _ in launched] == [
        ("codex", "--version"), ("claude", "--version"), ("agy", "--version"), ("codex", "debug", "models", "--bundled"),
    ]
    for argv, env in launched:
        assert set(argv).isdisjoint({"-c", "check_for_update_on_startup=false", "--strict-mcp-config", "--disable-slash-commands", "--disable"}), argv
        assert all(name not in env for name in (*ENV_NAMES, *CC_TURN_ENV_NAMES)), argv


def test_the_agy_usage_and_credits_probes_carry_the_switch(spawned):
    """#1201: the quota launches that spawned agy's updater (`-p /usage`) do carry the switch; agy 1.5.32 ignores it in
    print mode, which diag reports (test_ag_self_update.py)."""
    sys_dir = Path(__file__).parent / "_sys"
    agy.poll_agy_usage(_Ids(), "i", "p", sys_dir=sys_dir)
    agy.poll_agy_account(sys_dir=sys_dir)
    assert [command[:3] for command, _ in spawned] == [["ag-bin", "-p", "/usage"], ["ag-bin", "-p", "/credits"]]
    assert all(env is not None and env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1" for _, env in spawned)


def test_the_instruction_diag_version_probe_carries_the_switch(monkeypatch, tmp_path):
    from peerhub.extensions import diag_instructions
    from peerhub.extensions.adapters.common import CliVersion

    seen: list[Mapping[str, str]] = []

    def probe(command, *, env, **_options):
        seen.append(env)
        return CliVersion("1.5.32")

    monkeypatch.setattr(diag_instructions, "resolve_binary", lambda spec: ["ag-bin"])
    monkeypatch.setattr(diag_instructions, "read_cached_cli_version", lambda command, env: None)
    monkeypatch.setattr(diag_instructions, "cached_cli_version", lambda command, env, run, **_options: run())
    monkeypatch.setattr(diag_instructions, "run_version_probe", probe)
    assert diag_instructions._ag_version(tmp_path, {"AGY_CLI_DISABLE_AUTO_UPDATE": "0"}) == "1.5.32"  # pyright: ignore[reportPrivateUsage]
    assert [env["AGY_CLI_DISABLE_AUTO_UPDATE"] for env in seen] == ["1"]
