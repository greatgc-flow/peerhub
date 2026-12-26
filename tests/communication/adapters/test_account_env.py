"""P1 RED adapter contracts: account identity before claims, guarded env after.

accounts.AccountRef(slot_id), AccountSnapshot(slot_id, provider, root_realpath)
are immutable dataclasses. CliRuntimeTarget.bind_account_env(snapshot) attaches
the validated environment; env_scrubbed exposes original-case names only.
"""
import hashlib
import json
import os
import re
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from peerhub.extensions import accounts
from peerhub.extensions.adapters import SPECS, CliRuntimeTarget
from peerhub.extensions.adapters import cli_runtime, common
from peerhub.extensions.adapters.cc import CcSpec
from peerhub.extensions.runtime_contract import PrespawnError
from peerhub.extensions.diag_readiness import _matches_binding
from tests.communication.adapters.conftest import calls
from tests.communication.adapters.test_t1_adapters import drain, rec

SLOT_A = "0123456789abcdef"
SLOT_B = "fedcba9876543210"
PREFIXES = ("ANTHROPIC_", "CLAUDE_CODE_", "OPENAI_", "CODEX_")
CALLER_MARKERS = {"PEERHUB_PEER", "PEERHUB_STREAM"}


@pytest.fixture
def parent_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    # A mapping models the original spelling on POSIX and case-insensitive
    # matching on Windows, where os.environ normally uppercases inserted keys.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(PREFIXES) and k.upper() != "CLAUDE_CONFIG_DIR"}
    env.update({"CLAUDE_CONFIG_DIR": str(tmp_path / "ambient-cc"),
                "CODEX_HOME": str(tmp_path / "ambient-cx"),
                "AnThRoPiC_ApI_KeY": "parent-anthropic-credential",
                "claude_code_auth_token": "parent-claude-credential",
                "OpenAI_API_KEY": "parent-openai-credential",
                "cOdEx_ApI_KeY": "parent-codex-credential",
                "ANTHROPIC_BASE_URL": "https://parent.invalid",
                "CLAUDE_CODE_SWITCH": "parent-switch",
                "OPENAI_MODEL": "parent-model",
                "CODEX_PROFILE": "parent-profile",
                "PEERHUB_PEER": "ag",
                "PEERHUB_STREAM": "parent-stream",
                "UNRELATED_SETTING": "keep-me"})
    monkeypatch.setattr(cli_runtime.os, "environ", env)
    return env


@pytest.mark.parametrize("kind", ["cc", "cx"])
@pytest.mark.parametrize("writable", [False, True])
def test_unbound_binding_and_fingerprint_golden(tmp_path, kind, writable):
    # Frozen pre-P1 formula; account support must not change this scope input.
    target = CliRuntimeTarget(kind, tmp_path, model="m-test", effort="low", writable=writable)
    scope = os.path.normcase(str(tmp_path.resolve())) + ("|w" if writable else "|r")
    golden = "m-test/low#" + hashlib.sha256(scope.encode("utf-8")).hexdigest()[:12]
    assert target.binding() == golden
    assert target.fingerprint() == f"adapter:{kind}:v2"


@pytest.mark.parametrize("kind", ["cc", "cx"])
@pytest.mark.parametrize("writable", [False, True])
def test_account_scope_hash_and_readiness_format(tmp_path, monkeypatch, kind, writable):
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.resolve_profile", lambda *args, **kwargs: ("m-test", "low"))
    profile = f"{kind}.standard"
    options = dict(model="m-test", effort="low", profile=profile, writable=writable)
    plain = CliRuntimeTarget(kind, tmp_path, **options)
    a = CliRuntimeTarget(kind, tmp_path, account=accounts.AccountRef(SLOT_A), **options)
    b = CliRuntimeTarget(kind, tmp_path, account=accounts.AccountRef(SLOT_B), **options)
    prefix = f"{profile}/m-test/low"
    scope = f"{os.path.normcase(str(tmp_path.resolve()))}|{'w' if writable else 'r'}|acct:{SLOT_A}"
    assert a.binding() == prefix + "#" + hashlib.sha256(scope.encode("utf-8")).hexdigest()[:12]
    assert re.fullmatch(re.escape(prefix) + r"#[0-9a-f]{12}", a.binding())
    assert _matches_binding(a.binding(), prefix)
    assert len({plain.binding(), a.binding(), b.binding()}) == 3
    assert plain.fingerprint() == a.fingerprint() == b.fingerprint() == f"adapter:{kind}:v2"


