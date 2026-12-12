"""Startup instruction-file evidence. Only exact reports can establish loaded paths."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import time
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from threading import Thread
from typing import Literal, TypedDict, cast

from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.store import StoreReplacedError
from peerhub.core.text import clean_text
from peerhub.extensions import instruction_evidence as cache
from peerhub.extensions.adapters import SPECS, launch_environment, resolve_binary
from peerhub.extensions.adapters.cc_instructions import CC_METHOD, read_capture
from peerhub.extensions.adapters.common import (
    cached_cli_version,
    executable_fingerprint,
    read_cached_cli_version,
    run_version_probe,
)
from peerhub.extensions.adapters.profiles import enabled_launch_options
from peerhub.extensions.adapters.registry import AG_SPEC, CC_SPEC, CX_SPEC
from peerhub.extensions.instruction_evidence import normalized
from peerhub.extensions.quota_probes.common import finish_probe, real_command, spawn_probe

CX_METHOD = "app-server thread/start"
CX_TIMEOUT_SECONDS = 5.0
_RPC_MAX_BYTES = 1024 * 1024
AG_METHOD = "documented discovery"
AG_OBSERVED_METHOD = "sentinel echo"

Confidence = Literal["exact", "unknown", "unverified"]
Coverage = Literal["complete", "partial", "unknown"]


@dataclass(frozen=True)
class Source:
    path: Path
    memory_type: str | None = None
    load_reason: str | None = None
    parent_file_path: Path | None = None
    trigger_file_path: Path | None = None
    globs: tuple[str, ...] = ()
    method: str | None = None
    level: str | None = None


@dataclass(frozen=True)
class Evidence:
    peer: str
    method: str
    confidence: Confidence
    coverage: Coverage
    collected_at: float | None = None
    files: tuple[Source, ...] = ()
    later_files: tuple[Source, ...] = ()
    reason: str | None = None
    unclassified_files: tuple[Source, ...] = ()


class FileRow(TypedDict):
    path: str
    display_path: str
    level: str
    memory_type: str | None
    load_reason: str | None
    parent_file_path: str | None
    trigger_file_path: str | None
    display_parent_file_path: str | None
    display_trigger_file_path: str | None
    globs: tuple[str, ...]
    method: str | None


class PeerRow(TypedDict):
    peer: str
    method: str
    confidence: Confidence
    coverage: Coverage
    collected_at: str | None
    files: list[FileRow]
    later_files: list[FileRow]
    unclassified_files: list[FileRow]
    reason: str | None


class Comparison(TypedDict):
    result: Literal["yes", "no", "unknown"]
    present_peer: str | None
    absent_peer: str | None
    path: str | None
    detail: str


class Report(TypedDict):
    cwd: str
    display_cwd: str
    worktree: str
    scope: Literal["startup"]
    peers: list[PeerRow]
    comparison: Comparison


def _short(path: Path, root: Path, home: Path) -> str:
    if path.is_relative_to(root):
        relative = path.relative_to(root)
        return "<repo>" if relative == Path(".") else f"<repo>/{relative.as_posix()}"
    if path.parent in root.parents:
        depth = list(root.parents).index(path.parent) + 1
        return "<repo>/" + "../" * depth + path.name
    if path.is_relative_to(home):
        return "~/" + path.relative_to(home).as_posix()
    return str(path)


def _level(source: Source, path: Path, cwd: Path, root: Path, home: Path) -> str:
    if source.level is not None:
        return source.level
    folder = path.parent
    memory_type = (source.memory_type or "").casefold()
    if memory_type == "plugin":
        return "plugin"
    if memory_type == "user":
        return "user"
    if folder == root:
        return "repo"
    if folder == cwd:
        return "cwd"
    if folder in cwd.parents and folder.is_relative_to(root):
        return "nested"
    if path.is_relative_to(home) and any(part.lower() in {".codex", ".claude", ".gemini"}
                                         for part in path.relative_to(home).parts[:-1]):
        return "user"
    return "ancestor" if folder in root.parents else "other"


def _file_row(source: Source, cwd: Path, root: Path, home: Path) -> FileRow:
    path = normalized(source.path)
    return FileRow(path=str(path), display_path=_short(path, root, home), level=_level(source, path, cwd, root, home),
                   memory_type=source.memory_type, load_reason=source.load_reason,
                   parent_file_path=str(source.parent_file_path) if source.parent_file_path is not None else None,
                   trigger_file_path=str(source.trigger_file_path) if source.trigger_file_path is not None else None,
                   display_parent_file_path=_short(source.parent_file_path, root, home) if source.parent_file_path else None,
                   display_trigger_file_path=_short(source.trigger_file_path, root, home) if source.trigger_file_path else None,
                   globs=source.globs, method=source.method)


def _compare(observations: tuple[Evidence, ...], root: Path, home: Path) -> Comparison:
    exact = [row for row in observations if row.confidence == "exact"]
    complete = [row for row in exact if row.coverage == "complete"]
    paths = {row.peer: dict.fromkeys(normalized(source.path) for source in row.files) for row in exact}
    gaps = [
        f"{row.peer} {row.confidence if row.confidence != 'exact' else row.coverage}"
        for row in observations if row not in complete
    ]
    for present in exact:
        for absent in complete:
            for path in paths[present.peer]:
                if path not in paths[absent.peer]:
                    detail = f"{present.peer} loaded {_short(path, root, home)}; {absent.peer} did not"
                    return Comparison(result="yes", present_peer=present.peer, absent_peer=absent.peer, path=str(path),
                                      detail=". ".join([detail, *gaps]))
    if not gaps and {row.peer for row in complete} == SPECS.keys():
        return Comparison(result="no", present_peer=None, absent_peer=None, path=None, detail="startup paths agree")
    if len(complete) >= 2:
        gaps.insert(0, " and ".join(row.peer for row in complete) + " agree")
    elif len(paths) == 2:
        first, second = paths
        if paths[first].keys() == paths[second].keys():
            gaps.insert(0, f"{first} and {second} reported the same paths")
    return Comparison(result="unknown", present_peer=None, absent_peer=None, path=None,
                      detail="; ".join(gaps) or "no startup evidence")


def instruction_report(cwd: Path, root: Path, home: Path, observations: tuple[Evidence, ...]) -> Report:
    cwd, root, home = map(normalized, (cwd, root, home))
    peers = [
        PeerRow(peer=row.peer, method=row.method, confidence=row.confidence, coverage=row.coverage,
                collected_at=(datetime.fromtimestamp(row.collected_at, timezone.utc).isoformat(timespec="seconds")
                              .replace("+00:00", "Z") if row.collected_at is not None else None),
                files=[_file_row(source, cwd, root, home) for source in row.files],
                later_files=[_file_row(source, cwd, root, home) for source in row.later_files],
                unclassified_files=[_file_row(source, cwd, root, home) for source in row.unclassified_files], reason=row.reason)
        for row in observations
    ]
    return Report(cwd=str(cwd), display_cwd=_short(cwd, root, home), worktree=str(root), scope="startup", peers=peers,
                  comparison=_compare(observations, root, home))


def format_instructions(report: Report) -> str:
    lines = [f"Instruction files   cwd={clean_text(report['cwd'])}   scope=startup"]
    for peer in report["peers"]:
        collected_at = peer["collected_at"]
        candidate_scan = peer["method"] in (AG_METHOD, AG_OBSERVED_METHOD)
        timing = ("scanned " if candidate_scan else "observed ") + collected_at if collected_at else None
        lines.append("  ".join(filter(None, (
            peer["peer"], peer["method"], peer["confidence"], f"coverage={peer['coverage']}", timing,
        ))))
        if peer["reason"]:
            lines.append(f"    {peer['reason']}")
        if peer["confidence"] == "exact" and not peer["files"]:
            lines.append("    no startup files reported")
        for heading, files in (("candidates" if candidate_scan else "", peer["files"]),
                               ("later loads", peer["later_files"]),
                               ("ambiguous phase", peer["unclassified_files"])):
            if heading and files:
                lines.append(f"    {heading}")
            for source in files:
                details = [source["display_path"], source["load_reason"], source["memory_type"], source["method"]]
                if source["display_parent_file_path"]:
                    details.append(f"parent={source['display_parent_file_path']}")
                if source["display_trigger_file_path"]:
                    details.append(f"trigger={source['display_trigger_file_path']}")
                if source["globs"]:
                    details.append("globs=" + ", ".join(source["globs"]))
                lines.append(f"    {source['level']:<8} " + "  ".join(filter(None, details)))
    comparison = report["comparison"]
    lines.append(f"Differs across peers: {comparison['result']} - {comparison['detail']}")
    return "\n".join(("    " if line.startswith("    ") else "") + clean_text(line) for line in lines)


class _RpcError(ValueError):
    pass


def _spawn_cx(command: list[str], cwd: Path, env: Mapping[str, str]) -> subprocess.Popen[str]:
    return spawn_probe(None, [*command, "app-server"], cwd=str(cwd), env=env, stdin=subprocess.PIPE,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                       text=True, encoding="utf-8", errors="strict")


def _finish_cx(proc: subprocess.Popen[str]) -> None:
    finish_probe(proc, None)
    with suppress(OSError, subprocess.TimeoutExpired):
        proc.wait(timeout=0.25)


def _instruction_paths(raw: object) -> tuple[Path, ...] | None:
    if not isinstance(raw, list):
        return None
    paths: list[Path] = []
    for value in cast(list[object], raw):
        path = cache.absolute_path(value)
        if path is None:
            return None
        paths.append(path)
    return tuple(paths)


def _cx_handshake(proc: subprocess.Popen[str], cwd: Path) -> tuple[Path, ...]:
    stdin, stdout = proc.stdin, proc.stdout
    if stdin is None or stdout is None:
        raise _RpcError("app-server pipes unavailable")
    remaining = _RPC_MAX_BYTES

    def send(method: str, **fields: object) -> None:
        stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, **fields}) + "\n")
        stdin.flush()

    def receive(method: str, request_id: int) -> dict[str, object]:
        nonlocal remaining
        while remaining > 0:
            line = stdout.readline(remaining + 1)
            if not line:
                raise _RpcError(f"app-server ended before {method} reply")
            remaining -= len(line.encode("utf-8"))
            if remaining < 0:
                break
            raw: object = json.loads(line)
            if not isinstance(raw, dict):
                raise _RpcError("malformed app-server reply")
            reply = cast(dict[str, object], raw)
            if type(reply.get("id")) is not int or reply["id"] != request_id or "method" in reply:
                continue
            if "error" in reply:
                raise _RpcError(f"{method} RPC error")
            result = reply.get("result")
            if not isinstance(result, dict):
                raise _RpcError(f"malformed {method} result")
            return cast(dict[str, object], result)
        raise _RpcError("app-server output limit exceeded")

    # #978: discovery only creates an ephemeral thread to read instructionSources. It never sends turn/start or a
    # command request, so no model turn runs and execpolicy `.rules` (which gate command execution) cannot act here;
    # app-server rejects `--ignore-rules`, and it is not needed. A test pins this request set.
    send("initialize", id=1, params={"clientInfo": {"name": "peerhub", "version": "1"}})
    receive("initialize", 1)
    send("initialized")
    send("thread/start", id=2, params={"cwd": str(cwd), "ephemeral": True})
    result = receive("thread/start", 2)
    if "instructionSources" not in result:
        raise _RpcError("omitted instructionSources")
    paths = _instruction_paths(result["instructionSources"])
    if paths is None:
        raise _RpcError("instructionSources must be an array of absolute paths")
    return paths


def collect_cx(command: list[str], cwd: Path, env: Mapping[str, str], *, clock: Callable[[], float] = time.time,
               timeout: float = CX_TIMEOUT_SECONDS) -> Evidence:
    proc = None
    worker = None
    try:
        proc = _spawn_cx(command, cwd, env)
        result: Future[tuple[Path, ...]] = Future()

        def exchange(child: subprocess.Popen[str]) -> None:
            try:
                result.set_result(_cx_handshake(child, cwd))
            except (ValueError, OSError, RecursionError) as exc:
                result.set_exception(exc)

        worker = Thread(target=exchange, args=(proc,), name="peerhub-instruction-rpc", daemon=True)
        worker.start()
        paths = result.result(timeout=timeout)
        return Evidence("cx", CX_METHOD, "exact", "complete", clock(), tuple(Source(path) for path in paths))
    except TimeoutError:
        reason = "app-server timed out"
    except _RpcError as exc:
        reason = str(exc)
    except (OSError, ValueError, RuntimeError):
        reason = "app-server launch or protocol I/O failed"
    finally:
        if proc is not None:
            _finish_cx(proc)
            if worker is not None and worker.ident is not None:
                worker.join(timeout=0.25)
                if not worker.is_alive():
                    for stream in (proc.stdin, proc.stdout):
                        if stream is not None:
                            with suppress(OSError):
                                stream.close()
    return Evidence("cx", CX_METHOD, "unknown", "unknown", clock(), reason=reason)


def cached_cx(command: list[str], settings: list[str], cwd: Path, root: Path, home: Path, env: Mapping[str, str],
              *, clock: Callable[[], float] = time.time) -> Evidence:
    config = normalized(Path(env.get("CODEX_HOME") or home / ".codex"))
    identity = executable_fingerprint(command, env)
    launch = [*command, *settings]
    if identity is None:
        return collect_cx(launch, cwd, env, clock=clock)
    location = cache.cache_path("cx", identity, cwd, root, home, config, env, settings, discovery_prefixes=("CODEX_",))
    rules = ("AGENTS.override.md", "AGENTS.md")
    watched = [config / name for name in (*rules, "config.toml", "auth.json")]
    watched.extend(folder / name for folder in (cwd, *cwd.parents)
                   for name in (*rules, ".codex/config.toml", ".git"))
    stamp, data, _ = cache.load(location, watched, clock())
    paths = _instruction_paths(data)
    if stamp is not None and paths is not None:
        row = Evidence("cx", CX_METHOD, "exact", "complete", stamp, tuple(Source(path) for path in paths))
        return _cx_user_level(row, config)
    before = cache.signature(watched)
    row = collect_cx(launch, cwd, env, clock=clock)
    after = cache.signature(watched)
    if row.confidence == "exact" and before is not None and after != before:
        return _cx_user_level(replace(row, coverage="partial", reason="rules changed during collection"), config)
    if row.confidence == "exact" and row.collected_at is not None and before is not None:
        paths = tuple(source.path for source in row.files)
        cache.save(location, watched, paths, row.collected_at, list(map(str, paths)))
    return _cx_user_level(row, config)


def _cx_user_level(row: Evidence, config: Path) -> Evidence:
    return replace(row, files=tuple(replace(source, level="user") if source.path.is_relative_to(config) else source
                                    for source in row.files))


@dataclass(frozen=True)
class SdkMemory:
    """An existing SDK session's startup snapshot, paired by session and collection time."""
    session: str
    phase: str
    collected_at: float
    files: tuple[Source, ...]


