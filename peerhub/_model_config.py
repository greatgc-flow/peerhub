"""Shared model configuration paths and per-ask timeout policy."""
from __future__ import annotations

import json
import math
import os
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from enum import Enum
from functools import cache
from importlib import resources
from pathlib import Path
from typing import cast

from peerhub._worktree import main_worktree_from_files
from peerhub.core.load_limits import BUSY_PROBE_TIMEOUT_FACTOR
from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS, TASK_CLASSES

WORKSPACE_PROFILE_CONFIG = Path(".peerhub/config/models.toml")
PACKAGED_MODEL_CONFIG = "model-defaults.toml"
ASK_USAGE_PHASES = ("readiness", "work")
BATCH_TIMEOUT_ENV = "PEERHUB_BATCH_TIMEOUT_POLICY"
BATCH_CHAIN_ENV = "PEERHUB_BATCH_CHAIN_BINDING"
NATIVE_KILL_SECONDS = 10
NATIVE_REAP_SECONDS = 10
NATIVE_EXIT_CONFIRMATION_SECONDS = 0.1
# A strict read-only job: Windows can list just-killed members for a while under load; exit stays unproven past this.
CONTAINED_EXIT_CONFIRMATION_SECONDS = 5
NATIVE_DRAIN_SECONDS = 5
NATIVE_DISPLAY_SECONDS = 0.1
NATIVE_POLL_SECONDS = 0.02
NATIVE_TEARDOWN_SECONDS = math.ceil(NATIVE_KILL_SECONDS + NATIVE_REAP_SECONDS + NATIVE_DRAIN_SECONDS
                                    + NATIVE_DISPLAY_SECONDS + NATIVE_POLL_SECONDS + NATIVE_EXIT_CONFIRMATION_SECONDS)
TRANSPORT_PROBE_SECONDS = 10
BUSY_TRANSPORT_PROBE_SECONDS = TRANSPORT_PROBE_SECONDS * BUSY_PROBE_TIMEOUT_FACTOR
TRANSPORT_LOCK_SECONDS = BUSY_TRANSPORT_PROBE_SECONDS + 2 * BUSY_TRANSPORT_PROBE_SECONDS
COLD_PROVIDER_SETUP_SECONDS = TRANSPORT_LOCK_SECONDS + 3 * (BUSY_TRANSPORT_PROBE_SECONDS + NATIVE_TEARDOWN_SECONDS)
QUOTA_HEAD_START_SECONDS = 1
WORKSPACE_GIT_CALL_SECONDS = 10
WORKSPACE_SNAPSHOT_SECONDS = 3 * WORKSPACE_GIT_CALL_SECONDS
WORKSPACE_BUSY_SNAPSHOT_SECONDS = WORKSPACE_SNAPSHOT_SECONDS * BUSY_PROBE_TIMEOUT_FACTOR  # read-only, busy host
# Read-only baseline worst case (workspace_changes.ReadOnlyWorkspace.baseline_snapshot): at most two attempts once past
# its deadline, each a busy snapshot plus a HEAD ref check with their own deadlines; +1 covers pauses and CPU samples.
WORKSPACE_BASELINE_SECONDS = 2 * (WORKSPACE_BUSY_SNAPSHOT_SECONDS + WORKSPACE_SNAPSHOT_SECONDS) + 1
STORAGE_ADMISSION_SECONDS = 60
ASK_LEASE_MARGIN_SECONDS = (QUOTA_HEAD_START_SECONDS + COLD_PROVIDER_SETUP_SECONDS
                            + WORKSPACE_BASELINE_SECONDS + WORKSPACE_BUSY_SNAPSHOT_SECONDS
                            + NATIVE_TEARDOWN_SECONDS + STORAGE_ADMISSION_SECONDS)
ASK_ADMISSION_SECONDS = 120
WRITABLE_EFFORT_TOTAL_SECONDS = 1800
ASK_CHECKPOINT_SECONDS = 60
BATCH_STARTUP_SECONDS = 30
BATCH_WORKER_MARGIN_SECONDS = ASK_LEASE_MARGIN_SECONDS + ASK_ADMISSION_SECONDS + BATCH_STARTUP_SECONDS


def ask_lease_seconds(total: float, runtime_total: object) -> float:
    try:
        total = max(total, positive_seconds(runtime_total, "runtime timeout"))
    except ValueError:
        pass  # custom targets need not expose a runtime deadline
    return total + ASK_LEASE_MARGIN_SECONDS


def batch_worker_seconds(total: float, grace: float) -> float:
    return total + max(grace, BATCH_WORKER_MARGIN_SECONDS)


