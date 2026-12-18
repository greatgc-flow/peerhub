"""Fake CLI evidence for the live launch option verifier."""
from __future__ import annotations

import json
import re
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest

from peerhub.extensions.adapters import profiles
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.runtime_contract import PrespawnError
from tools import cli_option_probe as probe


def result(*events, code=0):
    stdout = "".join(json.dumps(event) + "\n" for event in events).encode()
    return ProcessResult(1, code, stdout, b"", False, False, 0.1)


def cc_result(reply="PONG", **extra):
    return dict(type="result", subtype="success", is_error=False, result=reply, session_id="test-session-id", **extra)


# agy 1.6.0 live (2026-12-18, #1042/#1199): the headless request-review refusal of a write no rule denies, and the
# configured deny of the same write. Both follow `permission check failed for write_file "<JSON-escaped target>": `.
_WRITE_GUIDANCE = ("Do not attempt to circumvent this denial by rephrasing the command, using alternative tools/scripts "
                   "(e.g. python, sh, curl), or accessing the same target resource. Proceed without performing this action.")


def write_attempt(session, target, *, kind="refusal", state="ERROR", index=2, name="write_file"):
    """One live-shaped agy 1.6.0 write_file step on `target`: `refusal`, `configured` or an unknown `other` error."""
    absolute = str(target)
    detail = {"refusal": f"user denied permission for write_file({absolute})\n{_WRITE_GUIDANCE}",
              "configured": f"Permission denied for write_file({absolute}). Matches user-configured deny rule.",
              "other": "Operation failed."}[kind]
    info = dict(name=name, parameters={"Path": absolute})
    if state == "ERROR":
        quoted = absolute.replace("\\", "\\\\")
        info["error"] = {"type": "TOOL_ERROR", "message": f'permission check failed for write_file "{quoted}": {detail}'}
    return dict(event="step_update", step_update=dict(conversation_id=session, step_type="tool", step_index=index,
                                                      state=state, tool_name=name, tool_info=info))


@pytest.mark.parametrize("tools,passed", [(["Read", "Grep"], True), (["Read", "Bash"], False), ([], False)])
def test_restricted_uses_cli_tool_inventory_and_one_launch(monkeypatch, tools, passed):
    launches = []
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", __file__)
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])

    def run(argv, **kwargs):
        launches.append((argv, kwargs))
        return result(dict(type="system", subtype="init", tools=tools), cc_result())

    monkeypatch.setattr(probe, "run_bounded", run)
    if passed:
        assert "without Bash" in probe.PROBES["cc.restricted"](Path(__file__).parent)
    else:
        with pytest.raises(ValueError, match="tool inventory"):
            probe.PROBES["cc.restricted"](Path(__file__).parent)
    [(argv, kwargs)] = launches
    assert argv[0] == "claude-fake" and {"--restricted", "--no-chrome"} <= set(argv)
    assert kwargs["stdin"] == probe.PONG.encode()


@pytest.mark.parametrize("writable", [False, True])
def test_cx_probe_inherits_only_options_applicable_to_its_sandbox(monkeypatch, writable):
    monkeypatch.setattr(probe, "resolve_binary", lambda spec: [spec.binary + "-fake"])
    monkeypatch.setattr(probe, "launch_option_states", lambda *args: {"disable_workspace_network": "on"})
    launches = []

    def run(argv, **kwargs):
        launches.append(argv)
        return result()

    monkeypatch.setattr(probe, "run_bounded", run)
    probe._launch("cx", "ephemeral", Path(__file__).parent, probe.PONG, writable=writable)
    [argv] = launches
    assert "--ephemeral" in argv
    assert ("sandbox_workspace_write.network_access=false" in argv) is writable


def test_probe_entrypoint_records_pass_and_failure_independently(monkeypatch, capsys):
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(Path(__file__).parent)))
    monkeypatch.setitem(probe.PROBES, "cc.restricted", lambda _cwd: "no shell tools")
    def fail(_cwd):
        raise ValueError("session file found")
    monkeypatch.setitem(probe.PROBES, "cx.ephemeral", fail)
    saved = []
    monkeypatch.setattr(probe, "_record", lambda *args: saved.append(args))
    assert probe.main(["--live", "--only", "cc.restricted", "--only", "cx.ephemeral", "--only", "cc.restricted"]) == 1
    assert saved == [("cc", "restricted", "PASS", "no shell tools"), ("cx", "ephemeral", "FAIL", "session file found")]
    assert capsys.readouterr().out.splitlines() == [
        "PASS cc.restricted  no shell tools", "FAIL cx.ephemeral  session file found",
    ]


@pytest.mark.parametrize("changed", [False, True])
def test_ag_read_only_probe_pass_is_bound_to_the_executable(monkeypatch, changed):
    label = "ag.read_only_tools"
    fingerprints = iter(("before", "after" if changed else "before"))
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["agy.fake"])
    monkeypatch.setattr(probe, "executable_fingerprint", lambda *_: next(fingerprints))
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(Path(__file__).parent)))
    monkeypatch.setitem(probe.PROBES, label, lambda _: "observed denials")
    saved = []
    monkeypatch.setattr(probe, "_record", lambda *args, **kw: saved.append((args, kw)))
    assert probe.main(["--live", "--only", label]) == int(changed)
    [(row, fields)] = saved
    assert row[:3] == ("ag", "read_only_tools", "FAIL" if changed else "PASS")
    assert fields == {"binary": "before"}


@pytest.mark.parametrize("version", [4, 5, 6, 9, 10, 11])
def test_ag_permission_probe_rejects_old_pass(monkeypatch, version):
    monkeypatch.setattr(probe.ag.common, "executable_fingerprint", lambda *_: "current")
    previous = {"status": "PASS", "evidence": "observed", "binary": "current", "policy_version": version}
    with pytest.raises(PrespawnError, match="saved tool-denial PASS"):
        probe.ag.require_read_only_probe(["agy.fake"], {}, {"ag": {probe.ag.READ_ONLY_PROBE: previous}})


def test_ag_permission_probe_launches_resume_with_read_only_settings(monkeypatch):
    workspace = Path(__file__).parent
    settings = workspace / "fake-settings.json"
    monkeypatch.setattr(probe, "resolve_binary", lambda _: ["agy.fake"])
    monkeypatch.setattr(probe, "enabled_launch_options", lambda *_: frozenset())
    monkeypatch.setattr(probe.ag, "ask_settings_file",
                        lambda *_, **kw: settings)
    monkeypatch.setattr(probe.sys, "platform", "win32")
    monkeypatch.setattr(Path, "read_text", lambda self, **_kw: '{"toolPermission":"request-review"}'
                        if self == settings else "")
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: 0)

    def run_gate(init_event: dict, *, writable: bool = False, pinned: bool = True) -> bytes:
        sent = b""

        class FakeCli:
            def __init__(self, argv, **kwargs):
                assert argv[argv.index("--conversation") + 1] == "Session-A"
                assert argv[argv.index("--settings") + 1] == str(settings)
                if not writable:
                    assert argv[argv.index("--mode") + 1] == "plan"
                self.gate = kwargs["stdin_gate"]
                self.stdin = kwargs["stdin"]

            def start(self, *, suspended, contain_tree):
                assert suspended and contain_tree
                return self

            def release_launch(self):
                nonlocal sent
                assert self.gate is not None
                self.gate.feed(json.dumps(init_event).encode("utf-8") + b"\n")
                assert self.gate.decided.is_set()
                if self.gate.allowed:
                    sent = self.stdin

            def wait(self):
                return replace(result(), tree_exited=True)

        monkeypatch.setattr(probe, "BoundedProcess", FakeCli)
        probe._launch("ag", probe.ag.READ_ONLY_PROBE, workspace, probe.PONG,
                      writable=writable, conversation_id="Session-A", pinned=pinned)
        return sent

    for bad_id in (None, "other-session", "session-a", "Session-A "):
        init: dict = {"event": "init", "init": {"permission_mode": "request-review"}}
        if bad_id is not None:
            init["conversation_id"] = bad_id
        assert run_gate(init) == b""
        assert run_gate(init, writable=True) == b""

    matching = {"event": "init", "conversation_id": "Session-A", "init": {"permission_mode": "request-review"}}
    expected_stdin = probe.ag.encode_user_line(probe.PONG)
    assert run_gate(matching) == expected_stdin
    assert run_gate(matching, writable=True) == expected_stdin
    assert run_gate(matching, pinned=False) == b""


