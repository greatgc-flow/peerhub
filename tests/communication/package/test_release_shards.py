"""Deterministic 8-shard packing and union verification contracts."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tools import ci_platform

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


def test_shard_plan_is_deterministic():
    plan_path = ROOT / "ci/release-shard-plan.json"
    plan = ci_platform.load_shard_plan(plan_path)
    assert plan["shard_count"] == 8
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