def _hook_source(event: object) -> Source | None:
    if not isinstance(event, dict):
        return None
    row = cast(dict[str, object], event)
    path = cache.absolute_path(row.get("file_path"))
    reason, memory = row.get("load_reason"), row.get("memory_type")
    if path is None or not isinstance(reason, str) or not isinstance(memory, str):
        return None
    globs = row.get("globs")
    return Source(path, memory, reason, cache.absolute_path(row.get("parent_file_path")),
                  cache.absolute_path(row.get("trigger_file_path")),
                  tuple(value for value in cast(list[object], globs) if isinstance(value, str))
                  if isinstance(globs, list) else ())


def _claude_phases(sources: list[Source]) -> dict[int, Literal["startup", "later"]]:
    occurrences: dict[Path, list[int]] = {}
    for index, source in enumerate(sources):
        occurrences.setdefault(source.path, []).append(index)
    phases: dict[int, Literal["startup", "later"]] = {}
    imports: dict[int, list[int]] = {}
    for index, source in enumerate(sources):
        if source.load_reason == "session_start":
            phases[index] = "startup"
        elif source.load_reason in ("nested_traversal", "path_glob_match", "compact"):
            phases[index] = "later"
        elif source.load_reason == "include" and source.parent_file_path is not None:
            parents = occurrences.get(source.parent_file_path, [])
            prior = bisect_left(parents, index)
            if prior:
                imports.setdefault(parents[prior - 1], []).append(index)
            elif len(parents) == 1 and parents[0] != index:
                imports.setdefault(parents[0], []).append(index)
    pending = deque(phases)
    while pending:
        parent = pending.popleft()
        for child in imports.get(parent, ()):
            phases[child] = phases[parent]
            pending.append(child)
    return phases


