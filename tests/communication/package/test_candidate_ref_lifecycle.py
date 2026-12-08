"""Candidate ref creation and the sealed release gate graph."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.communication.harness import pkg_env
from tests.communication.package.test_rel_validator_evidence import pkg_copy
from tests.communication.package.test_release_flow import REPO, RUN_ID, VERSION
from tools import release_flow

pytestmark = [pytest.mark.package, pytest.mark.release]
SHA = "ab" * 20
BRANCH = f"rel/ci-{SHA}"
REF = f"refs/heads/{BRANCH}"


@pytest.fixture
def dispatch(monkeypatch):
    def invoke(*, post_status=201, lookup_status=200, identity=None, lookup_body=None,
               post_detail="", post_newline="\n"):
        effects = []
        write = Mock()

        def runner(cmd, **kwargs):
            if cmd[:2] == ["git", "push"]:
                effects.append("push")
                return subprocess.CompletedProcess(cmd, 0, b"")
            if cmd[-1] == f"repos/{REPO}/git/refs":
                effects.append("create")
                assert cmd[4:7] == ["--method", "POST", "--input"]
                path, raw = write.call_args.args
                assert cmd[7] == str(path)
                assert json.loads(raw) == {"ref": REF, "sha": SHA}
                if post_status == 201:
                    return subprocess.CompletedProcess(cmd, 0, b"{}")
                message = "Reference already exists" if post_status == 422 else "Forbidden"
                status = f" (HTTP {post_status})" if post_status is not None else ""
                detail = f"gh: {message}{status}{post_newline}{post_detail}"
                return subprocess.CompletedProcess(cmd, 1, b"", detail.encode())
            if cmd[-1] == f"repos/{REPO}/git/ref/heads/{BRANCH}":
                effects.append("lookup")
                assert "--method" not in cmd
                if lookup_status != 200:
                    return subprocess.CompletedProcess(cmd, 1, b"", f"gh: Ref lookup failed (HTTP {lookup_status})\n".encode())
                raw = json.dumps(identity).encode() if lookup_body is None else lookup_body
                return subprocess.CompletedProcess(cmd, 0, raw)
            assert cmd == ["gh", "workflow", "run", "ci.yml", "--ref", BRANCH, "-f", "full_matrix=true",
                           "--repo", f"github.com/{REPO}"]
            effects.append("dispatch")
            return subprocess.CompletedProcess(cmd, 0, f"https://github.com/{REPO}/actions/runs/{RUN_ID}\n".encode())

        flow = release_flow.ReleaseFlow(VERSION, Path("."), runner, lambda _: None)
        flow.repo, flow.head = REPO, SHA
        monkeypatch.setattr(flow, "write_atomic", write)
        monkeypatch.setattr(flow, "fetch_main", lambda: None)
        monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *_: None)
        return flow.dispatch, effects

    return invoke


def test_created_ref(dispatch):
    run, effects = dispatch()
    assert run() == RUN_ID
    assert effects == ["create", "dispatch"]


@pytest.mark.parametrize("post_newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("post_detail", ["", "Additional diagnostic"], ids=["single-line", "multiline"])
def test_same_ref_on_422(dispatch, post_detail, post_newline):
    identity = {"ref": REF, "object": {"sha": "aB" * 20, "type": "commit"}}
    run, effects = dispatch(post_status=422, identity=identity, post_detail=post_detail, post_newline=post_newline)
    assert run() == RUN_ID
    assert effects == ["create", "lookup", "dispatch"]


def test_different_ref_on_422(dispatch):
    run, effects = dispatch(post_status=422, identity={"ref": REF, "object": {"sha": "b" * 40, "type": "commit"}})
    with pytest.raises(release_flow.FlowError, match="identity mismatch"):
        run()
    assert effects == ["create", "lookup"]


@pytest.mark.parametrize("status", [404, 503])
def test_422_lookup_fails(dispatch, status):
    run, effects = dispatch(post_status=422, lookup_status=status)
    with pytest.raises(release_flow.FlowError, match=rf"\(HTTP {status}\)$"):
        run()
    # A transient 5xx lookup is retried with bounded backoff (#803); 4xx is not.
    lookups = 4 if status >= 500 else 1
    assert effects == ["create"] + ["lookup"] * lookups


@pytest.mark.parametrize("identity", [
    {"ref": REF.upper(), "object": {"sha": SHA, "type": "commit"}},
    {"ref": REF, "object": {"sha": SHA[:7], "type": "commit"}},
    {"ref": REF, "object": {"sha": "z" * 40, "type": "commit"}},
    {"object": {"sha": SHA, "type": "commit"}},
    {"ref": REF},
    {"ref": REF, "object": {"sha": None, "type": "commit"}},
    {"ref": REF, "object": []},
    [],
], ids=["wrong-ref", "short-sha", "nonhex-sha", "missing-ref", "missing-object", "null-sha", "bad-object", "bad-root"])
def test_422_wrong_identity(dispatch, identity):
    run, effects = dispatch(post_status=422, identity=identity)
    with pytest.raises(release_flow.FlowError, match="identity mismatch"):
        run()
    assert effects == ["create", "lookup"]


@pytest.mark.parametrize("target", [{"sha": SHA}, {"sha": SHA, "type": "tag"}], ids=["missing", "tag"])
def test_422_requires_commit_target(dispatch, target):
    run, effects = dispatch(post_status=422, identity={"ref": REF, "object": target})
    with pytest.raises(release_flow.FlowError, match="identity mismatch"):
        run()
    assert effects == ["create", "lookup"]


def test_422_invalid_json(dispatch):
    run, effects = dispatch(post_status=422, lookup_body=b"invalid JSON")
    with pytest.raises(release_flow.FlowError, match="malformed"):
        run()
    assert effects == ["create", "lookup"]


def test_other_error_propagates(dispatch):
    run, effects = dispatch(post_status=403)
    with pytest.raises(release_flow.FlowError, match=r"gh: Forbidden \(HTTP 403\)$"):
        run()
    assert effects == ["create"]


def test_forbidden_with_spoofed_422_does_not_look_up_ref(dispatch):
    identity = {"ref": REF, "object": {"sha": SHA, "type": "commit"}}
    run, effects = dispatch(post_status=403, identity=identity, post_detail="x (HTTP 422)")
    with pytest.raises(release_flow.FlowError, match=r"gh: Forbidden \(HTTP 403\)"):
        run()
    assert effects == ["create"]


def test_statusless_error_with_spoofed_422_does_not_look_up_ref(dispatch):
    identity = {"ref": REF, "object": {"sha": SHA, "type": "commit"}}
    run, effects = dispatch(post_status=None, identity=identity, post_detail="x (HTTP 422)")
    with pytest.raises(release_flow.FlowError, match=r"gh: Forbidden\nx \(HTTP 422\)$"):
        run()
    assert effects == ["create"]


@pytest.fixture
def gate_errors(pkg_copy):
    path = pkg_copy / "08_LIFECYCLE/release-gates.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    gates = {gate["id"]: gate for gate in config["gates"]}

    def errors():
        config["gates"] = list(gates.values())
        path.write_bytes((json.dumps(config) + "\n").encode("utf-8"))
        result = pkg_env.run([sys.executable, str(pkg_copy / "tools/seal_package.py")],
                             cwd=pkg_copy.parent, env=pkg_env.clean_env({"PYTHONIOENCODING": "utf-8"}))
        errors = [line.removeprefix("ERROR: ") for line in result.stdout.splitlines() if line.startswith("ERROR: ")]
        assert result.returncode == bool(errors), (result.stdout, result.stderr)
        return errors

    return gates, errors


def live_gate(*, blocking=False, on_fail="OBSERVE"):
    return dict(id="G8", phase="live", blocking=blocking, on_fail=on_fail,
                evidence=["live observation"], depends_on=["G2"])


@pytest.mark.parametrize("blocking", [True, False])
def test_blocking_live_gate(gate_errors, blocking):
    gates, errors = gate_errors
    gates["G8"] = live_gate(blocking=blocking, on_fail="HOLD")
    assert errors() == ["Live gate must be non-blocking and OBSERVE: G8"]


@pytest.mark.parametrize("dependent", ["G5", "G4", "G7"])
def test_live_ancestor(gate_errors, dependent):
    gates, errors = gate_errors
    gates["G8"] = live_gate()
    gates[dependent]["depends_on"].append("G8")
    assert errors() == ["Live gate cannot be a publish or invariant dependency: G8"]


def test_live_gate_as_publish_evidence(gate_errors):
    gates, errors = gate_errors
    gates["G8"] = live_gate()
    gates["G5"]["evidence"].append("G8")
    assert errors() == ["Live gate cannot be a publish or invariant dependency: G8"]


@pytest.mark.parametrize("blocking", [False, True])
def test_g3_messages_unchanged(gate_errors, blocking):
    gates, errors = gate_errors
    if blocking:
        gates["G3"].update(blocking=True, on_fail="HOLD")
        assert errors() == ["G3 must be non-blocking and OBSERVE"]
    else:
        gates["G5"]["depends_on"].append("G3")
        assert errors() == ["G3 cannot be a publish or invariant dependency or required publish evidence"]


def test_shipped_package_still_valid(gate_errors):
    _, errors = gate_errors
    assert errors() == []
