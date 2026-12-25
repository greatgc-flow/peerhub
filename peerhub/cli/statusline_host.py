"""Host metrics cache and detached refresher for `peerhub statusline`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO, cast

from peerhub.core.helper_python import helper_python
from peerhub.core.scalars import finite_number

CACHE_FILENAME = "statusline-host.json"
LOCK_FILENAME = "statusline-host.lock"
HOST_STALE_SECONDS = 30.0
HOST_EXPIRE_SECONDS = 3600.0


def host_cache_path(config_home: Path | None = None, *, env: Mapping[str, str] | None = None) -> Path:
    """Return `<config home>/cache/statusline-host.json`."""
    if config_home is not None:
        base = config_home
    else:
        source = os.environ if env is None else env
        configured = source.get("PEERHUB_CONFIG_HOME")
        base = Path(configured) if configured else Path.home() / ".peerhub" / "config"
    return (base / "cache" / CACHE_FILENAME).resolve()


def host_lock_path(cache_path: Path) -> Path:
    return cache_path.with_name(LOCK_FILENAME)


def read_host_cache(cache_path: Path) -> dict[str, Any]:
    """Read the host cache JSON object; return `{}` when missing or invalid."""
    try:
        raw = cache_path.read_bytes()
        loaded = json.loads(raw.decode("utf-8"))
        if isinstance(loaded, dict):
            return cast(dict[str, Any], loaded)
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return {}


def write_host_cache(cache_path: Path, data: Mapping[str, Any]) -> None:
    """Atomically write the host cache JSON file."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(dict(data), ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".statusline-host-", suffix=".tmp", dir=str(cache_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
        os.replace(tmp_path, cache_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def host_due(cache: Mapping[str, Any], now: float) -> tuple[bool, bool]:
    """Return `(cpu_ram_due, gpu_due)` according to monitor watch intervals."""
    from peerhub.extensions.monitor_system import GPU_WATCH_CACHE_SECONDS, GPU_WATCH_RETRY_SECONDS

    cpu_ram_at = finite_number(cache.get("cpu_ram_at"), overflow_is_missing=True)
    cpu_ram_due = cpu_ram_at is None or (now - cpu_ram_at) >= GPU_WATCH_CACHE_SECONDS

    gpu_good_at = finite_number(cache.get("gpu_good_at"), overflow_is_missing=True)
    gpu_attempt_at = finite_number(cache.get("gpu_attempt_at"), overflow_is_missing=True)
    gpu_last_failed = bool(cache.get("gpu_last_failed"))
    if gpu_last_failed and gpu_attempt_at is not None:
        gpu_due = (now - gpu_attempt_at) >= GPU_WATCH_RETRY_SECONDS
    elif gpu_good_at is not None:
        gpu_due = (now - gpu_good_at) >= GPU_WATCH_CACHE_SECONDS
    else:
        gpu_due = True
    return cpu_ram_due, gpu_due


def project_host_for_draw(cache: Mapping[str, Any], now: float) -> dict[str, Any]:
    """Project cached host samples for rendering, applying stale age and 1-hour expiry."""
    out: dict[str, Any] = {}
    cpu_ram_at = finite_number(cache.get("cpu_ram_at"), overflow_is_missing=True)
    if cpu_ram_at is not None:
        age = max(0.0, now - cpu_ram_at)
        if age <= HOST_EXPIRE_SECONDS:
            for key in ("cpu_busy_pct", "ram_free_gb", "ram_total_gb"):
                if key in cache:
                    out[key] = cache[key]
            if age > HOST_STALE_SECONDS:
                out["cpu_ram_age_seconds"] = age

    gpu_good_at = finite_number(cache.get("gpu_good_at"), overflow_is_missing=True)
    if gpu_good_at is not None and isinstance(cache.get("gpus"), list):
        age = max(0.0, now - gpu_good_at)
        if age <= HOST_EXPIRE_SECONDS:
            out["gpus"] = cache["gpus"]
            if age > HOST_STALE_SECONDS:
                out["gpu_age_seconds"] = age
    return out


def _try_nonblocking_lock(file: BinaryIO) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _release_lock(file: BinaryIO) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_UN)
    except OSError:
        pass


def refresh_host_cache(
    cache_path: Path,
    *,
    now_fn: Callable[[], float] = time.time,
    host_fn: Callable[[], dict[str, Any]] | None = None,
    gpu_fn: Callable[[], dict[str, Any]] | None = None,
) -> bool:
    """Acquire non-blocking OS lock, sample only due host metrics, and write cache atomically."""
    if host_fn is None or gpu_fn is None:
        from peerhub.extensions.monitor_system import host_readings, probe_gpus

        host_fn = host_readings if host_fn is None else host_fn
        gpu_fn = probe_gpus if gpu_fn is None else gpu_fn
    lock = host_lock_path(cache_path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+b") as handle:
        if not _try_nonblocking_lock(handle):
            return False
        try:
            cache = read_host_cache(cache_path)
            now = now_fn()
            cpu_due, gpu_due = host_due(cache, now)
            if not (cpu_due or gpu_due):
                return True
            updated = dict(cache)
            if cpu_due:
                try:
                    sample = host_fn()
                    updated["cpu_busy_pct"] = sample.get("cpu_busy_pct")
                    updated["ram_free_gb"] = sample.get("ram_free_gb")
                    updated["ram_total_gb"] = sample.get("ram_total_gb")
                    updated["cpu_ram_at"] = now
                except Exception:
                    pass
            if gpu_due:
                updated["gpu_attempt_at"] = now
                try:
                    gpu_sample = gpu_fn()
                    gpus = gpu_sample.get("gpus")
                    gpu_list = cast(list[Any], gpus) if isinstance(gpus, list) else None
                    ok = gpu_sample.get("gpu_status") in ("ok", "partial") or bool(gpu_list)
                    if ok:
                        updated["gpus"] = list(gpu_list) if gpu_list is not None else []
                        updated["gpu_good_at"] = now
                        updated["gpu_last_failed"] = False
                    else:
                        updated["gpu_last_failed"] = True
                except Exception:
                    updated["gpu_last_failed"] = True
            write_host_cache(cache_path, updated)
            return True
        finally:
            _release_lock(handle)


def spawn_host_refresher(
    cache_path: Path,
    *,
    popen_fn: Callable[..., Any] = subprocess.Popen,
) -> bool:
    """Spawn a detached refresher through `helper_python` and return immediately."""
    try:
        resolved = cache_path.resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        code = (
            "from pathlib import Path; "
            "from peerhub.cli.statusline_host import refresh_host_cache; "
            "import sys; refresh_host_cache(Path(sys.argv[1]))"
        )
        argv = helper_python(code, str(resolved))
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "cwd": str(resolved.parent),
            "close_fds": True,
        }
        if sys.platform == "win32":
            # A hidden console that nvidia-smi inherits; DETACHED_PROCESS would give that child a visible window.
            kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        else:
            kwargs["start_new_session"] = True
        popen_fn(argv, **kwargs)
        return True
    except Exception:
        return False
