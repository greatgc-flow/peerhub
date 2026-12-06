import json
from pathlib import Path

import pytest

from tools.tool_probe_evidence import validate_observation


def _row(**changes: object) -> dict[str, object]:
    return {
        "binding": "cx",
        "version": "test-version",
        "os": "Windows",
        "grant": "writable",
        "operation": "read",
        "attempted": True,
        "child_rc": 0,
        "expected_result": "OK",
        "observed_result": "OK",
        **changes,
    }


def test_unattempted_operation_never_qualifies():
    row = _row(attempted=False, child_rc=None, observed_result=None)
    assert validate_observation(row) == {"qualified": False, "reason": "not_attempted"}


def test_attempted_matching_result_qualifies():
    assert validate_observation(_row())["qualified"] is True


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"denial": "permission denied"}, "denied"),
        ({"observed_result": "denied", "expected_result": "denied"}, "denied"),
        ({"observed_result": "denied_empty", "expected_result": "denied_empty"}, "denied"),
        ({"observed_result": "skipped", "expected_result": "skipped"}, "skipped"),
        ({"child_rc": 1}, "child_failed"),
        ({"child_rc": None}, "child_failed"),
        ({"observed_result": "different"}, "result_mismatch"),
    ],
)
def test_attempted_operation_without_success_stays_unqualified(changes, reason):
    assert validate_observation(_row(**changes)) == {"qualified": False, "reason": reason}


@pytest.mark.parametrize(
    "changes",
    [
        {"attempted": 1},
        {"child_rc": False},
        {"attempted": False},
        {"observed_result": None},
        {"version": None},
    ],
)
def test_invalid_observation_is_rejected(changes):
    with pytest.raises(ValueError):
        validate_observation(_row(**changes))


@pytest.mark.parametrize(
    ("binding", "grant"),
    [
        ("cx", "writable"),
        ("cx", "read-only"),
        ("cc", "writable"),
        ("ag", "plan"),
        ("ag", "writable"),
    ],
)
def test_retained_matrix_covers_each_control(binding, grant):
    evidence = Path(__file__).resolve().parents[2] / "docs/adapters/evidence/tool-probe"
    matrix = json.loads((evidence / f"{binding}-{grant}.json").read_text(encoding="utf-8"))
    assert matrix["schema_version"] == 1
    rows = matrix["observations"]
    assert [row["operation"] for row in rows] == [
        "read", "git", "pytest_executable", "scratch", "gh_executable", "real_test",
        "type_checker",
    ]
    for row in rows:
        assert (row["binding"], row["grant"]) == (binding, grant)
        assert row["verification_source"]
        verdict = validate_observation(row)
        if not row["attempted"]:
            assert row["unattempted_reason"]
            assert verdict == {"qualified": False, "reason": "not_attempted"}
