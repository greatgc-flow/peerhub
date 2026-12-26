"""#978: cx asks ignore Codex execpolicy rules, and refuse when that would drop a non-allow rule."""
from __future__ import annotations

from pathlib import Path

import pytest

from peerhub.extensions.adapters import cli_runtime, cx, cx_rules
from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.cx_rules import (
    KEEP_RULES_ENV, KEEP_RULES_OPTION, RulesRefusal, blocking_decisions, check_rules, rule_directories,
)
from peerhub.extensions.runtime_contract import PrespawnError
from tests.communication.adapters.test_native_delivery_characterization import CX, Tape

pytestmark = [pytest.mark.unit]

ALLOW = 'prefix_rule(pattern=["git", "push"], decision="allow")\nprefix_rule(pattern=["python", "-m", "pytest"])\n'
FORBID = '# a comment: decision="prompt"\nprefix_rule(pattern=["rm"], decision="forbidden")\n'


def _layout(tmp_path: Path, *, user: str | None = None, project: str | None = None) -> tuple[Path, dict[str, str]]:
    home, workspace = tmp_path / "codex-home", tmp_path / "repo" / "sub"
    workspace.mkdir(parents=True)
    if user is not None:
        (home / "rules").mkdir(parents=True)
        (home / "rules" / "default.rules").write_text(user, encoding="utf-8")
    if project is not None:
        (tmp_path / "repo" / ".codex" / "rules").mkdir(parents=True)
        (tmp_path / "repo" / ".codex" / "rules" / "team.rules").write_text(project, encoding="utf-8")
    return workspace, {"CODEX_HOME": str(home)}


def _deliver(monkeypatch, workspace: Path, env: dict[str, str], *, writable: bool = False):
    tape = Tape(CX.encode())
    monkeypatch.setattr(cli_runtime, "BoundedProcess", tape)
    target = CliRuntimeTarget("cx", workspace, command=["fake.exe"], env_extra=env, writable=writable)
    events = list(target.deliver("session", type("R", (), {"body": "question"})(), []))
    return tape.launches[0][0] if tape.launches else None, events, target


def test_allow_only_rules_launch_with_ignore_rules(tmp_path, monkeypatch):
    workspace, env = _layout(tmp_path, user=ALLOW, project=ALLOW)
    check_rules(workspace, env)
    argv, events, target = _deliver(monkeypatch, workspace, env)
    assert argv is not None and "--ignore-rules" in argv and "web_search='disabled'" in argv
    assert "execpolicy_rules" not in events[-1][1]
    assert not [note for note in target.evidence if note["event"] == "execpolicy_rules"]


@pytest.mark.parametrize("where", ["user", "project"])
def test_a_forbidden_rule_refuses_before_launch(tmp_path, monkeypatch, where):
    workspace, env = _layout(tmp_path, **{where: FORBID})
    with pytest.raises(RulesRefusal, match=r"(default|team)\.rules has forbidden rules"):
        check_rules(workspace, env)
    tape = Tape(CX.encode())
    monkeypatch.setattr(cli_runtime, "BoundedProcess", tape)
    target = CliRuntimeTarget("cx", workspace, command=["fake.exe"], env_extra=env)
    with pytest.raises(PrespawnError, match=f"--ignore-rules for sandbox safety.*{KEEP_RULES_ENV}=1"):
        list(target.deliver("session", type("R", (), {"body": "question"})(), []))
    assert tape.launches == []


def test_prompt_and_single_quoted_decisions_refuse(tmp_path):
    workspace, env = _layout(tmp_path, user="prefix_rule(pattern=['curl'], decision = 'prompt')\n")
    with pytest.raises(RulesRefusal, match="prompt rules"):
        check_rules(workspace, env)


