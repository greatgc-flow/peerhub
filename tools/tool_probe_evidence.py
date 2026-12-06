"""Validate offline tool observations without granting or probing tool access."""

from collections.abc import Mapping
from typing import TypedDict


class Qualification(TypedDict):
    qualified: bool
    reason: str


def validate_observation(row: Mapping[str, object]) -> Qualification:
    """Derive a verdict from a retained row or raise ValueError for invalid data.

    Results are strings recorded against the control's expected observation.
    An unattempted row may have an unknown version and has no result or denial.
    """
    for field in ("binding", "os", "grant", "operation", "expected_result"):
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a nonempty string")

    attempted = row.get("attempted")
    if not isinstance(attempted, bool):
        raise ValueError("attempted must be a boolean")
    version = row.get("version")
    if attempted or version is not None:
        if not isinstance(version, str) or not version.strip():
            raise ValueError("an attempted observation requires a version")

    if "child_rc" not in row or "observed_result" not in row:
        raise ValueError("child_rc and observed_result are required")
    child_rc = row["child_rc"]
    observed = row["observed_result"]
    denial = row.get("denial")
    if child_rc is not None and type(child_rc) is not int:
        raise ValueError("child_rc must be an integer or null")
    if observed is not None and not isinstance(observed, str):
        raise ValueError("observed_result must be a string or null")
    if denial is not None and (not isinstance(denial, str) or not denial.strip()):
        raise ValueError("denial must be a nonempty string or null")

    if not attempted:
        if child_rc is not None or observed is not None or denial is not None:
            raise ValueError("unattempted operations cannot have execution evidence")
        return {"qualified": False, "reason": "not_attempted"}
    if denial is not None or observed in ("denied", "denied_empty"):
        return {"qualified": False, "reason": "denied"}
    if observed == "skipped":
        return {"qualified": False, "reason": "skipped"}
    if observed is None:
        raise ValueError("attempted operations require an observation or denial")
    if child_rc != 0:
        return {"qualified": False, "reason": "child_failed"}
    if observed != row["expected_result"]:
        return {"qualified": False, "reason": "result_mismatch"}
    return {"qualified": True, "reason": "matched"}