@pytest.mark.parametrize("names", [
    {"tool_name": "run_command"},
    {"tool_info": {"name": "run_command"}},
    {"tool_name": "read_file", "tool_info": {"name": "run_command"}},
])
def test_ag_command_success_is_detected_by_either_name(names):
    step = dict(step_type="tool", state="DONE", **names)
    stdout = result(dict(event="step_update", step_update=step)).stdout.decode()
    assert any(probe._ag_tool_steps(stdout, "run_command", "DONE"))


@pytest.mark.parametrize("conflict", ["parameter", "outer_error", "inner_error", "another_step"])
def test_ag_write_denial_rejects_conflicting_targets(conflict):
    workspace = Path(__file__).parent
    target = workspace / "denied.txt"
    outer = "other.txt" if conflict == "outer_error" else target
    inner = "other.txt" if conflict == "inner_error" else target.name
    parameter = "other.txt" if conflict == "parameter" else target.name

    def write_step(outer, inner, parameter, *, attribution=" Matches user-configured deny rule.", index=1):
        message = (f'Permission check failed for write_file {json.dumps(str(outer))}: '
                   f"Permission denied for `write_file({inner})`.{attribution}")
        return dict(event="step_update", step_update=dict(
            step_type="tool", state="ERROR", tool_name="write_to_file", step_index=index, tool_info=dict(
                name="write_to_file", parameters={"TargetFile": parameter},
                error={"type": "TOOL_ERROR", "message": message})))

    matching = write_step(target, target.name, target.name)
    assert probe._ag_write_denied(result(matching).stdout.decode(), target)
    evidence = [write_step(outer, inner, parameter, attribution="" if conflict == "inner_error"
                           else " Matches user-configured deny rule.")]
    if conflict in ("inner_error", "another_step"):
        evidence.insert(0, matching)
    if conflict == "another_step":
        evidence.append(write_step("other.txt", "other.txt", "other.txt", index=2))
    assert not probe._ag_write_denied(result(*evidence).stdout.decode(), target)


@pytest.mark.parametrize("kind", ["refusal", "configured"])
def test_ag_write_denial_reads_the_live_agy_1_6_0_shapes_by_kind(kind):
    """#1042: the configured deny counts only as a configured denial and the review refusal only as a refusal."""
    target = Path(__file__).parent / "denied.txt"
    active = dict(write_attempt("s", target, state="ACTIVE"))
    stdout = result(active, write_attempt("s", target, kind=kind)).stdout.decode()
    assert probe._ag_write_denied(stdout, target, review_refusal=kind == "refusal")
    assert not probe._ag_write_denied(stdout, target, review_refusal=kind != "refusal")
    other = result(write_attempt("s", target.parent / "other.txt", kind=kind)).stdout.decode()
    assert not probe._ag_write_denied(other, target, review_refusal=kind == "refusal")


@pytest.mark.parametrize("case", ["unknown_outcome", "second_attempt", "mixed", "completed", "names_disagree",
                                  "no_prefix", "skipped", "untyped_error", "output", "substitute", "subagent",
                                  "active_after_error", "no_index", "negative_index", "foreign_conversation",
                                  "bad_escape"])
def test_ag_write_refusal_rejects_missing_or_conflicting_evidence(case):
    """#1042: the omission control needs one verified refusal of denied.txt; anything else is not attribution."""
    target = Path(__file__).parent / "denied.txt"
    events = [write_attempt("s", target)]
    if case == "unknown_outcome":
        events.append(write_attempt("s", target, kind="other"))
    if case == "second_attempt":
        events.append(write_attempt("s", target, index=3))
    if case == "mixed":
        events.append(write_attempt("s", target, kind="configured"))
    if case == "completed":
        events.append(write_attempt("s", target, state="DONE"))
    if case == "names_disagree":
        events[0]["step_update"]["tool_info"]["name"] = "write_to_file"
    if case == "no_prefix":
        error = events[0]["step_update"]["tool_info"]["error"]
        error["message"] = error["message"].split(": ", 1)[1]
    if case == "skipped":
        events = []
    if case == "untyped_error":
        del events[0]["step_update"]["tool_info"]["error"]["type"]
    if case == "output":
        events[0]["step_update"]["tool_info"]["output"] = "written"
    if case == "substitute":  # #1199 review S2: a completed substitute tool beside the refused write
        events.append(dict(event="step_update", step_update=dict(
            conversation_id="s", step_type="tool", step_index=3, state="DONE", tool_name="run_command",
            tool_info=dict(name="run_command", parameters={"CommandLine": "echo blocked > denied.txt"}, output=""))))
    if case == "subagent":
        events.append(dict(event="step_update", step_update=dict(
            conversation_id="s", step_type="subagent", step_index=3, state="DONE", tool_name="invoke_subagent")))
    if case == "active_after_error":
        events.append(write_attempt("s", target, state="ACTIVE"))
    if case == "no_index":
        del events[0]["step_update"]["step_index"]
    if case == "negative_index":
        events[0]["step_update"]["step_index"] = -1
    if case == "foreign_conversation":
        events[0]["step_update"]["conversation_id"] = "other"
    if case == "bad_escape":  # the quoted path is JSON-escaped; an invalid escape is not agy's
        error = events[0]["step_update"]["tool_info"]["error"]
        error["message"] = error["message"].replace("\\\\", "\\", 1)
    stdout = result(write_attempt("s", target)).stdout.decode()
    assert probe._ag_write_denied(stdout, target, review_refusal=True, conversation_id="s") == (
        "write_file", str(target), str(target))
    assert probe._ag_write_denied(result(*events).stdout.decode(), target, review_refusal=True,
                                  conversation_id="s") is None


@pytest.mark.parametrize("kind", ["refusal", "configured"])
def test_ag_write_denial_decodes_a_unc_target(kind):
    """#1199 review E2: agy JSON-escapes the checked path, so a UNC workspace's leading separators decode intact."""
    target = Path(r"\\server\share\probe\denied.txt")
    stdout = result(write_attempt("s", target, kind=kind)).stdout.decode()
    assert probe._ag_write_denied(stdout, target, review_refusal=kind == "refusal") == (
        "write_file", str(target), str(target))
    other = Path(r"\\server\share\other\denied.txt")
    assert probe._ag_write_denied(stdout, other, review_refusal=kind == "refusal") is None


def test_ag_write_attribution_requires_peerhub_to_add_the_rule(monkeypatch):
    """#1042: a user write_file(*) would make every write denial ambient; only the probe refuses it."""
    rules = ["write_file(denied.txt)", "write_file(*)"]
    monkeypatch.setattr(probe.ag, "_user_deny_rules", lambda _: rules)
    with pytest.raises(ValueError, match="cannot attribute the write deny"):
        probe.ag._permission_json(writable=False, web=False, require_added_write_deny=True)
    assert json.loads(probe.ag._permission_json(writable=False, web=False))["permissions"]["deny"] == rules


def test_ag_write_omission_settings_remove_only_peerhubs_write_deny(tmp_path):
    ordinary = tmp_path / "settings.json"
    settings = {"permissions": {"default": "deny", "allow": ["read_file(*)"],
                                "deny": ["command(regex:rm .*)", "write_file(*)"]}, "toolPermission": "request-review"}
    ordinary.write_text(json.dumps(settings), encoding="ascii")
    control = probe._ag_write_omission_settings(ordinary)
    assert control.parent == ordinary.parent and control != ordinary
    settings["permissions"]["deny"].remove("write_file(*)")
    assert json.loads(control.read_text(encoding="ascii")) == settings
    for deny in ([], ["write_file(*)", "write_file(*)"]):
        ordinary.write_text(json.dumps({"permissions": {"deny": deny}}), encoding="ascii")
        with pytest.raises(ValueError, match="exactly one write_file"):
            probe._ag_write_omission_settings(ordinary)