def claude_evidence(events: object, stamp: float | None, *, session: str | None = None,
                    sdk: SdkMemory | None = None) -> Evidence:
    raw = cast(list[object], events) if isinstance(events, list) else []
    sources = [source for event in raw if (source := _hook_source(event)) is not None]
    phases = _claude_phases(sources)
    startup = [source for index, source in enumerate(sources) if phases.get(index) == "startup"]
    later = tuple(source for index, source in enumerate(sources) if phases.get(index) == "later")
    ambiguous = tuple(source for index, source in enumerate(sources) if index not in phases)

    sdk_method = "Agent SDK getContextUsage"
    method = CC_METHOD
    if (sdk is not None and session and sdk.session == session and sdk.phase == "startup"
            and (stamp is None or abs(stamp - sdk.collected_at) < cache.TTL_SECONDS)):
        matching = {normalized(source.path): source for source in sdk.files if source.path.is_absolute()}
        extra = matching.keys() - {source.path for source in startup}
        if extra and not startup:
            method = sdk_method
            stamp = sdk.collected_at
        startup.extend(Source(path, source.memory_type, method=sdk_method)
                       for path, source in matching.items() if path in extra)
    if not startup:
        reason = "no InstructionsLoaded startup events"
        if ambiguous:
            reason += "; ambiguous import phase"
        return Evidence("cc", method, "unknown", "unknown", stamp, later_files=later, reason=reason,
                        unclassified_files=ambiguous)
    reason = "direct AGENTS.md loads may be absent from hook evidence" if method == CC_METHOD else "SDK startup paths"
    if ambiguous:
        reason += "; ambiguous import phase"
    return Evidence("cc", method, "exact", "partial", stamp, tuple(startup), later, reason, ambiguous)


