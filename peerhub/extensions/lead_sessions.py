"""Claude Code lead sessions read from the owner's registered config folders (#376 design v5, section 3.2).

Read-only and bounded: nothing is written and no store is opened. Folders come from the environment and from the
user-level folder registry that PeerHub writes itself (passed in by the CLI, #1056); no path comes from a session or
transcript file. Every file and folder is confined below its registered folder (no link or junction), and the reader
never raises."""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import sqlite3
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, cast

from peerhub.extensions import process_tree
from peerhub.extensions.monitor_queries import ACTIVITY_SPAN_S
from peerhub.extensions.monitor_values import SAFE_MODEL, activity_lines, display_text, iso_seconds
from peerhub.extensions.session_receipts import CONTEXT_TOKENS_MAX, context_estimate

LEAD_DIRS_CAP = 8
LEAD_FILES_CAP = 64
LEAD_FILE_MAX = 16_384
LEAD_PROJECTS_CAP = 2_000
LEAD_TAIL_BYTES = 262_144
LEAD_HEAD_BYTES = 65_536
LEAD_CATALOG_MAX = 1_048_576
LEAD_PID_SLACK_S = 2.0

_SESSION_NAME = re.compile(r"[0-9]{1,10}\.json")
_SESSION_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
_PROC_START = re.compile(r"[0-9]{1,20}")
_STATE = re.compile(r"[a-z_]{1,16}")
_ENTRY = re.compile(r"[a-z0-9_-]{1,24}")

# The file system calls that tests replace (a resolver, a lister, a stat and an open that depend on the platform).
_realpath = os.path.realpath
_listdir = os.listdir
_stat = os.stat
_open = os.open

Probe = Callable[[int], object]
Listing = tuple[str, tuple[int, int], list[str]]
Read = tuple[bytes, int, float]
_TAIL_CACHE_CAP = LEAD_DIRS_CAP * LEAD_FILES_CAP
_tail_cache: OrderedDict[tuple[str, int, int, int, int], Read] = OrderedDict()
_start_cache: OrderedDict[tuple[Any, ...], int | None] = OrderedDict()
_CONTEXT_COMPONENTS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
_GROWTH_CALLS = 9
_MIN_GROWTH_INTERVALS = 4


@dataclass(frozen=True)
class _ContextEvidence:
    components: dict[str, int]
    output_tokens: int | None
    at: float | None
    model: str | None
    invalid: bool

    @property
    def tokens(self) -> int | None:
        return sum(self.components.values()) if len(self.components) == len(_CONTEXT_COMPONENTS) else None


class _Unreadable(Exception):
    """A file or folder exists but cannot be used: an OS error, not a regular file, too large, or behind a link."""


def lead_dirs(env: Mapping[str, str], registered: Sequence[str] = ()) -> list[str]:
    """CLAUDE_CONFIG_DIR (else ~/.claude), the PEERHUB_LEAD_DIRS entries, then `registered` (the folders other PeerHub
    runs recorded, newest first, #1056): absolute, without normcase duplicates.

    `read_leads` reads the first LEAD_DIRS_CAP of them and counts the rest as not read."""
    entries = [env.get("CLAUDE_CONFIG_DIR") or "~/.claude", *(p for p in env.get("PEERHUB_LEAD_DIRS", "").split(os.pathsep) if p),
               *registered]
    dirs: list[str] = []
    for entry in entries:
        path = os.path.abspath(os.path.expanduser(entry))
        if all(os.path.normcase(path) != os.path.normcase(known) for known in dirs):
            dirs.append(path)
    return dirs


def process_ticks(pid: int, *, os_name: str | None = None) -> int | None:
    """The creation FILETIME of `pid` as one int (Windows only), else None; never raises."""
    if ((os_name or sys.platform) != "win32" or not isinstance(pid, int)  # pyright: ignore[reportUnnecessaryIsInstance]
            or isinstance(pid, bool) or not 1 <= pid <= 2**32 - 1):
        return None
    try:
        value = process_tree.creation_ticks(pid)
    except Exception:  # any failure of the kernel calls
        return None
    return None if value == -1 else value


