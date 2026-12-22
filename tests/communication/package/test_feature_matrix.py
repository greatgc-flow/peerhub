"""R-peer-feature-matrix: the peer feature matrix has every peer, no blank cell, and agrees with the adapter facts."""
from __future__ import annotations

import re
from pathlib import Path

from peerhub.core.peer_kinds import API_PEER_KINDS, CLI_PEER_ALIASES
from peerhub.extensions.ask import provider_traits

MATRIX = Path(__file__).resolve().parents[3] / "docs/adapters/feature-matrix.md"
COLUMNS = [*CLI_PEER_ALIASES, "API"]


def _table(heading: str) -> tuple[list[str], list[list[str]]]:
    section = MATRIX.read_text(encoding="utf-8").split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in section.splitlines() if line.startswith("|")]
    return rows[0], rows[2:]


def _declared(kind: str, fact: str) -> str:
    value: object = getattr(provider_traits(kind), fact, None)
    if fact in ("workspace_access", "read_only_isolation"):
        return str(value)
    return "yes" if value else "no"


def test_every_peer_has_a_column_and_every_cell_is_filled():
    for heading in ("Declared in code", "Tracked by hand"):
        header, rows = _table(heading)
        assert header[1:-1] == COLUMNS, heading
        assert rows and all(len(row) == len(header) and all(row) for row in rows), heading


def test_declared_facts_match_the_adapters():
    _, rows = _table("Declared in code")
    for name, *cells, _ in rows:
        fact = name.strip("`")
        assert any(hasattr(provider_traits(kind), fact) for kind in CLI_PEER_ALIASES), f"{fact} is not an adapter fact"
        assert cells[:-1] == [_declared(kind, fact) for kind in CLI_PEER_ALIASES], fact
        assert {_declared(kind, fact) for kind in API_PEER_KINDS} == {cells[-1]}, fact


def test_tracked_cells_use_the_documented_states():
    _, rows = _table("Tracked by hand")
    for name, *cells, _ in rows:
        for cell in cells:
            assert re.fullmatch(r"yes|partial|no|n/a|planned #\d+", cell), f"{name}: {cell}"