def _collect_cc_evidence(cwd: Path, env: Mapping[str, str]) -> Evidence:
    try:
        command = resolve_binary(CC_SPEC)
        if not command:
            return Evidence("cc", CC_METHOD, "unknown", "unknown", reason="Claude CLI not found")
        options = CC_SPEC.applicable_options(enabled_launch_options(CC_SPEC.kind, cwd), writable=False, task_class=None)
        child_env = launch_environment(CC_SPEC, env, model_turn=True, options=options)
        stamp, events, reason = read_capture(command, cwd, child_env, options)
        if reason:
            return Evidence("cc", CC_METHOD, "unknown", "unknown", stamp, reason=reason)
        evidence = claude_evidence(events, stamp)
        if "setting_sources" in options and evidence.confidence == "unknown":
            return Evidence("cc", CC_METHOD, "unknown", "unknown", stamp, later_files=evidence.later_files,
                            reason="no startup hook evidence under --setting-sources project,local",
                            unclassified_files=evidence.unclassified_files)
        return evidence
    except (OSError, ValueError, RuntimeError):
        return Evidence("cc", CC_METHOD, "unknown", "unknown", reason="could not read Claude hook evidence")


def _path_kind(path: Path) -> Literal["file", "directory"] | None:
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "directory"
    return None


