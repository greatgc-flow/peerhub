"""Plan and apply a narrowly scoped, offline rewrite of stored workspace paths."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import NotRequired, TypedDict, cast

from peerhub.cli.diag_roots import absolute_path, classify_stored_paths, settled_signature, stored_path_counts
from peerhub.core.migrations import core_schema_statements
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError
from peerhub.extensions import bridge_registry
from peerhub.extensions.bridge_ledger import BridgeLedger
from peerhub.extensions.session_receipts import json_object

DRY_RUN = "dry run: nothing changed"
_CONSEQUENCE = ("Exact resume compares a binding that hashes the workspace path. A moved path can still block "
                "resume, and stored request digests and historical session proofs retain their original inputs.")
_TARGETS = {
    ("records", "metadata_json"): ("ask_workspace", "binding"),
    ("bridge_session_history", "binding"): ("",),
    ("bridge_sessions", "binding"): ("",),
    ("account_bindings", "config_root"): ("",),
    ("ext_skills", "path"): ("",),
}
_BINDING_HASH = re.compile(r"#[0-9a-f]{12}$", re.IGNORECASE)
_ROOT_HASH = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_JSON_SPACE = re.compile(r"[ \t\r\n]*")
_JSON_DECODER = json.JSONDecoder()
_SUSPENDED_GUARDS = {"records_immutable_update", "bridge_history_identity_immutable"}
_TRIGGER_PREFIX = "CREATE TRIGGER IF NOT EXISTS "
_KNOWN_TRIGGERS = {
    table: {stmt.split()[5]: stmt.replace(_TRIGGER_PREFIX, "CREATE TRIGGER ", 1).removesuffix(";")
            for stmt in statements if stmt.startswith(prefix)}
    for table, statements, prefix in (
        ("records", core_schema_statements(), _TRIGGER_PREFIX),
        ("bridge_session_history", bridge_registry.SCHEMA_DDL, _TRIGGER_PREFIX + "bridge_history_"),
    )
}
# The retained Bridge registry has no version stamp of its own. Match the
# retained-session layout and its upgrade columns before changing it.
_REGISTRY_LAYOUT = {
    "bridge_sessions": {"stream_id", "peer_id", "session_handle", "session_generation", "updated_at"},
    "bridge_session_counters": {"stream_id", "peer_id", "next_generation"},
    "bridge_session_history": {
        "session_handle", "stream_id", "peer_id", "runtime_kind", "external_session_id", "session_generation",
        "adapter_fingerprint", "binding", "resumable", "state", "last_seen", "workspace_generation",
        "vendor_session_id", "context_watermark", "bootstrap_truncated", "usage_json", "context_watermark_version",
        "created_at", "tombstoned_at",
    },
}


class _Sample(TypedDict):
    before: str
    after: str


class _Column(TypedDict):
    count: int
    samples: list[_Sample]


class RetargetReport(TypedDict):
    status: str
    store: str
    columns: dict[str, _Column]
    not_rewritable: dict[str, int]
    consequence: str
    dry_run: NotRequired[str]
    remaining_stale_count: NotRequired[int]
    remaining_old_root_count: NotRequired[int]
    backup_path: NotRequired[str]
    restore: NotRequired[str]


@dataclass(frozen=True)
class _Change:
    table: str
    column: str
    rowid: int
    value: str


def _replacement(value: object, old: PurePath, new: PurePath) -> str | None:
    path = absolute_path(value)
    if path is None or not path.is_relative_to(old) or old == new:
        return None
    suffix = path.relative_to(old)
    target = absolute_path(str(new / suffix))
    if target is None or not target.is_relative_to(new) or target.relative_to(new).parts != suffix.parts:
        raise ValueError("A matched path suffix cannot be represented under NEW")
    return str(target)


def _skip_space(raw: str, pos: int) -> int:
    space = _JSON_SPACE.match(raw, pos)
    assert space is not None
    return space.end()


def _rewrite_metadata(raw: str, replacements: dict[str, str]) -> str:
    # The scanner has decoded a valid object. Splice only the selected string
    # tokens so unrelated values, duplicate members and number precision survive.
    pos = _skip_space(raw, _skip_space(raw, 0) + 1)
    spans: dict[str, tuple[int, int]] = {}
    while raw[pos] != "}":
        key, end = _JSON_DECODER.raw_decode(raw, pos)
        assert isinstance(key, str)
        start = _skip_space(raw, _skip_space(raw, end) + 1)
        _, end = _JSON_DECODER.raw_decode(raw, start)
        if key in replacements:
            if key in spans:
                raise ValueError(f"Ambiguous record metadata contains duplicate {key} fields")
            spans[key] = (start, end)
        pos = _skip_space(raw, end)
        if raw[pos] == ",":
            pos = _skip_space(raw, pos + 1)
    for key, (start, end) in reversed(spans.items()):
        raw = raw[:start] + json.dumps(replacements[key], ensure_ascii=False) + raw[end:]
    return raw


def _metadata(raw: object) -> dict[str, object]:
    try:
        return json_object(raw if isinstance(raw, str) else None)
    except RecursionError:
        return {}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def _plan(conn: sqlite3.Connection, old: PurePath, new: PurePath, report: RetargetReport) -> list[_Change]:
    changes: list[_Change] = []
    for (table, column), keys in _TARGETS.items():
        columns = _columns(conn, table)
        if column not in columns:
            continue
        name = f"{table}.{column}"
        counts = {key: report["columns"].setdefault(name + (f".{key}" if key else ""), {"count": 0, "samples": []})
                  for key in keys}
        excluded = report["not_rewritable"]
        is_tombstoned = "state = 'TOMBSTONED'" if table == "bridge_session_history" and "state" in columns else "0"
        for rowid, raw, tombstoned in conn.execute(f"SELECT rowid, {column}, {is_tombstoned} FROM {table}"):
            if tombstoned:
                excluded["tombstoned, left unchanged"] += 1
            if not isinstance(raw, str):
                continue
            metadata = _metadata(raw) if keys != ("",) else {}
            replacements: dict[str, str] = {}
            for key, summary in counts.items():
                value = metadata.get(key) if key else raw
                if not isinstance(value, str):
                    continue
                if _BINDING_HASH.search(value):
                    excluded["hashed bindings"] += 1
                    continue
                if not tombstoned and (after := _replacement(value, old, new)) is not None:
                    replacements[key] = after
                    summary["count"] += 1
                    if len(summary["samples"]) < 3:
                        summary["samples"].append({"before": value, "after": after})
            if replacements:
                updated = replacements[""] if keys == ("",) else _rewrite_metadata(raw, replacements)
                changes.append(_Change(table, column, rowid, updated))
    return changes


def _member(value: object, key: str) -> object:
    return cast(dict[str, object], value).get(key) if isinstance(value, dict) else None


def _count_opaque_values(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = dict.fromkeys(("payload_digest", "downstream_request_digest", "root-key hashes", "hashed bindings",
                            "tombstoned, left unchanged"), 0)
    if "payload_digest" in _columns(conn, "records"):
        counts["payload_digest"] = conn.execute("SELECT count(*) FROM records WHERE payload_digest != ''").fetchone()[0]
    for table, column, keys in (
        ("streams", "metadata_json", ("downstream_request_digest",)),
        ("bridge_claim_callers", "detail", ("codex_root_key",)),
        ("bridge_evidence", "detail", ("codex_root_key", "caller.codex_root_key", "binding", "session_bound.binding")),
        ("bridge_session_monitor_stats", "binding_json", ("codex_root_key",)),
        ("observations", "payload_json", ("account_scope",)),
    ):
        if column not in _columns(conn, table):
            continue
        for (raw,) in conn.execute(f"SELECT {column} FROM {table}"):
            metadata = _metadata(raw)
            for key in keys:
                value: object = metadata
                for part in key.split("."):
                    value = _member(value, part)
                if not isinstance(value, str) or not value:
                    continue
                if key == "downstream_request_digest":
                    counts[key] += 1
                elif key.endswith("binding"):
                    if _BINDING_HASH.search(value):
                        counts["hashed bindings"] += 1
                elif _ROOT_HASH.fullmatch(value):
                    counts["root-key hashes"] += 1
    return counts


def _require_paths(old: PurePath, new: PurePath) -> None:
    if not isinstance(new, Path) or not new.is_dir():
        raise OSError("NEW must exist and be a directory")
    if not isinstance(old, Path):
        raise OSError("OLD must use native path syntax so its absence can be verified")
    try:
        old.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return
    raise OSError("OLD still exists")


def _require_schema(conn: sqlite3.Connection, *, apply: bool) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SUPPORTED_SCHEMA_VERSION or (apply and version != SUPPORTED_SCHEMA_VERSION):
        raise SchemaVersionError(f"Expected store schema version {SUPPORTED_SCHEMA_VERSION}, found {version}")
    if apply:
        registry = {table: _columns(conn, table) for table in _REGISTRY_LAYOUT}
        if any(registry.values()) and (
            registry != _REGISTRY_LAYOUT
            or not {"retained_session_count", "retained_complete"} <= _columns(conn, "bridge_session_monitor_scope")
            or not {"session_handle", "session_snapshot_json"} <= _columns(conn, "bridge_deliveries")
        ):
            raise SchemaVersionError("Unsupported Bridge registry schema. Upgrade the registry before applying retarget.")


def _require_idle(conn: sqlite3.Connection) -> None:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    busy = "Store has running or reserved asks. Settle all asks before applying retarget."
    if conn.execute(
        "SELECT 1 FROM streams s WHERE json_type(CASE WHEN json_valid(s.metadata_json) THEN s.metadata_json END,"
        "'$.downstream_request_digest') IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM records r WHERE r.stream_id=s.stream_id) LIMIT 1"
    ).fetchone():
        raise OSError(busy)
    if "bridge_claims" in tables:
        now = time.time()
        if conn.execute("SELECT 1 FROM bridge_claims WHERE expires_at>? LIMIT 1", (now,)).fetchone():
            raise OSError(busy)
        if {"bridge_deliveries", "bridge_invocations", "bridge_invocation_resolutions", "bridge_evidence"} <= tables:
            for (generation,) in conn.execute("SELECT DISTINCT workspace_generation FROM bridge_claims"):
                for row in BridgeLedger.claim_activity(conn, generation, now, include_expired=True):
                    if BridgeLedger._current_invocation(row):  # pyright: ignore[reportPrivateUsage]
                        raise OSError(busy)
            if conn.execute(
                "SELECT 1 FROM bridge_deliveries d WHERE d.acked=0 AND d.result_json IS NULL AND d.certainty='STARTED' "
                "AND NOT EXISTS (SELECT 1 FROM bridge_invocations i WHERE i.delivery_id=d.delivery_id) LIMIT 1"
            ).fetchone():
                raise OSError(busy)
            return
    if "bridge_deliveries" in tables and conn.execute(
        "SELECT 1 FROM bridge_deliveries WHERE acked=0 AND result_json IS NULL "
        "AND certainty IN ('NOT_STARTED','STARTED','MAY_HAVE_STARTED') LIMIT 1"
    ).fetchone():
        raise OSError(busy)


def _backup(db: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = db.with_name(f"{db.name}.retarget-{stamp}.bak")
    partial = backup.with_suffix(".bak.partial")
    dest = open(partial, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
    renamed = False
    try:
        try:
            with dest, db.open("rb") as source:
                shutil.copyfileobj(source, dest)
                dest.flush()
                os.fsync(dest.fileno())
        except OSError as exc:
            raise OSError(f"Could not finish backup {backup}. {exc}") from exc
        with db.open("rb") as source, partial.open("rb") as saved:
            if (os.fstat(source.fileno()).st_size != os.fstat(saved.fileno()).st_size
                    or hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(saved, "sha256").digest()):
                raise OSError(f"Backup verification failed for {backup}")
        if os.name == "nt":
            partial.rename(backup)
            renamed = True
        else:
            # POSIX rename replaces the destination. Publish the verified inode
            # with an atomic create-if-absent before removing the staging name.
            os.link(partial, backup)
    finally:
        if not renamed:
            partial.unlink(missing_ok=True)
    return backup


def _guards_for_changes(conn: sqlite3.Connection, changes: list[_Change]) -> dict[str, str]:
    targets = {table for table, _ in _TARGETS}
    changed_tables = {change.table for change in changes}
    guards: dict[str, str] = {}
    present: dict[str, set[str]] = {}
    for name, table, sql in conn.execute("SELECT name,tbl_name,sql FROM sqlite_schema WHERE type='trigger'"):
        table = table.casefold()
        if table not in targets:
            continue
        expected = _KNOWN_TRIGGERS.get(table, {}).get(name)
        if expected is None or sql != expected:
            raise sqlite3.OperationalError(f"Unexpected trigger {name} on retarget table {table}")
        present.setdefault(table, set()).add(name)
        if table in changed_tables and name in _SUSPENDED_GUARDS:
            guards[name] = sql
    for table, known in _KNOWN_TRIGGERS.items():
        if _columns(conn, table) and (missing := known.keys() - present.get(table, set())):
            raise sqlite3.OperationalError(f"Missing triggers on retarget table {table}: {', '.join(sorted(missing))}")
    return guards


def _apply_changes(conn: sqlite3.Connection, changes: list[_Change], guards: dict[str, str]) -> None:
    # Suspend only the known guards. Dropping and restoring them is part of the
    # transaction, so a failed update rolls back data and schema together.
    for name in guards:
        conn.execute(f"DROP TRIGGER {name}")

    target: tuple[str, str] | None = None

    def authorize(action: int, table: str | None, column: str | None, db: str | None, trigger: str | None) -> int:
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE):
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_UPDATE and (
            trigger is not None or db != "main" or (table, column) != target
        ):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorize)
    try:
        for change in changes:
            target = change.table, change.column
            if conn.execute(f"UPDATE {change.table} SET {change.column}=? WHERE rowid=?",
                            (change.value, change.rowid)).rowcount != 1:
                raise sqlite3.OperationalError("A planned path update did not affect exactly one row")
    finally:
        conn.set_authorizer(None)
    for sql in guards.values():
        conn.execute(sql)


def retarget(db: Path, old_input: str, new_input: str, *, apply: bool) -> RetargetReport:
    old, new = absolute_path(old_input), absolute_path(new_input)
    if old is None or new is None:
        raise ValueError("OLD and NEW must be absolute paths")
    if apply:
        _require_paths(old, new)

    before = settled_signature(db)
    report: RetargetReport = {"status": "OK", "store": str(db), "columns": {}, "not_rewritable": {},
                              "consequence": _CONSEQUENCE}
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        _require_schema(conn, apply=apply)
        if apply:
            _require_idle(conn)
        else:
            report["not_rewritable"] = _count_opaque_values(conn)
            _plan(conn, old, new, report)
    if settled_signature(db) != before:
        raise OSError("Store changed during preflight. Rerun on a settled store.")
    if not apply:
        report["dry_run"] = DRY_RUN
        return report

    backup = None
    committed = False
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=0)) as conn, conn:
            # Check for foreign sidecars before any SQL opens this connection's journal.
            settled_signature(db)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("BEGIN IMMEDIATE")
            journal_mode: str = conn.execute("PRAGMA journal_mode").fetchone()[0]
            locked_signature = settled_signature(db, lock_journal_mode=journal_mode)
            _require_paths(old, new)
            _require_schema(conn, apply=True)
            _require_idle(conn)
            if locked_signature != before:
                raise OSError("Store changed while acquiring the write lock")
            report["not_rewritable"] = _count_opaque_values(conn)
            changes = _plan(conn, old, new, report)
            guards = _guards_for_changes(conn, changes)
            backup = _backup(db)
            if settled_signature(db, lock_journal_mode=journal_mode) != before:
                raise OSError("Store changed during backup")
            _apply_changes(conn, changes, guards)
            conn.commit()
            committed = True
            sources = stored_path_counts(conn)
            _, stale = classify_stored_paths(sources, new)
            report["remaining_stale_count"] = stale.total()
            report["remaining_old_root_count"] = sum(
                count for _, paths in sources.values()
                for path, count in paths.items() if path.is_relative_to(old)
            )
    except (OSError, sqlite3.Error) as exc:
        if backup is not None:
            state = "Changes committed, but verification failed" if committed else "Retarget transaction failed"
            raise OSError(f"{state}. Verified backup: {backup}. {exc}") from exc
        raise
    report["backup_path"] = str(backup)
    report["restore"] = "To restore, stop all store users and copy the backup over the settled database file."
    return report