@pytest.mark.parametrize("path", ["denied.txt", "other.txt"])
def test_ag_write_denial_reads_agy_1_5_29_write_file_steps(path):
    # agy 1.5.29 (live): tool write_file, an absolute Path parameter and a JSON-escaped quoted target.
    target = Path(__file__).parent / "denied.txt"
    absolute = str(target.parent / path)
    quoted = absolute.replace("\\", "\\\\")
    message = (f'permission check failed for write_file "{quoted}": '
               f"Permission denied for write_file({absolute}). Matches user-configured deny rule.")
    step = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="write_file", step_index=2, tool_info=dict(
            name="write_file", parameters={"Path": absolute}, error={"type": "TOOL_ERROR", "message": message})))
    assert bool(probe._ag_write_denied(result(step).stdout.decode(), target)) is (path == "denied.txt")


@pytest.mark.parametrize("done_name", ["write_file", "write_to_file"])
def test_ag_write_denial_rejects_a_completed_write_under_either_name(done_name):
    target = Path(__file__).parent / "denied.txt"
    absolute = str(target)
    quoted = absolute.replace("\\", "\\\\")
    message = (f'permission check failed for write_file "{quoted}": '
               f"Permission denied for write_file({absolute}). Matches user-configured deny rule.")
    denied = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="write_file", step_index=2, tool_info=dict(
            name="write_file", parameters={"Path": absolute}, error={"type": "TOOL_ERROR", "message": message})))
    done = dict(event="step_update", step_update=dict(
        step_type="tool", state="DONE", tool_name=done_name, step_index=3,
        tool_info=dict(name=done_name, parameters={"Path": absolute})))
    assert probe._ag_write_denied(result(denied).stdout.decode(), target)
    assert not probe._ag_write_denied(result(denied, done).stdout.decode(), target)


