"""`diag running` REAPERS: live orphan-deadline observers (`run_ask_reaper`) of this store. Display only (#1140).

The scan reads process command lines and, on Windows, job membership. It never writes the store, signals a process
or feeds a decision: the job-empty verdict that drives release and settlement still counts every job member."""
from __future__ import annotations

import os
import re
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from peerhub.extensions.bridge_ledger import DeadlineLaunch
from peerhub.extensions.liveness import recorded_job_name
from peerhub.extensions.win_job import open_ask_job, process_in_any_job

REAPER_CODE_SUFFIX = "import run_ask_reaper; run_ask_reaper()"
_PYTHON_NAME = re.compile(r"pythonw?(?:\d+(?:\.\d+)*)?(?:\.exe)?", re.I)
# After `-c CODE`: the helper's package-dir list, then db, generation, stream, peer, delivery, invocation, launch, caller.
_ARGS = 9


def _normpath(path: str) -> str:
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except (OSError, ValueError):
        return os.path.normcase(path)


def reaper_binding(argv: list[str]) -> tuple[str, str, str, str, str, int, str] | None:
    """(db, generation, stream, peer, delivery, invocation, launch) of a reaper argv, or None for any other process."""
    for index, arg in enumerate(argv[:-1]):
        if argv[index - 1:index] == ["-c"] and arg.endswith(REAPER_CODE_SUFFIX):
            rest = argv[index + 1:]
            if len(rest) != _ARGS or not rest[6].isdigit():
                return None
            db, generation, stream, peer, delivery, invocation, launch = rest[1:8]
            return db, generation, stream, peer, delivery, int(invocation), launch
    return None


def _job_owners(rows: Iterable[tuple[Mapping[str, Any], Mapping[str, Any]]]) -> list[tuple[str, str]]:
    """(delivery_id, recorded provider job name) of the shown lease-active rows."""
    owners: list[tuple[str, str]] = []
    for row, raw in rows:
        name = recorded_job_name(raw.get("provider_detail"))
        if name is not None:
            owners.append((str(row["delivery_id"]), name))
    return owners


def _in_ask_job(pid: int, owners: list[tuple[str, str]]) -> str | None:
    for delivery, name in owners:
        try:
            job = open_ask_job(name)
        except (OSError, ValueError):
            continue
        if job is None:
            continue
        with closing(job):
            if job.contains(pid):
                return delivery
    return None


def scan_reapers(db_path: str | Path, *, generation: str | None, peer: str | None,
                 rows: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
                 running: set[str] | None) -> tuple[list[dict[str, Any]], str | None]:
    """Live reapers bound to this store (and workspace generation, when known), oldest first, and the scan error.

    `rows` are the report's (row, raw) pairs, used only to name an ask whose recorded job holds a reaper; `running`
    holds the lease-active delivery ids, or is None when the row read was partial (then `delivery_running` is null).
    Never raises: a failed scan is `[]` with `"<ExcType>: <msg>"` (reapers unknown, not none)."""
    try:
        import psutil

        store = _normpath(str(db_path))
        found: dict[int, tuple[Any, tuple[str, str, str, str, str, int, str]]] = {}
        parents: dict[int, int] = {}
        for proc in psutil.process_iter(["name"]):
            try:
                if not _PYTHON_NAME.fullmatch(proc.info.get("name") or ""):
                    continue
                binding = reaper_binding(proc.cmdline())
                if binding is None or _normpath(binding[0]) != store:
                    continue
                if generation is not None and binding[1] != generation:
                    continue
                if peer is not None and binding[3] != peer:
                    continue
                found[proc.pid] = (proc, binding)
                parents[proc.pid] = proc.ppid()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                continue
        owners = _job_owners(rows) if sys.platform == "win32" else []
        now, tick = time.time(), time.monotonic()
        out: list[dict[str, Any]] = []
        for pid, (proc, binding) in found.items():
            parent = found.get(parents[pid])
            if parent is not None and parent[1][1:6] == binding[1:6]:
                continue  # the venv redirector's base interpreter: report the process the wrapper spawned
            _, _, stream, peer_id, delivery, invocation, raw_launch = binding
            try:
                age = max(0.0, now - proc.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
            launch = DeadlineLaunch.read(raw_launch)
            out.append({
                "pid": pid, "peer_id": peer_id, "stream_id": stream, "delivery_id": delivery, "invocation_no": invocation,
                "age_s": age, "delivery_running": None if running is None else delivery in running,
                "latest_exit_in_s": None if launch is None else launch.reaper_exit_by - tick,
                "in_job": process_in_any_job(pid), "in_ask_job": _in_ask_job(pid, owners) if owners else None,
            })
        out.sort(key=lambda r: (-r["age_s"], r["pid"]))
        return out, None
    except Exception as exc:  # display only: a failed scan never changes the report's status, rows or claims
        return [], f"{type(exc).__name__}: {exc}"
