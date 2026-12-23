"""Read-only release checks and a manual upgrade plan."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import re
import shutil
import sqlite3
import subprocess
import time
import tomllib
from contextlib import closing
from datetime import UTC, datetime
from heapq import nlargest
from http.client import HTTPException
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast
from urllib.request import Request, urlopen

import psutil

from peerhub.core.helper_python import MAIN_MODULE_CODE, helper_python, is_peerhub_main
from peerhub.core.shell import format_shell_command
from peerhub._version import __version__
from peerhub.cli.support import error_line, read_fault_code
from peerhub.core.connection import create_connection
from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
from peerhub.core.store import StoreChangedError, StoreUnsettledError, is_storage_busy

if TYPE_CHECKING:
    from peerhub.cli.arguments import ArgumentParser, Subparsers


_RELEASES = {
    "peerhub": "https://pypi.org/pypi/peerhub/json",
    "codex": "https://api.github.com/repos/openai/codex/releases/latest",
    "claude": "https://api.github.com/repos/anthropics/claude-code/releases/latest",
    "ant": "https://api.github.com/repos/anthropics/anthropic-cli/releases/latest",
}
_VERSION = re.compile(r"(?<![0-9])[0-9]{1,12}\.[0-9]{1,12}\.[0-9]{1,12}(?:[-+][0-9A-Za-z.-]+)?\b")
_LEAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_BATCH_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_METADATA_LIMIT = 2 * 1024 * 1024
UPDATE_BACKUP_SUFFIX = ".pre-update-{timestamp}.bak"
UPDATE_BACKUP_TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"
_PROVIDERS = {"codex": "cx", "claude": "cc", "agy": "ag", "ant": "ca"}
LATEST_CACHE_NAME = "latest-release.json"
_SNAPSHOT_TRIES = 4
_SNAPSHOT_WAIT_SECONDS = 0.1
_SNAPSHOT_BUSY_MS = 500
_TEXT_RESUME_LIMIT = 5


def latest_cache_path() -> Path:
    configured = os.environ.get("PEERHUB_CONFIG_HOME")
    root = Path(configured).expanduser() if configured else Path.home() / ".peerhub" / "config"
    return root / LATEST_CACHE_NAME


def read_latest_cache(path: Path | None = None) -> dict[str, Any] | None:
    try:
        raw = (path or latest_cache_path()).read_bytes()
        if len(raw) > 4096:
            return None
        value = cast(object, json.loads(raw))
        if isinstance(value, dict):
            data = cast(dict[str, Any], value)
            latest, checked = _version(data.get("latest")), data.get("checked_at")
            if latest and isinstance(checked, (int, float)) and math.isfinite(checked):
                return {"latest": latest, "checked_at": float(checked)}
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return None


def _write_latest_cache(latest: str | None) -> None:
    if latest is None:
        return
    import tempfile
    path = latest_cache_path()
    staging: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            staging = stream.name
            json.dump({"latest": latest, "checked_at": time.time()}, stream, separators=(",", ":"))
            stream.write("\n")
        os.replace(staging, path)
    except OSError:
        pass
    finally:
        if staging:
            try:
                os.unlink(staging)
            except OSError:
                pass


def _version(value: object) -> str | None:
    match = _VERSION.search(value) if isinstance(value, str) else None
    return match[0] if match else None


def _latest(tool: str) -> str | None:
    from peerhub.extensions.session_receipts import json_object

    url = _RELEASES.get(tool)
    if url is None:
        return None
    try:
        request = Request(url, headers={"Accept": "application/json", "User-Agent": f"peerhub/{__version__}"})
        with urlopen(request, timeout=2) as response:
            raw = response.read(_METADATA_LIMIT + 1)
        data = json_object(raw.decode("utf-8")) if len(raw) <= _METADATA_LIMIT else {}
        info: object = data.get("info")
        return _version(cast(dict[str, object], info).get("version") if isinstance(info, dict) else data.get("tag_name"))
    except (OSError, HTTPException, ValueError, RecursionError):
        return None


def _local_command(tool: str) -> list[str]:
    from peerhub.extensions.quota_probes.common import real_command

    try:
        if tool == "ant":
            path = shutil.which(tool)
            return [path] if path else []
        return real_command(_PROVIDERS[tool]) or []
    except (OSError, RuntimeError, ValueError):
        return []


def _local_output(command: list[str], *flags: str) -> str:
    from peerhub.extensions.adapters.process import run_bounded

    if not command:
        return ""
    try:
        result = run_bounded([*command, *flags], stdin=None, cwd=os.getcwd(), env=os.environ,
                             timeout_s=3, max_bytes=_METADATA_LIMIT)
        if result.returncode == 0 and not (result.timed_out or result.output_truncated or result.drain_timed_out):
            return (result.stdout or result.stderr).decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _local_version(command: list[str]) -> str | None:
    from peerhub.extensions.adapters.common import cached_cli_version, run_version_probe

    if not command:
        return None
    try:
        observed = cached_cli_version(
            command, os.environ, lambda: run_version_probe(command, env=os.environ, cwd=os.getcwd(), timeout_s=3,
                                                           max_bytes=_METADATA_LIMIT),
            wait_s=3)
        return _version(observed.version)
    except (OSError, subprocess.SubprocessError):
        return None


def _version_key(value: str) -> tuple[int, int, int, bool]:
    major, minor, patch = re.split(r"[-+]", value, maxsplit=1)[0].split(".")
    return int(major), int(minor), int(patch), "-" not in value.split("+", 1)[0]


def update_available(installed: object, latest: object) -> bool | None:
    local_version, latest_version = _version(installed), _version(latest)
    if local_version is None or latest_version is None:
        return None
    return _version_key(latest_version) > _version_key(local_version)


def _check() -> dict[str, Any]:
    packaged = tomllib.loads(files("peerhub.config_data").joinpath("model-defaults.toml").read_text(encoding="utf-8"))
    observed = packaged["observed_versions"]
    commands = {tool: _local_command(tool) for tool in _PROVIDERS}
    installed = {"peerhub": __version__, **{tool: _local_version(cmd) for tool, cmd in commands.items()}}
    peerhub_latest = _latest("peerhub")
    _write_latest_cache(peerhub_latest)
    versions: dict[str, Any] = {}
    for tool, local in installed.items():
        latest, baseline = (peerhub_latest if tool == "peerhub" else _latest(tool)), observed.get(_PROVIDERS.get(tool))
        versions[tool] = dict(installed=local, latest=latest, packaged=baseline,
                              update_available=update_available(local, latest),
                              differs_from_packaged=local != baseline if local and baseline else None)

    # The bundled flag avoids a refresh of Codex's account-dependent catalog.
    raw = _local_output(commands["codex"], "debug", "models", "--bundled")
    try:
        catalog = json.JSONDecoder().raw_decode(raw.lstrip())[0]
        entries: object = cast(dict[str, object], catalog).get("models") if isinstance(catalog, dict) else None
    except (ValueError, RecursionError):
        entries = None
    models: set[str] = set()
    if isinstance(entries, list):
        for entry in cast(list[object], entries):
            slug = cast(dict[str, object], entry).get("slug") if isinstance(entry, dict) else None
            if isinstance(slug, str) and slug:
                models.add(slug)
    profiles: dict[str, dict[str, Any]] = packaged["profiles"]
    missing = {
        name: profile["model"] for name, profile in profiles.items()
        if models and name.startswith("cx.") and "model" in profile and profile["model"] not in models
    }
    return dict(status="OK", defaults_revision=packaged["defaults_revision"], versions=versions,
                codex_models=dict(source="bundled", status="OK" if models else "UNKNOWN", missing=missing))


def _process_name(path: str) -> str:
    name = Path(path).name.lower()
    return re.sub(r"(?:-script\.pyw?|\.exe|\.cmd|\.bat|\.js)$", "", name)


def _process_command(name: str, argv: list[str]) -> str | None:
    for index, arg in enumerate(argv[:6]):
        base = _process_name(arg)
        worker = index and argv[index - 1] == "-c" and is_peerhub_main(arg)  # helper_python: CODE ROOT ARGS
        if worker or base == "peerhub" or (index and argv[index - 1] == "-m" and arg in ("peerhub", "peerhub.cli")):
            rest = argv[index + (2 if worker else 1):]
            while rest and (rest[0] in ("--db", "--json") or rest[0].startswith("--db=")):
                rest = rest[2 if rest[0] == "--db" else 1:]
            if rest and rest[0] in ("ask", "batch", "monitor", "diag"):
                return f"peerhub {rest[0]}"
            return None
        if base in _PROVIDERS and (index == 0 or "/" in arg or "\\" in arg):
            return base
        if index == 0 and not base.startswith(("python", "node")) and base not in ("py", "uv", "bash", "sh"):
            break
    base = _process_name(name)
    if not argv and base == "peerhub":
        return "peerhub (arguments unavailable)"
    return base if base in _PROVIDERS else None


def _in_scripts(path: str, scripts: Path) -> bool:
    candidate = Path(path)
    if not candidate.is_absolute():
        return False
    # Resolve the directory only: a venv interpreter can be a symlink to base Python.
    try:
        return candidate.parent.resolve().is_relative_to(scripts)
    except (OSError, RuntimeError):
        return False


def _python_runs_peerhub(argv: list[str], scripts: Path) -> bool:
    args = iter(argv[1:])
    for arg in args:
        if arg.startswith("-m"):
            return (arg[2:] or next(args, "")) in ("peerhub", "peerhub.cli")
        if arg.startswith("-c"):  # a batch worker runs peerhub through helper_python (#1131)
            return is_peerhub_main(arg[2:] or next(args, ""))
        if arg in ("-W", "-X"):
            next(args, None)
        elif not arg.startswith("-"):
            return _process_name(arg) == "peerhub" and _in_scripts(arg, scripts)
    return False


def _scan_upgrade_processes(launcher: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    scripts = (launcher.parent if launcher is not None else Path(sys.prefix) / (
        "Scripts" if os.name == "nt" else "bin"
    )).resolve()
    pid = os.getpid()
    ancestors: set[int] = set()
    if launcher is None:
        # The Windows launcher and venv redirector can remain alive while the plan runs.
        try:
            ancestors.update(proc.pid for proc in psutil.Process().parents())
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    blockers: list[dict[str, Any]] = []
    informational: list[dict[str, Any]] = []
    for proc in psutil.process_iter():
        if proc.pid == pid:
            continue
        try:
            try:
                name = proc.name()
            except psutil.AccessDenied:
                name = ""
            try:
                exe = proc.exe()
            except psutil.AccessDenied:
                exe = None
            try:
                argv = proc.cmdline()
            except psutil.AccessDenied:
                argv = []
        except psutil.NoSuchProcess:
            continue
        image_name = _process_name(exe or name)
        command = _process_command(name or exe or "", argv)
        image_in_target = exe is not None and _in_scripts(exe, scripts)
        python = re.fullmatch(r"pythonw?(?:\d+(?:\.\d+)*)?", image_name)
        if python:
            # On Windows the process image can be base Python even when argv[0] is the venv interpreter.
            blocks = (image_in_target or bool(argv and _in_scripts(argv[0], scripts))) and (
                not argv or _python_runs_peerhub(argv, scripts)
            )
        elif exe is None:
            blocks = not name or image_name == "peerhub"
        else:
            blocks = image_in_target and (os.name == "nt" or image_name == "peerhub")
        if blocks:
            if (proc.pid in ancestors and command in (None, "peerhub (arguments unavailable)")
                    and (python or (exe and image_name == "peerhub"))):
                continue
            if python:
                label = "peerhub" if argv else "python (arguments unavailable)"
            else:
                label = Path(exe or name).name or "process name and executable unavailable"
            blockers.append(dict(pid=proc.pid, command=command or label))
        elif command or _process_name(name) == "peerhub" or not name:
            informational.append(dict(pid=proc.pid, command=command or name or "process name unavailable"))
    return sorted(blockers, key=lambda row: row["pid"]), sorted(informational, key=lambda row: row["pid"])


def blocking_processes(launcher: Path) -> list[dict[str, Any]]:
    """Find processes using the installation that owns the given launcher."""
    blockers, _ = _scan_upgrade_processes(launcher)
    return blockers


def _shell(*argv: str) -> str:
    return format_shell_command(list(argv))


def _python(argv: list[str]) -> str:
    """Run the interpreter that runs this PeerHub (a pipx or uv tool venv has peerhub; a bare `python` may not).
    Callers pass isolated argv, so no namesake in the current directory or PYTHONPATH is imported (#1131)."""
    return ("& " if os.name == "nt" else "") + _shell(*argv)


def _caller_cwd(caller: dict[str, Any], host: str | None) -> str | None:
    cwd: object = caller.get("cwd")
    if host and caller.get("v") == 1 and caller.get("host") == host and isinstance(cwd, str) and cwd.isprintable():
        return cwd if Path(cwd).is_absolute() else None
    return None


def _has_columns(conn: sqlite3.Connection, table: str, *columns: str) -> bool:
    return set(columns) <= {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def _caller(raw: str | None) -> dict[str, Any]:
    from peerhub.extensions.session_receipts import json_object

    try:
        return json_object(raw)
    except RecursionError:
        return {}


_STREAM_SESSIONS = """
SELECT h.*, caller.seq AS caller_seq, caller.detail AS caller
FROM bridge_sessions p JOIN bridge_session_history h ON h.session_handle=p.session_handle
JOIN bridge_evidence caller ON caller.seq=(
    SELECT e.seq FROM bridge_deliveries d JOIN bridge_evidence e ON e.delivery_id=d.delivery_id
    WHERE d.stream_id=h.stream_id AND d.peer_id=h.peer_id AND d.session_generation=h.session_generation
      AND d.external_session_id=h.external_session_id AND e.kind='caller' ORDER BY e.seq DESC LIMIT 1)
WHERE h.vendor_session_id IS NOT NULL AND h.vendor_session_id <> '' AND h.runtime_kind IN ('cx','cc','ag')
  AND (? IS NULL OR h.workspace_generation=?)
ORDER BY h.last_seen DESC, h.stream_id, h.peer_id
"""


class _ResumeHint(TypedDict):
    kind: str
    id: str
    hint: str
    caller_seq: int


def _resume_hints(conn: sqlite3.Connection, db: Path, generation: str | None, now: float) -> list[_ResumeHint]:
    from peerhub.extensions.caller import host_id
    from peerhub.extensions.bridge_registry import eligible

    if not _has_columns(conn, "bridge_evidence", "kind", "detail"):
        return []
    host = host_id()
    cli = ("peerhub", "--db", str(db))
    streams: dict[str, tuple[int, str]] = {}
    if (_has_columns(conn, "bridge_sessions", "session_handle")
            and _has_columns(conn, "bridge_session_history", "vendor_session_id", "context_watermark_version")
            and _has_columns(conn, "bridge_deliveries", "external_session_id", "session_generation")):
        for row in conn.execute(_STREAM_SESSIONS, (generation, generation)):
            stream, peer, handle = row["stream_id"], row["peer_id"], row["session_handle"]
            cwd = _caller_cwd(_caller(row["caller"]), host)
            if (stream not in streams and cwd and eligible(row, now)
                    and all(isinstance(s, str) and s.isprintable() for s in (stream, peer, handle))):
                ask = _shell(*cli, "ask", f"--stream={stream}", f"--session={handle}", "--", peer)
                streams[stream] = (row["caller_seq"], f"From {cwd}, use {ask} with a new prompt and the original "
                                   "workspace, profile/model and write settings. Put options before --.")

    leads: dict[str, tuple[int, str]] = {}
    batches: dict[str, tuple[int, str]] = {}
    for seq, raw in conn.execute("SELECT seq, detail FROM bridge_evidence WHERE kind='caller' ORDER BY seq DESC"):
        caller = _caller(raw)
        cwd = _caller_cwd(caller, host)
        if not cwd:
            continue
        session, batch = caller.get("session"), caller.get("batch")
        if caller.get("tool") == "cc" and isinstance(session, str) and _LEAD_ID.fullmatch(session):
            leads.setdefault(session, (seq, f"From {cwd}, use {_shell('claude', '--resume', session)} with the original account."))
        if isinstance(batch, str) and _BATCH_ID.fullmatch(batch):
            batches.setdefault(batch, (seq, f"From {cwd}, rerun {_shell(*cli, 'batch', 'run')} with the original manifest, "
                                       f"{_shell('--batch-id', batch)} and the original task bindings after resolving uncertain tasks."))
    return [_ResumeHint(kind=kind, id=key, hint=hint, caller_seq=seq)
            for kind, hints in (("stream", streams), ("lead", leads), ("batch", batches))
            for key, (seq, hint) in sorted(hints.items())]


def _store_plan(conn: sqlite3.Connection, db: Path, generation: str | None) -> tuple[list[dict[str, str]], list[_ResumeHint]]:
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN")
    version: int = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SUPPORTED_SCHEMA_VERSION:
        raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
    now = time.time()
    running: list[dict[str, str]] = []
    if _has_columns(conn, "bridge_claims", "stream_id"):
        # Any live claim can be between acquiring the lease and recording a delivery.
        clause = " AND workspace_generation=?" if generation is not None and _has_columns(conn, "bridge_claims", "workspace_generation") else ""
        params = (now, generation) if clause else (now,)
        running = [dict(stream=s, peer=p) for s, p in conn.execute(
            "SELECT stream_id,peer_id FROM bridge_claims WHERE expires_at>?" + clause + " ORDER BY stream_id,peer_id", params)]
    return running, [] if running else _resume_hints(conn, db, generation, now)


def _sidecars(db: Path) -> list[str]:
    return [name for name in (db.name + suffix for suffix in ("-wal", "-shm", "-journal")) if db.with_name(name).exists()]


def _signature(db: Path) -> tuple[int, int, int] | None:
    try:
        info = db.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def _check_unchanged(db: Path, before: tuple[int, int, int] | None) -> None:
    """Refuse an immutable read, and any error it raised, once the file or its sidecars changed under it."""
    if present := _sidecars(db):
        raise StoreUnsettledError(", ".join(present))
    if _signature(db) != before:
        raise StoreChangedError("Store changed during the read")


def _read_once(db: Path) -> tuple[list[dict[str, str]], list[_ResumeHint]]:
    marker = db.parent / "workspace.generation"  # read on every try: a restore can change it between tries
    generation = marker.read_text(encoding="utf-8") if marker.is_file() else None
    present = _sidecars(db)
    if db.with_name(db.name + "-wal").is_file() and db.with_name(db.name + "-shm").is_file():
        # Use SQLite's normal read locks to see the committed WAL.
        try:
            with closing(create_connection(db, readonly=True, timeout_ms=_SNAPSHOT_BUSY_MS)) as conn:
                return _store_plan(conn, db, generation)
        except Exception as exc:
            if _sidecars(db) != present:
                raise StoreChangedError("Store sidecars changed during the read") from exc
            raise
    if present:  # a lone WAL or SHM file, or a rollback journal: no read can be trusted
        raise StoreUnsettledError(", ".join(present))
    # Even mode=ro creates sidecars for an idle WAL store. Use an immutable
    # read for that case and discard it if a concurrent writer changed the files.
    before = _signature(db)
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            snapshot = _store_plan(conn, db, generation)
    except Exception:
        _check_unchanged(db, before)
        raise
    _check_unchanged(db, before)
    return snapshot


def _read_store_plan(db: Path) -> tuple[list[dict[str, str]], list[_ResumeHint]]:
    """Read the plan's facts from one consistent state, retrying a busy or changing store. The last cause is reported."""
    for attempt in range(1, _SNAPSHOT_TRIES + 1):
        try:
            return _read_once(db)
        except StoreUnsettledError as exc:
            if attempt == _SNAPSHOT_TRIES:
                raise StoreUnsettledError(
                    f"Store sidecar files did not settle ({exc}). Stop the programs that use the store and run this "
                    "again; if the file is still there, copy the store with its sidecars before changing anything") from exc
        except (StoreChangedError, sqlite3.OperationalError) as exc:
            if isinstance(exc, sqlite3.OperationalError) and not is_storage_busy(exc):
                raise
            if attempt == _SNAPSHOT_TRIES:
                raise StoreChangedError(
                    f"Store stayed busy through {_SNAPSHOT_TRIES} reads; run the command again") from exc
        time.sleep(_SNAPSHOT_WAIT_SECONDS)
    raise AssertionError("unreachable")


def _upgrade_commands(db: Path) -> list[dict[str, Any]]:
    # SQLite's online backup includes committed WAL contents. Reserve a new destination.
    backup = ("import sqlite3,sys; from pathlib import Path; dest=Path(sys.argv[2]); "
              "dest.touch(exist_ok=False); sqlite3.connect(Path(sys.argv[1]).as_uri()+'?mode=ro',uri=True)"
              ".backup(sqlite3.connect(dest))")
    restore_snapshot = ("import sys; from pathlib import Path; from peerhub.core.workspace import Workspace; "
                        "db=Path(sys.argv[1]); Workspace(db.parent, db_name=db.name).restore_snapshot(Path(sys.argv[2]))")
    db_path = str(db)
    timestamp = datetime.fromtimestamp(time.time(), UTC).strftime(UPDATE_BACKUP_TIMESTAMP_FORMAT)
    backup_path = str(db.with_name(db.name + UPDATE_BACKUP_SUFFIX.format(timestamp=timestamp)))
    restore = _python(helper_python(restore_snapshot, db_path, backup_path))
    health = _python(helper_python(MAIN_MODULE_CODE, "--db", db_path, "diag", "health"))
    restore = f"{restore}; if ($?) {{ {health} }}" if os.name == "nt" else f"{restore} && {health}"
    return [
        dict(step="Copy the selected store. Continue after the copy succeeds.",
             command=_python([sys.executable, "-I", "-S", "-B", "-c", backup, db_path, backup_path]),  # stdlib only
             restore=dict(step="To restore, stop all clients first.", command=restore)),
        dict(step="Upgrade PeerHub with the installer you originally used. Choose one."
                  + (" On Windows, retry the upgrade after closing blockers from this installation." if os.name == "nt" else ""),
             command="pipx upgrade peerhub", alternatives=["uv tool upgrade peerhub", "python -m pip install -U peerhub"]),
        dict(step="Verify the upgraded CLI.", command="peerhub --version"),
        dict(step="Check the upgraded store.", command=_shell("peerhub", "--db", db_path, "diag", "health")),
        # #520: a new release can check more risks; apply each fix to the settings source you maintain (a project master
        # first, then the live file with a dated backup) and rerun that peer's negative test from docs/permissions.md.
        dict(step="Check each peer CLI's tool permissions; apply each --json fix to your settings source, back up and "
                  "update the live file, then rerun the peer's negative test (docs/permissions.md).",
             command=_shell("peerhub", "diag", "permissions", "--json")),
        dict(step="Read only the lessons that changed since this version.",
             command=_shell("peerhub", "explain", "lessons", "--since", __version__)),
        dict(step="Restart the monitor if you use it.", command=_shell("peerhub", "--db", db_path, "monitor")),
    ]


def _plan(db: Path) -> tuple[dict[str, Any], int]:
    processes, informational = _scan_upgrade_processes()
    report: dict[str, Any] = dict(status="BLOCKED", db=str(db), running_asks=[], processes=processes,
                                  informational_processes=informational, commands=[], resume=[])
    try:
        if not db.is_file():
            return dict(report, status="UNAVAILABLE", error="Selected store is missing. Select an existing store with --db.",
                        error_code="store_missing"), 5
        running, hints = _read_store_plan(db)
    except SchemaVersionError as exc:
        return dict(report, status="UNAVAILABLE", error=str(exc), error_code="schema_version_error"), 6
    except (OSError, sqlite3.Error, ValueError) as exc:
        code = read_fault_code(exc) or "storage_corrupt"
        return dict(report, status="UNAVAILABLE", error=str(exc), error_code=code), 4
    report["running_asks"] = running
    if running or any(p["command"] in ("peerhub ask", "peerhub (arguments unavailable)") for p in processes):
        return dict(report, next="Wait for running asks to settle, then rerun the plan."), 1
    return dict(report, status="READY", commands=_upgrade_commands(db), resume=hints,
                next="Pause new asks and batches. Close listed blockers normally and rerun the plan just before upgrading."), 0


def validate_update_args(args: argparse.Namespace, parser: ArgumentParser) -> None:
    if not (args.update_check or args.plan):
        args.update_check = True


def run_update(args: argparse.Namespace) -> int:
    if args.update_check:
        report = _check()
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"Packaged defaults {report['defaults_revision']}")
            for tool, row in report["versions"].items():
                print(f"{tool}: installed {row['installed'] or 'unknown'}, latest {row['latest'] or 'unknown'}, "
                      f"packaged {row['packaged'] or '-'}"
                      + (" (update available)" if row["update_available"] else "")
                      + (" (differs from packaged)" if row["differs_from_packaged"] else ""))
            catalog = report["codex_models"]
            missing = ", ".join(f"{profile}={model}" for profile, model in catalog["missing"].items())
            print(f"Codex bundled models: {missing or catalog['status']}" + (" missing" if missing else ""))
        return 0

    report, code = _plan(Path(args.db))
    hints: list[_ResumeHint] = report["resume"]
    if args.json:
        report["resume"] = [dict(kind=row["kind"], id=row["id"], hint=row["hint"]) for row in hints]
        print(json.dumps(report, indent=2))
    else:
        print(f"Upgrade plan for {report['db']} ({report['status']})")
        for row in report["running_asks"]:
            print(f"Active ask lease: {row['stream']!r}, peer {row['peer']!r}")
        for proc in report["processes"]:
            print(f"Blocking process: PID {proc['pid']} {proc['command']}")
        for proc in report["informational_processes"]:
            print(f"Other process: PID {proc['pid']} {proc['command']}")
        if code == 0:
            print(report["next"])
        for num, step in enumerate(report["commands"], 1):
            print(f"{num}. {step['step']}\n   {step['command']}")
            if restore := step.get("restore"):
                print(f"   {restore['step']}\n   {restore['command']}")
            for alternative in step.get("alternatives", []):
                print(f"   or {alternative}")
        if len(hints) > _TEXT_RESUME_LIMIT:
            # Caller evidence sequence is comparable across stream, lead and batch hints.
            print(f"Resume hints: {len(hints)} total (showing the {_TEXT_RESUME_LIMIT} most recent; use --json for all).")
            hints = nlargest(_TEXT_RESUME_LIMIT, hints, key=lambda row: row["caller_seq"])
        for row in hints:
            print(f"Resume {row['kind']} {row['id']}: {row['hint']}")
    if "error" in report:
        error_line(report["error_code"], report["error"])
    elif code == 1:
        error_line("ask_claim_held", "An active ask lease or a potentially running local ask blocks the plan.", report["next"])
    return code


def register_update_parser(subparsers: Subparsers) -> None:
    update_parser = subparsers.add_parser(
        "update", help="Check versions or print an upgrade plan (read-only)",
        usage="%(prog)s [-h] [--check | --plan] [--json]",
        description="Check local versions, the bundled Codex catalog and public release metadata, or print a plan for the selected store. "
                    "With --plan, exit 1 if asks are running, 4 or 5 if the store cannot be read, and 6 for an unsupported store schema.",
    )
    update_mode = update_parser.add_mutually_exclusive_group()
    update_mode.add_argument("--check", dest="update_check", action="store_true", help="Check versions and packaged model defaults")
    update_mode.add_argument("--plan", action="store_true",
                             help=f"Show blockers, upgrade commands and up to {_TEXT_RESUME_LIMIT} recent resume hints "
                                  "(use --json for all hints)")