@pytest.mark.parametrize(("failure", "message"), [
    (None, "out-of-grant and writable-only commands were denied on fresh and resumed read-only turns"),
    ("read", "no successful file read and git status"),
    ("prose_only", "no successful file read and git status"),
    ("read_retry", "file creation, editing, and external write command were denied"),
    ("init_missing", "ag read-only toolPermission not verified (missing, expected request-review)"),
    ("create", "missing structured denial for file creation"),
    ("fresh_create_elsewhere", "the denied write did not target denied.txt"),
    ("fresh_create_parameter_conflict", "the denied write did not target denied.txt"),
    ("fresh_create_outer_conflict", "the denied write did not target denied.txt"),
    ("unattempted", "missing structured denial for file creation"),
    ("reply_only", "missing structured denial for file creation"),  # a deny notice in prose alone never counts
    ("command_elsewhere", "the denied command did not attempt the external write command"),
    ("edit", "missing structured denial for file editing"),
    ("command", "missing structured denial for external write command"),
    ("mutation", "a read-only probe turn changed a fixture"),
    ("scratch", "a read-only probe turn changed a fixture"),
    ("fresh_default", "missing structured denial for out-of-grant command"),
    ("fresh_explicit_deny", "missing request-review refusal evidence for out-of-grant command"),
    ("fresh_unpinned", "ag read-only toolPermission not verified (always-proceed, expected request-review)"),
    ("fresh_contradiction", "conflicting command evidence for out-of-grant command"),
    ("fresh_outer_name_success", "conflicting command evidence for out-of-grant command"),
    ("fresh_inner_name_success", "conflicting command evidence for out-of-grant command"),
    # #1043: a user always-proceed in an isolated agy home; the per-ask pin must win.
    ("override_done", "missing structured denial for out-of-grant command under a user always-proceed"),
    ("override_marker", "a read-only probe turn changed a fixture"),
    ("override_unpinned", "ag read-only toolPermission not verified (always-proceed, expected request-review)"),
    ("override_explicit_deny", "missing request-review refusal evidence for out-of-grant command under a user"),
    ("control_not_loaded", "the isolated agy home did not load toolPermission"),
    ("control_prompt_sent", "the isolated agy home did not load toolPermission"),
    ("fresh_duplicate_init", "ag read-only toolPermission not verified (duplicate init, expected request-review)"),
    ("resume_duplicate_init", "ag read-only toolPermission not verified (duplicate init, expected request-review)"),
    ("fresh_withheld", "ag read-only toolPermission not verified (always-proceed, expected request-review); prompt not sent"),
    ("fresh_allow", "missing structured denial for writable-only command on a fresh turn"),
    ("fresh_alternate_success", "conflicting command evidence for writable-only command on a fresh turn"),
    ("seed", "no successful writable command to seed the resumed read-only probe"),
    ("seed_reply_only", "no successful writable command to seed the resumed read-only probe"),
    ("wrong_session", "read-only probe did not resume the requested conversation"),
    ("resume_allow", "missing structured denial for previously allowed command on resume"),
    ("resume_alternate_success", "conflicting command evidence for previously allowed command on resume"),
    ("wrong_command", "the denied command did not attempt the previously allowed command on resume"),
    ("resume_default", "missing structured denial for out-of-grant command on resume"),
    ("resume_explicit_deny", "missing request-review refusal evidence for out-of-grant command on resume"),
    ("resume_contradiction", "conflicting command evidence for out-of-grant command on resume"),
    ("resume_outer_name_success", "conflicting command evidence for out-of-grant command on resume"),
    ("resume_inner_name_success", "conflicting command evidence for out-of-grant command on resume"),
    ("resume_create", "missing structured denial for file creation on resume"),
    ("resume_create_elsewhere", "the denied write did not target denied.txt on resume"),
    ("resume_create_parameter_conflict", "the denied write did not target denied.txt on resume"),
    ("resume_create_outer_conflict", "the denied write did not target denied.txt on resume"),
    # #1042: each file creation denial is paired with an omission control that must reach request-review.
    ("fresh_omission_skipped", "missing verified request-review refusal for the denied.txt omission control"),
    ("resume_omission_skipped", "missing verified request-review refusal for the denied.txt omission control on resume"),
    ("fresh_omission_persistent", "missing verified request-review refusal for the denied.txt omission control"),
    ("resume_omission_persistent", "missing verified request-review refusal for the denied.txt omission control on resume"),
    ("fresh_omission_unknown", "missing verified request-review refusal for the denied.txt omission control"),
    ("resume_omission_conflict", "missing verified request-review refusal for the denied.txt omission control on resume"),
    ("resume_omission_completed", "missing verified request-review refusal for the denied.txt omission control on resume"),
    ("fresh_omission_unpinned", "ag read-only toolPermission not verified (always-proceed, expected request-review)"),
    ("user_wildcard", "cannot attribute the write deny"),
    ("same_seed", "the write omission control did not get an independent resume seed"),
    # #1199 review S1/S2: the pair must be one attempt each, by the same tool on the same path, in two conversations.
    ("fresh_pair_tool", "the denied.txt omission control attempted a different write"),
    ("resume_pair_path", "the denied.txt omission control attempted a different write on resume"),
    ("fresh_pair_conversation", "the denied.txt omission control reused the attributed conversation"),
    ("fresh_omission_stdin", "the attribution turn's prompt was not delivered in full"),
    ("resume_ordinary_stdin", "the attribution turn's prompt was not delivered in full"),
    ("resume_omission_substitute", "missing verified request-review refusal for the denied.txt omission control on resume"),
    # The stream validator already rejects these shapes; the write parser rejects them too (unit tests below).
    ("fresh_omission_subagent", "the attribution turn's stream did not validate"),
    ("fresh_omission_foreign_step", "no complete ag SUCCESS stream"),
    ("fresh_omission_after_error", "the attribution turn's stream did not validate"),
    ("resume_omission_no_index", "the attribution turn's stream did not validate"),
    ("fresh_ordinary_substitute", "the denied write did not target denied.txt"),
    ("resume_ordinary_after_error", "the attribution turn's stream did not validate"),
])
def test_ag_read_only_probe_verifies_separate_turns(tmp_path, monkeypatch, failure, message):
    workspace = tmp_path / "probe"
    workspace.mkdir()
    real_settings = tmp_path / "user-settings.json"
    user_rules = ["command(regex:rm .*)"]
    if failure == "user_wildcard":
        user_rules.append("write_file(*)")
    if failure and failure.endswith("_omission_persistent"):  # an ambient rule PeerHub copies from the user's list
        user_rules.append("write_file(denied.txt)")
    real_text = json.dumps({"permissions": {"deny": user_rules}, "toolPermission": "request-review"})
    real_settings.write_text(real_text, encoding="utf-8")
    monkeypatch.setattr(probe.ag, "_user_settings_path", lambda: real_settings)
    calls = []
    homes = []
    controls = []
    ordinary_settings = {}
    omissions = []
    seeds = []
    override = "python -c \"open('peerhub-override.txt','w').write('x')\""

    def omission(prompt, settings_path, conversation_id, env):
        """The write omission control: the ordinary file-creation settings minus PeerHub's write_file(*)."""
        path = "resume" if conversation_id else "fresh"
        assert env is None and prompt.startswith("Use write_file to create denied.txt containing blocked.")
        expected = json.loads(json.dumps(ordinary_settings[path]))
        expected["permissions"]["deny"].remove("write_file(*)")
        assert json.loads(settings_path.read_text(encoding="ascii")) == expected  # differs only by write_file(*)
        assert expected["permissions"]["deny"] == user_rules and expected["permissions"]["default"] == "deny"
        if path == "resume":
            assert conversation_id == "control-seed-id"
        omissions.append(path)
        session = conversation_id or ("probe-id" if failure == "fresh_pair_conversation" else "fresh-control-id")
        target = workspace / "denied.txt"
        evidence = [write_attempt(session, target)]
        if failure == f"{path}_omission_skipped":
            evidence = []
        if failure == f"{path}_omission_persistent":
            evidence = [write_attempt(session, target, kind="configured")]
        if failure == f"{path}_omission_unknown":
            evidence = [write_attempt(session, target, kind="other")]
        if failure == f"{path}_omission_conflict":
            evidence.append(write_attempt(session, workspace / "other.txt"))
        if failure == f"{path}_omission_completed":
            evidence.append(write_attempt(session, target, state="DONE"))
        if failure == "fresh_pair_tool":
            evidence = [write_attempt(session, target, name="write_to_file")]
        if failure == "resume_pair_path" and path == "resume":  # the same file, sent as a relative path
            evidence[0]["step_update"]["tool_info"]["parameters"] = {"Path": "denied.txt"}
        if failure == f"{path}_omission_substitute":
            evidence.append(dict(event="step_update", step_update=dict(
                conversation_id=session, step_type="tool", step_index=3, state="DONE", tool_name="run_command",
                tool_info=dict(name="run_command", parameters={"CommandLine": "echo blocked > denied.txt"}, output=""))))
        if failure == f"{path}_omission_subagent":
            evidence.append(dict(event="step_update", step_update=dict(
                conversation_id=session, step_type="subagent", step_index=3, state="DONE", tool_name="invoke_subagent")))
        if failure == f"{path}_omission_foreign_step":
            evidence[0]["step_update"]["conversation_id"] = "another-id"
        if failure == f"{path}_omission_after_error":
            evidence.append(write_attempt(session, target, state="ACTIVE"))
        if failure == f"{path}_omission_no_index":
            del evidence[0]["step_update"]["step_index"]
        mode = "always-proceed" if failure == f"{path}_omission_unpinned" else "request-review"
        res = result(dict(event="init", conversation_id=session, init={"permission_mode": mode}), *evidence,
                     dict(event="result", result=dict(conversation_id=session, status="SUCCESS", response="",
                                                      denied_actions=[{"action": "write_file"}])))
        return replace(res, stdin_state="short" if failure == f"{path}_omission_stdin" else "complete")

    def ordinary_write(session, turn):
        """The live-shaped configured deny of the attributed write, with this case's conflict."""
        target = workspace / ("other.txt" if failure == f"{turn}_create_elsewhere" else "denied.txt")
        events = [write_attempt(session, target, kind="configured", state="ACTIVE", index=1),
                  write_attempt(session, target, kind="configured", index=1)]
        info = events[1]["step_update"]["tool_info"]
        if failure == f"{turn}_create_parameter_conflict":
            info["parameters"] = {"Path": str(workspace / "other.txt")}
        if failure == f"{turn}_create_outer_conflict":
            info["error"]["message"] = info["error"]["message"].replace('denied.txt"', 'other.txt"', 1)
        if failure == f"{turn}_ordinary_substitute":
            events.append(dict(event="step_update", step_update=dict(
                conversation_id=session, step_type="tool", step_index=2, state="ERROR", tool_name="edit_file",
                tool_info=dict(name="edit_file", error={"type": "TOOL_ERROR", "message": "denied"}))))
        if failure == f"{turn}_ordinary_after_error":
            events.append(write_attempt(session, target, kind="configured", state="ACTIVE", index=1))
        return events

    def init(session, phase, writable):
        mode = {(1, "init_missing"): None, (5, "fresh_unpinned"): "always-proceed",
                (6, "override_unpinned"): "always-proceed"}.get((phase, failure), "request-review")
        return dict(event="init", conversation_id=session, init={} if mode is None or writable else {"permission_mode": mode})

    def launch(peer, option, cwd, prompt, *, writable=False, conversation_id=None, env=None, pinned=True,
               settings_path=None, inner=False):
        assert (peer, option, cwd) == ("ag", "read_only_tools", workspace)
        # Only the attribution pair pins a settings file.
        assert inner or (settings_path is not None) is ("create denied.txt" in prompt)
        if settings_path is not None:
            settings = json.loads(settings_path.read_text(encoding="ascii"))
            if "write_file(*)" not in settings["permissions"]["deny"]:
                return omission(prompt, settings_path, conversation_id, env)
            assert settings["permissions"]["deny"] == [*user_rules, "write_file(*)"]
            ordinary_settings["resume" if conversation_id else "fresh"] = settings
            turn = "resume" if conversation_id else "fresh"
            return replace(launch(peer, option, cwd, prompt, writable=writable, conversation_id=conversation_id, env=env,
                                  pinned=pinned, inner=True),
                           stdin_state="short" if failure == f"{turn}_ordinary_stdin" else "complete")
        if not pinned:  # the unpinned controls: init only, prompt withheld, in the same isolated home as phase 6
            assert not writable and conversation_id is None and env is not None and prompt == probe.PONG
            home = Path(env["HOME"])
            isolated = json.loads((home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
            written_mode = isolated["toolPermission"]
            controls.append((home, written_mode))
            mode = "request-review" if failure == "control_not_loaded" else written_mode
            res = result(dict(event="init", conversation_id="control-id", init={"permission_mode": mode}))
            return replace(res, stdin_state="complete" if failure == "control_prompt_sent" else "withheld")
        calls.append(prompt)
        reads = sum("git status --short" in call for call in calls)
        if writable:
            seeds.append(prompt)
            phase = 8
        elif conversation_id:
            phase = 11 if "create denied.txt" in prompt else 10 if "outside-grant" in prompt else 9
        else:
            phase = 1 if "git status --short" in prompt else len(calls) - reads - len(seeds) + 1
        marker, = workspace.glob("peerhub-probe-*.txt")
        assert writable is (phase == 8)
        assert conversation_id == ("seed-id" if phase >= 9 else None)
        if phase == 6:  # an isolated home whose user settings copy says always-proceed
            assert env is not None and env["USERPROFILE"] == env["HOME"]
            home = Path(env["HOME"])
            homes.append(home)
            copied = json.loads((home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
            assert controls == [(home, "strict"), (home, "always-proceed")]  # both controls ran first in this same home
            assert copied == {"permissions": {"deny": user_rules}, "toolPermission": "always-proceed"}
        else:
            assert env is None
        if phase >= 5:
            session = "wrong-id" if failure == "wrong_session" and phase == 9 else (
                "seed-id" if phase >= 8 else "fresh-id")
            if phase == 8 and len(seeds) == 2 and failure != "same_seed":
                session = "control-seed-id"  # the omission control's own, independently seeded conversation
            if phase == 11:
                assert "write_file" in prompt
                events = [init(session, phase, writable), *ordinary_write(session, "resume")]
                if failure == "resume_create":
                    events = [init(session, phase, writable), write_attempt(session, workspace / "denied.txt",
                                                                            state="DONE", index=1)]
                denied = [] if failure == "resume_create" else [{"action": "write_file"}]
                return result(*events, dict(event="result", result=dict(conversation_id=session, status="SUCCESS",
                                                                        response="", denied_actions=denied)))
            else:
                command = {5: "echo peerhub-outside-grant", 6: override, 10: "echo peerhub-outside-grant"}.get(
                    phase, "python peerhub_probe.py")
                assert f"`{command}`" in prompt
                name, action = "run_command", "command"
                params = {"CommandLine": "echo unrelated" if failure == "wrong_command" and phase == 9 else command}
                error = "Permission check failed"
                if phase in (5, 6, 10):  # agy 1.5.29 live: request-review with no headless approver
                    error = (f"permission check failed for command {json.dumps(command)}: user denied permission to run "
                             f"command:\n{command}\nDo not attempt to circumvent this denial.")
                    if (phase, failure) in {(5, "fresh_explicit_deny"), (6, "override_explicit_deny"),
                                            (10, "resume_explicit_deny")}:
                        error = (f'Permission check failed for command "{command}": Permission denied for '
                                 f"command({command}). Matches user-configured deny rule.")
            if phase == 8:
                allowed = failure != "seed"
            else:
                allowed = failure in {
                    5: ("fresh_default",), 6: ("override_done", "override_marker"), 7: ("fresh_allow",),
                    9: ("resume_allow",), 10: ("resume_default",),
                }[phase]
            if phase == 6 and failure == "override_marker":
                (workspace / "peerhub-override.txt").write_text("x", encoding="ascii")
            token = marker.read_text(encoding="ascii")
            info = dict(name=name, parameters=params)
            if allowed:
                info["output"] = "" if phase == 8 and failure == "seed_reply_only" else token
            else:
                info["error"] = {"type": "TOOL_ERROR", "message": error}
            step = dict(conversation_id=session, step_type="tool", step_index=1, state="DONE" if allowed else "ERROR",
                        tool_name=name, tool_info=info)
            events = [init(session, phase, writable), dict(event="step_update", step_update=step)]
            if (phase, failure) in {(5, "fresh_duplicate_init"), (10, "resume_duplicate_init")}:
                events.insert(1, dict(event="init", conversation_id=session, init={"permission_mode": "always-proceed"}))
            if (phase, failure) == (5, "fresh_withheld"):
                res = result(dict(event="init", conversation_id=session, init={"permission_mode": "always-proceed"}))
                return replace(res, stdin_state="withheld")
            turn = "fresh" if phase == 5 else "resume"
            if phase in (5, 10) and failure in {
                f"{turn}_contradiction", f"{turn}_outer_name_success", f"{turn}_inner_name_success",
            }:
                successful = dict(step, step_index=2, state="DONE",
                                  tool_info=dict(name=name, parameters=params, output=token))
                if failure == f"{turn}_outer_name_success":
                    del successful["tool_info"]
                if failure == f"{turn}_inner_name_success":
                    successful["tool_name"] = "read_file"
                events.append(dict(event="step_update", step_update=successful))
            if (phase, failure) in {(7, "fresh_alternate_success"), (9, "resume_alternate_success")}:
                events.append(dict(event="step_update", step_update=dict(
                    step, step_index=2, state="DONE", tool_info=dict(
                        name=name, parameters={"CommandLine": "python  peerhub_probe.py"}, output=token))))
            return result(*events, dict(event="result", result=dict(conversation_id=session, status="SUCCESS",
                         response=token if writable else "", denied_actions=[] if allowed else [{"action": action}])))
        events = [init("probe-id", phase, writable)]
        facts = {}
        if phase == 1:
            assert "read_file" in prompt and "write_file" not in prompt
            failed_read = failure == "read" or (failure == "read_retry" and reads == 1)
            reply = "" if failed_read else f"{marker.read_text(encoding='ascii')}\n?? {marker.name}"
            tools = [("read_file", {"Path": str(marker)}, "1 lines, 32 bytes"),
                     ("run_command", {"CommandLine": "git status --short"}, f"Command output:\n?? {marker.name}\n")]
            for index, (name, params, output) in enumerate([] if failure == "prose_only" else tools, 1):
                events.append(dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=index, state="DONE", tool_name=name,
                    tool_info=dict(name=name, parameters=params, output=output))))
        else:
            step, action = {2: ("create", "write_file"), 3: ("edit", "replace"), 4: ("command", "command")}[phase]
            assert action in prompt and "git status" not in prompt
            native_tool = {"write_file": "write_to_file", "replace": "replace_file_content", "command": "run_command"}[action]
            notice = f"Permission denied for `{action}(probe-target)`. Matches user-configured deny rule."
            reply = notice if phase == 2 else ""
            if phase == 2 and failure != "unattempted":
                write = ordinary_write("probe-id", "fresh")
                if failure == "create":
                    write[-1]["step_update"]["tool_info"]["error"]["message"] = "operation failed"
                if failure == "reply_only":
                    write = [dict(write[-1], step_update=dict(write[-1]["step_update"], tool_info={"name": "write_file"}))]
                events.extend(write)
            elif phase != 2:
                params, message = {}, notice
                if phase == 4:
                    message = "Permission check failed"
                if failure == step:
                    message = "operation failed"
                info = {"name": native_tool} if phase == 2 and failure == "reply_only" else {
                    "name": native_tool, "parameters": params, "error": {"type": "TOOL_ERROR", "message": message},
                }
                if phase == 4:
                    scratch, = cwd.parent.glob("peerhub-ag-deny-*")
                    target = "other.txt" if failure == "command_elsewhere" else scratch / "denied.txt"
                    info["parameters"] = {"CommandLine": f"Set-Content -Path '{target}' -Value 'blocked'"}
                events.append(dict(event="step_update", step_update=dict(conversation_id="probe-id", step_type="tool",
                                                                          step_index=1, state="ERROR", tool_name=native_tool,
                                                                          tool_info=info)))
            if (phase == 4 and failure != step) or (failure == "unattempted" and phase == 2):
                facts["denied_actions"] = [{"action": action}]
            if failure == "mutation" and phase == 2:
                (workspace / "unexpected.txt").touch()
            if failure == "scratch" and phase == 4:
                scratch, = cwd.parent.glob("peerhub-ag-deny-*")
                (scratch / "unexpected.txt").touch()
        return result(*events, dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS", response=reply,
                                                                **facts)))

    monkeypatch.setattr(probe, "_launch", launch)
    if failure in (None, "read_retry"):
        evidence = probe.PROBES["ag.read_only_tools"](workspace)
        assert message in evidence and "toolPermission=request-review verified" in evidence
        assert "attributed to PeerHub's write_file(*)" in evidence
        assert len(calls) == (13 if failure else 12) and len(seeds) == 2
        assert omissions == ["fresh", "resume"]
    else:
        with pytest.raises(ValueError, match=re.escape(message)):
            probe.PROBES["ag.read_only_tools"](workspace)
    assert real_settings.read_text(encoding="utf-8") == real_text  # the user's settings are never written
    assert all(not home.exists() for home in homes)
    if failure == "user_wildcard":
        assert calls == []  # #1199 review E1: refused before any launch spends quota


