"""Report absolute paths retained in a selected store after a workspace move."""
from __future__ import annotations

import ntpath
import os
import posixpath
import sqlite3
import stat
from collections import Counter
from contextlib import closing
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Literal, TypedDict, cast

from peerhub._exit_codes import DIAG_EXIT_BY_STATUS
from peerhub.cli.output import emit
from peerhub.cli.store_select import report_missing_store
from peerhub.cli.support import error_line, read_fault_code
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.store import StoreChangedError, StoreUnsettledError
from peerhub.core.text import clean_text
from peerhub.extensions.session_receipts import json_object

_PREFIX_LIMIT = 10
_DRY_RUN = "dry run: nothing changed"
_STATES = ("CURRENT", "STALE", "FOREIGN")
_PathRole = Literal["workspace", "directory", "file"]

# Empty keys denote direct SQL values. Hashes, digests and scope IDs cannot be resolved to paths.
_SOURCES: dict[tuple[str, str], dict[str, _PathRole]] = {
    ("records", "metadata_json"): {"ask_workspace": "workspace", "binding": "directory", "add_dirs": "directory"},
    ("records", "body_json"): {"path": "directory"},
    ("bridge_session_history", "binding"): {"": "directory"},
    ("bridge_sessions", "binding"): {"": "directory"},
    ("account_bindings", "config_root"): {"": "directory"},
    ("ext_skills", "path"): {"": "directory"},
    ("bridge_deliveries", "result_json"): {"closure.workspace": "workspace"},
    ("bridge_evidence", "detail"): {
        "workspace": "workspace", "binding": "directory", "cwd": "directory", "query_file": "file",
    },
    ("bridge_claim_callers", "detail"): {"workspace": "workspace", "cwd": "directory", "query_file": "file"},
    ("reply_source", "source_path"): {"": "file"},
}


class _Prefix(TypedDict):
    root: str
    count: int


class _Report(TypedDict):
    status: str
    workspace_root: str
    store_selection: dict[str, str]
    columns: dict[str, dict[str, int]]
    stale_prefixes: list[_Prefix]
    stale_prefix_count: int
    consequence: str
    dry_run: str


def absolute_path(value: object) -> PurePath | None:
    if not isinstance(value, str) or "\0" in value:
        return None
    if Path(value).is_absolute():
        return Path(os.path.normpath(value))
    if PureWindowsPath(value).is_absolute():
        return PureWindowsPath(ntpath.normpath(value))
    if PurePosixPath(value).is_absolute():
        return PurePosixPath(posixpath.normpath(value))
    return None


def _paths(value: object, key: str) -> list[PurePath]:
    if key:
        for part in key.split("."):
            value = cast(dict[str, object], value).get(part) if isinstance(value, dict) else None
    values = cast(list[object], value) if key == "add_dirs" and isinstance(value, list) else [value]
    return [path for item in values if (path := absolute_path(item)) is not None]


def stored_path_counts(conn: sqlite3.Connection) -> dict[str, tuple[_PathRole, Counter[PurePath]]]:
    sources: dict[str, tuple[_PathRole, Counter[PurePath]]] = {}
    for (table, column), fields in _SOURCES.items():
        columns = {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}
        if column not in columns:
            continue
        where = ""
        if (table, column) == ("records", "body_json"):
            if "kind" not in columns:
                continue
            where = " WHERE kind = 'm2.skill.registered'"
        counts: dict[str, Counter[PurePath]] = {key: Counter() for key in fields}
        for (raw,) in conn.execute(f"SELECT {column} FROM {table}{where}"):
            value: object = raw
            if "" not in fields:
                try:
                    value = json_object(raw if isinstance(raw, str) else None)
                except RecursionError:
                    continue
            for key in fields:
                counts[key].update(_paths(value, key))
        for key, role in fields.items():
            name = f"{table}.{column}" + (f".{key}" if key else "")
            sources[name] = role, counts[key]
    return sources