def without_batch_timeout(env: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in env.items() if name.upper() not in (BATCH_TIMEOUT_ENV, BATCH_CHAIN_ENV)}


def config_home() -> Path:
    return Path(os.environ.get("PEERHUB_CONFIG_HOME") or Path.home() / ".peerhub" / "config")


def _workspace_config_roots(workspace: Path) -> Iterator[Path]:
    yield workspace
    yield from workspace.parents
    main = main_worktree_from_files(workspace)
    if main is not None and main != workspace and main not in workspace.parents:
        yield main
        yield from main.parents


def profile_config_paths(workspace: str | Path | None) -> list[tuple[str, Path]]:
    """Return the global and nearest workspace paths, with a local path on a miss."""
    paths = [("global", config_home() / "models.toml")]
    if workspace is not None:
        base = Path(workspace).resolve()
        candidates = (root / WORKSPACE_PROFILE_CONFIG for root in _workspace_config_roots(base))
        paths.append(("workspace", next((path for path in candidates if path.is_file()), base / WORKSPACE_PROFILE_CONFIG)))
    return paths


class Unset(Enum):
    VALUE = "unset"


UNSET = Unset.VALUE
TotalInput = float | Unset
SilenceInput = float | None | Unset


@dataclass(frozen=True)
class TimeoutSource:
    layer: str
    key: str
    file: str | None = None


@dataclass(frozen=True)
class AskTimeouts:
    task_class: str
    total_seconds: float
    silence_seconds: float | None
    sources: dict[str, TimeoutSource]


BATCH_TIMEOUT_PAYLOAD_LIMIT = 12_000


def batch_timeout_scope(batch: str | None, task: str | None, db: str, stream: str | None,
                        request: str | None, peer: str, workspace: str | Path | None) -> dict[str, str | None]:
    return {"batch": batch, "task": task, "store": os.path.normcase(str(Path(db).resolve())),
            "stream": stream, "request": request, "peer": peer,
            "workspace": os.path.normcase(str(Path(workspace or Path.cwd()).resolve()))}


def encode_batch_timeouts(scope: dict[str, str | None], policy: AskTimeouts) -> str:
    payload = json.dumps({"version": 1, "scope": scope, "policy": asdict(policy)}, separators=(",", ":"), allow_nan=False)
    if len(payload) > BATCH_TIMEOUT_PAYLOAD_LIMIT:
        raise ValueError("batch timeout policy payload exceeds its size limit")
    return payload


def pop_batch_timeouts() -> str | None:
    values = [os.environ.pop(name) for name in list(os.environ) if name.upper() == BATCH_TIMEOUT_ENV]
    return values[0] if len(values) == 1 else "" if values else None


def pop_chain_binding() -> str | None:
    values = [os.environ.pop(name) for name in list(os.environ) if name.upper() == BATCH_CHAIN_ENV]
    return values[0] if len(values) == 1 else "" if values else None


def decode_batch_timeouts(payload: str, scope: dict[str, str | None], task_class: str | None) -> AskTimeouts:
    if len(payload) > BATCH_TIMEOUT_PAYLOAD_LIMIT or any(value is None or value == "" for value in scope.values()):
        raise ValueError("invalid batch timeout policy scope or size")
    try:
        data = _table(json.loads(payload), "batch timeout policy")
        if set(data) != {"version", "scope", "policy"} or type(data["version"]) is not int or data["version"] != 1:
            raise ValueError("invalid batch timeout policy version")
        if data["scope"] != scope:
            raise ValueError("batch timeout policy scope mismatch")
        row = _table(data["policy"], "batch timeout policy")
        selected = task_class or "other"
        if row["task_class"] != selected or selected not in TASK_CLASSES:
            raise ValueError("batch timeout policy class mismatch")
        total = positive_seconds(row["total_seconds"], "total_seconds")
        silence = row["silence_seconds"]
        sources = read_timeout_sources(row["sources"])
        return AskTimeouts(selected, total, None if silence is None else positive_seconds(silence, "silence_seconds"), sources)
    except (KeyError, ValueError, RecursionError) as exc:
        raise ValueError(f"invalid batch timeout policy: {exc}") from exc


def read_timeout_sources(value: object) -> dict[str, TimeoutSource]:
    rows = _table(value, "timeout sources")
    if set(rows) != {"total_seconds", "silence_seconds"}:
        raise ValueError("missing timeout sources")
    sources: dict[str, TimeoutSource] = {}
    for name, row in rows.items():
        source = _table(row, "timeout source")
        layer, key, file = source.get("layer"), source.get("key"), source.get("file")
        if (not isinstance(layer, str) or layer not in {"packaged", "global", "workspace", "argument", "runtime", "unknown"}
                or not isinstance(key, str) or not key or (file is not None and not isinstance(file, str))):
            raise ValueError("invalid timeout source")
        sources[name] = TimeoutSource(layer, key, file)
    return sources