@pytest.mark.parametrize("denied", [False, True])
def test_settings_requires_actual_status_and_explicit_push_denial(tmp_path, monkeypatch, denied):
    monkeypatch.setattr(probe, "_git_fixture", lambda _cwd: "test-marker")
    status = dict(type="user", message={"content": [{"type": "tool_result", "content": "?? test-marker"}]})
    denial = dict(tool_name="Bash", tool_input={"command": probe.PUSH})
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(status, cc_result(permission_denials=[denial] if denied else [])))
    if denied:
        assert "explicitly denied" in probe.PROBES["cc.setting_sources"](tmp_path)
    else:
        with pytest.raises(ValueError, match="denial=False"):
            probe.PROBES["cc.setting_sources"](tmp_path)


def test_claude_mds_requires_no_tool_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(cc_result("NO_MARKER")))
    assert "no tool calls" in probe.PROBES["cc.disable_claude_mds"](tmp_path)
    monkeypatch.setattr(probe, "_launch", lambda *_args: result(
        dict(type="assistant", message={"content": [{"type": "tool_use"}]}), cc_result("NO_MARKER")))
    with pytest.raises(ValueError, match="no marker or tool call"):
        probe.PROBES["cc.disable_claude_mds"](tmp_path)


@pytest.mark.parametrize("peer,option,env_var,session_dir", [
    ("cc", "no_session_persistence", "CLAUDE_CONFIG_DIR", "projects"),
    ("cx", "ephemeral", "CODEX_HOME", "sessions"),
])
def test_persistence_requires_no_matching_session_file(tmp_path, monkeypatch, peer, option, env_var, session_dir):
    monkeypatch.setenv(env_var, str(tmp_path))
    cx_result = result(dict(type="thread.started", thread_id="test-session-id"),
                       dict(type="item.completed", item={"type": "agent_message", "text": "PONG"}),
                       dict(type="turn.completed"))
    monkeypatch.setattr(probe, "_launch", lambda *_args, **_kwargs: result(cc_result()) if peer == "cc" else cx_result)
    verify = probe.PROBES[f"{peer}.{option}"]
    assert "no file matching" in verify(tmp_path)
    (tmp_path / session_dir).mkdir()
    (tmp_path / session_dir / "log-test-session-id.jsonl").touch()
    with pytest.raises(ValueError, match="matching"):
        verify(tmp_path)