def read_leads(dirs: list[str], *, now: float, text_on: bool, secrets: list[str], created: Probe,
               ticks: Probe = process_ticks, os_name: str = sys.platform,
               host: str | None = None, context_evidence: bool = False,
               include_headless: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(sessions, read) of the registered folders; read = {state: read | partial | error, unreadable, not_read, folders}.

    `folders` counts the folders looked in, so a full read of one folder is not mistaken for every lead on the machine.

    A folder whose sessions cannot be listed (or that fails unexpectedly) makes the state `error`; the next folder is
    still read. One row per session id: the first kept file, replaced (in its place) by a later file of the same id only
    when the first could not be confirmed (`alive` None) and the later one is (`alive` True). Each session carries `key`,
    the full SHA-256 digest of its id, which callers must not emit."""
    domain = f"{os_name}:{platform.node().lower() if host is None else host}"
    counts = {"unreadable": 0, "not_read": max(0, len(dirs) - LEAD_DIRS_CAP)}
    kept: dict[str, dict[str, Any]] = {}  # session id -> row
    failed = False
    for base in dirs[:LEAD_DIRS_CAP]:
        try:
            kept.update(_read_folder(base, kept, counts, now=now, text_on=text_on, secrets=secrets,
                                     created=created, ticks=ticks, domain=domain, context_evidence=context_evidence,
                                     include_headless=include_headless))
        except Exception:  # _Unreadable for the sessions folder; anything else is a defect that must not stop the frame
            failed = True
    state = "error" if failed else "partial" if counts["unreadable"] + counts["not_read"] else "read"
    return list(kept.values()), {"state": state, **counts, "folders": min(len(dirs), LEAD_DIRS_CAP)}


def _read_folder(base: str, kept: dict[str, dict[str, Any]], counts: dict[str, int], *, now: float, text_on: bool,
                 secrets: list[str], created: Probe, ticks: Probe, domain: str,
                 context_evidence: bool, include_headless: bool) -> dict[str, dict[str, Any]]:
    """The rows of one folder by session id: new sessions, and whole rows that replace an unconfirmed row of `kept`."""
    pinned = _pin_root(base)
    if pinned is None:
        counts["not_read"] += 1
        return {}
    names, sessions_id = _candidates(pinned, counts)
    if not names:
        return {}
    projects = _projects(pinned, counts)
    windows = _windows(pinned, counts)
    rows: dict[str, dict[str, Any]] = {}
    transcripts: dict[str, tuple[Read | None, int | None]] = {}
    for name in names:
        item = _candidate(pinned, name, counts, created, dir_id=sessions_id)
        if item is None:
            continue
        entrypoint = item.get("entrypoint")
        headless = item.get("kind") != "interactive" or not isinstance(entrypoint, str) or entrypoint.startswith("sdk-")
        if headless and not include_headless:
            continue
        sid = item["sessionId"]
        known = rows.get(sid) or kept.get(sid)  # only a kept row hides a later file of the same session (a dead file never does)
        if known is not None and known["alive"] is True:
            continue
        alive = _liveness(item, created=created, ticks=ticks, domain=domain)
        if alive is False or (known is not None and alive is None):
            continue
        if sid not in transcripts:
            try:
                transcripts[sid] = _transcript(pinned, projects, sid)
            except _Unreadable:
                counts["unreadable"] += 1
                transcripts[sid] = None, None
        tail, start = transcripts[sid]
        if alive is None and (tail is None or now - tail[2] > ACTIVITY_SPAN_S):
            continue
        facts = _tail_facts(tail[0], tail[1], text_on, context_evidence=context_evidence) if tail else {}
        facts["session_start_tokens"] = start
        row = _row(item, alive, tail[2] if tail else None, facts, windows, text_on, secrets)
        if headless:
            row["_requires_caller"] = True
        if context_evidence:
            evidence = _inspection_context(facts.get("context_evidence"), windows, secrets, cut=bool(tail and tail[1]))
            if tail is None:
                evidence["reason"] = "unreadable_or_missing_transcript"
            row["_context_evidence"] = evidence
            row.update(context_tokens=evidence["tokens"], context_window=evidence["window"],
                       context_pct=evidence["percent"], context_at=evidence["at"])
            if "context_growth" in facts:
                row["context_growth"] = facts["context_growth"]
                row["context_growth_intervals"] = facts["context_growth_intervals"]
        rows[sid] = row
    return rows


@dataclass(frozen=True)
class _PinnedRoot:
    path: str
    ident: tuple[int, int]


def _pin_root(base: str) -> _PinnedRoot | None:
    try:
        root = _realpath(base)
        info = _stat(root)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _Unreadable from exc
    if not stat.S_ISDIR(info.st_mode):
        raise _Unreadable
    return _PinnedRoot(root, (info.st_dev, info.st_ino))


def _dir_matches(folder: str, ident: tuple[int, int]) -> bool:
    try:
        info = _stat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == ident


def _confined(base: str | _PinnedRoot, parts: tuple[str, ...]) -> str | None:
    """The resolved path of `parts` below `base`, or None when a link or junction below `base` changes where it leads."""
    try:
        if isinstance(base, _PinnedRoot):
            root_info = _stat(base.path)
            if not stat.S_ISDIR(root_info.st_mode) or (root_info.st_dev, root_info.st_ino) != base.ident:
                return None
            root = base.path
            resolved = _realpath(os.path.join(root, *parts))
        else:
            root = _realpath(base)
            resolved = _realpath(os.path.join(base, *parts))
    except (OSError, ValueError):
        return None
    return resolved if os.path.normcase(resolved) == os.path.normcase(os.path.join(root, *parts)) else None


def _list(base: str | _PinnedRoot, parts: tuple[str, ...]) -> Listing | None:
    """(resolved folder, (st_dev, st_ino), names) of a confined folder; None when it does not exist; _Unreadable otherwise."""
    folder = _confined(base, parts)
    if folder is None:
        raise _Unreadable
    try:
        info = _stat(folder)
        if not stat.S_ISDIR(info.st_mode):
            raise _Unreadable
        names = _listdir(folder)
        current = _stat(folder)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _Unreadable from exc
    if _confined(base, parts) != folder or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
        raise _Unreadable
    return folder, (info.st_dev, info.st_ino), names


def _read(base: str | _PinnedRoot, parts: tuple[str, ...], limit: int, *, tail: bool = False, head: bool = False,
          dir_id: tuple[int, int] | None = None) -> Read | None:
    """(data, offset, mtime) from a confined file, bounded to the first or last `limit` bytes in head or tail mode."""
    path = _confined(base, parts)
    if path is None or (dir_id is not None and not _dir_matches(os.path.dirname(path), dir_id)):
        raise _Unreadable
    before = None
    try:
        path_info = _stat(path)
        if not stat.S_ISREG(path_info.st_mode):  # a FIFO or a device is never opened
            raise _Unreadable
        expected_id = (path_info.st_dev, path_info.st_ino)
        if tail:
            before = (path, path_info.st_dev, path_info.st_ino, path_info.st_size, path_info.st_mtime_ns)
            cached = _tail_cache.get(before)
            if cached is not None:
                # Confirm the path, parent directory and metadata remained stable while checking confinement/cache.
                current = _stat(path)
                if (_confined(base, parts) != path
                        or (dir_id is not None and not _dir_matches(os.path.dirname(path), dir_id))
                        or (current.st_dev, current.st_ino) != expected_id):
                    raise _Unreadable
                if (current.st_size, current.st_mtime_ns) == before[3:]:
                    _tail_cache.move_to_end(before)
                    return cached
        fd = _open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _Unreadable from exc
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode)
                    or (info.st_dev, info.st_ino) != expected_id
                    or (not (tail or head) and info.st_size > limit)):
                raise _Unreadable
            offset = max(0, info.st_size - limit) if tail else 0
            handle.seek(offset)
            data = handle.read(limit if tail or head else limit + 1)
    except OSError as exc:
        raise _Unreadable from exc
    if (len(data) > limit or _confined(base, parts) != path
            or (dir_id is not None and not _dir_matches(os.path.dirname(path), dir_id))):
        raise _Unreadable
    result = (data, offset, info.st_mtime)
    if tail and before is not None and (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) == before[1:]:
        _tail_cache[before] = result
        _tail_cache.move_to_end(before)
        while len(_tail_cache) > _TAIL_CACHE_CAP:
            _tail_cache.popitem(last=False)
    return result


def _mtime(path: str) -> float:
    try:
        return os.lstat(path).st_mtime
    except OSError:
        return 0.0


def _candidates(base: _PinnedRoot, counts: dict[str, int]) -> tuple[list[str], tuple[int, int] | None]:
    """The newest LEAD_FILES_CAP session file names and folder id; the rest count as not read. _Unreadable when listing fails.

    A missing sessions folder counts as one not read (#948): a monitor started outside Claude Code may look in the
    wrong config folder, so discovery stays partial; an existing empty folder is a full read."""
    listed = _list(base, ("sessions",))
    if listed is None:
        counts["not_read"] += 1
        return [], None
    folder, dir_id, names = listed
    names = sorted((n for n in names if _SESSION_NAME.fullmatch(n)), key=lambda n: _mtime(os.path.join(folder, n)), reverse=True)
    counts["not_read"] += max(0, len(names) - LEAD_FILES_CAP)
    return names[:LEAD_FILES_CAP], dir_id


def _candidate(base: _PinnedRoot, name: str, counts: dict[str, int], created: Probe,
               *, dir_id: tuple[int, int] | None = None) -> dict[str, Any] | None:
    """A valid session file, or None; an invalid one counts as unreadable only when a process has the pid of its name."""
    pid = int(name[:-len(".json")])
    try:
        read = _read(base, ("sessions", name), LEAD_FILE_MAX, dir_id=dir_id)
    except _Unreadable:
        read = (b"", 0, 0.0)
    if read is None:  # removed since the listing (a headless ask that ended)
        return None
    item = _json_object(read[0])
    if item is not None and _valid_session(item, pid):
        return item
    if created(pid) is not None:
        counts["unreadable"] += 1
    return None


def _valid_session(item: dict[str, Any], pid: int) -> bool:
    sid, own = item.get("sessionId"), item.get("pid")
    started = _finite(item.get("startedAt"))
    return (isinstance(sid, str) and _SESSION_ID.fullmatch(sid) is not None
            and isinstance(own, int) and not isinstance(own, bool) and own > 0 and own == pid
            and started is not None and started > 0)


def _liveness(item: dict[str, Any], *, created: Probe, ticks: Probe, domain: str) -> bool | None:
    """True alive, None unknown, False excluded (section 3.2 step 4): the machine, then the process, then its identity."""
    if item.get("pidDomain") != domain:
        return None
    born = created(item["pid"])
    if born is None:
        return False
    raw = item.get("procStart")
    recorded = int(raw) if isinstance(raw, str) and _PROC_START.fullmatch(raw) else None
    actual = ticks(item["pid"]) if recorded is not None else None
    if recorded is not None and isinstance(actual, int) and not isinstance(actual, bool):
        return recorded == actual
    seconds = _finite(born)
    return False if seconds is not None and seconds > item["startedAt"] / 1000 + LEAD_PID_SLACK_S else None


def _projects(base: _PinnedRoot, counts: dict[str, int]) -> Listing | None:
    """The sorted project folder names (at most LEAD_PROJECTS_CAP) of one registered folder, listed once."""
    try:
        listed = _list(base, ("projects",))
    except _Unreadable:
        counts["unreadable"] += 1
        return None
    if listed is None:
        return None
    folder, dir_id, names = listed
    counts["not_read"] += max(0, len(names) - LEAD_PROJECTS_CAP)
    return folder, dir_id, sorted(names)[:LEAD_PROJECTS_CAP]


def _transcript(base: _PinnedRoot, projects: Listing | None, sid: str) -> tuple[Read | None, int | None]:
    """Read the first matching transcript's tail and its bounded session-start usage."""
    if projects is None:
        return None, None
    folder, projects_id, names = projects
    for project in names:
        if os.path.lexists(os.path.join(folder, project, f"{sid}.jsonl")):
            if not _dir_matches(folder, projects_id):
                raise _Unreadable
            parts = ("projects", project, f"{sid}.jsonl")
            project_path = _confined(base, ("projects", project))
            if project_path is None:
                raise _Unreadable
            try:
                proj_info = _stat(project_path)
            except OSError as exc:
                raise _Unreadable from exc
            if not stat.S_ISDIR(proj_info.st_mode):
                raise _Unreadable
            project_id = (proj_info.st_dev, proj_info.st_ino)
            tail = _read(base, parts, LEAD_TAIL_BYTES, tail=True, dir_id=project_id)
            return tail, _session_start(base, parts, tail, dir_id=project_id) if tail is not None else None
    return None, None


def _session_start(base: str | _PinnedRoot, parts: tuple[str, ...], tail: Read,
                   *, dir_id: tuple[int, int] | None = None) -> int | None:
    if isinstance(base, _PinnedRoot):
        try:
            info = _stat(os.path.join(base.path, *parts))
        except OSError:
            return None
        key: tuple[Any, ...] = (base.path, base.ident, parts, (info.st_dev, info.st_ino))
    else:
        key = (base, parts)
    if key in _start_cache:
        _start_cache.move_to_end(key)
        return _start_cache[key]
    if tail[1]:
        try:
            head = (_read(base, parts, LEAD_HEAD_BYTES, head=True, dir_id=dir_id)
                    if dir_id is not None else _read(base, parts, LEAD_HEAD_BYTES, head=True))
        except _Unreadable:
            return None
        if head is None:
            return None
        data = head[0]
    else:
        data = tail[0][:LEAD_HEAD_BYTES]
    start = None
    for piece in data.splitlines():
        line = _json_object(piece)
        if line is not None and line.get("type") == "assistant" and (evidence := _context_evidence(line)) is not None:
            values = list(evidence.components.values())
            if evidence.output_tokens is not None:
                values.append(evidence.output_tokens)
            if values and not evidence.invalid:
                start = sum(values)
            break
    if start is not None or len(data) == LEAD_HEAD_BYTES:
        _start_cache[key] = start
        while len(_start_cache) > _TAIL_CACHE_CAP:
            _start_cache.popitem(last=False)
    return start


def _windows(base: _PinnedRoot, counts: dict[str, int]) -> dict[str, int]:
    """{model id: max input tokens} from the newest catalog file; a catalog that cannot be read counts as unreadable."""
    try:
        listed = _list(base, ("cache", "model-catalog"))
        if listed is None:
            return {}
        folder, dir_id, names = listed
        files = [n for n in names if n.endswith(".json") and not os.path.isdir(os.path.join(folder, n))]
        read = _read(base, ("cache", "model-catalog", max(files, key=lambda n: _mtime(os.path.join(folder, n)))),
                     LEAD_CATALOG_MAX, dir_id=dir_id) if files else None
    except _Unreadable:
        counts["unreadable"] += 1
        return {}
    catalog = _json_object(read[0]) if read else None
    if read and catalog is None:
        counts["unreadable"] += 1
    return _catalog_windows(catalog) if catalog else {}


def _catalog_windows(catalog: dict[str, Any]) -> dict[str, int]:
    windows: dict[str, int] = {}
    for model in _items(_obj(_obj(catalog.get("catalog")).get("config")).get("models")):
        entry = _obj(model)
        size = _obj(entry.get("runtime")).get("max_input_tokens")
        if isinstance(entry.get("id"), str) and isinstance(size, int) and not isinstance(size, bool) and size > 0:
            windows[entry["id"]] = size
    return windows


def agy_windows(base: str) -> dict[str, int]:
    """Read an installed agy model catalog export, when available."""
    try:
        read = _read(os.path.expanduser(base), ("cache", "model-catalog.json"), LEAD_CATALOG_MAX)
    except _Unreadable:
        return {}
    return _catalog_windows(_json_object(read[0]) or {}) if read else {}


def codex_context(base: str, thread: object, model: object = None) -> dict[str, Any]:
    """Read numeric last-call evidence for one registered thread."""
    def unknown(reason: str) -> dict[str, Any]:
        return {"tokens": None, "window": None, "percent": None, "at": None,
                "basis": "last_call_input", "source": "cx.rollout.token_count", "reason": reason}

    base = os.path.abspath(os.path.expanduser(base))
    if not isinstance(thread, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread):
        return unknown("missing_registration")
    try:
        index = _confined(base, ("state_5.sqlite",))
        if index is None or not stat.S_ISREG(_stat(index).st_mode):
            return unknown("thread_index_unavailable")
        with closing(sqlite3.connect(Path(index).as_uri() + "?mode=ro", uri=True, timeout=0.2)) as conn:
            # Require the known indexed identity before querying a foreign SQLite file.
            schema = {row[1]: (row[2], row[5]) for row in conn.execute("PRAGMA table_info(threads)")}
            if (schema.get("id") != ("TEXT", 1) or schema.get("rollout_path") != ("TEXT", 0)
                    or schema.get("model") != ("TEXT", 0)):
                return unknown("thread_index_schema")
            rows = conn.execute("SELECT rollout_path,model FROM threads WHERE id=? LIMIT 2", (thread,)).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        return unknown("thread_index_unavailable")
    if len(rows) != 1:
        return unknown("ambiguous_registration" if rows else "missing_registration")
    raw_path, indexed_model = rows[0]
    if not isinstance(indexed_model, str) or not SAFE_MODEL.fullmatch(indexed_model) or (model is not None and model != indexed_model):
        return unknown("turn_or_model_mismatch")
    if not isinstance(raw_path, str):
        return unknown("inaccessible_rollout")
    try:
        parts = Path(raw_path).relative_to(Path(os.path.abspath(base))).parts
    except ValueError:
        return unknown("inaccessible_rollout")
    if len(parts) != 5 or parts[0] != "sessions" or not (
        re.fullmatch(r"[0-9]{4}/[0-9]{2}/[0-9]{2}", "/".join(parts[1:4]))
        and re.fullmatch(r"rollout-[0-9T:-]+-" + re.escape(thread) + r"\.jsonl", parts[4])
    ):
        return unknown("inaccessible_rollout")
    try:
        head = _read(base, parts, LEAD_HEAD_BYTES, head=True)
        tail = _read(base, parts, LEAD_TAIL_BYTES, tail=True)
    except _Unreadable:
        return unknown("inaccessible_rollout")
    if not head or not tail:
        return unknown("inaccessible_rollout")
    meta = _json_object(head[0].partition(b"\n")[0]) or {}
    if meta.get("type") != "session_meta" or _obj(meta.get("payload")).get("id") != thread:
        return unknown("thread_mismatch")
    return _codex_tail(tail, indexed_model, unknown)


def _codex_tail(tail: Read, model: object, unknown: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    data, offset, _ = tail
    lines = (data.partition(b"\n")[2] if offset else data).split(b"\n")[:-1]
    turn: object = None
    current_model: object = None
    sample = unknown("absent_sample")
    for piece in lines:
        event = _json_object(piece) or {}
        kind = event.get("type")
        payload = _obj(event.get("payload"))
        event_kind = payload.get("type") if kind == "event_msg" else None
        if kind == "compacted" or event_kind == "context_compacted":
            sample = unknown("compaction_without_sample")
        elif event_kind in ("task_started", "turn_started"):
            turn, current_model = payload.get("turn_id"), None
        elif kind == "turn_context":
            if turn is None:  # a complete turn context can be the first anchor in a bounded tail
                turn = payload.get("turn_id")
            current_model = payload.get("model") if turn == payload.get("turn_id") else None
        elif event_kind == "token_count" and payload.get("info") is not None:
            if (not isinstance(turn, str) or not turn or payload.get("turn_id", turn) != turn
                    or not isinstance(current_model, str) or not SAFE_MODEL.fullmatch(current_model)
                    or (model is not None and current_model != model)):
                sample = unknown("turn_or_model_mismatch")
                continue
            info = _obj(payload.get("info"))
            tokens = _obj(info.get("last_token_usage")).get("input_tokens")
            window = info.get("model_context_window")
            at = iso_seconds(event.get("timestamp"))
            if type(tokens) is not int or not 0 <= tokens <= CONTEXT_TOKENS_MAX or at is None:
                sample = unknown("invalid_sample")
                continue
            estimate = context_estimate(tokens, window)
            if window is not None and estimate is None:
                sample = unknown("invalid_sample")
                continue
            sample = unknown("window_unknown") | {"tokens": tokens, "at": at}
            if estimate is not None:
                sample.update(window=estimate[1], percent=tokens * 100 / estimate[1], reason=None,
                              window_source="reported")
    return sample


def _obj(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _items(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _json_object(piece: bytes) -> dict[str, Any] | None:
    try:
        value: object = json.loads(piece.decode("utf-8"))
    except (ValueError, RecursionError):  # invalid UTF-8 or JSON, or a deeply nested value
        return None
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _tail_facts(data: bytes, offset: int, text_on: bool, *, context_evidence: bool = True) -> dict[str, Any]:
    """The newest context, said, title and prompt values of a transcript tail, walking from the last line backwards."""
    pieces = data.split(b"\n")[1 if offset > 0 else 0:]
    wanted = {"context", "said", "title", "prompt"} if text_on else {"context"}
    found: dict[str, Any] = {}
    calls: dict[str, int] = {}
    gathering = context_evidence
    compacted = False
    for piece in reversed(pieces):
        if not gathering and wanted <= found.keys():
            break
        line = _json_object(piece) if piece else None
        if line is None:
            if piece.strip():
                gathering = False
            continue
        kind = line.get("type")
        if kind == "system" and line.get("subtype") == "compact_boundary":
            gathering = False
            compacted = True
        if kind == "assistant":
            evidence = _context_evidence(line)
            if context_evidence and evidence is not None:
                found.setdefault("context_evidence", evidence)
                if gathering:
                    call_id = line.get("requestId")
                    previous = cast(_ContextEvidence, found["context_evidence"])
                    tokens = evidence.tokens
                    if (not isinstance(call_id, str) or not call_id or tokens is None or evidence.model is None
                            or evidence.model != previous.model or (call_id in calls and
                                (call_id != next(reversed(calls)) or calls[call_id] != tokens))):
                        gathering = False
                    else:
                        calls[call_id] = tokens
                        gathering = len(calls) < _GROWTH_CALLS
            context = _context(line, evidence)
            if context is None:
                continue
            if "context" not in found:
                found["context"] = context
                if compacted:
                    found["compacted_since_sample"] = True
            if "turn_usage" not in found and evidence is not None:
                found["turn_usage"] = {"cache_read_tokens": evidence.components.get("cache_read_input_tokens"),
                                       "cache_write_tokens": evidence.components.get("cache_creation_input_tokens"),
                                       "output_tokens": evidence.output_tokens}
            said = _said(line["message"]) if "said" in wanted and "said" not in found else None
            if said is not None:
                found["said"] = said
        elif kind == "ai-title" and "title" in wanted and isinstance(line.get("aiTitle"), str):
            found.setdefault("title", line["aiTitle"])
        elif kind == "last-prompt" and "prompt" in wanted and isinstance(line.get("lastPrompt"), str):
            found.setdefault("prompt", line["lastPrompt"])
    if len(calls) > _MIN_GROWTH_INTERVALS:
        counts = list(reversed(calls.values()))
        deltas = [b - a for a, b in zip(counts, counts[1:])]
        # Median can average two integers. Reject excessive values before it converts to float.
        if _finite(2 * max(map(abs, deltas))) is not None:
            found.update(context_growth=median(deltas), context_growth_intervals=len(deltas))
    return found


def _context_evidence(line: dict[str, Any]) -> _ContextEvidence | None:
    message = _obj(line.get("message"))
    if line.get("isSidechain") is True or line.get("parent_tool_use_id") is not None or not isinstance(line.get("message"), dict):
        return None
    usage = _obj(message.get("usage"))
    components = {key: value for key in _CONTEXT_COMPONENTS if type(value := usage.get(key)) is int and value >= 0}
    output = usage.get("output_tokens")
    return _ContextEvidence(components, output if type(output) is int and output >= 0 else None,
                            iso_seconds(line.get("timestamp")), _matching(SAFE_MODEL, message.get("model")),
                            any(key in usage and key not in components for key in _CONTEXT_COMPONENTS))


def _context(line: dict[str, Any], evidence: _ContextEvidence | None = None) -> tuple[int, float | None, str | None] | None:
    """Legacy LEADS sample, with absent kinds zero-filled and all-zero samples skipped."""
    evidence = evidence if evidence is not None else _context_evidence(line)
    if evidence is None or evidence.invalid:
        return None
    tokens = sum(evidence.components.values())
    return (tokens, evidence.at, evidence.model) if tokens else None


def _inspection_context(evidence: object, windows: dict[str, int], secrets: list[str], *, cut: bool) -> dict[str, Any]:
    if not isinstance(evidence, _ContextEvidence):
        return {"tokens": None, "window": None, "percent": None, "at": None,
                "basis": "occupancy_estimate", "source": "lead_usage",
                "reason": "incomplete_tail" if cut else "no_context_measurement"}
    tokens = evidence.tokens
    model = _cleaned_match(SAFE_MODEL, evidence.model, 128, secrets)
    window = windows.get(model) if model else None
    if tokens is not None and (tokens > CONTEXT_TOKENS_MAX or (window is not None and tokens > window)):
        return {"tokens": None, "window": None, "percent": None, "at": None,
                "basis": "occupancy_estimate", "source": "lead_usage", "reason": "invalid_sample"}
    return {"tokens": tokens, "window": window, "at": evidence.at,
            "percent": tokens * 100 / window if tokens is not None and window is not None else None,
            "basis": "occupancy_estimate", "source": "lead_usage", "components": evidence.components,
            "reason": ("incomplete_components" if tokens is None else "window_unknown" if window is None else None)}


def _said(message: object) -> str | None:
    blocks = [_obj(block) for block in _items(_obj(message).get("content"))]
    texts = [b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"]]
    return texts[-1] if texts else None


def _row(item: dict[str, Any], alive: bool | None, active_at: float | None, facts: dict[str, Any],
         windows: dict[str, int], text_on: bool, secrets: list[str]) -> dict[str, Any]:
    digest = hashlib.sha256(item["sessionId"].encode("ascii")).hexdigest()
    tokens, context_at, raw_model = facts.get("context", (None, None, None))
    model = _cleaned_match(SAFE_MODEL, raw_model, 128, secrets)
    window = windows.get(model) if model else None
    cleaned_cwd = display_text(item.get("cwd"), LEAD_FILE_MAX, secrets)  # cleaned and redacted whole before its last part is taken
    return {
        "key": digest, "id": digest[:8], "tool": "cc", "pid": item["pid"], "alive": alive,
        "entry": _cleaned_match(_ENTRY, item.get("entrypoint"), 24, secrets),
        "name": display_text(item.get("name"), 40, secrets) if text_on else None,
        "folder": display_text(re.split(r"[\\/]", cleaned_cwd.rstrip("\\/"))[-1], 40, secrets) if cleaned_cwd else None,
        "cwd": display_text(item.get("cwd"), 200, secrets),
        "state": _cleaned_match(_STATE, item.get("status"), 16, secrets),
        "state_since": _epoch_ms(item.get("statusUpdatedAt")),
        "started_at": item["startedAt"] / 1000,
        "version": display_text(item.get("version"), 20, secrets),
        "active_at": active_at, "model": model, "context_tokens": tokens, "context_window": window,
        "context_pct": min(tokens, window) * 100 / window if tokens and window else None,
        "context_at": context_at,
        **({"compacted_since_sample": True} if facts.get("compacted_since_sample") else {}),
        **facts.get("turn_usage", {"cache_read_tokens": None, "cache_write_tokens": None, "output_tokens": None}),
        "session_start_tokens": facts.get("session_start_tokens"),
        "title": display_text(facts.get("title"), 80, secrets),
        "prompt_line": _line(facts.get("prompt"), last=False, secrets=secrets),
        "said_line": _line(facts.get("said"), last=True, secrets=secrets),
    }


def _line(text: object, *, last: bool, secrets: list[str]) -> str | None:
    """The line as cut for --expand: the first line with a letter or digit, or with `last` the last such line."""
    return activity_lines(text, last=last, secrets=secrets)[1] if isinstance(text, str) else None


def _matching(pattern: re.Pattern[str], value: object) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _cleaned_match(pattern: re.Pattern[str], value: object, cap: int, secrets: list[str]) -> str | None:
    """`value` cleaned and redacted like every string from a file (#376 3.5) when it matches `pattern` before and after;
    None otherwise (a redacted secret no longer matches)."""
    return _matching(pattern, display_text(value, cap, secrets)) if _matching(pattern, value) else None


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an integer of 2**1024 or more
        return None
    return number if math.isfinite(number) else None


def _epoch_ms(value: object) -> float | None:
    number = _finite(value)
    return number / 1000 if number is not None and number > 0 else None
