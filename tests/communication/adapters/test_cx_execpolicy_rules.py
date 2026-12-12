"""#978: cx asks ignore Codex execpolicy rules, and refuse when that would drop a non-allow rule."""
from __future__ import annotations

from pathlib import Path

import pytest

from peerhub.extensions.adapters import cli_runtime
from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.cx_rules import KEEP_RULES_ENV, KEEP_RULES_OPTION, RulesRefusal, check_rules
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


def _deliver(monkeypatch, workspace: Path, env: dict[str, str]):
    tape = Tape(CX.encode())
    monkeypatch.setattr(cli_runtime, "BoundedProcess", tape)
    target = CliRuntimeTarget("cx", workspace, command=["fake.exe"], env_extra=env)
    events = list(target.deliver("session", type("R", (), {"body": "question"})(), []))
    return tape.launches[0][0] if tape.launches else None, events, target


def test_allow_only_rules_launch_with_ignore_rules(tmp_path, monkeypatch):
    workspace, env = _layout(tmp_path, user=ALLOW, project=ALLOW)
    check_rules(workspace, env)
    argv, events, target = _deliver(monkeypatch, workspace, env)
    assert argv is not None and "--ignore-rules" in argv and 'web_search="disabled"' in argv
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


def test_env_opt_out_launches_without_ignore_rules_and_says_so(tmp_path, monkeypatch):
    workspace, env = _layout(tmp_path, user=FORBID)
    argv, events, target = _deliver(monkeypatch, workspace, {**env, KEEP_RULES_ENV: "1"})
    assert argv is not None and "--ignore-rules" not in argv
    assert events[-1][1]["execpolicy_rules"] == {"status": "kept", "reason": f"{KEEP_RULES_ENV}=1"}
    assert [note["status"] for note in target.evidence if note["event"] == "execpolicy_rules"] == ["kept"]


def test_argv_honours_the_keep_option_on_fresh_and_resume():
    spec = CxSpec()
    keep = frozenset({KEEP_RULES_OPTION})
    for session in (None, "opaque.A_1:-"):
        assert "--ignore-rules" in spec.argv(None, None, "q", False, session)
        assert "--ignore-rules" not in spec.argv(None, None, "q", False, session, options=keep)