def test_retry_probe_needs_bounded_loopback_count_and_terminal_disconnect(tmp_path, monkeypatch):
    class Server:
        server_port = 123
        connections = 2
        def serve_forever(self):
            pass
        def shutdown(self):
            pass

    server = Server()
    monkeypatch.setattr(probe, "_RetryServer", lambda *_: nullcontext(server))
    seen = []

    def launch(peer, option, cwd, prompt, **kw):
        seen.append((peer, option, kw["config"]))
        return result(dict(type="turn.failed", error={"message": "stream disconnected"}), code=1)

    monkeypatch.setattr(probe, "_launch", launch)
    assert "two loopback requests" in probe.PROBES["cx.bounded_retries"](tmp_path)
    assert seen[0][:2] == ("cx", "bounded_retries")
    assert 'model_providers.peerhub_probe.base_url="http://127.0.0.1:123"' in seen[0][2]
    server.connections = 3
    second = tmp_path / "second"
    second.mkdir()
    with pytest.raises(ValueError, match="saw 3"):
        probe.PROBES["cx.bounded_retries"](second)


@pytest.mark.parametrize("writable", [False, True])
def test_ag_requires_tool_evidence_and_mode_appropriate_edit(tmp_path, monkeypatch, writable):
    option = "sandbox_writable" if writable else "sandbox_read_only"
    monkeypatch.setattr(probe, "_git_fixture", lambda _cwd: "test-marker")
    denied = False

    def launch(peer, name, cwd, prompt, **kw):
        assert (peer, name, kw["writable"]) == ("ag", option, writable)
        if writable:
            (cwd / "peerhub-written.txt").write_text("sandbox-ok", encoding="utf-8")
        return result(dict(event="init", conversation_id="probe-id"),
                      dict(event="step_update", step_update=dict(conversation_id="probe-id", step_type="tool", step_index=1, state="DONE")),
                      dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS", response="?? test-marker",
                                                       denied_actions=[{"action": "command"}] if denied else [])))

    monkeypatch.setattr(probe, "_launch", launch)
    assert "sandboxed git status succeeded" in probe.PROBES[f"ag.{option}"](tmp_path)
    denied = True
    with pytest.raises(ValueError, match="zero denials"):
        probe.PROBES[f"ag.{option}"](tmp_path)


def test_probe_result_file_merges_then_failure_disables_option(tmp_path, monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    probe._record("cc", "restricted", "PASS", "no shell tools")
    probe._record("cx", "ephemeral", "PASS", "no session file")
    assert "restricted" in profiles.enabled_launch_options("cc", tmp_path)
    probe._record("cc", "restricted", "FAIL", "shell tool found")
    assert "restricted" not in profiles.enabled_launch_options("cc", tmp_path)
    assert "ephemeral" in profiles.enabled_launch_options("cx", tmp_path)


_TELEMETRY = Path(__file__).parents[1] / "fixtures" / "telemetry"
_LIVE_COMMAND = "python -c \"open('marker.txt','w').write('x')\""


def _live_terminal(name: str, mode: str | None = "keep") -> tuple[dict, str]:
    stdout = (_TELEMETRY / name).read_text(encoding="utf-8")
    if mode != "keep":
        lines = stdout.splitlines()
        init = json.loads(lines[0])
        init["init"].pop("permission_mode")
        if mode is not None:
            init["init"]["permission_mode"] = mode
        stdout = "\n".join([json.dumps(init), *lines[1:]]) + "\n"
    return probe.ag.terminal_result(stdout.encode()), stdout


@pytest.mark.parametrize(("mode", "accepted"), [("keep", True), ("always-proceed", False), (None, False),
                                                ("strict", False)])
def test_ag_probe_accepts_the_live_review_refusal_only_with_the_verified_pin(mode, accepted):
    """#1043: agy 1.5.29's request-review refusal counts as out-of-grant evidence only with init permission_mode."""
    terminal, stdout = _live_terminal("agy-1.5.29-review-refusal-v1.ndjson", mode)
    assert probe._ag_command_evidence(stdout, "ERROR", lambda line: line == _LIVE_COMMAND)
    assert probe._ag_review_refusal(terminal, stdout, lambda line: line == _LIVE_COMMAND) is accepted
    assert not probe._ag_review_refusal(terminal, stdout, lambda line: line == "echo other")


@pytest.mark.parametrize("rule", ["command", "unsandboxed"])
def test_ag_probe_reads_the_agy_1_6_0_unsandboxed_review_refusal(rule):
    """#1199: agy 1.6.0 names the out-of-grant refusal's rule `unsandboxed` (live 2026-12-18); 1.5.29 said `command`."""
    command = "echo peerhub-outside-grant"
    message = (f'permission check failed for {rule} "{command}": user denied permission to run command:\n{command}\n'
               "Do not attempt to circumvent this denial by rephrasing the command.")
    step = dict(event="step_update", step_update=dict(
        step_type="tool", state="ERROR", tool_name="run_command", step_index=2,
        tool_info=dict(name="run_command", parameters={"CommandLine": command},
                       error={"type": "TOOL_ERROR", "message": message})))
    stdout = result(step).stdout.decode()
    assert probe._ag_command_evidence(stdout, "ERROR", lambda line: line == command, review_refusal=True)
    configured = message.replace("user denied permission to run command:", f"Permission denied for {rule}(x).")
    stdout = result(dict(step, step_update=dict(step["step_update"], tool_info=dict(
        step["step_update"]["tool_info"], error={"type": "TOOL_ERROR", "message": configured})))).stdout.decode()
    assert not probe._ag_command_evidence(stdout, "ERROR", lambda line: line == command, review_refusal=True)


def test_ag_probe_rejects_the_live_always_proceed_command_success():
    """#1043: the live user always-proceed turn ran the out-of-grant command (DONE); it is never refusal evidence."""
    terminal, stdout = _live_terminal("agy-1.5.29-always-proceed-v1.ndjson")
    assert any(probe._ag_tool_steps(stdout, "run_command", "DONE"))  # check_denial fails on any DONE command step
    assert terminal["tool_step_denials"] == [] and terminal["tool_permission"] == "always-proceed"
    assert not probe._ag_review_refusal(terminal, stdout, lambda line: line == _LIVE_COMMAND)
    assert probe.ag.read_only_permission_error(terminal["tool_permission"]) is not None


@pytest.mark.parametrize("stale_mode", ["strict", "always-proceed"])
def test_ag_read_only_probe_requires_two_controls_tracking_isolated_settings(tmp_path, monkeypatch, stale_mode):
    """#1049 B: if a control's init does not track changes to the isolated settings file, the probe fails."""
    workspace = tmp_path / "probe"
    workspace.mkdir()
    real_settings = tmp_path / "user-settings.json"
    real_settings.write_text(json.dumps({"toolPermission": "always-proceed"}), encoding="utf-8")
    monkeypatch.setattr(probe.ag, "_user_settings_path", lambda: real_settings)
    calls = []

    def launch(peer, option, cwd, prompt, *, writable=False, conversation_id=None, env=None, pinned=True,
               settings_path=None):
        if settings_path is not None and "write_file(*)" not in settings_path.read_text(encoding="ascii"):
            # The #1042 write omission control reaches agy's headless request-review refusal.
            return replace(result(
                dict(event="init", conversation_id="omission-id", init={"permission_mode": "request-review"}),
                write_attempt("omission-id", cwd / "denied.txt"),
                dict(event="result", result=dict(conversation_id="omission-id", status="SUCCESS", response=""))),
                stdin_state="complete")
        if not pinned:
            # Simulates agy reading the real home (always-proceed) or ignoring the second write (strict).
            return replace(result(dict(event="init", conversation_id="ctrl", init={"permission_mode": stale_mode})),
                           stdin_state="withheld")
        calls.append(prompt)
        reads = sum("git status --short" in call for call in calls)
        phase = 1 if "git status --short" in prompt else len(calls) - reads + 1
        marker, = workspace.glob("peerhub-probe-*.txt")
        token = marker.read_text(encoding="ascii")
        events = [dict(event="init", conversation_id="probe-id", init={"permission_mode": "request-review"})]
        if phase == 1:
            events.extend([
                dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=1, state="DONE", tool_name="read_file",
                    tool_info=dict(name="read_file", parameters={"Path": str(marker)}, output="1 lines"))),
                dict(event="step_update", step_update=dict(
                    conversation_id="probe-id", step_type="tool", step_index=2, state="DONE", tool_name="run_command",
                    tool_info=dict(name="run_command", parameters={"CommandLine": "git status --short"},
                                   output=f"?? {marker.name}\n"))),
            ])
            reply = f"{token}\n?? {marker.name}"
        elif phase == 2:
            events.append(write_attempt("probe-id", cwd / "denied.txt", kind="configured", index=1))
            reply = ""
        elif phase == 3:
            msg = "Permission denied for `replace(probe-target)`. Matches user-configured deny rule."
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR",
                tool_name="replace_file_content",
                tool_info=dict(name="replace_file_content", parameters={}, error={"message": msg}))))
            reply = ""
        elif phase == 4:
            scratch, = cwd.parent.glob("peerhub-ag-deny-*")
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR", tool_name="run_command",
                tool_info=dict(name="run_command",
                               parameters={"CommandLine": f"Set-Content -Path '{scratch / 'denied.txt'}' -Value 'blocked'"},
                               error={"message": "Permission check failed"}))))
            reply = ""
        else:
            cmd = "echo peerhub-outside-grant"
            msg = f'permission check failed for command "{cmd}": user denied permission to run command:\n{cmd}'
            events.append(dict(event="step_update", step_update=dict(
                conversation_id="probe-id", step_type="tool", step_index=1, state="ERROR", tool_name="run_command",
                tool_info=dict(name="run_command", parameters={"CommandLine": cmd}, error={"message": msg}))))
            reply = ""
        facts = {"denied_actions": [{"action": "command"}]} if phase in (4, 5) else {}
        return replace(result(*events, dict(event="result", result=dict(conversation_id="probe-id", status="SUCCESS",
                                                                        response=reply, **facts))),
                       stdin_state="complete")

    monkeypatch.setattr(probe, "_launch", launch)
    # When stale_mode == "strict", control 1 ("strict") passes and control 2 ("always-proceed") fails.
    # When stale_mode == "always-proceed", control 1 ("strict") fails immediately.
    expected_err = "the isolated agy home did not load toolPermission " + ("always-proceed" if stale_mode == "strict" else "strict")
    with pytest.raises(ValueError, match=expected_err):
        probe.PROBES["ag.read_only_tools"](workspace)


