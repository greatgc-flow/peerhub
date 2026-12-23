"""Keep durable requirements tied to regression tests in the checkout."""

import ast
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.package


def test_requirements_registry_names_existing_tests() -> None:
    registry = (ROOT / "docs/requirements.md").read_text(encoding="utf-8")
    rows = [line.strip().removeprefix("|").removesuffix("|").split("|")
            for line in registry.splitlines() if line.lstrip().startswith("|")]
    assert len(rows) > 2, "The requirements registry must contain test rows."
    assert [cell.strip() for cell in rows[0]] == ["ID", "requirement", "test"]

    ids = [row[0].strip() for row in rows[2:]]
    assert len(ids) == len(set(ids)), "Requirement IDs must be unique."
    for requirement_id in ids:  # legacy numbers, or a topic slug so parallel lanes never pick the same next number
        assert re.fullmatch(r"R[1-9]\d*|R-[a-z0-9]+(?:-[a-z0-9]+)*", requirement_id), (
            f"{requirement_id}: use R<number> (existing rows) or a unique topic slug R-<topic> for new rows")
    tests_in: dict[Path, set[str]] = {}  # each file is parsed once; the registry names some of them many times
    for row in rows[2:]:
        requirement_id, _, references = (cell.strip() for cell in row)
        if re.fullmatch(r"MISSING \(tracked #[1-9]\d*\)", references):
            continue
        assert references, f"{requirement_id} has an empty test cell"

        for reference in references.split(","):
            node = reference.strip().strip("`")
            filename, separator, name = node.partition("::")
            path = (ROOT / filename).resolve()
            assert separator and name.startswith("test_"), (
                f"{requirement_id} needs a path::test_name or MISSING (tracked #N), got {node!r}"
            )
            assert path.is_relative_to(ROOT / "tests") and path.suffix == ".py" and path.is_file(), (
                f"{requirement_id} names a missing test file: {filename}"
            )
            if path not in tests_in:
                module = ast.parse(path.read_text(encoding="utf-8"), filename=filename)
                tests_in[path] = {definition.name for definition in module.body
                                  if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef))}
            assert name in tests_in[path], f"{requirement_id} names a missing test: {node}"


def test_owner_requirements_keep_their_wording() -> None:
    """Owner-stated rows change only with the owner's approval: edit owner_requirements.json in that same PR."""
    import json
    frozen = json.loads((Path(__file__).with_name("owner_requirements.json")).read_text(encoding="utf-8"))
    rows = {cells[0].strip(): cells[1].strip()
            for line in (ROOT / "docs/requirements.md").read_text(encoding="utf-8").splitlines()
            if line.startswith("| R") and len(cells := line.strip().strip("|").split("|")) == 3}
    monitor_inventory = ROOT / "docs/design/roadmap-2026-12/10-monitor-requirements.md"
    rows.update({cells[0].strip(): cells[1].strip()
                 for line in monitor_inventory.read_text(encoding="utf-8").splitlines()
                 if line.startswith("| M") and len(cells := line.strip().strip("|").split("|")) >= 3})
    for requirement_id, text in frozen.items():
        assert rows.get(requirement_id) == text, (
            f"{requirement_id} is an owner requirement; keep its wording or get the owner's approval first")


def test_quota_precision_and_profile_evidence_requirements_are_consolidated() -> None:
    registry = (ROOT / "docs/requirements.md").read_text(encoding="utf-8")
    ids = set(re.findall(r"^\| (R[\w-]+) \|", registry, flags=re.MULTILINE))
    assert {"R-view-only-rounding", "R-left-step", "R-profile-card-evidence", "R-model-ping-evidence"} <= ids
    assert ids.isdisjoint({
        "R-provider-decimal-reserve", "R-pace-threshold-precision", "R-quota-report-observed-exhaustion",
        "R-hydrogen-profile", "R-live-profile-check-dates", "R-codex-card-provenance",
        "R-gemini-pool-family", "R-carbon-pool-evidence", "R-batch-plan-guidance",
    })