def test_reference_and_validated_snapshot_are_immutable(tmp_path):
    ref = accounts.AccountRef(SLOT_A)
    snapshot = accounts.AccountSnapshot(slot_id=SLOT_A, provider="cc", root_realpath=tmp_path)
    with pytest.raises(FrozenInstanceError):
        ref.slot_id = SLOT_B
    with pytest.raises(FrozenInstanceError):
        snapshot.root_realpath = tmp_path / "elsewhere"


@pytest.mark.parametrize("kind", ["cc", "cx"])
def test_read_only_preflight_without_gate_needs_no_launch_inputs(monkeypatch, kind):
    target = CliRuntimeTarget(kind, Path.cwd(), account=accounts.AccountRef(SLOT_A))

    def forbidden():
        pytest.fail("a provider without a gate must not read probe results or resolve a binary for policy validation")

    monkeypatch.setattr(cli_runtime, "read_launch_probe_results", forbidden)
    monkeypatch.setattr(target, "_base", forbidden)
    for snapshot in (None, accounts.AccountSnapshot(SLOT_A, kind, Path.cwd() / "account")):
        if snapshot is not None:
            target.bind_account_env(snapshot)
        assert target.validate_execution_policy() is None
        assert "read_only_check" not in target.execution_metadata()


@pytest.mark.parametrize("collect_metadata", [False, True], ids=["direct", "bridge"])
def test_bound_read_only_gate_rechecks_before_launch(monkeypatch, collect_metadata):
    root = Path.cwd() / "account"
    checked = []
    saved = {"allow": True}

    class GatedSpec(CcSpec):
        def read_only_check(self, base, env, results):
            assert base == ["fixture"]
            assert env["CLAUDE_CONFIG_DIR"] == str(root)
            assert "ANTHROPIC_API_KEY" not in env
            checked.append(results["allow"])
            if results["allow"]:
                return common.ReadOnlyCheck("passed", "saved proof")
            return common.ReadOnlyCheck("refused", "proof withdrawn", "proof withdrawn")

    monkeypatch.setitem(SPECS, "cc", GatedSpec())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-test-credential")
    monkeypatch.setattr(cli_runtime, "read_launch_probe_results", lambda: saved)
    target = CliRuntimeTarget("cc", Path.cwd(), command=["fixture"], account=accounts.AccountRef(SLOT_A))

    def forbidden(*args, **kwargs):
        pytest.fail("a turn reached subprocess setup without a passing gate")

    monkeypatch.setattr(target, "_check_workspace", forbidden)
    monkeypatch.setattr(cli_runtime, "BoundedProcess", forbidden)
    assert target.validate_execution_policy() is None
    assert checked == []
    with pytest.raises(PrespawnError, match="account environment has not been bound"):
        drain(target.deliver(target.create_session(), rec(), []))
    assert checked == []

    target.bind_account_env(accounts.AccountSnapshot(SLOT_A, "cc", root))
    check = target.validate_execution_policy()
    assert check is not None and check.status == "passed"
    if collect_metadata:
        assert "read_only_check" not in target.execution_metadata()
    saved["allow"] = False
    with pytest.raises(PrespawnError, match="proof withdrawn"):
        drain(target.deliver(target.create_session(), rec(), []))
    assert checked == ([True, True, False] if collect_metadata else [True, False])


def test_read_only_launch_enforcement_override_enables_gate(monkeypatch):
    class LaunchGateSpec(CcSpec):
        def require_read_only_launch(self, base, env, results):
            raise PrespawnError("launch gate refused")

    spec = LaunchGateSpec()
    monkeypatch.setitem(SPECS, "cc", spec)
    monkeypatch.setattr(cli_runtime, "read_launch_probe_results", lambda: {})
    target = CliRuntimeTarget("cc", Path.cwd(), command=["fixture"])
    assert spec.has_read_only_gate
    with pytest.raises(PrespawnError, match="launch gate refused"):
        target.validate_execution_policy()