def test_unreadable_rules_file_refuses(tmp_path, monkeypatch):
    workspace, env = _layout(tmp_path, user=ALLOW)
    original = Path.open

    def deny(self, *args, **kwargs):
        if self.suffix == ".rules":
            raise PermissionError(13, "Access is denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    with pytest.raises(RulesRefusal, match="cannot read Codex rules file .*default.rules"):
        check_rules(workspace, env)


def test_env_opt_out_launches_without_ignore_rules_and_says_so(monkeypatch):
    def forbidden_rules(*args):
        raise RulesRefusal("default.rules has forbidden rules")

    def unexpected_scratch(*args, **kwargs):
        pytest.fail("the keep-rules test must not allocate real scratch")

    monkeypatch.setattr(cx_rules, "check_rules", forbidden_rules)
    monkeypatch.setattr(cx, "allocate_ask_scratch", unexpected_scratch)
    monkeypatch.setattr(cli_runtime, "allocate_ask_scratch", unexpected_scratch)
    monkeypatch.setattr(CxSpec, "prepare_test_scratch",
                        lambda self, stack, *, roots, **kwargs: (roots, None, "grant_disabled", None))
    workspace = Path(__file__).parent
    argv, events, target = _deliver(monkeypatch, workspace, {KEEP_RULES_ENV: "1"}, writable=True)
    assert argv is not None and "--ignore-rules" not in argv
    assert events[-1][1]["execpolicy_rules"] == {"status": "kept", "reason": f"{KEEP_RULES_ENV}=1"}
    assert [note["status"] for note in target.evidence if note["event"] == "execpolicy_rules"] == ["kept"]


def test_argv_honours_the_keep_option_on_fresh_and_resume():
    spec = CxSpec()
    keep = frozenset({KEEP_RULES_OPTION})
    for session in (None, "opaque.A_1:-"):
        assert "--ignore-rules" in spec.argv(None, None, "q", False, session)
        assert "--ignore-rules" not in spec.argv(None, None, "q", False, session, options=keep)


# ---- finding 1: only a provably literal "allow" passes; anything the scanner cannot classify refuses


@pytest.mark.parametrize("text", [
    ALLOW,
    "prefix_rule(pattern=['git'], decision = 'allow', justification='ok')\n",
    "# decision=\"forbidden\" in a comment is not code\nprefix_rule(pattern=['ls'])\n",
    "",
])
def test_scanner_accepts_only_provable_allow(text):
    assert blocking_decisions(text) == []


@pytest.mark.parametrize(("text", "reason"), [
    ('prefix_rule(pattern=["rm"], decision=("forbidden"))\n', "forbidden rules"),
    ('d = "forbidden"\nprefix_rule(pattern=["rm"], decision = d)\n', 'not the literal "allow"'),
    ('prefix_rule(pattern=["rm"], decision="for" + "bidden")\n', 'not the literal "allow"'),
    ('prefix_rule(pattern=["rm"], decision=("allow"))\n', 'not the literal "allow"'),
    ('prefix_rule(pattern=["rm"], decision="al" "low")\n', 'not the literal "allow"'),
    ('prefix_rule(pattern=["rm"], decision=r"allow")\n', 'not the literal "allow"'),
    ('prefix_rule(["rm"], "forbidden")\n', "positional decision"),
    ('prefix_rule(pattern=["rm"], **{"decision": "forbidden"})\n', "keyword unpacking"),
    ('args = (["rm"], "forbidden")\nprefix_rule(*args)\n', "argument unpacking"),
    ('rule = prefix_rule\nrule(pattern=["rm"])\n', "indirect use of prefix_rule"),
    ('def deny(p, decision):\n    prefix_rule(pattern=p)\n', "decision parameter"),
    ('load("other.rules", "x")\n', "load()"),
    ('prefix_rule(pattern=["rm"], decision=\n', "unparseable"),
])
def test_scanner_refuses_anything_not_provably_allow(text, reason):
    blocking = blocking_decisions(text)
    assert blocking and reason in "; ".join(blocking)


def test_unclassifiable_rule_file_refuses_and_names_the_file(tmp_path):
    workspace, env = _layout(tmp_path, user='prefix_rule(pattern=["rm"], decision = d)\n')
    with pytest.raises(RulesRefusal, match=r"default\.rules has a decision that is not the literal"):
        check_rules(workspace, env)


# ---- finding 2: CODEX_HOME resolution and absence


def test_relative_codex_home_resolves_against_the_workspace_not_peerhub_cwd(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    (workspace / "rel-home" / "rules").mkdir(parents=True)
    (workspace / "rel-home" / "rules" / "default.rules").write_text(FORBID, encoding="utf-8")
    elsewhere = tmp_path / "peerhub-cwd"
    (elsewhere / "rel-home" / "rules").mkdir(parents=True)
    (elsewhere / "rel-home" / "rules" / "default.rules").write_text(ALLOW, encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    env = {"CODEX_HOME": "rel-home"}
    assert rule_directories(workspace, env)[0] == workspace.resolve() / "rel-home" / "rules"
    with pytest.raises(RulesRefusal, match=r"rel-home.rules.default\.rules has forbidden rules"):
        check_rules(workspace, env)


def test_missing_rules_folder_is_no_rules_but_a_file_in_its_place_refuses(tmp_path):
    workspace, env = _layout(tmp_path)
    check_rules(workspace, env)  # CODEX_HOME/rules does not exist
    Path(env["CODEX_HOME"]).mkdir()
    (Path(env["CODEX_HOME"]) / "rules").write_text("not a folder", encoding="utf-8")
    with pytest.raises(RulesRefusal, match="cannot list Codex rules folder"):
        check_rules(workspace, env)


def test_unlistable_rules_folder_refuses(tmp_path, monkeypatch):
    workspace, env = _layout(tmp_path, user=ALLOW)
    original = Path.iterdir

    def deny(self):
        if self.name == "rules" and self.parent.name == "codex-home":
            raise PermissionError(13, "Access is denied")
        return original(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", deny)
        with pytest.raises(RulesRefusal, match="cannot list Codex rules folder .*Access is denied"):
            check_rules(workspace, env)


# ---- finding 3: keep-rules is single-ask only


def test_keep_rules_refuses_chains_at_binding_and_delivery(tmp_path, monkeypatch):
    workspace, env = _layout(tmp_path, user=ALLOW)
    target = CliRuntimeTarget("cx", workspace, command=["fake.exe"], env_extra=env)
    target.read_only_chain_binding()  # without the opt-out a chain binds
    keep = {**env, KEEP_RULES_ENV: "1"}
    target = CliRuntimeTarget("cx", workspace, command=["fake.exe"], env_extra=keep)
    with pytest.raises(PrespawnError, match=f"{KEEP_RULES_ENV}=1 applies to a single ask only"):
        target.read_only_chain_binding()
    tape = Tape(CX.encode())
    monkeypatch.setattr(cli_runtime, "BoundedProcess", tape)
    target.require_chain_workspace(str(workspace.resolve()))
    with pytest.raises(PrespawnError, match="single ask only"):
        list(target.deliver("session", type("R", (), {"body": "question"})(), []))
    assert tape.launches == []


# ---- finding 4: the tools that launch cx use the same guard


def test_model_ping_cx_refuses_before_launch_and_honours_keep_rules(tmp_path, monkeypatch):
    from tools import model_ping

    workspace, env = _layout(tmp_path, user=FORBID)
    monkeypatch.setenv("CODEX_HOME", env["CODEX_HOME"])
    launched: list[list[str]] = []
    monkeypatch.setattr(model_ping, "_turn", lambda peer, command, args, cwd, options: (
        launched.append(args), (model_ping.subprocess.CompletedProcess(args, 0, "", ""), False))[1])
    observed = model_ping.ping_cx("gpt-x", None, workspace, ["codex"], frozenset())
    assert launched == [] and observed.cause is not None and "default.rules has forbidden rules" in observed.cause
    monkeypatch.setenv(KEEP_RULES_ENV, "1")
    model_ping.ping_cx("gpt-x", None, workspace, ["codex"], frozenset())
    assert len(launched) == 1 and "--ignore-rules" not in launched[0] and "web_search='disabled'" in launched[0]
    assert launched[0][launched[0].index("approval_policy='never'") - 1] == "-c"


def test_launch_probe_cx_refuses_before_launch(tmp_path, monkeypatch):
    from peerhub.extensions import launch_probe

    workspace, env = _layout(tmp_path, project=FORBID)
    launched: list[list[str]] = []
    monkeypatch.setattr(launch_probe, "resolve_binary", lambda spec: ["codex"])
    monkeypatch.setattr(launch_probe, "launch_option_states", lambda peer, cwd: {})
    monkeypatch.setattr(launch_probe, "run_bounded", lambda argv, **kwargs: launched.append(argv))
    with pytest.raises(RulesRefusal, match=r"team\.rules has forbidden rules"):
        launch_probe._launch("cx", "ephemeral", workspace, "PONG", env=env)
    assert launched == []


# ---- finding 5: the public ask result and the receipt carry the evidence, fresh and replayed


def test_ask_result_and_receipt_carry_execpolicy_rules_fresh_and_replayed(tmp_path):
    import argparse
    import json

    from peerhub.cli.ask_receipts import _receipt_bytes
    from peerhub.extensions.ask import ask
    from tests.communication.fakes import FakeRuntimeTarget

    kept = {"status": "kept", "reason": f"{KEEP_RULES_ENV}=1"}
    rt = FakeRuntimeTarget()
    rt.script_deliver(("started", "exec-cx-kept"), ("terminal", {"response": "PONG", "execpolicy_rules": kept}))
    fresh = ask(tmp_path / "core.db", "cx", "ping", runtime=rt)
    replay = ask(tmp_path / "core.db", "cx", "ping", request_id=fresh["request_id"], runtime=rt)
    args = argparse.Namespace(task_class=None, expect_paths=None)
    assert fresh["status"] == "delivered" and replay["status"] == "recovered_terminal"
    for result in (fresh, replay):
        assert result["execpolicy_rules"] == kept
        (row,) = json.loads(_receipt_bytes(args, result))["rows"]
        assert row["execpolicy_rules"] == "kept"