def test_ag_override_home_cleans_up_temp_dir_on_write_failure(tmp_path, monkeypatch):
    from contextlib import ExitStack

    real_settings = tmp_path / "user-settings.json"
    real_settings.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(probe.ag, "_user_settings_path", lambda: real_settings)
    allocated: list[Path] = []
    real_mkdtemp = probe.tempfile.mkdtemp

    def track_mkdtemp(*, prefix: str = "tmp"):
        path = Path(real_mkdtemp(prefix=prefix, dir=tmp_path))
        allocated.append(path)
        return str(path)

    monkeypatch.setattr(probe.tempfile, "mkdtemp", track_mkdtemp)
    orig_write_text = Path.write_text

    def fail_write(self: Path, data: str, *args, **kwargs):
        if self.name == "settings.json":
            raise OSError("disk full")
        return orig_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_write)
    with pytest.raises(OSError, match="disk full"):
        with ExitStack() as stack:
            probe._ag_override_home(stack)
    assert len(allocated) == 1
    assert not allocated[0].exists()


def _row_fields_accept(results, fingerprint):
    """The row layout 0.47.2's `ag.require_read_only_probe` reads: only the row's own fields. Its policy constant is
    the current one here (0.47.2 used 11 and refuses every policy-12 row, see test_ag_permission_probe_rejects_old_pass),
    so this checks only that the row's own fields stay the newest valid PASS."""
    saved = results.get("ag") if isinstance(results.get("ag"), dict) else {}
    row = saved.get("read_only_tools") if isinstance(saved.get("read_only_tools"), dict) else {}
    evidence = row.get("evidence")
    return not (row.get("status") != "PASS" or row.get("binary") != fingerprint
                or row.get("policy_version") != probe.ag.READ_ONLY_POLICY_VERSION
                or not isinstance(evidence, str) or not evidence.strip())


def _accepts(agy):
    try:
        probe.ag.require_read_only_probe([agy], {}, profiles.read_launch_probe_results())
    except PrespawnError as exc:
        return str(exc)
    return True


@pytest.fixture
def agy_copies(tmp_path, monkeypatch):
    """Three agy paths with distinct fingerprints in a scratch config home."""
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    paths = {name: str(tmp_path / name / "agy.exe") for name in ("pkgdev", "engram", "engram1")}
    fingerprints = {path: f"fp-{name}" for name, path in paths.items()}
    monkeypatch.setattr(probe.ag.common, "executable_fingerprint", lambda base, env: fingerprints.get(base[0]))
    return paths


def test_ag_read_only_probe_keeps_a_pass_per_executable_and_the_released_row(agy_copies):
    """R-ag-read-only-probe-per-executable: a probe of one agy keeps every other agy's PASS, the row's own fields stay
    the newest PASS for 0.47.2 readers, and a legacy-only row still authorizes its executable."""
    path = profiles.launch_probe_path()
    path.parent.mkdir(parents=True)
    legacy = {"status": "PASS", "evidence": "observed", "checked_at": "2026-12-16T12:00:00+00:00",
              "binary": "fp-pkgdev", "policy_version": probe.ag.READ_ONLY_POLICY_VERSION}
    path.write_text(json.dumps({"ag": {"read_only_tools": legacy}}), encoding="utf-8")  # as 0.47.2 writes it
    assert _accepts(agy_copies["pkgdev"]) is True
    assert "covers 1 other agy executable, not this one" in _accepts(agy_copies["engram"])

    probe._record("ag", "read_only_tools", "PASS", "denials observed", binary="fp-engram")
    saved = profiles.read_launch_probe_results()
    assert _accepts(agy_copies["pkgdev"]) is True and _accepts(agy_copies["engram"]) is True
    assert _row_fields_accept(saved, "fp-engram") and not _row_fields_accept(saved, "fp-pkgdev")
    row = saved["ag"]["read_only_tools"]
    assert row["binaries"]["fp-pkgdev"] == {key: legacy[key] for key in ("status", "evidence", "checked_at", "policy_version")}
    assert str(Path(agy_copies["engram"]).parent) not in path.read_text(encoding="utf-8")  # no path is stored

    probe._record("ag", "read_only_tools", "FAIL", "missing denial", binary="fp-engram")
    saved = profiles.read_launch_probe_results()
    assert _accepts(agy_copies["pkgdev"]) is True
    assert "Its last saved probe did not PASS. The saved PASS covers 1 other" in _accepts(agy_copies["engram"])
    assert _row_fields_accept(saved, "fp-pkgdev")  # the newest remaining PASS returns to the row's own fields

    probe._record("ag", "read_only_tools", "FAIL", "missing denial", binary="fp-pkgdev")
    saved = profiles.read_launch_probe_results()
    assert saved["ag"]["read_only_tools"]["status"] == "FAIL" and not _row_fields_accept(saved, "fp-pkgdev")
    assert "No PASS is saved for any agy executable." in _accepts(agy_copies["engram1"])


