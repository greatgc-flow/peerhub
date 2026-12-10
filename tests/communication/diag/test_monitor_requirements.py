"""Freeze the monitor inventory and verify its pins against real pytest collection."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
INVENTORY = ROOT / "docs/design/roadmap-2026-12/10-monitor-requirements.md"
REGISTRY = Path(__file__).with_name("monitor_requirements.json")
OWNERS = Path(__file__).parents[1] / "package/owner_requirements.json"
INVENTORY_IDS = {f"M{number:02d}" for number in range(1, 52)}
MAX_UNMET = 33


def test_monitor_all_requirements_have_pins():
    inventory = [line.split("|")[1:4] for line in INVENTORY.read_text(encoding="utf-8").splitlines()
                 if line.startswith("| M")]
    source = {key.strip(): reference.strip() for key, _, reference in inventory}
    assert len(inventory) == len(source) and source.keys() == INVENTORY_IDS
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    rows = {row["id"]: row for row in registry}
    assert len(registry) == len(rows) and rows.keys() == INVENTORY_IDS
    owners = {key: value for key, value in json.loads(OWNERS.read_text(encoding="utf-8")).items()
              if key.startswith("M")}
    assert owners.keys() == {f"M{number:02d}" for number in range(1, 8)}
    assert {key.strip(): wording.strip() for key, wording, _ in inventory if key.strip() in owners} == owners
    assert sum(row["status"] != "met" for row in registry) <= MAX_UNMET

    met_pins = set()
    pins = set()
    for key, row in rows.items():
        assert row["source"] == source[key]
        assert row["pins"] and len(row["pins"]) == len(set(row["pins"])), key
        assert row["status"] in {"met", "deferred", "frame_pending"}, key
        if row["status"] == "met":
            met_pins.update(row["pins"])
        else:
            assert row["pending"], key
            if row["status"] == "deferred":
                assert isinstance(row["issue"], int) and f"#{row['issue']}" in row["source"], key
        pins.update(row["pins"])

    class Pins:
        def __init__(self) -> None:
            self.passed: set[str] = set()

        def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
            self.items = {item.nodeid for item in items}
            items[:] = [item for item in items if item.nodeid in met_pins]

        def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
            if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
                self.passed.add(report.nodeid)

    collected = Pins()
    files = sorted({pin.partition("::")[0] for pin in pins})
    assert pytest.main(["-q", "-p", "no:cacheprovider", *files], plugins=[collected]) == 0
    assert not (pins - collected.items), sorted(pins - collected.items)
    assert not (met_pins - collected.passed), sorted(met_pins - collected.passed)
