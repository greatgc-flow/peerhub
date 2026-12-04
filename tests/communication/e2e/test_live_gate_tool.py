"""The live gate spends real provider quota: it must refuse to run without consent, in CI, or without the provider CLIs."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from shutil import rmtree
from tempfile import gettempdir
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest

from tools import live_gate


def test_refuses_without_yes(capsys, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    assert live_gate.main([]) == 2
    assert "--yes" in capsys.readouterr().err


def test_refuses_in_ci_even_with_yes(capsys, monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(live_gate.subprocess, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    assert live_gate.main(["--yes"]) == 2
    assert "local-only" in capsys.readouterr().err


def test_refuses_when_provider_clis_missing(capsys, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: None)
    monkeypatch.setattr(live_gate.subprocess, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    assert live_gate.main(["--yes"]) == 2
    assert "agy" in capsys.readouterr().err


def test_runs_each_stage_with_live_env_and_junit(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: name)
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **k: "abc1234567890" if "rev-parse" in cmd else "")
    calls = []
    stamps = []
    import tools.release_evidence as re_mod
    monkeypatch.setattr(re_mod, "stamp_junit", lambda path, **k: stamps.append((path.name, k)))

    def fake_call(cmd, cwd, env):
        calls.append((cmd, env["PEERHUB_LIVE"]))
        junit = next(x for x in cmd if x.startswith("--junitxml=")).split("=", 1)[1]
        Path(junit).write_text("<testsuite/>")
        return 0

    monkeypatch.setattr(live_gate.subprocess, "call", fake_call)
    from peerhub import __version__
    monkeypatch.setattr(live_gate, "EVIDENCE_DIR", tmp_path)  # a full passing run needs its evidence file
    (tmp_path / f"2026-11-14-v{__version__}.json").write_text("{}", encoding="utf-8")
    assert live_gate.main(["--yes", "--out", str(tmp_path)]) == 0
    assert [c[0][len(c[0]) - c[0][::-1].index("-m")] for c in calls] == [live_gate.STAGE_SELECTIONS[stage] for stage in ("live", "slow", "e2e")]
    assert all(env == "1" for _, env in calls) and any("g3-slow.xml" in a for a in calls[1][0])
    assert stamps == [(n, {"commit": "abc1234567890", "gate": "G3"}) for n in ("g3.xml", "g3-slow.xml", "g3-e2e.xml")]
    calls.clear()
    assert live_gate.main(["--yes", "--only", "slow", "--out", str(tmp_path)]) == 0 and len(calls) == 1


def test_failed_live_stage_does_not_spend_quota_on_later_stages(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: name)
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **k: "abc123" if "rev-parse" in cmd else "")
    import tools.release_evidence as re_mod
    stamps = []
    monkeypatch.setattr(re_mod, "stamp_junit", lambda path, **k: stamps.append(path.name))
    (tmp_path / "g3-slow.xml").write_text("stale", encoding="utf-8")
    (tmp_path / "g3-e2e.xml").write_text("stale", encoding="utf-8")
    calls = []

    def failed_call(cmd, **kwargs):
        calls.append(cmd)
        junit = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml="))
        Path(junit).write_text("<testsuite failures='1'/>", encoding="utf-8")
        return 1

    monkeypatch.setattr(live_gate.subprocess, "call", failed_call)
    assert live_gate.main(["--yes", "--out", str(tmp_path)]) == 1
    assert len(calls) == 1
    assert stamps == ["g3.xml"]
    assert not (tmp_path / "g3-slow.xml").exists()
    assert not (tmp_path / "g3-e2e.xml").exists()


@pytest.mark.parametrize("mode_args", [
    [],
    ["--allow-dirty"],
    ["--only", "canary"],
    ["--allow-dirty", "--only", "canary"],
])
def test_dirty_tree_never_runs_or_stamps_g3(mode_args, capsys, monkeypatch, tmp_path):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: name)
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **k: "deadbeef" if "rev-parse" in cmd else " M peerhub/x.py")
    calls = []
    monkeypatch.setattr(live_gate.subprocess, "call", lambda *a, **k: calls.append(a) or 0)
    import tools.release_evidence as re_mod
    stamps = []
    monkeypatch.setattr(re_mod, "stamp_junit", lambda *a, **k: stamps.append((a, k)))
    argv = ["--yes", "--out", str(tmp_path), *mode_args]
    try:
        code = live_gate.main(argv)
    except SystemExit as exc:  # argparse rejects the retired --allow-dirty option
        code = exc.code
    assert code == 2
    assert calls == []
    assert stamps == []
    assert list(tmp_path.iterdir()) == []
    err = capsys.readouterr().err
    assert "uncommitted" in err or "unrecognized arguments" in err


def test_stage_selections_are_disjoint_and_preserve_union():
    from itertools import product
    for live, slow, e2e in product((False, True), repeat=3):
        names = {"live": live, "slow": slow, "e2e": e2e}
        selected = [eval(expr, {"__builtins__": {}}, names)
                    for expr in live_gate.STAGE_SELECTIONS.values()]
        assert sum(selected) == int(live or slow or e2e)


def test_single_peer_live_stage_allows_missing_binaries_and_filters(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: None)
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **k: "abc123" if "rev-parse" in cmd else "")
    calls = []
    monkeypatch.setattr(live_gate.subprocess, "call", lambda cmd, **k: calls.append(cmd) or 0)
    assert live_gate.main(["--yes", "--only", "live", "--peer", "cx", "--out", str(tmp_path)]) == 0
    assert len(calls) == 1
    assert calls[0][len(calls[0]) - 1 - calls[0][::-1].index("-m") + 1] == "(live and not slow and not e2e) and cx"


def test_single_peer_canary_has_separate_output_without_release_stamp(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: None)
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **k: "abc123" if "rev-parse" in cmd else "")
    import tools.release_evidence as re_mod
    stamps = []
    monkeypatch.setattr(re_mod, "stamp_junit", lambda *a, **k: stamps.append((a, k)))
    calls = []

    def fake_call(cmd, **kwargs):
        calls.append(cmd)
        junit = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml="))
        Path(junit).write_text("<testsuite/>\n", encoding="utf-8")
        assert kwargs["env"]["PEERHUB_LIVE"] == "1"
        return 0

    monkeypatch.setattr(live_gate.subprocess, "call", fake_call)
    assert live_gate.main(["--yes", "--only", "canary", "--peer", "cc", "--out", str(tmp_path)]) == 0
    assert len(calls) == 1
    assert calls[0][len(calls[0]) - 1 - calls[0][::-1].index("-m") + 1] == "(canary) and cc"
    assert (tmp_path / "canary.xml").is_file()
    assert not (tmp_path / "g3.xml").exists()
    assert stamps == []


def test_peer_filter_requires_live_or_canary_stage():
    import pytest
    with pytest.raises(SystemExit) as exc:
        live_gate.main(["--yes", "--peer", "cc"])
    assert exc.value.code == 2


@pytest.mark.parametrize("corrupt", [None, "junit", "json", "sha", "stale"])
def test_checkpoint_reuses_only_verified_completed_live_stages(monkeypatch, capsys, corrupt):
    from tools import release_evidence

    sha = "a" * 40
    version = live_gate.source_version(live_gate.ROOT)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(live_gate.shutil, "which", lambda name: name)
    monkeypatch.setattr(live_gate.subprocess, "check_output", lambda cmd, **k: sha if "rev-parse" in cmd else "")
    out = Path(gettempdir()).resolve() / f"peerhub-live-checkpoint-test-{uuid4().hex}"
    out.mkdir()
    try:
        monkeypatch.setattr(live_gate, "EVIDENCE_DIR", out)
        checkpoint = out / "checkpoint.json"
        evidence = out / f"2026-11-14-v{version}.json"
        args = ["--yes", "--out", str(out), "--checkpoint", str(checkpoint)]
        calls = []
        fail_at = "g3-slow.xml"

        def fake_call(cmd, **kwargs):
            junit = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--junitxml=")))
            calls.append(junit.name)
            if junit.name == fail_at:
                junit.write_text('<testsuite><testcase name="failed"><failure/></testcase></testsuite>', encoding="utf-8")
                return 1
            suite = ET.Element("testsuite")
            for node in sorted(release_evidence.g3_case_nodes(junit.name, set(), selected=True)):
                module, name = node.split("::")
                ET.SubElement(suite, "testcase", classname=module.removesuffix(".py").replace("/", "."), name=name)
            ET.ElementTree(suite).write(junit, encoding="utf-8")
            if junit.name == "g3.xml":
                evidence.write_text('{"providers": {}}\n', encoding="utf-8")
            return 0

        monkeypatch.setattr(live_gate.subprocess, "call", fake_call)
        assert live_gate.main(args) == 1
        assert calls == ["g3.xml", "g3-slow.xml"]
        assert not (out / "g3-e2e.xml").exists()
        digest = live_gate.file_digest(out / "g3.xml")
        if corrupt == "junit":
            (out / "g3.xml").write_text("changed", encoding="utf-8")
        elif corrupt == "json":
            evidence.write_text("changed", encoding="utf-8")
        elif corrupt == "sha":
            checkpoint.write_text(checkpoint.read_text(encoding="utf-8").replace(sha, "b" * 40), encoding="utf-8")
        elif corrupt == "stale":
            ttl, _ = release_evidence.load_release_policy(live_gate.ROOT / live_gate.RELEASE_POLICY_REL)
            later = release_evidence._now() + timedelta(seconds=ttl + 1)
            monkeypatch.setattr(release_evidence, "_now", lambda: later)
        calls.clear()
        fail_at = None
        assert live_gate.main([*args, "--resume"]) == int(corrupt is not None)
        if corrupt:
            assert calls == []
            assert ("stale" if corrupt == "stale" else "checkpoint") in capsys.readouterr().err
        else:
            assert calls == ["g3-slow.xml", "g3-e2e.xml"]
            assert live_gate.file_digest(out / "g3.xml") == digest
    finally:
        if out.resolve() == out:
            rmtree(out)