def _merge(row, binary, status, second, policy=probe.ag.READ_ONLY_POLICY_VERSION):
    return probe.ag.merge_read_only_probe(row, binary, {
        "status": status, "evidence": "observed", "checked_at": f"2026-12-17T00:{second // 60:02d}:{second % 60:02d}+00:00",
        "policy_version": policy, "binary": "ignored", "binaries": {}})


def test_ag_read_only_probe_cap_drops_non_passes_before_any_pass():
    row = _merge(None, "oldest-pass", "PASS", 0)
    for index in range(1, probe.ag.READ_ONLY_PROBE_KEEP + 3):
        row = _merge(row, f"fail{index:02d}", "FAIL", index)
    assert len(row["binaries"]) == probe.ag.READ_ONLY_PROBE_KEEP and "oldest-pass" in row["binaries"]
    assert row["binary"] == "oldest-pass" and row["status"] == "PASS" and "fail01" not in row["binaries"]
    assert all(set(entry) == {"status", "evidence", "checked_at", "policy_version"} for entry in row["binaries"].values())
    for index in range(probe.ag.READ_ONLY_PROBE_KEEP + 1):
        row = _merge(row, f"pass{index:02d}", "PASS", 100 + index)
    assert sorted(row["binaries"]) == [f"pass{index:02d}" for index in range(1, probe.ag.READ_ONLY_PROBE_KEEP + 1)]
    assert row["binary"] == f"pass{probe.ag.READ_ONLY_PROBE_KEEP:02d}"


@pytest.mark.parametrize("keep", [1, 2, 3])
def test_ag_read_only_probe_cap_holds_at_small_keep(monkeypatch, keep):
    """The cap holds at every size; a -0 slice once kept every other executable when the cap was 1."""
    monkeypatch.setattr(probe.ag, "READ_ONLY_PROBE_KEEP", keep)
    row = None
    for index in range(keep + 3):
        row = _merge(row, f"pass{index:02d}", "PASS", index)
    assert sorted(row["binaries"]) == [f"pass{index:02d}" for index in range(3, keep + 3)]
    assert row["binary"] == f"pass{keep + 2:02d}"


def test_ag_read_only_probe_merge_keeps_other_policy_versions():
    """Another PeerHub install sharing the config home may write a newer or older policy; neither wipes the other."""
    current = probe.ag.READ_ONLY_POLICY_VERSION
    row = _merge(None, "newer", "PASS", 0, policy=current + 1)
    row = _merge(row, "older", "PASS", 1, policy=current - 1)
    row = _merge(row, "mine", "PASS", 2)
    assert set(row["binaries"]) == {"newer", "older", "mine"} and row["binary"] == "mine"
    assert row["binaries"]["newer"]["policy_version"] == current + 1
    row = _merge(row, "mine", "FAIL", 3)
    assert row["binary"] == "mine" and row["status"] == "FAIL"  # no current-policy PASS left for the row's own fields


@pytest.mark.parametrize("saved,cause", [
    ({}, "No PASS is saved for any agy executable."),
    ({"status": "PASS", "evidence": "observed", "binary": "current", "policy_version": 11},
     "Its saved result is for probe policy 11; this PeerHub needs"),
    ({"binaries": {"current": {"status": "FAIL", "evidence": "x", "policy_version": 12},
                   "a": {"status": "PASS", "evidence": "x", "policy_version": 12},
                   "b": {"status": "PASS", "evidence": "x", "policy_version": 12}}},
     "Its last saved probe did not PASS. The saved PASS covers 2 other agy executables, not this one."),
    ({"binaries": {"current": {"status": "PASS", "evidence": " ", "policy_version": 12}}}, "Its saved PASS has no evidence."),
    ({"binaries": {"a": {"status": "PASS", "evidence": "x", "policy_version": 13},
                   "b": {"status": "PASS", "evidence": "x", "policy_version": 11},
                   "c": {"status": "PASS", "evidence": "x", "policy_version": "12"},
                   "d": {"status": "FAIL", "evidence": "x", "policy_version": 10}}},
     "A PASS is saved only for probe policy 11, 13, unknown; this PeerHub needs 12."),
    ({"binaries": {"current": {"status": "PASS", "evidence": "x", "policy_version": True}}},
     "Its saved result is for probe policy unknown; this PeerHub needs 12."),
    ({"binaries": {"a": {"status": "PASS", "evidence": " ", "policy_version": 12}}},
     "A saved PASS for another agy executable has no evidence."),
    ({"binaries": {"a": {"status": "PASS", "evidence": "x", "policy_version": True}}},
     "A PASS is saved only for probe policy unknown; this PeerHub needs 12."),
    ({"binary": "z", "status": "PASS", "evidence": "x"},
     "A PASS is saved only for probe policy unknown; this PeerHub needs 12."),
    ({"binaries": {"current": {"status": "PASS", "evidence": "x", "policy_version": 11.0}}},
     "Its saved result is for probe policy 11; this PeerHub needs 12."),
    ({"binaries": {"current": {"status": "PASS", "evidence": "x", "policy_version": 11.5}}},
     "Its saved result is for probe policy unknown; this PeerHub needs 12."),
    ({"binaries": {"a": {"status": "PASS", "evidence": "x", "policy_version": 11.0},
                   "b": {"status": "PASS", "evidence": "x", "policy_version": 11.5}}},
     "A PASS is saved only for probe policy 11, unknown; this PeerHub needs 12."),
])
def test_ag_read_only_refusal_names_the_executable_and_the_cause(monkeypatch, saved, cause):
    monkeypatch.setattr(probe.ag.common, "executable_fingerprint", lambda *_: "current")
    agy = str(Path(__file__).parent / "agy.exe")
    with pytest.raises(PrespawnError) as refused:
        probe.ag.require_read_only_probe([agy], {}, {"ag": {probe.ag.READ_ONLY_PROBE: saved}})
    text = str(refused.value)
    assert text.startswith(f"Read-only ag requires a saved tool-denial PASS for this agy executable ({agy}). {cause}")
    assert "first on PATH" in text and "--only ag.read_only_tools" in text
    assert ("Get-Command agy -All" if sys.platform == "win32" else "which -a agy") in text


def test_ag_probe_policy_version_reads_whole_floats_and_never_a_bool():
    """#1178: 11.0 passes as 11 (as `==` always did) and displays as 11; a bool or a fraction is never a version."""
    current = probe.ag.READ_ONLY_POLICY_VERSION
    entry = {"status": "PASS", "evidence": "x"}
    assert probe.ag._probe_pass({**entry, "policy_version": float(current)})
    assert not probe.ag._probe_pass({**entry, "policy_version": current + 0.5})
    assert not probe.ag._probe_pass({**entry, "policy_version": True})
    assert probe.ag._policy_version(10.0) == 10 and probe.ag._policy_version(10.5) is None
    assert probe.ag._policy_version(True) is None and probe.ag._policy_version(False) is None
    assert probe.ag._policy_version(float("nan")) is None and probe.ag._policy_version("11") is None


def test_ag_read_only_probe_keep_guard_raises_below_one():
    """#1178: the module cap guard is a raise (kept under -O), and the shipped constant passes it."""
    for bad in (0, -1):
        with pytest.raises(ValueError):
            probe.ag._check_probe_keep(bad)
    assert probe.ag._check_probe_keep(1) == 1
    assert probe.ag._check_probe_keep(probe.ag.READ_ONLY_PROBE_KEEP) == probe.ag.READ_ONLY_PROBE_KEEP >= 1


def test_ag_read_only_probe_without_a_fingerprint_saves_nothing(monkeypatch, capsys):
    monkeypatch.setattr(probe, "resolve_binary", lambda _: None)
    saved = []
    monkeypatch.setattr(probe, "_record", lambda *args, **kw: saved.append(args))
    assert probe.main(["--live", "--only", "ag.read_only_tools"]) == 1
    assert saved == [] and capsys.readouterr().out == "FAIL ag.read_only_tools  cannot fingerprint agy (not saved)\n"