@pytest.mark.parametrize("kind", ["cc", "cx"])
@pytest.mark.parametrize("operation", ["env", "discover", "deliver"])
def test_bound_target_fails_closed_until_env_attached(mk, monkeypatch, kind, operation):
    target = mk(kind, account=accounts.AccountRef(SLOT_A))

    def forbidden(*args, **kwargs):
        raise AssertionError("unbound account environment reached subprocess")

    monkeypatch.setattr(common, "run_bounded", forbidden)  # CLI probes spawn through adapters/common.py
    monkeypatch.setattr(cli_runtime, "BoundedProcess", forbidden)
    with pytest.raises(PrespawnError, match="(?i)account|environment|bound"):
        if operation == "env":
            _ = target._env
        elif operation == "discover":
            target.discover()
        else:
            drain(target.deliver(target.create_session(), rec(), []))
    assert calls(mk.log) == []


@pytest.mark.parametrize("kind,root_var", [("cc", "CLAUDE_CONFIG_DIR"), ("cx", "CODEX_HOME")])
def test_scrubbed_env_disclosure_parent_unchanged_and_sanitized(tmp_path, parent_env, kind, root_var):
    root = tmp_path / "private account root"
    root.mkdir()
    before = dict(parent_env)
    target = CliRuntimeTarget(kind, tmp_path, account=accounts.AccountRef(SLOT_A), env_extra={"FAKE_MODE": "ok"})
    target.bind_account_env(accounts.AccountSnapshot(slot_id=SLOT_A, provider=kind, root_realpath=root))
    child = target._env
    assert child[root_var] == str(root)
    removed = {name for name in before if name.upper().startswith(PREFIXES) and name.upper() != root_var}
    expected = {name: value for name, value in before.items() if name not in removed | CALLER_MARKERS}
    expected[root_var] = str(root)
    expected["FAKE_MODE"] = "ok"
    expected.update(SPECS[kind].launch_env)  # R-cli-no-self-update
    assert child == expected  # all unrelated variables retain their original values
    assert set(target.env_scrubbed) == removed
    assert len(target.env_scrubbed) == len(removed)
    assert parent_env == before and os.environ == before
    for name in removed:
        assert name not in child
        assert before[name] not in target.env_scrubbed
    # Parent credentials remain sanitizer inputs after they disappear from env.
    secrets = [before[name] for name in before if "credential" in before[name]]
    evidence = target._san.clean(" | ".join([*secrets, str(root)]))
    assert all(value not in evidence for value in [*secrets, str(root)])
    assert "[REDACTED]" in evidence


@pytest.mark.parametrize("kind", ["cc", "cx"])
def test_unbound_environment_golden(tmp_path, parent_env, kind):
    before = dict(parent_env)
    target = CliRuntimeTarget(kind, tmp_path, env_extra={"OPENAI_API_KEY": "explicit-override", "NEW": "extra"})
    expected = {name: value for name, value in before.items() if name not in CALLER_MARKERS}
    assert target._env == {**expected, "OPENAI_API_KEY": "explicit-override", "NEW": "extra", **SPECS[kind].launch_env}
    assert parent_env == before


def test_mismatched_snapshot_never_attaches_another_account(tmp_path):
    target = CliRuntimeTarget("cc", tmp_path, account=accounts.AccountRef(SLOT_A))
    with pytest.raises(PrespawnError):
        target.bind_account_env(accounts.AccountSnapshot(slot_id=SLOT_B, provider="cc", root_realpath=tmp_path))
    with pytest.raises(PrespawnError):
        _ = target._env


@pytest.mark.parametrize("root", [r"C:\Private\RootCase\계정", "/Private/RootCase/계정"])
def test_account_root_representations_are_redacted(tmp_path, root):
    target = CliRuntimeTarget("cc", tmp_path, account=accounts.AccountRef(SLOT_A))
    snapshot = accounts.AccountSnapshot(slot_id=SLOT_A, provider="cc", root_realpath=Path(root))
    target.bind_account_env(snapshot)
    raw = str(snapshot.root_realpath)
    spellings = {raw, raw.replace("\\", "/"), raw.lower(), raw.casefold(), raw.replace("\\", "/").casefold()}
    spellings |= {json.dumps(value)[1:-1] for value in list(spellings)}
    for spelling in spellings:
        cleaned = target._san.clean(f"failed to open {spelling}")
        assert spelling not in cleaned and "[REDACTED]" in cleaned
