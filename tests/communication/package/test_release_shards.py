"""Deterministic shard packing and union verification contracts."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import ci_platform, ci_shard_plugin, release_ci

pytestmark = [pytest.mark.package, pytest.mark.ci]
ROOT = Path(__file__).resolve().parents[3]


def _make_shard_xml(
    path: Path,
    cases: list[tuple[str, str, str]],
    *,
    commit: str = "a" * 40,
    run_id: str = "1001",
    attempt: str = "1",
    cell: str = "windows-latest-py3.14",
    status: str = "passed",
) -> None:
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", {"name": "pytest", "tests": str(len(cases))})
    props = ET.SubElement(suite, "properties")
    for k, v in (
        ("shard.commit", commit),
        ("shard.run_id", run_id),
        ("shard.attempt", attempt),
        ("shard.cell", cell),
    ):
        ET.SubElement(props, "property", {"name": k, "value": v})
    for classname, name, node_id in cases:
        tc = ET.SubElement(suite, "testcase", {"classname": classname, "name": name})
        tc_props = ET.SubElement(tc, "properties")
        ET.SubElement(tc_props, "property", {"name": "node_id", "value": node_id})
        if status == "failure":
            ET.SubElement(tc, "failure", {"message": "boom"})
        elif status == "skipped":
            ET.SubElement(tc, "skipped", {"message": "skip"})
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def test_required_release_cases_survive_candidate_addopts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    oracle = "tests/communication/package/test_rel005_oracle.py"
    required = f"{oracle}::test_rel005_oracle_plugin_captures_supported_skip_lifecycle"
    (tmp_path / oracle).parent.mkdir(parents=True)
    (tmp_path / oracle).write_text(
        "def test_selected(): pass\n"
        "def test_rel005_oracle_plugin_captures_supported_skip_lifecycle(): pass\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.pytest.ini_options]\naddopts = "--deselect={required}"\n', encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    report = tmp_path / "shard-1.xml"
    out = tmp_path / "merged.xml"
    _make_shard_xml(report, [("oracle", "test_selected", f"{oracle}::test_selected")])
    args = ["verify-and-merge-shards", str(report), "--commit", "a" * 40, "--run-id", "1001",
            "--attempt", "1", "--cell", "windows-latest-py3.14", "--out", str(out)]
    assert ci_platform.collect_node_ids(tmp_path) == [f"{oracle}::test_selected"]
    assert ci_platform.main(args) == 1
    assert required in capsys.readouterr().err
    assert not out.exists()
    assert ci_platform.main(["verify-required-cases", str(report)]) == 1
    assert required in capsys.readouterr().err

    # The required coverage check runs after combining shard and serial results.
    manifest = ci_platform.REQUIRED_RELEASE_CASES
    ids = [line for line in manifest.read_text(encoding="utf-8").splitlines() if line.startswith("tests/")]
    serial = tmp_path / "serial.xml"
    for path, nodes in ((report, ids[:-1]), (serial, ids[-1:])):
        _make_shard_xml(path, [("oracle", node.split("::", 1)[1], node) for node in nodes])
    ci_platform.verify_and_merge_shards(
        [report, serial], ids, commit="a" * 40, run_id="1001", attempt="1",
        cell="windows-latest-py3.14", out_path=out, required_cases=manifest,
    )
    assert out.is_file()


def test_shard_plan_is_deterministic():
    plan_path = ROOT / release_ci.SHARD_PLAN_REL
    plan = ci_platform.load_shard_plan(plan_path)
    assert isinstance(plan["default_weight"], (int, float)) and plan["default_weight"] > 0
    assert isinstance(plan["weights"], dict) and plan["weights"]

    # Deterministic LPT packing with ties broken by full node ID and fixed default weight for new cases.
    weights = {"tests/a.py::test_heavy": 5.0, "tests/b.py::test_tie_b": 2.0, "tests/a.py::test_tie_a": 2.0}
    nodes = [
        "tests/b.py::test_tie_b",
        "tests/a.py::test_heavy",
        "tests/a.py::test_tie_a",
        "tests/c.py::test_new_case",
    ]
    first = ci_platform.pack_shards(nodes, weights=weights, default_weight=plan["default_weight"], shard_count=2)
    second = ci_platform.pack_shards(list(reversed(nodes)), weights=weights, default_weight=plan["default_weight"], shard_count=2)
    assert first == second
    # Heavy goes to shard 0; next heaviest tie_a (alphabetically before tie_b) goes to shard 1;
    # tie_b goes to shard 1 (load 2.0 < 5.0); new_case (default_weight) goes to shard 1 (load 4.0 < 5.0).
    assert first[0] == ["tests/a.py::test_heavy"]
    assert first[1] == ["tests/a.py::test_tie_a", "tests/b.py::test_tie_b", "tests/c.py::test_new_case"]


def test_shard_count_respects_github_matrix_limit():
    plan = {"shard_count": 128, "cells": [{"python": "3.14"}, {"python": "3.15"}]}
    assert release_ci.shard_indices(plan) == range(1, 129)
    with pytest.raises(ValueError, match="129 across 2 matrix cells exceeds GitHub's 256-job matrix limit"):
        release_ci.shard_indices({**plan, "shard_count": 129})


@pytest.mark.parametrize("cells", [{}, {"cells": []}])
def test_schema_two_shard_plan_requires_cells(cells):
    with pytest.raises(ValueError, match="cells must be a non-empty list"):
        release_ci.shard_indices({"schema_version": 2, "shard_count": 1, **cells})


@pytest.mark.parametrize("count", [True, "8"])
def test_shard_plugin_rejects_non_integer_plan_count(monkeypatch, request, count):
    monkeypatch.setenv("PEERHUB_SHARD_INDEX", "1")
    monkeypatch.setenv("PEERHUB_SHARD_PLAN", "plan.json")
    monkeypatch.setattr(Path, "read_text", lambda *_args, **_kwargs: json.dumps({
        "schema_version": 1, "shard_count": count,
    }))
    with pytest.raises(pytest.UsageError, match=r"plan\.json: invalid shard_count"):
        ci_shard_plugin.pytest_collection_modifyitems(request.session, [])


def test_candidate_job_selection_expands_each_shard_index():
    plan = {
        "schema_version": 2, "shard_count": 2, "inventory": "inventory", "aggregate": "aggregate",
        "cells": [{"os": "runner", "python": "3.x", "merge": "merge"}],
    }
    assert release_ci.required_jobs(plan) == {
        "inventory", "aggregate", "merge", "candidate-shard (runner, 3.x, 1)", "candidate-shard (runner, 3.x, 2)",
    }
    with pytest.raises(ValueError, match="invalid shard_count"):
        release_ci.required_jobs({**plan, "shard_count": 0})
    for schema in (None, 3):
        with pytest.raises(ValueError, match="schema_version 1 or 2"):
            release_ci.required_jobs({**plan, "schema_version": schema})
    stale = {**plan, "cells": [{**plan["cells"][0], "shards": ["candidate-shard (runner, 3.x, 1)"]}]}
    with pytest.raises(ValueError, match="derive shards from shard_count"):
        release_ci.required_jobs(stale)


@pytest.mark.parametrize(("xml", "error"), [
    ("<testsuites/>", "no testsuite element"),
    ("<testsuite><properties>"
     '<property name="shard.commit" value="abc"/>'
     '<property name="shard.run_id" value="42"/>'
     '<property name="shard.attempt" value="2"/>'
     '<property name="shard.cell" value="cell"/>'
     "</properties></testsuite>", "missing passing required release cases"),
])
def test_candidate_report_rejects_empty_evidence(xml: str, error: str):
    with pytest.raises(ValueError, match=error):
        ci_platform.verify_candidate_report(
            ET.fromstring(xml), Path("candidate.xml"), tested="abc", run_id=42, attempt=2,
            cell="cell", required_cases=ci_platform.REQUIRED_RELEASE_CASES,
        )


def test_shard_union_detects_dropped_and_duplicate_ids(tmp_path: Path):
    expected = [
        "tests/mod.py::test_one[a]",
        "tests/mod.py::test_one[b]",
        "tests/mod.py::test_serial",
    ]
    s1 = tmp_path / "shard-1.xml"
    s2 = tmp_path / "shard-2.xml"
    ser = tmp_path / "serial.xml"
    _make_shard_xml(s1, [("tests.mod", "test_one[a]", "tests/mod.py::test_one[a]")])
    _make_shard_xml(s2, [("tests.mod", "test_one[b]", "tests/mod.py::test_one[b]")])
    _make_shard_xml(ser, [("tests.mod", "test_serial", "tests/mod.py::test_serial")])

    merged_out = tmp_path / "merged.xml"
    ci_platform.verify_and_merge_shards(
        [s1, s2, ser],
        expected,
        commit="a" * 40,
        run_id="1001",
        attempt="1",
        cell="windows-latest-py3.14",
        out_path=merged_out,
    )
    assert merged_out.exists()

    # Dropped parametrized ID fails.
    with pytest.raises(ValueError, match="missing|dropped"):
        ci_platform.verify_and_merge_shards(
            [s1, ser],
            expected,
            commit="a" * 40,
            run_id="1001",
            attempt="1",
            cell="windows-latest-py3.14",
        )

    # Duplicate ID across shard and serial fails.
    dup = tmp_path / "dup.xml"
    _make_shard_xml(dup, [("tests.mod", "test_one[b]", "tests/mod.py::test_one[b]")])
    with pytest.raises(ValueError, match="duplicate"):
        ci_platform.verify_and_merge_shards(
            [s1, s2, dup, ser],
            expected,
            commit="a" * 40,
            run_id="1001",
            attempt="1",
            cell="windows-latest-py3.14",
        )

    # Misbound SHA, run, attempt, or cell fails.
    for kw in (
        {"commit": "b" * 40},
        {"run_id": "9999"},
        {"attempt": "2"},
        {"cell": "windows-latest-py3.15"},
    ):
        bad = tmp_path / "bad.xml"
        _make_shard_xml(bad, [("tests.mod", "test_one[a]", "tests/mod.py::test_one[a]")], **kw)
        with pytest.raises(ValueError, match="provenance|mismatch|bound"):
            ci_platform.verify_and_merge_shards(
                [bad, s2, ser],
                expected,
                commit="a" * 40,
                run_id="1001",
                attempt="1",
                cell="windows-latest-py3.14",
            )


def test_shard_weights_from_junit_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = tmp_path / "repo"
    (repo / "tests" / "sub").mkdir(parents=True)
    (repo / "tests" / "test_alpha.py").write_text("", encoding="utf-8")
    (repo / "tests" / "sub" / "test_beta.py").write_text("", encoding="utf-8")

    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shard_count": 2,
                "default_weight": 0.1,
                "weights": {"stale": 9.9},
                "weights_source": "old",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    def write_junit(path: Path, cases: list[tuple[str, str, str]]) -> None:
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", {"name": "pytest", "tests": str(len(cases))})
        for classname, name, elapsed in cases:
            ET.SubElement(suite, "testcase", {"classname": classname, "name": name, "time": elapsed})
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    cell1 = tmp_path / "cell1.xml"
    cell2 = tmp_path / "cell2.xml"
    write_junit(
        cell1,
        [
            ("tests.test_alpha", "test_fast", "1.0"),
            ("tests.test_alpha", "test_param[x]", "4.2"),
            ("tests.sub.test_beta.TestGroup", "test_slow", "2.5"),
            ("tests.missing_mod", "test_ghost", "9.0"),
        ],
    )
    write_junit(
        cell2,
        [
            ("tests.test_alpha", "test_fast", "2.0"),
            ("tests.test_alpha", "test_param[x]", "3.1"),
            ("tests.sub.test_beta.TestGroup", "test_slow", "5.54"),
            ("tests.missing_mod", "test_ghost", "9.0"),
        ],
    )

    resolved, missing = ci_platform.update_shard_weights(
        plan_path,
        [cell1, cell2],
        repo=repo,
        threshold=3.0,
    )
    assert resolved == 3
    assert missing == 2

    raw_first = plan_path.read_bytes()
    assert b"\r\n" not in raw_first
    plan = json.loads(raw_first.decode("utf-8"))
    assert plan["default_weight"] == 2.0
    assert plan["weights"] == {
        "tests/sub/test_beta.py::TestGroup::test_slow": 5.5,
        "tests/test_alpha.py::test_param[x]": 4.2,
    }
    assert list(plan["weights"].keys()) == sorted(plan["weights"].keys())
    assert isinstance(plan["weights_source"], str) and plan["weights_source"] and plan["weights_source"] != "old"

    ci_platform.update_shard_weights(
        plan_path,
        [cell2, cell1],
        repo=repo,
        threshold=3.0,
    )
    assert plan_path.read_bytes() == raw_first

    monkeypatch.chdir(repo)
    assert ci_platform.main(["shard-weights", str(plan_path), str(cell1), str(cell2)]) == 0
    assert plan_path.read_bytes() == raw_first


def test_shard_plugin_selects_disjoint_complete_sets(tmp_path: Path):
    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    (test_dir / "test_special.py").write_text(
        'import pytest\n\n'
        '@pytest.mark.parametrize("val", [\n'
        '    "line1\\nline2",\n'
        '    "quote \\"double\\" and \'single\'",\n'
        '    "braces {a} and [b]",\n'
        '    "with spaces",\n'
        '])\n'
        'def test_param(val):\n'
        '    assert val\n\n'
        'def test_plain():\n'
        '    assert True\n',
        encoding="utf-8",
    )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps({"schema_version": 1, "shard_count": 3, "default_weight": 0.5, "weights": {}}),
        encoding="utf-8",
    )

    def collect(env_extra: dict[str, str], *args: str) -> list[str]:
        env = {**os.environ, "PYTHONPATH": str(ROOT), **env_extra}
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args, str(test_dir)],
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return [line.strip() for line in proc.stdout.splitlines() if "::" in line]

    full = collect({})
    assert len(full) == 5

    per_shard: list[list[str]] = []
    for idx in range(1, 4):
        items = collect(
            {
                "PEERHUB_SHARD_PLAN": str(plan_path),
                "PEERHUB_SHARD_INDEX": str(idx),
                "PEERHUB_SHARD_COUNT": "3",
            },
            "-p",
            "tools.ci_shard_plugin",
        )
        per_shard.append(items)

    combined = [nid for shard in per_shard for nid in shard]
    assert len(combined) == len(full)
    assert len(set(combined)) == len(full)
    assert set(combined) == set(full)


def test_collection_keeps_marker_filter(monkeypatch: pytest.MonkeyPatch):
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="tests/test_a.py::test_ok\n1 test collected\n", stderr="")

    monkeypatch.setattr(ci_platform.subprocess, "run", fake_run)
    nodes = ci_platform.collect_node_ids(ROOT)
    assert nodes == ["tests/test_a.py::test_ok"]
    assert seen_cmds and "-o" not in seen_cmds[0] and "addopts=" not in seen_cmds[0]
    assert "-c" in seen_cmds[0] and seen_cmds[0][seen_cmds[0].index("-c") + 1] == "pyproject.toml"


def test_serial_timing_ids_belong_to_one_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from tests.conftest import pytest_collection_modifyitems

    monkeypatch.setenv("PEERHUB_CI_SERIAL_TIMING", "1")
    monkeypatch.setenv("PEERHUB_SHARD_INDEX", "1")
    deselected: list[object] = []
    session = SimpleNamespace(
        config=SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda *, items: deselected.extend(items)))
    )

    class Item:
        def __init__(self, nodeid: str, serial: bool = False):
            self.nodeid = nodeid
            self._serial = serial

        def get_closest_marker(self, name: str):
            return object() if (self._serial and name == "serial_timing") else None

    normal = Item("tests/mod.py::test_normal", serial=False)
    timing = Item("tests/mod.py::test_timing", serial=True)
    items = [normal, timing]
    pytest_collection_modifyitems(session, items)
    assert items == [normal]
    assert deselected == [timing]

    # Union check counts serial_timing once and rejects duplicates across shard and serial reports.
    s1 = tmp_path / "shard-1.xml"
    ser = tmp_path / "serial.xml"
    _make_shard_xml(s1, [("tests.mod", "test_normal", "tests/mod.py::test_normal")])
    _make_shard_xml(ser, [("tests.mod", "test_timing", "tests/mod.py::test_timing")])
    ci_platform.verify_and_merge_shards(
        [s1, ser],
        ["tests/mod.py::test_normal", "tests/mod.py::test_timing"],
        commit="a" * 40,
        run_id="1001",
        attempt="1",
        cell="windows-latest-py3.14",
    )
    s1_dup = tmp_path / "shard-1-dup.xml"
    _make_shard_xml(
        s1_dup,
        [
            ("tests.mod", "test_normal", "tests/mod.py::test_normal"),
            ("tests.mod", "test_timing", "tests/mod.py::test_timing"),
        ],
    )
    with pytest.raises(ValueError, match="duplicate"):
        ci_platform.verify_and_merge_shards(
            [s1_dup, ser],
            ["tests/mod.py::test_normal", "tests/mod.py::test_timing"],
            commit="a" * 40,
            run_id="1001",
            attempt="1",
            cell="windows-latest-py3.14",
        )


def test_merge_allows_only_listed_skips(tmp_path: Path):
    expected_skips = {
        (
            "tests.communication.adapters.test_ag_grant_link_effects",
            "test_granted_searches_never_read_through_a_link",
            "tests/communication/adapters/test_ag_grant_link_effects.py::test_granted_searches_never_read_through_a_link",
            "requires ripgrep on PATH",
        ),
        (
            "tests.communication.adapters.test_ag_grant_link_effects",
            "test_link_escape_commands_are_outside_the_grant",
            "tests/communication/adapters/test_ag_grant_link_effects.py::test_link_escape_commands_are_outside_the_grant",
            "requires ripgrep on PATH",
        ),
        (
            "tests.communication.adapters.test_exclusive_root_codex",
            "test_the_measured_table_holds_for_the_installed_codex",
            "tests/communication/adapters/test_exclusive_root_codex.py::test_the_measured_table_holds_for_the_installed_codex",
            "#1301 test 7 is Windows only and needs an installed codex",
        ),
        (
            "tests.communication.adapters.test_recorded_error_classes",
            "test_a_cc_launch_failure_in_the_oem_code_page_reads_as_text",
            "tests/communication/adapters/test_recorded_error_classes.py::test_a_cc_launch_failure_in_the_oem_code_page_reads_as_text",
            "needs a Korean OEM code page host",
        ),
        (
            "tests.communication.e2e.test_cli_monitor",
            "test_monitor_reset_countdown_posix_pty_plain_parity",
            "tests/communication/e2e/test_cli_monitor.py::test_monitor_reset_countdown_posix_pty_plain_parity",
            "POSIX PTY parity; simulated TTY parity runs on Windows",
        ),
        (
            "tests.communication.e2e.test_cli_monitor",
            "test_posix_pty_snapshot_obeys_physical_viewport",
            "tests/communication/e2e/test_cli_monitor.py::test_posix_pty_snapshot_obeys_physical_viewport",
            "POSIX PTY smoke; Windows TTY behavior is covered by ConPTY/manual tests",
        ),
        (
            "tests.communication.package.test_provider_branch_ratchet",
            "test_freeze_shrinks_the_allowlist",
            "tests/communication/package/test_provider_branch_ratchet.py::test_freeze_shrinks_the_allowlist",
            "set PEERHUB_RATCHET_FREEZE=1 to shrink the allowlist",
        ),
        (
            "tests.communication.unit.test_lead_sessions",
            "test_a_fifo_named_like_a_session_file_is_not_opened",
            "tests/communication/unit/test_lead_sessions.py::test_a_fifo_named_like_a_session_file_is_not_opened",
            "FIFOs are POSIX only",
        ),
        (
            "tests.communication.test_adapters_process_posix",
            "test_supervised_process_only_execs_after_approval[False]",
            "tests/communication/test_adapters_process_posix.py::test_supervised_process_only_execs_after_approval[False]",
            "POSIX launch gate",
        ),
        (
            "tests.communication.test_adapters_process_posix",
            "test_supervised_process_only_execs_after_approval[True]",
            "tests/communication/test_adapters_process_posix.py::test_supervised_process_only_execs_after_approval[True]",
            "POSIX launch gate",
        ),
    }
    assert set(ci_platform.ALLOWED_SKIPS.items()) == {(nid, reason) for _, _, nid, reason in expected_skips}
    expected = ["tests/mod.py::test_ok", *(nid for _, _, nid, _ in expected_skips)]

    def write_xml(path: Path, cases: list[tuple[str, str, str, str | None, str | None]]) -> None:
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", {"name": "pytest", "tests": str(len(cases))})
        props = ET.SubElement(suite, "properties")
        for k, v in (("shard.commit", "a" * 40), ("shard.run_id", "1001"), ("shard.attempt", "1"), ("shard.cell", "windows-latest-py3.14")):
            ET.SubElement(props, "property", {"name": k, "value": v})
        for classname, name, nid, skip_type, skip_msg in cases:
            tc = ET.SubElement(suite, "testcase", {"classname": classname, "name": name})
            tp = ET.SubElement(tc, "properties")
            ET.SubElement(tp, "property", {"name": "node_id", "value": nid})
            if skip_type is not None:
                attrs = {"type": skip_type}
                if skip_msg is not None:
                    attrs["message"] = skip_msg
                ET.SubElement(tc, "skipped", attrs)
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

    ok_xml = tmp_path / "ok.xml"
    write_xml(
        ok_xml,
        [
            ("tests.mod", "test_ok", "tests/mod.py::test_ok", None, None),
            *((cls, name, nid, "pytest.skip", reason) for cls, name, nid, reason in expected_skips),
        ],
    )
    ci_platform.verify_and_merge_shards(
        [ok_xml], expected, commit="a" * 40, run_id="1001", attempt="1", cell="windows-latest-py3.14",
    )

    sample_cls, sample_name, allowed_nid, allowed_reason = next(iter(expected_skips))
    bad_reason = tmp_path / "bad_reason.xml"
    write_xml(
        bad_reason,
        [
            ("tests.mod", "test_ok", "tests/mod.py::test_ok", None, None),
            (sample_cls, sample_name, allowed_nid, "pytest.skip", "other reason"),
        ],
    )
    with pytest.raises(ValueError, match="skip"):
        ci_platform.verify_and_merge_shards(
            [bad_reason], ["tests/mod.py::test_ok", allowed_nid], commit="a" * 40, run_id="1001", attempt="1", cell="windows-latest-py3.14",
        )

    bad_xfail = tmp_path / "bad_xfail.xml"
    write_xml(
        bad_xfail,
        [
            ("tests.mod", "test_ok", "tests/mod.py::test_ok", None, None),
            (sample_cls, sample_name, allowed_nid, "pytest.xfail", allowed_reason),
        ],
    )
    with pytest.raises(ValueError, match="skip"):
        ci_platform.verify_and_merge_shards(
            [bad_xfail], ["tests/mod.py::test_ok", allowed_nid], commit="a" * 40, run_id="1001", attempt="1", cell="windows-latest-py3.14",
        )


@pytest.mark.parametrize(("shard_properties", "job_changes", "rerun_changes", "error"), [
    ({}, {}, {}, ""),
    ({}, {}, {"run_attempt": 2}, ""),
    ({}, {}, {"id": 4}, ""),
    ({"shard.attempt": "3"}, {}, {}, "provenance mismatch for shard.attempt"),
    ({"shard.run_id": "1002"}, {}, {}, "provenance mismatch for shard.run_id"),
    ({"shard.commit": "c" * 40}, {}, {"id": 4}, "provenance mismatch for shard.commit"),
    ({}, {"conclusion": "failure"}, {}, "not a successful completed job"),
    ({}, {}, {"id": 4, "conclusion": "failure"}, "not a successful completed job"),
    ({}, {"conclusion": "failure"}, {"id": 4, "conclusion": "success"}, "provenance mismatch for shard.attempt"),
    ({}, {"head_sha": "c" * 40}, {"id": 4, "head_sha": "b" * 40}, "provenance mismatch for shard.attempt"),
    ({"shard.attempt": "3"}, {}, {"run_attempt": 3}, "invalid producing attempt"),
])
def test_merge_cli_partial_rerun(monkeypatch, capsys, shard_properties, job_changes, rerun_changes, error):
    merge_sha, pr_head = "a" * 40, "b" * 40
    os_name, py = release_ci.CELLS[0]
    cell, run_id = f"{os_name}-py{py}", "1001"
    node_ids = ["tests/mod.py::test_a", "tests/mod.py::test_b"]
    reports = {}
    jobs = []
    for index, node_id in enumerate(node_ids, 1):
        suite = ET.Element("testsuite")
        props = {
            "shard.commit": merge_sha, "shard.run_id": run_id,
            "shard.attempt": str(index), "shard.cell": cell,
        }
        if index == 1:
            props.update(shard_properties)
        properties = ET.SubElement(suite, "properties")
        for key, value in props.items():
            ET.SubElement(properties, "property", name=key, value=value)
        case = ET.SubElement(suite, "testcase")
        ET.SubElement(ET.SubElement(case, "properties"), "property", name="node_id", value=node_id)
        reports[Path(f"shard-{index}.xml")] = ET.ElementTree(suite)
        jobs.append({
            "id": index, "name": release_ci.shard_job_name(os_name, py, index),
            "head_sha": pr_head, "run_id": int(run_id), "status": "completed", "conclusion": "success",
        })
    jobs[0].update(job_changes)
    attempt_one_jobs = [jobs[0], {**jobs[1], "id": 3, "conclusion": "failure"}]
    attempt_two_jobs = [{**jobs[0], **rerun_changes}, jobs[1]]
    endpoint = f"repos/o/r/actions/runs/{run_id}/attempts"
    rows = {f"{endpoint}/1/jobs": attempt_one_jobs, f"{endpoint}/2/jobs": attempt_two_jobs}
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: rows[endpoint])
    monkeypatch.setattr(ci_platform.ET, "parse", reports.__getitem__)
    monkeypatch.setattr(ci_platform, "collect_node_ids", lambda *_a, **_kw: node_ids)
    monkeypatch.setattr(ci_platform, "verify_required_cases", lambda *_a: None)
    written = []
    monkeypatch.setattr(ET.ElementTree, "write", lambda tree, *_a, **_kw: written.append(tree))
    monkeypatch.setattr(Path, "mkdir", lambda *_a, **_kw: None)
    monkeypatch.setattr(Path, "replace", lambda _source, target: target)

    assert ci_platform.main([
        "verify-and-merge-shards", *(str(path) for path in reports), "--repo", "o/r",
        "--commit", merge_sha, "--job-head", pr_head, "--run-id", run_id,
        "--attempt", "2", "--cell", cell, "--out", "merged.xml",
    ]) == (1 if error else 0)
    if error:
        assert error in capsys.readouterr().err
        assert not written
    else:
        (merged,) = written
        assert [prop.get("value") for prop in merged.findall(
            "testsuite/properties/property[@name='shard.attempt']"
        )] == ["2", "2"]


def test_merge_cli_uses_only_successes_after_last_failed_shard_attempt(monkeypatch, capsys):
    merge_sha, pr_head, run_id = "a" * 40, "b" * 40, "1001"
    os_name, py = release_ci.CELLS[0]
    cell = f"{os_name}-py{py}"
    shard_name = release_ci.shard_job_name(os_name, py, "1")
    jobs = {
        "id": 1, "name": shard_name, "head_sha": pr_head, "run_id": int(run_id),
        "status": "completed", "conclusion": "success",
    }
    rows = {
        f"repos/o/r/actions/runs/{run_id}/attempts/1/jobs": [dict(jobs)],
        f"repos/o/r/actions/runs/{run_id}/attempts/2/jobs": [{**jobs, "id": 2, "conclusion": "failure"}],
        f"repos/o/r/actions/runs/{run_id}/attempts/3/jobs": [{**jobs, "id": 3}],
    }
    monkeypatch.setattr(release_ci, "github_rows", lambda endpoint, _key: rows[endpoint])

    effective = ci_platform._successful_shard_attempts(
        "o/r", run_id=run_id, max_attempt=3, commit=merge_sha, cell=cell,
        report_paths=[Path("shard-1.xml")], job_head=pr_head,
    )

    assert effective == {"shard-1.xml": frozenset({"3"})}


def test_merge_accepts_shards_from_their_effective_attempts(tmp_path: Path):
    s1 = tmp_path / "shard-1.xml"
    s2 = tmp_path / "shard-2.xml"
    _make_shard_xml(s1, [("tests.mod", "test_a", "tests/mod.py::test_a")], attempt="1")
    _make_shard_xml(s2, [("tests.mod", "test_b", "tests/mod.py::test_b")], attempt="2")
    out = tmp_path / "merged.xml"

    tree = ci_platform.verify_and_merge_shards(
        [s1, s2],
        ["tests/mod.py::test_a", "tests/mod.py::test_b"],
        commit="a" * 40,
        run_id="1001",
        attempt="2",
        cell="windows-latest-py3.14",
        out_path=out,
        effective_attempts={"shard-1.xml": "1", "shard-2.xml": "2"},
    )
    attempts = [
        prop.get("value")
        for suite in tree.getroot().findall("testsuite")
        for prop in suite.findall("properties/property")
        if prop.get("name") == "shard.attempt"
    ]
    assert attempts == ["2", "2"]

    with pytest.raises(ValueError, match=r"missing=.*test_a"):
        ci_platform.verify_and_merge_shards(
            [s2], ["tests/mod.py::test_a", "tests/mod.py::test_b"],
            commit="a" * 40, run_id="1001", attempt="2", cell="windows-latest-py3.14",
            effective_attempts={"shard-1.xml": "1", "shard-2.xml": "2"},
        )

    with pytest.raises(ValueError, match="attempt|provenance"):
        ci_platform.verify_and_merge_shards(
            [s1, s2],
            ["tests/mod.py::test_a", "tests/mod.py::test_b"],
            commit="a" * 40,
            run_id="1001",
            attempt="2",
            cell="windows-latest-py3.14",
            effective_attempts={"shard-1.xml": "2", "shard-2.xml": "2"},
        )


@pytest.mark.parametrize("env, raw, match", [
    ({"PEERHUB_SHARD_INDEX": "x"}, '{"schema_version": 1, "shard_count": 2}', "PEERHUB_SHARD_INDEX must be an integer"),
    ({"PEERHUB_SHARD_INDEX": "1", "PEERHUB_SHARD_COUNT": "two"}, '{"schema_version": 1, "shard_count": 2}',
     "PEERHUB_SHARD_COUNT must be an integer"),
    ({"PEERHUB_SHARD_INDEX": "1"}, "{not json", r"plan\.json: invalid JSON"),
])
def test_shard_plugin_reports_bad_env_and_plan_json_as_usage_errors(monkeypatch, request, env, raw, match):
    """#660: malformed shard env values and plan JSON name the culprit instead of raising raw errors."""
    for key, value in {"PEERHUB_SHARD_PLAN": "plan.json", **env}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(Path, "read_text", lambda *_args, **_kwargs: raw)
    with pytest.raises(pytest.UsageError, match=match):
        ci_shard_plugin.pytest_collection_modifyitems(request.session, [])