def _is_directory(path: PurePath) -> bool:
    if not isinstance(path, Path):
        return False  # Absolute path using the other platform's syntax.
    try:
        return stat.S_ISDIR(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _other_prefix(path: PurePath, role: _PathRole, workspaces: set[PurePath]) -> PurePath:
    if role == "workspace":
        return path
    directory = path.parent if role == "file" else path
    for ancestor in (directory, *directory.parents):
        if ancestor in workspaces:
            return ancestor
    if not isinstance(directory, Path):
        return directory
    # A checkout marker identifies an extant workspace. Otherwise use the
    # outermost missing directory under the nearest existing ancestor.
    first_missing = directory
    found_existing = False
    for ancestor in (directory, *directory.parents):
        if _is_directory(ancestor):
            found_existing = True
            if (ancestor / ".git").exists():
                return ancestor
        elif not found_existing:
            first_missing = ancestor
    return first_missing


def classify_stored_paths(
    sources: dict[str, tuple[_PathRole, Counter[PurePath]]], workspace_root: PurePath,
) -> tuple[dict[str, dict[str, int]], Counter[PurePath]]:
    workspaces = {path for role, paths in sources.values() if role == "workspace" for path in paths}
    stale: Counter[PurePath] = Counter()
    columns: dict[str, dict[str, int]] = {}
    existing: dict[PurePath, bool] = {}
    for column, (role, paths) in sources.items():
        counts = columns[column] = dict.fromkeys(_STATES, 0)
        for path, count in paths.items():
            if path.is_relative_to(workspace_root):
                counts["CURRENT"] += count
                continue
            prefix = _other_prefix(path, role, workspaces)
            if prefix not in existing:
                existing[prefix] = _is_directory(prefix)
            if existing[prefix]:
                counts["FOREIGN"] += count
            else:
                counts["STALE"] += count
                stale[prefix] += count
    return columns, stale


def _scan(conn: sqlite3.Connection, workspace_root: Path, store_selection: dict[str, str]) -> _Report:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SUPPORTED_SCHEMA_VERSION:
        raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))

    columns, stale = classify_stored_paths(stored_path_counts(conn), workspace_root)
    ranked = sorted(stale.items(), key=lambda item: (-item[1], str(item[0])))
    return {
        "status": "OK",
        "workspace_root": str(workspace_root),
        "store_selection": store_selection,
        "columns": columns,
        "stale_prefixes": [{"root": str(root), "count": count} for root, count in ranked[:_PREFIX_LIMIT]],
        "stale_prefix_count": len(ranked),
        "consequence": "Exact resume can reject sessions bound to a moved workspace. Hashed bindings contain no path.",
        "dry_run": _DRY_RUN,
    }


def settled_signature(db: Path, *, lock_journal_mode: str | None = None) -> tuple[int, int, int, int]:
    empty_lock_sidecar = {"wal": "-wal", "delete": "-journal", "truncate": "-journal", "persist": "-journal"}.get(
        lock_journal_mode or ""
    )
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            sidecar = db.with_name(db.name + suffix).lstat()
        except FileNotFoundError:
            continue
        # An exclusive connection can open its own journal before the first update.
        if suffix == empty_lock_sidecar and stat.S_ISREG(sidecar.st_mode) and sidecar.st_size == 0:
            continue
        raise StoreUnsettledError("Store has SQLite sidecars. Select a settled store or a consistent offline copy.")
    info = db.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _format(report: _Report) -> str:
    columns = {name: counts for name, counts in report["columns"].items() if any(counts.values())}
    width = max(map(len, columns), default=6)
    lines = [f"Workspace {clean_text(report['workspace_root'])}",
             f"{'Column':<{width}}  {'CURRENT':>7}  {'STALE':>7}  {'FOREIGN':>7}"]
    for name, counts in columns.items():
        lines.append(f"{name:<{width}}  " + "  ".join(f"{counts[state]:7d}" for state in _STATES))
    lines.append(f"Stale root prefixes ({report['stale_prefix_count']} distinct)")
    lines.extend(f"  {row['count']:>7d}  {clean_text(row['root'])}" for row in report["stale_prefixes"])
    return "\n".join([*lines, f"{report['consequence']} {_DRY_RUN}"])


def run_stale_roots(db_path: str, workspace: Path | None, *, source: str, json_output: bool) -> int:
    db = Path(db_path)
    if report_missing_store(db, json_output=json_output, selected=source in ("explicit", "env"), source=source):
        return DIAG_EXIT_BY_STATUS["UNAVAILABLE"]
    try:
        workspace_root = workspace
        if workspace_root is None:
            workspace_root = db.parent.parent if db.parent == db.parent.parent / ".peerhub" else Path.cwd()
        workspace_root = workspace_root.resolve()
        before = settled_signature(db)
        # mode=ro alone can create WAL sidecars. Only read a settled file, and
        # discard the result if a concurrent writer touched it during the scan.
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            report = _scan(conn, workspace_root, {"path": str(db), "source": source})
        if settled_signature(db) != before:
            raise StoreChangedError("Store changed during the read. Rerun the report on a settled store.")
    except (sqlite3.Error, OSError, SchemaVersionError) as exc:
        status = "SCHEMA_VERSION" if isinstance(exc, SchemaVersionError) else "FAILED"
        code = read_fault_code(exc) or "diag_unavailable"
        if json_output:
            emit({"status": status, "error": str(exc), "error_code": code, "dry_run": _DRY_RUN}, True)
        else:
            error_line(code, str(exc), "peerhub diag --stale-roots --help")
        return DIAG_EXIT_BY_STATUS[status]
    if json_output:
        emit(report, True)
    else:
        print(_format(report))
    return DIAG_EXIT_BY_STATUS["OK"]
