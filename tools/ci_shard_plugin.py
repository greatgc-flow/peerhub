"""Pytest plugin for deterministic in-process LPT test sharding."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tools.ci_platform import load_shard_plan, pack_shards

ALLOWED_SKIPS: dict[str, str] = {
    "tests/communication/package/test_provider_branch_ratchet.py::test_freeze_shrinks_the_allowlist": (
        "set PEERHUB_RATCHET_FREEZE=1 to shrink the allowlist"
    ),
}


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session: pytest.Session, items: list[pytest.Item]) -> None:
    index_raw = os.environ.get("PEERHUB_SHARD_INDEX")
    if not index_raw:
        return
    plan_raw = os.environ.get("PEERHUB_SHARD_PLAN")
    if not plan_raw:
        raise pytest.UsageError("PEERHUB_SHARD_PLAN must be set when PEERHUB_SHARD_INDEX is set")
    plan_data = load_shard_plan(Path(plan_raw))
    shard_count = int(plan_data["shard_count"])
    count_raw = os.environ.get("PEERHUB_SHARD_COUNT")
    if count_raw and int(count_raw) != shard_count:
        raise pytest.UsageError(f"PEERHUB_SHARD_COUNT {count_raw} != plan shard_count {shard_count}")
    shard_index = int(index_raw)
    if not 1 <= shard_index <= shard_count:
        raise pytest.UsageError(f"PEERHUB_SHARD_INDEX {shard_index} out of range 1..{shard_count}")

    exclude_serial = os.environ.get("PEERHUB_CI_SERIAL_TIMING") == "1"
    eligible: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        if exclude_serial and item.get_closest_marker("serial_timing") is not None:
            deselected.append(item)
        else:
            eligible.append(item)

    shards = pack_shards(
        [item.nodeid for item in eligible],
        weights=plan_data.get("weights", {}),
        default_weight=float(plan_data.get("default_weight", 0.5)),
        shard_count=shard_count,
    )
    chosen = set(shards[shard_index - 1])
    selected: list[pytest.Item] = []
    for item in eligible:
        if item.nodeid in chosen:
            selected.append(item)
        else:
            deselected.append(item)
    items[:] = selected
    if deselected:
        session.config.hook.pytest_deselected(items=deselected)