@dataclass(frozen=True)
class AgEvidence:
    version: str
    method: str
    confidence: Confidence
    observed_at: str | None = None
    global_line_match: bool | Literal["unobservable"] = "unobservable"


def load_ag_evidence(version: str | None, evidence_dir: Path | None = None) -> AgEvidence | None:
    if not version:
        return None
    directory = evidence_dir if evidence_dir is not None else files("peerhub.extensions") / "instruction_probes"
    path = directory / f"ag-{version}.json"
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, object], raw)
    method = data.get("method")
    confidence = data.get("confidence")
    if not isinstance(method, str) or confidence not in ("exact", "unknown", "unverified"):
        return None
    global_match = data.get("global_line_match")
    observed_at = data.get("observed_at")
    return AgEvidence(
        version=version,
        method=method,
        confidence=confidence,
        observed_at=observed_at if isinstance(observed_at, str) else None,
        global_line_match=global_match if isinstance(global_match, bool) else "unobservable",
    )


def _ag_version(cwd: Path, env: Mapping[str, str]) -> str | None:
    try:
        command = resolve_binary(AG_SPEC)
        if not command:
            return None
        cached = read_cached_cli_version(command, env)
        if cached is not None:
            return cached.version
        if not cwd.is_dir():
            return None
        probed = cached_cli_version(
            command, env,
            lambda: run_version_probe(command, env=launch_environment(AG_SPEC, env), cwd=str(cwd),
                                      timeout_s=5.0, max_bytes=4096),
            wait_s=1.0,
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None
    return probed.version


def collect_ag(cwd: Path, root: Path, home: Path, installed_version: str | None = None, *,
               clock: Callable[[], float] = time.time, evidence_dir: Path | None = None) -> Evidence:
    evidence = load_ag_evidence(installed_version, evidence_dir)
    files: dict[Path, Source] = {}
    inaccessible: dict[Path, None] = {}
    checked = False

    def kind(path: Path) -> str | None:
        nonlocal checked
        try:
            result = _path_kind(path)
            checked = True
            return result
        except OSError:
            inaccessible[path] = None
            return None

    def children(path: Path) -> list[Path]:
        if kind(path) != "directory":
            return []
        try:
            return sorted(path.iterdir())
        except OSError:
            inaccessible[path] = None
            return []

    def candidate(path: Path, level: str) -> None:
        if kind(path) == "file":
            files.setdefault(path, Source(path, level=level))

    def rules(directory: Path, level: str) -> None:
        for path in children(directory):
            suffix = os.path.normcase(path.suffix)
            if suffix == ".md":
                candidate(path, level)

    def standalone(directory: Path, level: str) -> None:
        for name in ("AGENTS.md", "GEMINI.md"):
            candidate(directory / name, level)

    if evidence is not None:
        for folder in reversed((cwd, *(parent for parent in cwd.parents if parent.is_relative_to(root)))):
            level = "repo" if folder == root else "cwd" if folder == cwd else "nested"
            standalone(folder, level)
        if evidence.global_line_match is True:
            candidate(home / ".gemini" / "GEMINI.md", "user")
        confidence: Confidence = evidence.confidence if checked else "unknown"
        coverage: Coverage = "unknown" if not checked else "partial" if inaccessible else "complete"
        reason = f"fixture probe: {evidence.method} on agy {evidence.version}"
        if evidence.observed_at:
            reason += f" ({evidence.observed_at})"
        if not checked:
            reason += "; instruction scan unavailable"
        elif inaccessible:
            reason += "; inaccessible candidate scopes: " + ", ".join(_short(path, root, home) for path in inaccessible)
        elif not files:
            reason += "; no candidates found"
        return Evidence("ag", evidence.method, confidence, coverage, clock(), tuple(files.values()), reason=reason)

    for folder in reversed((cwd, *(parent for parent in cwd.parents if parent.is_relative_to(root)))):
        level = "repo" if folder == root else "cwd" if folder == cwd else "nested"
        standalone(folder, level)
        rules(folder / ".agents" / "rules", level)
    global_home = home / ".gemini"
    config = global_home / "config"
    standalone(global_home, "user")
    standalone(config, "user")
    rules(config / "rules", "user")
    for plugin in children(config / "plugins"):
        if kind(plugin) == "directory":
            rules(plugin / "rules", "plugin")
    if not checked:
        return Evidence("ag", AG_METHOD, "unknown", "unknown", clock(),
                        reason="unverified (no CLI method); candidate scan unavailable")
    reason = "unverified (no CLI method)"
    if inaccessible:
        reason += "; inaccessible candidate scopes: " + ", ".join(_short(path, root, home) for path in inaccessible)
    elif not files:
        reason += "; no candidates found"
    return Evidence("ag", AG_METHOD, "unverified", "partial" if inaccessible else "complete",
                    clock(), tuple(files.values()), reason=reason)


class _AccountUnavailable(ValueError):
    pass


def _account_environment(peer: str, selected: str | None, db: str, cwd: Path) -> Mapping[str, str]:
    if selected is None:
        return os.environ
    try:
        from peerhub.extensions import accounts

        binding = accounts.get_binding(db, selected)
        if binding is None or binding.provider != peer:
            raise accounts.AccountError("account binding unavailable")
        snapshot = accounts.validate_launch(db, binding, cwd)
    except (ImportError, ValueError, OSError, sqlite3.Error, SchemaVersionError, StoreReplacedError) as exc:
        raise _AccountUnavailable("account binding unavailable") from exc
    root_var = accounts.ROOT_VARS[peer]
    removed = {name.upper() for name in accounts.scrub_names(os.environ, peer)} | {root_var}
    env = {name: value for name, value in os.environ.items() if name.upper() not in removed}
    env[root_var] = str(snapshot.root_realpath)
    return env


def collect_instruction_report(cwd: Path, *, db: str = "", cc_account: str | None = None,
                               cx_account: str | None = None) -> Report:
    cwd = normalized(cwd)
    root, home = cache.worktree_root(cwd), cache.user_home(os.environ)
    try:
        cc = _collect_cc_evidence(cwd, _account_environment("cc", cc_account, db, cwd))
    except _AccountUnavailable:
        cc = Evidence("cc", CC_METHOD, "unknown", "unknown", reason="could not resolve Claude account binding")
    ag = collect_ag(cwd, root, home, _ag_version(cwd, os.environ))
    try:
        env = launch_environment(CX_SPEC, _account_environment(CX_SPEC.kind, cx_account, db, cwd))
        command = real_command(CX_SPEC.kind)
        cx = (cached_cx(command, CX_SPEC.launch_prefix(cwd), cwd, root, home, env) if command else
              Evidence("cx", CX_METHOD, "unknown", "unknown", reason="Codex CLI not found"))
    except _AccountUnavailable:
        cx = Evidence("cx", CX_METHOD, "unknown", "unknown", reason="could not resolve Codex account binding")
    except (OSError, ValueError, RuntimeError):
        cx = Evidence("cx", CX_METHOD, "unknown", "unknown", reason="could not resolve Codex launch settings")
    return instruction_report(cwd, root, home, (cc, cx, ag))
