"""Keep the documented library freeze aligned with the extension import graph."""

import re
from collections import Counter

from tests.communication.architecture.test_arch_extension_graph import edges
from tests.continuity.test_m2_m3_exit_gates import M2_MODULES, M3_MODULES, REPO


def test_status_matches_unreached_modules():
    assert (len(M2_MODULES), len(M3_MODULES)) == (21, 12)
    graph = edges()
    reached = {"ask", "batch", "diag", "monitor_read_model"}
    pending = list(reached)
    while pending:
        dependencies = graph.get(pending.pop(), set()) - reached
        reached.update(dependencies)
        pending.extend(dependencies)

    frozen = (set(M2_MODULES) | set(M3_MODULES)) - reached
    assert len(frozen) == 28, f"four-root freeze scope changed: {sorted(frozen)}"

    status = (REPO / "docs" / "STATUS.md").read_text(encoding="utf-8")
    _, start, section = status.partition("<!-- frozen-modules:start -->")
    section, end, _ = section.partition("<!-- frozen-modules:end -->")
    assert start and end, "docs/STATUS.md is missing the frozen-module section markers"

    documented: Counter[str] = Counter()
    for line in section.strip().splitlines():
        match = re.fullmatch(r"- `([a-z_][a-z0-9_]*)`", line)
        assert match, f"invalid frozen-module entry: {line!r}"
        documented[match[1]] += 1

    missing = sorted(frozen - documented.keys())
    extra = sorted(documented.keys() - frozen)
    duplicates = sorted(name for name, count in documented.items() if count > 1)
    assert (missing, extra, duplicates) == ([], [], []), (
        f"missing={missing}, extra={extra}, duplicates={duplicates}"
    )