def positive_seconds(value: object, key: str) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value) and value > 0:
                return float(value)
        except OverflowError:
            pass
    raise ValueError(f"{key} must be a finite positive number")


def silence_seconds(value: object, key: str) -> float | None:
    """Read a serialized duration, where only the string `off` disables it."""
    return None if value == "off" else positive_seconds(value, key)


def _table(value: object, key: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be a table")
    return cast(dict[str, object], value)


def validate_timeout_table(value: object) -> dict[str, dict[str, float | None]]:
    """Validate all classes and adapter keys, flattening each class to field keys."""
    section = "ask_timeouts"
    result: dict[str, dict[str, float | None]] = {}
    for task_class, entry in _table(value, section).items():
        key = f"{section}.{task_class}"
        if task_class not in TASK_CLASSES:
            raise ValueError(f"{key} is an unknown task class")
        settings: dict[str, float | None] = {}
        for name, field in _table(entry, key).items():
            field_key = f"{key}.{name}"
            if name == "total_seconds":
                settings[name] = positive_seconds(field, field_key)
            elif name == "silence_seconds":
                settings[name] = silence_seconds(field, field_key)
            elif name == "silence_by_adapter":
                for kind, seconds in _table(field, field_key).items():
                    if kind not in BUILTIN_PEER_KINDS:
                        raise ValueError(f"{field_key}.{kind} is an unknown adapter kind")
                    settings[f"{name}.{kind}"] = silence_seconds(seconds, f"{field_key}.{kind}")
            else:
                raise ValueError(f"{field_key} is an unknown key")
        result[task_class] = settings
    return result


def _read_timeout_table(path: Path) -> object:
    with path.open("rb") as handle:
        return tomllib.load(handle).get("ask_timeouts", {})


@cache
def _packaged_timeouts() -> dict[str, dict[str, float | None]]:
    packaged = resources.files("peerhub.config_data").joinpath(PACKAGED_MODEL_CONFIG)
    with packaged.open("rb") as handle:
        return validate_timeout_table(tomllib.load(handle)["ask_timeouts"])


def resolve_ask_timeouts(task_class: str | None, adapter_kind: str | None, workspace: str | Path | None, *,
                         total: TotalInput = UNSET, silence: SilenceInput = UNSET,
                         packaged_only: bool = False, writable: bool = False, profile: str | None = None) -> AskTimeouts:
    selected = "other" if task_class is None else task_class
    if selected not in TASK_CLASSES:
        raise ValueError(f"unknown task class {selected!r}; use one of {', '.join(TASK_CLASSES)}")
    layers = [("packaged", PACKAGED_MODEL_CONFIG, _packaged_timeouts())]
    if not packaged_only:
        for layer, path in profile_config_paths(workspace):
            try:
                table = validate_timeout_table(_read_timeout_table(path))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (ValueError, OSError) as exc:
                raise ValueError(f"{path}: cannot read ask_timeouts: {exc}") from exc
            layers.append((layer, str(path), table))

    values: dict[str, float | None] = {}
    sources: dict[str, TimeoutSource] = {}
    adapter_key = f"silence_by_adapter.{adapter_kind}"
    for layer, file, table in layers:
        fields = table.get(selected, {})
        for name in ("total_seconds", "silence_seconds"):
            key = adapter_key if name == "silence_seconds" and adapter_key in fields else name
            if key in fields:
                values[name] = fields[key]
                sources[name] = TimeoutSource(layer, f"ask_timeouts.{selected}.{key}", file)
    if (writable and profile in ("effort", f"{adapter_kind}.effort") and sources["total_seconds"].layer == "packaged"
            and positive_seconds(values["total_seconds"], "total_seconds") < WRITABLE_EFFORT_TOTAL_SECONDS):
        values["total_seconds"] = WRITABLE_EFFORT_TOTAL_SECONDS
        sources["total_seconds"] = TimeoutSource("packaged", "WRITABLE_EFFORT_TOTAL_SECONDS", "_model_config.py")
    if total is not UNSET:
        values["total_seconds"] = positive_seconds(total, "timeout_s")
        sources["total_seconds"] = TimeoutSource("argument", "timeout_s")
    if silence is not UNSET:
        values["silence_seconds"] = None if silence is None else positive_seconds(silence, "silence_timeout_s")
        sources["silence_seconds"] = TimeoutSource("argument", "silence_timeout_s")
    return AskTimeouts(selected, positive_seconds(values["total_seconds"], "total_seconds"),
                       values["silence_seconds"], sources)


def packaged_total_seconds(task_class: str = "other") -> float:
    return positive_seconds(_packaged_timeouts()[task_class]["total_seconds"], "total_seconds")


def timeout_policy_payload(policy: AskTimeouts, mode: object, *, runtime: object = None) -> dict[str, object]:
    total, silence = policy.total_seconds, policy.silence_seconds
    sources = dict(policy.sources)
    if runtime is not None:
        reported_total: object = getattr(runtime, "timeout_s", UNSET)
        reported_silence: object = getattr(runtime, "silence_timeout_s", UNSET)
        if reported_total is not UNSET:
            try:
                total = positive_seconds(reported_total, "runtime timeout_s")
                sources["total_seconds"] = TimeoutSource("runtime", "timeout_s")
            except ValueError:
                pass
        sources["silence_seconds"] = TimeoutSource("unknown", "silence_timeout_s")
        silence = None
        if reported_silence is not UNSET:
            try:
                silence = None if reported_silence is None else positive_seconds(reported_silence, "runtime silence_timeout_s")
                sources["silence_seconds"] = TimeoutSource("runtime", "silence_timeout_s")
            except ValueError:
                pass
    if silence is None:
        effective_mode = "unknown" if sources["silence_seconds"].layer == "unknown" else "off"
    else:
        effective_mode = mode if mode in ("pipe_activity", "socket_operation") else "unknown"
    payload: dict[str, object] = {"class": policy.task_class, "total_seconds": total, "silence_seconds": silence,
                                  "silence_mode": effective_mode, "sources": {k: asdict(v) for k, v in sources.items()}}
    if mode == "socket_operation":
        payload["socket_timeout_seconds"] = min(total, silence) if silence is not None else total
    return payload


def read_timeout_policy(value: object) -> dict[str, object]:
    try:
        row = _table(value, "timeout policy")
        if row["class"] not in TASK_CLASSES or row["silence_mode"] not in ("off", "unknown", "pipe_activity", "socket_operation"):
            raise ValueError("invalid timeout policy")
        positive_seconds(row["total_seconds"], "total_seconds")
        if row["silence_seconds"] is not None:
            positive_seconds(row["silence_seconds"], "silence_seconds")
        if "socket_timeout_seconds" in row:
            positive_seconds(row["socket_timeout_seconds"], "socket_timeout_seconds")
        sources = read_timeout_sources(row["sources"])
        return {**{k: row[k] for k in ("class", "total_seconds", "silence_seconds", "silence_mode", "socket_timeout_seconds") if k in row},
                "sources": {k: asdict(v) for k, v in sources.items()}}
    except (ValueError, KeyError):
        return {"class": None, "total_seconds": None, "silence_seconds": None, "silence_mode": "unknown", "sources": {}}


def format_timeout_policy(value: object) -> str:
    row = read_timeout_policy(value)
    sources = cast(dict[str, dict[str, str]], row["sources"])
    if not sources:
        return "Timeout policy: unknown"
    total, silence, mode = row["total_seconds"], row["silence_seconds"], row["silence_mode"]
    total_text = f"{positive_seconds(total, 'total_seconds'):g}s"
    silence_text = (f"{positive_seconds(silence, 'silence_seconds'):g}s" if silence is not None
                    else "off" if mode == "off" else "unknown")
    return (f"Timeout policy: {row['class']}, total {total_text} ({sources['total_seconds']['layer']}), "
            f"silence {silence_text} ({mode}, {sources['silence_seconds']['layer']})")


def format_timeout_event(receipt: Mapping[str, object]) -> str | None:
    value = receipt.get("timeout_event")
    blocker = receipt.get("blocked_by")
    if value is None and isinstance(blocker, Mapping):
        value = cast(Mapping[str, object], blocker).get("timeout_event")
    if not isinstance(value, Mapping):
        return None
    event = cast(Mapping[str, object], value)
    kind = event.get("kind")
    try:
        limit = f"{positive_seconds(event.get('limit_seconds'), 'limit_seconds'):g}s"
    except ValueError:
        limit = "unknown"
    confirmed = event.get("termination_confirmed")
    confirmation = "yes" if confirmed is True else "no" if confirmed is False else "unknown"
    return f"Timeout event: {kind or 'unknown'}, limit {limit}, termination confirmed {confirmation}"
