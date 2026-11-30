"""Owner dispatch exclusions and advisory pool freshness at launch."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from pathlib import Path

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.core.peer_kinds import QUOTA_CAPABLE_PEERS
from peerhub.extensions.adapters.profiles import DISPATCH_KEY, inspect_profile, known_model_pools, profile_pool_mapping
from peerhub.extensions.diag import ReadonlyDiag
from peerhub.extensions.diag_read_model import plan_pools


class DispatchExcluded(ValueError):
    code = "dispatch_excluded"
    exit_code = INVALID_ARGUMENTS_EXIT


def check_dispatch(peer: str, kind: str | None, sources: dict[str, list[Path]]) -> None:
    if kind is not None and kind in sources:
        files = ", ".join(map(str, sources[kind]))
        raise DispatchExcluded(f"peer {peer!r} (adapter {kind}) excluded by {DISPATCH_KEY} in {files}")


def stale_pool_warning(db: str | Path, profiles: Iterable[tuple[str, str, str, Path]],
                       open_snapshot: Callable[[Path], sqlite3.Connection]) -> str | None:
    """One warning for the selected pools, using the same stored freshness and omission facts as the plan."""
    selected = {(peer, kind, profile, workspace) for peer, kind, profile, workspace in profiles
                if kind in QUOTA_CAPABLE_PEERS}
    if not selected or not Path(db).is_file():
        return None
    try:
        # The cached probes measure the ambient account. A bound login has a separate quota.
        bound: set[str] = set()
        with closing(open_snapshot(Path(db).resolve())) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_bindings'").fetchone():
                from peerhub.extensions.accounts import get_binding
                bound = {peer for peer in {row[0] for row in selected} if get_binding(db, peer, conn=conn) is not None}
        refs: dict[str, str] = {}
        for peer, kind, profile, workspace in selected:
            if peer in bound:
                continue
            fields = inspect_profile(profile, workspace, include_pool_source=True)["fields"]
            pools, _ = profile_pool_mapping(fields, known_model_pools(workspace))
            for pool in pools:
                refs[pool if pool.startswith("quota:") else f"quota:{kind}:{pool}"] = kind
        if not refs:
            return None
        report = ReadonlyDiag(db, connection_factory=lambda path: open_snapshot(Path(path).resolve())).render(
            ["resource_pools", "observations"])
        stale = sorted(str(row["resource_pool_ref"]) for _, row, health in plan_pools(report)
                       if health["stale"] and row["resource_pool_ref"] in refs)
    except Exception:  # Cache inspection is advisory and must never refuse an otherwise valid ask.
        return None
    if not stale:
        return None
    peers = " ".join(sorted({refs[ref] for ref in stale}))
    return f"Warning: stale pool reading: {', '.join(stale)}. Refresh: peerhub observation refresh --peers {peers}"
