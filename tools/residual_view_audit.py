"""Seal synthetic audit inputs, capture offline views, and ingest reader JSONL.

Use a clean checkout and operator-owned output directories. `seed` accepts an
approved scenario matrix, `capture` publishes evidence, and `packet` stages one
batch in its own approved read root. The operator keeps replies and attribution
receipts outside the read root. `check` verifies the contents of a sealed root.

Use `header.json` as the first JSONL line. A reader returns assigned source,
rule and evidence IDs. B readers return pass/null or defect/{id, detail}.
An operator receipt binds packet_sha256, reply_sha256, rc, request_id, scope,
prompt_id, response_record_id and locator. Hash the UTF-8 response body in the
receipt, including any final LF. For result-json that body is the response field.

For native observations, --frames takes an operator-supplied JSON object with a
binding (source_sha, tree, bundle_sha256, fixture_sha256, protocol_sha256, clock)
and frames keyed by case ID. Each frame includes id, rc, stdout, stderr, the
visible frame text, real_peer_starts and renderer (platform, mode, tty, width,
height). Supply evidence from the approved Windows runner for those cases.
Set the optional fixture_db string to the runner's absolute Windows database
path when it uses a custom scratch location. Visual comparison masks that path.
An approved --fixture directory may also supply workspace.generation, a framed
review.txt and arguments.json for {name} substitutions. Seed scoped fixture
records under the synthetic reader owner residual-audit.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import ntpath
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from functools import partial
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory, mkdtemp
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import url2pathname

from tools import cli_snapshot
from tools.command_inventory import ROOT, derive, help_paths
from tools.release_receipt import canonical_json, is_commit_sha

VERSION = 1
RELEASE_SHA = "f55e10b99da105efd2ce4aa8f09ec7c8eedcd0b4"
KIT = Path(__file__).absolute()
MANIFEST = "manifest.json"
DB = "fixture.sqlite"
FIXTURE_FILES = (DB, "workspace.generation", "arguments.json", "review.txt")
REVIEW = b"VERDICT: AGREE\nSCORE: 100/100\nREPORT\nSAFETY: none\nPRE-EXISTING: none\nEDGE: none\nEND REPORT\n"
TASKS = ("choose-peer", "retrieve-disputed-result", "triage-stalled-writer", "transfer-work")
A_COLUMNS = ["key", "source", "rule", "evidence"]
B_COLUMNS = ["case", "verdict", "evidence", "finding"]
PLAN_SOURCES = (
    "peerhub/cli/diag_cmd.py", "peerhub/cli/diag_plan_view.py", "peerhub/cli/monitor_format.py",
    "peerhub/cli/monitor_legend.py", "peerhub/cli/quota_format.py", "peerhub/cli/view.py",
    "peerhub/_console.py", "peerhub/_version.py", "peerhub/core/load_limits.py", "peerhub/core/peer_kinds.py",
    "peerhub/core/quota_policy.py", "peerhub/core/scalars.py", "peerhub/core/text.py", "peerhub/extensions/diag_quota.py",
    "peerhub/extensions/diag_read_model.py", "peerhub/extensions/diag_running.py", "peerhub/extensions/dispatch_policy.py",
    "peerhub/extensions/observation_model.py", "peerhub/extensions/pool_health.py", "peerhub/extensions/quota_projection.py",
    "peerhub/extensions/quota_read_model.py", "peerhub/extensions/quota_restarts.py", "peerhub/extensions/quota_windows.py",
)
RULE_PROPERTIES = {"transform", "scope", "age", "unit", "unknown", "redaction", "comparator"}
START_EVENTS = {"subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork",
                "os.forkpty", "os.startfile", "os.startfile/2", "_winapi.CreateProcess"}
PATH_MUTATIONS = {"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.utime", "os.truncate", "os.chdir"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value: object) -> bytes:
    return canonical_json(value) + b"\n"


def json_lines(rows: list[Any]) -> bytes:
    return b"".join(map(json_bytes, rows))


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON property")
        result[name] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def load_json(data: bytes | str) -> Any:
    return json.loads(data.decode("utf-8") if isinstance(data, bytes) else data,
                      object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant)


def load_lines(data: bytes) -> list[Any]:
    return [load_json(line) for line in data.decode("utf-8").removesuffix("\n").split("\n")]


def _relative(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if any(not part or part in {".", ".."} or ntpath.isreserved(part)
           or any(char in part for char in "\\:") for part in parts):
        raise ValueError("invalid root-relative locator")
    return parts


def _checked_path(path: Path, *, directory: bool, allow_missing: bool = False) -> Path:
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("path contains a parent traversal")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if not allow_missing or part == part.parent:
                raise
            remaining = path.relative_to(part.parent)
            _relative(remaining.as_posix())
            return part.parent.resolve(strict=True) / remaining
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("symlink or reparse point in audit path")
        if part != path or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("audit path component is not a directory")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("audit file must be a regular file with one link")
    return path.resolve(strict=True)


def read_locator(root: Path, name: str) -> bytes:
    approved = _checked_path(root, directory=True)
    path = _checked_path(approved.joinpath(*_relative(name)), directory=False)
    if not path.is_relative_to(approved):
        raise ValueError("locator escapes the approved read root")
    return path.read_bytes()


def _tree_files(root: Path) -> set[str]:
    files = set()
    for path in root.iterdir():
        if stat.S_ISDIR(path.lstat().st_mode):
            _checked_path(path, directory=True)
            files.update(f"{path.name}/{name}" for name in _tree_files(path))
        else:
            _checked_path(path, directory=False)
            files.add(path.name)
    return files


def read_seal(root: Path, kind: str | None = None) -> tuple[dict[str, Any], str, dict[str, bytes]]:
    root = _checked_path(root, directory=True)
    raw = read_locator(root, MANIFEST)
    manifest = load_json(raw)
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != VERSION
            or not isinstance(manifest.get("files"), dict) or (kind is not None and manifest.get("kind") != kind)):
        raise ValueError("invalid audit manifest")
    if _tree_files(root) != {MANIFEST, *manifest["files"]} or MANIFEST in manifest["files"]:
        raise ValueError("sealed file inventory mismatch")
    files = {name: read_locator(root, name) for name in manifest["files"]}
    if {name: digest(data) for name, data in files.items()} != manifest["files"]:
        raise ValueError("sealed file digest mismatch")
    return manifest, digest(raw), files


def _outside(path: Path, *roots: Path, create_parents: bool = False) -> Path:
    target = _checked_path(path.absolute().parent, directory=True, allow_missing=create_parents) / path.name
    for root in roots:
        root = _checked_path(root, directory=True)
        if target.is_relative_to(root) or root.is_relative_to(target):
            raise ValueError("audit output or spool overlaps an input root")
    _relative(target.name)
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)
        _checked_path(target.parent, directory=True)
    return target


def _require_same_directory(path: Path, expected: os.stat_result) -> None:
    current = _checked_path(path, directory=True).lstat()
    if not os.path.samestat(current, expected):
        raise ValueError("audit directory was replaced")


def _discard_owned_directory(path: Path, expected: os.stat_result) -> None:
    try:
        _require_same_directory(path, expected)
    except (OSError, ValueError):
        # A moved or replaced entry is outside this cleanup's authority.
        return
    shutil.rmtree(path)


def _publish(out: Path, kind: str, meta: dict[str, Any], files: dict[str, bytes]) -> str:
    if MANIFEST in files:
        raise ValueError("data files cannot replace the manifest")
    names = ["/".join(_relative(name)).casefold() for name in files]
    if len(set(names)) != len(names):
        raise ValueError("duplicate case-insensitive file locator")
    hashes = {name: digest(data) for name, data in files.items()}
    raw = json_bytes({**meta, "schema_version": VERSION, "kind": kind, "files": hashes})
    seal = digest(raw)
    parent = _checked_path(out.parent, directory=True)
    parent_info = parent.lstat()
    out = parent / out.name
    if os.path.lexists(out):
        raise FileExistsError("audit output already exists")
    staging = Path(mkdtemp(prefix=".residual-", dir=parent))
    staging_info = staging.lstat()
    try:
        payload = staging / "sealed"
        # Keep the payload's owner-only Windows ACL through the rename.
        payload.mkdir(mode=0o700 if os.name == "nt" else 0o777)
        payload_info = payload.lstat()
        for name, data in {**files, MANIFEST: raw}.items():
            path = payload.joinpath(*_relative(name))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if os.path.lexists(out):
            raise FileExistsError("audit output already exists")
        _require_same_directory(parent, parent_info)
        payload.rename(out)
        try:
            _require_same_directory(out, payload_info)
            if read_seal(out, kind)[1] != seal:
                raise ValueError("published audit manifest digest mismatch")
            _require_same_directory(parent, parent_info)
            _require_same_directory(out, payload_info)
            if os.name == "nt":
                # Restore the root's inheritance before resetting any children against it.
                subprocess.run(["icacls", str(out), "/reset", "/L", "/Q"],
                               check=True, capture_output=True, timeout=30)
                _require_same_directory(parent, parent_info)
                _require_same_directory(out, payload_info)
                subprocess.run(["icacls", str(out / "*"), "/reset", "/T", "/L", "/Q"],
                               check=True, capture_output=True, timeout=30)
        except (OSError, ValueError, subprocess.SubprocessError):
            _discard_owned_directory(out, payload_info)
            raise
    finally:
        _discard_owned_directory(staging, staging_info)
    return seal


def _git(root: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(root), *args], env=env,
                          check=True, capture_output=True, timeout=30).stdout


def _checkout(root: Path, expect_sha: str | None) -> tuple[Path, str, str]:
    root = _checked_path(root, directory=True)
    if root != Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").strip())).resolve():
        raise ValueError("candidate must be the Git worktree root")
    sha = _git(root, "rev-parse", "HEAD").decode().strip()
    if not is_commit_sha(sha) or (expect_sha is not None and sha != expect_sha):
        raise ValueError("candidate SHA mismatch")
    if _git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("capture requires a clean checkout")
    return root, sha, _git(root, "rev-parse", "HEAD^{tree}").decode().strip()


class CaptureEffect(BaseException):
    """A forbidden effect must escape CLI handlers that catch Exception."""


def offline_guard(event: str, _args: tuple[Any, ...]) -> None:
    if event in START_EVENTS or (event.startswith("socket.") and event != "socket.gethostname"):
        raise CaptureEffect(f"offline capture blocked {event}")


def _isolate(scratch: Path, event: str, args: tuple[Any, ...]) -> None:
    offline_guard(event, args)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        paths = args[:1]
    elif event == "sqlite3.connect":
        database = os.fsdecode(args[0])
        if database == ":memory:":
            return
        uri = urlsplit(database) if database.startswith("file:") else None
        if uri and uri.netloc:
            raise CaptureEffect("offline capture blocked an external database host")
        paths = (url2pathname(uri.path) if uri else database,)
    elif event in {"os.link", "os.symlink"}:
        raise CaptureEffect(f"offline capture blocked {event}")
    elif event == "os.rename":
        paths = args[:2]
    elif event in PATH_MUTATIONS:
        paths = args[:1]
    else:
        return
    for path in paths:
        if isinstance(path, int) or not Path(os.fsdecode(path)).resolve().is_relative_to(scratch):
            raise CaptureEffect(f"offline capture blocked an external path for {event}")


def _inventory() -> dict[str, list[str]]:
    from peerhub.cli.app import build_parser
    from peerhub.cli.lessons import load_lessons
    from peerhub.cli.recovery import REGISTRY
    from peerhub.cli.recovery_render import RESULT_GUIDANCE_CODES
    from peerhub.extensions.adapters import profiles

    parser = build_parser()
    with patch.object(profiles, "profile_config_paths", return_value=[]):
        snapshots = cli_snapshot.capture()
        # Retain original topic spellings, including topics with spaces.
        topics = sorted({*derive(parser)["explain_topics"], *REGISTRY, *RESULT_GUIDANCE_CODES, "lessons", "list",
                         *(alias for lesson in load_lessons() for alias in lesson.get("aliases", ())),
                         *(profile["profile"] for profile in profiles.list_profiles(Path.cwd()))})
    paths = sorted(" ".join(path) for path in help_paths(parser))
    expected = {f"help/{path.replace(' ', '-') or 'peerhub'}.txt" for path in paths}
    expected.update(f"explain/{topic.replace(' ', '-')}.txt" for topic in topics)
    expected.add("guide.txt")
    if expected != snapshots.keys() or len(expected) != len(paths) + len(topics) + 1:
        raise ValueError("parser and snapshot inventories disagree")
    return {"help": paths, "explain": topics}


def _command(case_id: str, argv: list[str], clock: float, **settings: Any) -> dict[str, Any]:
    case = {"id": case_id, "lane": "B", "argv": argv, "fixture": "synthetic", "clock": clock,
            "tty": False, "width": 100, "height": 30, "expected_rc": 0, "stdout_kind": "text",
            "stderr_kind": "empty", "expected_keys": None, "sources": ["peerhub/cli/app.py"]}
    return {**case, **settings}


def commands(matrix: dict[str, Any], inventory: dict[str, list[str]]) -> list[dict[str, Any]]:
    if matrix.get("schema_version") != VERSION or type(matrix.get("clock")) not in (int, float):
        raise ValueError("invalid scenario matrix schema or clock")
    clock = matrix["clock"]
    static = [_command("B:default", [], clock), _command("B:version", ["--version"], clock)]
    static.extend(_command(f"B:help:{path or 'root'}", [*path.split(), "--help"], clock) for path in inventory["help"])
    static.extend(_command(f"B:explain:{topic}", ["explain", *topic.split()], clock,
                           sources=["peerhub/cli/explain_cmd.py"]) for topic in inventory["explain"])
    applicable = set()
    matrix_cases = []
    for scenario in matrix["cases"]:
        path = scenario["command"]
        applicable.add(path)
        case_id = scenario["id"]
        case = _command(case_id, scenario["argv"], clock, **{
            name: value for name, value in scenario.items() if name not in {"command", "id", "argv"}})
        if (path not in inventory["help"] or case["argv"][:len(path.split())] != path.split()
                or case["lane"] not in {"A1", "A2", "B", "workflow"}
                or case["fixture"] != "synthetic" or case["clock"] != clock
                or any(case[f"{channel}_kind"] not in {"empty", "text", "json"} for channel in ("stdout", "stderr"))
                or type(case["tty"]) is not bool or type(case["expected_rc"]) is not int
                or any(type(case[name]) is not int or case[name] <= 0 for name in ("width", "height"))):
            raise ValueError(f"invalid scenario: {case_id}")
        if case["lane"] == "workflow" and (case["tty"] or not isinstance(case.get("task"), dict)
                                           or case["task"].keys() != {"decision", "optional_reads", "cutoff"}):
            raise ValueError(f"incomplete workflow contract: {case_id}")
        for source in case["sources"]:
            _relative(source)
        matrix_cases.append(case)
    na = matrix["not_applicable"]
    if any(not isinstance(reason, str) or not reason.strip() for reason in na.values()):
        raise ValueError("missing N/A reason")
    missing = set(inventory["help"]) - applicable - na.keys() - {"", "explain"}
    extra = na.keys() - set(inventory["help"])
    if missing or extra or applicable & na.keys():
        raise ValueError(f"missing or conflicting output cases: {sorted(missing | extra | (applicable & na.keys()))}")
    result = static + matrix_cases
    if len({case["id"] for case in result}) != len(result):
        raise ValueError("duplicate case ID")
    if {case["id"] for case in result if case["lane"] == "workflow"} != set(TASKS):
        raise ValueError("missing or extra workflow cases")
    return result


def check(root: Path, require_complete: bool = False) -> dict[str, Any]:
    manifest, sha, files = read_seal(root)
    if manifest["kind"] == "bundle":
        expected = commands(load_json(files["cases.json"]), load_json(files["inventory.json"]))
        if load_lines(files["commands.jsonl"]) != expected or _fixture_digest(files) != manifest["fixture_sha256"]:
            raise ValueError("missing or changed command case or fixture")
    elif manifest["kind"] == "packet":
        header = load_json(files["header.json"])
        if any(manifest.get(k) != v for k, v in header.items()):
            raise ValueError("reader header differs from sealed manifest")
        _reader_assignment(header, files)
    elif manifest["kind"] not in {"capture", "ingest"}:
        raise ValueError("unknown audit artifact kind")
    summary = {"kind": manifest["kind"], "digest": sha, "count": len(files)}
    pending = manifest.get("pending_native") or []
    if pending:
        # A lane with unobserved native frames is never complete; frames must be ingested later.
        if require_complete:
            raise ValueError(f"capture is incomplete: {len(pending)} native cases pending: {', '.join(pending)}")
        summary.update(complete=False, pending_native=pending)
    return summary


def _worker_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE"}}
    env.update({name: str(home) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
                                             "XDG_DATA_HOME", "TEMP", "TMP", "TMPDIR")})
    env.update(PATH=str(home / "empty-bin"), PEERHUB_CONFIG_HOME=str(home / "config"), COLUMNS="100",
               PYTHON_COLORS="0", NO_COLOR="1", TZ="UTC0", PEERHUB_MONITOR_PROBE="off", PEERHUB_OWNER="residual-audit")
    return env


def _worker(root: Path, job: dict[str, Any], scratch: Path) -> Any:
    home = scratch / "home"
    (home / "config").mkdir(parents=True)
    # Import protocol helpers from the harness checkout, then resolve the product
    # imports against the candidate (which can predate this audit tooling).
    program = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); "
               "worker = runpy.run_path(sys.argv[2])['worker_main']; sys.path.insert(0, sys.argv[3]); worker()")
    run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", program, str(ROOT), str(KIT), str(root)],
                         cwd=scratch, env=_worker_env(home), input=canonical_json(job), capture_output=True, timeout=300)
    if run.returncode or run.stderr:
        blocked = re.search(rb"(?m)^(?:\S+\.)?CaptureEffect: (offline capture blocked [a-zA-Z0-9_. /-]+)\r?$", run.stderr)
        if blocked:
            raise ValueError(blocked[1].decode())
        raise ValueError(f"offline capture worker failed (exit {run.returncode}); no evidence published")
    return load_json(run.stdout)


def _fixture(path: Path, clock: float) -> None:
    from peerhub.core.models import Peer, Stream
    from peerhub.core.store import CoreStore
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore
    from peerhub.extensions.observation import ObservationStore

    stamp = datetime.fromtimestamp(clock, timezone.utc).isoformat()
    store = CoreStore(str(path))
    store.register_peer(Peer(peer_id="fixture", display_name="Synthetic peer", created_at=stamp))
    store.create_stream(Stream(stream_id="audit", title="Synthetic transfer", members=["fixture"], created_at=stamp))
    ObservationStore(str(path))
    Bridge(store, ClaimStore(str(path), generation="residual-audit"))
    # Consolidate WAL bytes before sealing a standalone offline SQLite copy.
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(path)) as conn:
        if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError("fixture database checkpoint is busy")


def _fixture_digest(files: dict[str, bytes]) -> str:
    return digest(canonical_json({name: digest(files[name]) for name in FIXTURE_FILES if name in files}))


def _supplied_fixture(root: Path) -> dict[str, bytes]:
    root = _checked_path(root, directory=True)
    names = {path.name for path in root.iterdir()}
    if DB not in names or names - set(FIXTURE_FILES):
        raise ValueError("synthetic fixture must contain standalone SQLite bytes and approved companion files")
    files = {name: read_locator(root, name) for name in sorted(names)}
    if not files[DB].startswith(b"SQLite format 3\x00"):
        raise ValueError("fixture is not a SQLite database")
    if "arguments.json" in files:
        arguments = load_json(files["arguments.json"])
        if (not isinstance(arguments, dict) or any(not re.fullmatch(r"\{[a-z][a-z0-9_]*\}", key)
                                                   or not isinstance(value, str) for key, value in arguments.items())):
            raise ValueError("invalid fixture argument substitutions")
    return files


class _Stream(io.StringIO):
    @property
    def encoding(self) -> str:
        return "utf-8"


def _invoke(main: Any, argv: list[str], clock: float) -> tuple[int, str, str]:
    from peerhub.cli import core_cmd

    # Peer uses a Pydantic default factory that reads datetime.now(), so
    # patching time.time() alone leaves peer register output nondeterministic.
    peer = partial(core_cmd.Peer, created_at=datetime.fromtimestamp(clock, timezone.utc).isoformat())
    stdout, stderr = _Stream(), _Stream()
    with patch.object(core_cmd, "Peer", peer), redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            rc = main(argv)
        except SystemExit as exc:
            rc = exc.code
    if type(rc) is not int:
        raise ValueError("CLI capture returned a noninteger exit code")
    return rc, stdout.getvalue(), stderr.getvalue()


@contextmanager
def _sandbox_settings(diag_permissions: Any, scratch: Path) -> Iterator[None]:
    """Hide host settings files that `diag permissions` finds by walking up from the sandbox to its ancestors."""
    read = diag_permissions._read_json_object

    def sandboxed(path: Path) -> dict[str, Any]:
        if not path.resolve().is_relative_to(scratch):
            raise FileNotFoundError(path)
        return cast(dict[str, Any], read(path))

    with patch.object(diag_permissions, "_read_json_object", sandboxed):
        yield


@contextmanager
def _cwd(path: Path) -> Iterator[None]:
    before = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(before)


def _run_case(case: dict[str, Any], main: Any, fixture: Path, workspace: Path, root: Path) -> dict[str, Any]:
    workspace.mkdir()
    config = workspace / ".peerhub" / "config"
    config.mkdir(parents=True)
    (config / "models.toml").touch()
    db = workspace / DB
    shutil.copyfile(fixture, db)
    # Store discovery must find the sandbox store in the working directory; otherwise the CLI walks to the host's
    # Git worktrees (a blocked subprocess) or to whatever store lives above the scratch directory.
    shutil.copyfile(fixture, workspace / ".peerhub" / "core.db")
    review = workspace / "review.txt"
    args_file = fixture.with_name("arguments.json")
    arguments = load_json(args_file.read_bytes()) if args_file.is_file() else {}
    for name in ("workspace.generation", "review.txt"):
        source = fixture.with_name(name)
        if source.is_file():
            shutil.copyfile(source, workspace / name)
    if not review.is_file():
        review.write_bytes(REVIEW)
    paths = {**arguments, "{db}": str(db), "{review}": str(review), "{workspace}": str(workspace)}
    argv = [paths.get(arg, arg) for arg in case["argv"]]
    # Root defaults and global options need their original argument shape.
    if argv and not argv[0].startswith("-") and "--help" not in argv and argv[0] != "explain":
        argv = ["--db", str(db), *argv]
    width, height = case["width"], case["height"]
    with (_cwd(workspace), patch.object(time, "time", return_value=case["clock"]),
          patch.dict(os.environ, {"COLUMNS": str(width), "LINES": str(height)})):
        start = time.perf_counter_ns()
        rc, stdout, stderr = _invoke(main, argv, case["clock"])
        elapsed = time.perf_counter_ns() - start
    rules = [(cli_snapshot.path_pattern(workspace, workspace.resolve(), serialized=True), "<fixture>"),
             (cli_snapshot.path_pattern(root, serialized=True), "<checkout>"),
             (cli_snapshot.path_pattern(workspace.parent, workspace.parent.resolve(), serialized=True), "<sandbox>")]
    return {"id": case["id"], "rc": rc, "elapsed_ns": elapsed, "reads": 1,
            "consumed_bytes": len(stdout.encode()) + len(stderr.encode()),
            "stdout": cli_snapshot.normalize_paths(stdout, rules), "stderr": cli_snapshot.normalize_paths(stderr, rules),
            "renderer": {"platform": sys.platform, "mode": "pipe", "tty": False, "width": width, "height": height}}


def worker_main() -> None:
    scratch = Path.cwd().resolve()
    sys.addaudithook(lambda event, args: _isolate(scratch, event, args))
    job = load_json(sys.stdin.buffer.read())
    if job["op"] in {"seed", "inventory"}:
        result = _inventory()
        if job["op"] == "seed" and not (scratch / DB).exists():
            _fixture(scratch / DB, job["clock"])
    else:
        import psutil
        from peerhub.cli.app import main
        from peerhub.extensions import diag_permissions, monitor_system

        with (patch.object(psutil, "virtual_memory", return_value=SimpleNamespace(available=16 * 2**30, total=32 * 2**30)),
              patch.object(psutil, "cpu_percent", return_value=12.0), patch.object(os, "cpu_count", return_value=8),
              patch.object(platform, "node", return_value="synthetic-host"),
              patch.object(monitor_system, "_load_nvml", side_effect=OSError, create=True),
              patch.object(monitor_system, "resolve_nvidia_smi", return_value=None),
              patch.object(shutil, "disk_usage", return_value=SimpleNamespace(total=512 * 2**30, used=20 * 2**30,
                                                                             free=492 * 2**30))):
            with _sandbox_settings(diag_permissions, scratch):
                result = [_run_case(case, main, scratch / DB, scratch / f"case-{i}", Path(sys.path[0]))
                          for i, case in enumerate(job["cases"])]
    sys.stdout.buffer.write(json_bytes(result))


def seed(cases: Path, out: Path, candidate: Path = ROOT, fixture: Path | None = None) -> dict[str, Any]:
    root, sha, tree = _checkout(candidate, None)
    out = _outside(out, root, fixture) if fixture is not None else _outside(out, root)
    matrix = load_json(_checked_path(cases, directory=False).read_bytes())
    supplied = _supplied_fixture(fixture) if fixture is not None else {}
    with TemporaryDirectory(prefix="residual-seed-", dir=out.parent) as work:
        scratch = Path(work)
        for name, data in supplied.items():
            (scratch / name).write_bytes(data)
        inventory = _worker(root, {"op": "seed", "clock": matrix["clock"]}, scratch)
        records = commands(matrix, inventory)
        fixture_files = {**supplied, DB: (scratch / DB).read_bytes()}
    _checkout(root, sha)
    files = {**fixture_files, "cases.json": json_bytes(matrix), "inventory.json": json_bytes(inventory),
             "commands.jsonl": json_lines(records)}
    seal = _publish(out, "bundle", {"source_sha": sha, "tree": tree, "fixture_sha256": _fixture_digest(files),
                                   "clock": matrix["clock"]}, files)
    return {"digest": seal, "count": len(records)}


def _select(cases: list[dict[str, Any]], lane: str) -> list[dict[str, Any]]:
    if lane == "A":
        return [case for case in cases if case["lane"] in {"A1", "A2"}]
    if lane.startswith("B"):
        return [case for case in cases if case["lane"] != "workflow"]
    return [case for case in cases if case["lane"] == lane]


def _instances(value: Any, semantic: str = "", pointer: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict) and value:
        for key, child in value.items():
            escaped = key.replace("~", "~0").replace("/", "~1").replace("[", "~2").replace("]", "~3")
            actual = key.replace("~", "~0").replace("/", "~1")
            yield from _instances(child, f"{semantic}/{escaped}", f"{pointer}/{actual}")
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from _instances(child, f"{semantic}[]", f"{pointer}/{index}")
    else:
        yield semantic, pointer


def _observed_fields(case: dict[str, Any], output: dict[str, Any]) -> dict[str, list[str]]:
    if type(output.get("rc")) is not int or output["rc"] != case["expected_rc"]:
        raise ValueError(f"unexpected exit for {case['id']}: {output.get('rc')}")
    fields: dict[str, list[str]] = {"exit": ["/rc"]}
    for channel in ("stdout", "stderr"):
        text = output.get(channel)
        if not isinstance(text, str):
            raise ValueError("capture channel must be text")
        kind = case[f"{channel}_kind"]
        if kind == "empty" and not text:
            continue
        if kind == "json" and text.strip():
            for key, instance in _instances(load_json(text)):
                fields.setdefault(channel + key, []).append(instance)
        elif kind == "text" and text.strip():
            for index, line in enumerate(text.splitlines(), 1):
                if line.strip():
                    fields[f"{channel}/line/{index}"] = [f"line:{index}"]
        else:
            raise ValueError(f"unexpected {channel} kind for {case['id']}")
    expected = case["expected_keys"]
    if expected is not None and set(expected) != fields.keys():
        raise ValueError(f"field key mismatch for {case['id']}")
    return fields


def _frames(data: dict[str, Any] | None, binding: dict[str, Any], cases: list[dict[str, Any]]) -> dict[str, Any]:
    wanted = {case["id"]: case for case in cases if case["tty"]}
    if not wanted and data is None:
        return {}
    if data is None:
        raise ValueError("TTY cases require observations from the approved Windows runner (--frames)")
    if data.get("binding") != binding or data["frames"].keys() != wanted.keys():
        raise ValueError("Windows frame binding or case coverage mismatch")
    for case_id, frame in data["frames"].items():
        case = wanted[case_id]
        renderer = frame["renderer"]
        if (frame.get("id") != case_id or renderer.get("tty") is not True or renderer.get("platform") != "win32"
                or renderer.get("mode") != case.get("mode", "tty")
                or any(renderer.get(name) != case[name] for name in ("width", "height"))
                or not isinstance(frame.get("frame"), str) or not frame["frame"].strip()
                or frame.get("real_peer_starts") != 0):
            raise ValueError("incomplete Windows viewport observation")
    return data["frames"]


def _frame_fixture_db(value: Any) -> PureWindowsPath:
    if not isinstance(value, str):
        raise ValueError("native fixture_db must be an absolute Windows database path")
    path = PureWindowsPath(value)
    if not path.is_absolute() or path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
        raise ValueError("native fixture_db must be an absolute Windows database path")
    _relative("/".join(path.parts[1:]))
    return path


def _normalize_native_db(text: str, fixture_db: PureWindowsPath | None) -> str:
    if fixture_db is None:
        # Old runner output has no path declaration. Only recognize DB display
        # rows under a Windows temp directory, never other paths in the frame.
        return re.sub(r"(?im)^([ \t]*(?:DB:[\w-]+[ \t]+\(|path[ \t]+))"
                      r"[a-z]:[/\\](?:[^\r\n()]*[/\\])?(?:temp|tmp)[/\\][^\r\n()/\\]+[/\\]"
                      rf"{re.escape(DB)}(?=\)|[ \t]*$)", r"\g<1><fixture-db>", text)
    spellings = {str(fixture_db), fixture_db.as_posix(), json.dumps(str(fixture_db))[1:-1]}
    wrap = r"(?:[ \t]*\r?\n[ \t]*)?"
    paths = "|".join(wrap.join(map(re.escape, path)) for path in sorted(spellings, key=len, reverse=True))
    return re.sub(rf"(?i)(?<![\w./\\-])(?:{paths})(?![\w./\\-])",
                  lambda match: "<fixture-db>" + "".join(re.findall(r"\r?\n", match[0])), text)


def _plan_source_map(case: dict[str, Any]) -> dict[str, Any]:
    if case["lane"] == "A1" and case["argv"][:1] == ["diag"] and "--plan" in case["argv"]:
        return {**case, "sources": list(dict.fromkeys([*case["sources"], *PLAN_SOURCES]))}
    return case


def capture(bundle: Path, lane: str, out: Path, candidate: Path = ROOT, expect_sha: str | None = None,
            role: str = "candidate", frames: Path | None = None) -> dict[str, Any]:
    sealed, bundle_sha, inputs = read_seal(bundle, "bundle")
    check(bundle)
    root, sha, tree = _checkout(candidate, expect_sha)
    if role not in {"release", "candidate"} or (role == "release") != (sha == RELEASE_SHA):
        raise ValueError("capture role does not match the pinned release or candidate SHA")
    out = _outside(out, root, bundle, create_parents=True)
    matrix = load_json(inputs["cases.json"])
    binding = {"source_sha": sha, "tree": tree, "bundle_sha256": bundle_sha,
               "fixture_sha256": sealed["fixture_sha256"], "protocol_sha256": digest(KIT.read_bytes()),
               "clock": sealed["clock"]}
    with TemporaryDirectory(prefix="residual-capture-", dir=out.parent) as work:
        scratch = Path(work)
        inventory_dir = scratch / "inventory"
        inventory_dir.mkdir()
        inventory = _worker(root, {"op": "inventory"}, inventory_dir)
        selected = [_plan_source_map(case) for case in _select(commands(matrix, inventory), lane)]
        if not selected:
            raise ValueError("empty capture lane")
        native = load_json(_checked_path(frames, directory=False).read_bytes()) if frames is not None else None
        # Without frames, native TTY cases stay pending; they are never synthesized.
        windows = _frames(native, binding, selected) if native is not None else {}
        fixture_db = _frame_fixture_db(native["fixture_db"]) if native is not None and "fixture_db" in native else None
        pending = sorted(case["id"] for case in selected if case["tty"] and native is None)
        selected = [case for case in selected if case["id"] not in pending]
        pipe = [case for case in selected if not case["tty"]]
        # Warm all cases once, then measure in forward and reverse order on fresh DBs.
        schedule = pipe * 2 + list(reversed(pipe)) if lane == "workflow" else pipe
        run = scratch / "run"
        run.mkdir()
        for name in FIXTURE_FILES:
            if name in inputs:
                (run / name).write_bytes(inputs[name])
        results = _worker(root, {"op": "capture", "cases": schedule}, run) if schedule else []
    if [item["id"] for item in results] != [case["id"] for case in schedule]:
        raise ValueError("capture worker case coverage mismatch")
    if lane == "workflow":
        for case, item in zip(schedule, results, strict=True):
            _observed_fields(case, item)
        measurements = results[len(pipe):]
        observations = {item["id"]: item for item in results[len(pipe):2 * len(pipe)]}
    else:
        measurements = []
        observations = {item["id"]: item for item in results}
    observations.update(windows)
    sources = {}
    files = {}
    for source in sorted({name for case in selected for name in case["sources"]}):
        # Both Git's blob and the checkout must match. Reject link/reparse locators before reading.
        blob = _git(root, "show", f"{sha}:{source}")
        checkout = read_locator(root, source)
        if blob != checkout:
            raise ValueError("source excerpt does not match pinned Git blob")
        locator = f"source/{source}"
        files[locator] = blob
        sources[source] = {"path": locator, "original_path": source, "source_sha": sha,
                           "lines": [1, len(blob.splitlines())], "sha256": digest(blob)}
    fields = []
    clips = []
    for number, case in enumerate(selected, 1):
        item = observations[case["id"]]
        clips.append(item)
        for path, instances in _observed_fields(case, item).items():
            fields.append({"key": [(case["argv"] or ["root"])[0], case["lane"], case["id"], path],
                           "instances": instances, "evidence": {"path": "captures.jsonl", "line": number},
                           "sources": case["sources"]})
    _checkout(root, sha)
    if read_seal(bundle, "bundle")[1] != bundle_sha:
        raise ValueError("audit bundle changed during capture")
    files.update({"commands.jsonl": json_lines(selected), "captures.jsonl": json_lines(clips),
                  "fields.jsonl": json_lines(fields), "sources.json": json_bytes(sources),
                  "rules.json": json_bytes(matrix["rules"]), "inventory.json": json_bytes(inventory),
                  "not-applicable.json": json_bytes({"paths": matrix["not_applicable"],
                                                     "scenarios": matrix.get("additional_boundaries", {})})})
    if measurements:
        files["measurements.jsonl"] = json_lines(measurements)
    tasks = [case for case in selected if case["lane"] == "workflow"]
    seal = _publish(out, "capture", {**binding, "lane": lane, "role": role, "real_peer_starts": 0,
                                    "plan_source_map": True,
                                    **({"native_fixture_db": str(fixture_db)} if fixture_db is not None else {}),
                                    **({"pending_native": pending} if pending else {}),
                                    "tasks_sha256": digest(json_lines(tasks)) if tasks else None}, files)
    return {"digest": seal, "count": len(clips), "fields": len(fields), **({"pending_native": pending} if pending else {})}


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value))


def packet(captured: Path, read_root: Path, lane: str, batch: str, assignments: Path | None = None) -> dict[str, Any]:
    manifest, capture_sha, files = read_seal(captured, "capture")
    read_root = _outside(read_root, captured)
    if not _identifier(lane) or not _identifier(batch) or lane[0] not in "AB":
        raise ValueError("invalid reader lane or batch")
    columns = A_COLUMNS if lane.startswith("A") else B_COLUMNS
    cases = _select(load_lines(files["commands.jsonl"]), lane)
    selected = {case["id"] for case in cases}
    clips = load_lines(files["captures.jsonl"])
    clip_lines = {clip["id"]: number for number, clip in enumerate(clips, 1)}
    sources = load_json(files["sources.json"])
    rules = load_json(files["rules.json"])
    if columns == A_COLUMNS:
        entries = {f"k{i}": {"key": field["key"], "instances": field["instances"], "line": field["evidence"]["line"],
                            "sources": field["sources"]}
                   for i, field in enumerate(load_lines(files["fields.jsonl"]), 1) if field["key"][2] in selected}
    else:
        entries = {case["id"]: {"case": case, "line": clip_lines[case["id"]], "sources": case["sources"]}
                   for case in cases}
    if assignments is not None:
        keys = load_json(_checked_path(assignments, directory=False).read_bytes())
        if not isinstance(keys, list) or len(set(keys)) != len(keys) or set(keys) - entries.keys():
            raise ValueError("invalid reader assignments")
        entries = {key: entries[key] for key in keys}
    if not entries:
        raise ValueError("reader packet has no assignments")
    evidence = {}
    used_lines = sorted({entry["line"] for entry in entries.values()})
    used_sources = sorted({name for entry in entries.values() for name in entry["sources"]})
    source_ids = {name: f"s{i}" for i, name in enumerate(used_sources, 1)}
    excerpts = {source_ids[name]: sources[name] for name in used_sources}
    for i, line in enumerate(used_lines, 1):
        evidence[f"e{line}"] = {"path": "clips.jsonl", "line": i, "original_line": line,
                                "source_sha": manifest["source_sha"], "capture_sha256": capture_sha}
    for entry in entries.values():
        entry["evidence"] = f"e{entry.pop('line')}"
        entry["sources"] = [source_ids[name] for name in entry["sources"]]
    data = {excerpt["path"]: files[excerpt["path"]] for excerpt in excerpts.values()}
    data["clips.jsonl"] = json_lines([clips[line - 1] for line in used_lines])
    data["assignment.json"] = json_bytes({"entries": entries, "sources": excerpts, "rules": rules, "evidence": evidence})
    reader_task = ("Trace each assigned field. Return `[\"field ID\", \"source ID\", \"rule ID\", \"evidence ID\"]`. "
                   "Copy the field ID (such as `k1`), an assigned source ID (such as `s1`), and the exact string "
                   "from the entry's `evidence` property (such as `e4`). Use the evidence ID itself in the row. "
                   "Use a rule ID or an object containing transform, scope, age, unit, unknown, redaction and comparator."
                   if columns == A_COLUMNS else
                   "Inspect every assigned case. Return pass with null, or defect with a finding object containing id and detail.")
    data["CARD.md"] = (f"# {lane} audit batch {batch}\n\n{reader_task}\n\n"
                       "Read `assignment.json` for the assigned IDs and locators. Return UTF-8 JSONL. Copy the object in "
                       "`header.json` as the first line, then emit one array per assignment in the declared column order.\n").encode()
    header = {"schema_version": VERSION, "lane": lane, "batch": batch, "manifest_sha256": manifest["bundle_sha256"],
              "capture_sha256": capture_sha, "source_sha": manifest["source_sha"], "columns": columns}
    data["header.json"] = json_bytes(header)
    _reader_assignment(header, data)
    seal = _publish(read_root, "packet", header, data)
    return {"digest": seal, "count": len(entries)}


def _locator(files: dict[str, bytes], item: dict[str, Any]) -> None:
    path = item.get("path", "")
    _relative(path)
    if path not in files:
        raise ValueError("locator absent from the sealed read root")
    count = len(files[path].splitlines())
    start, end = item["lines"] if "lines" in item else (item["line"], item["line"])
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= count:
        raise ValueError("invalid locator line range")
    if "sha256" in item and digest(files[path]) != item["sha256"]:
        raise ValueError("source locator digest mismatch")


def _rule(value: Any) -> dict[str, Any]:
    if (not isinstance(value, dict) or value.keys() != RULE_PROPERTIES
            or any(not isinstance(item, str) or not item.strip() for item in value.values())):
        raise ValueError("invalid annotation rule properties")
    return value


def _reader_assignment(header: dict[str, Any], files: dict[str, bytes]) -> dict[str, Any]:
    if header["columns"] not in (A_COLUMNS, B_COLUMNS):
        raise ValueError("unknown annotation columns")
    assignment = load_json(files["assignment.json"])
    entries, sources, evidence = (assignment[name] for name in ("entries", "sources", "evidence"))
    if not entries:
        raise ValueError("reader packet has no assignments")
    for item in (*sources.values(), *evidence.values()):
        _locator(files, item)
        if item.get("source_sha") != header["source_sha"]:
            raise ValueError("wrong source SHA in locator")
    if any(entry["evidence"] not in evidence or set(entry["sources"]) - sources.keys() for entry in entries.values()):
        raise ValueError("unresolvable reader assignment")
    return assignment


def _reply_rows(data: bytes) -> list[Any]:
    lines = data.decode("utf-8").split("\n")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped in {"```", "```json", "```jsonl"}:
            body = "\n".join(lines[i + 1:]).rstrip("\r\n")
            body, closing, end = body.rpartition("\n```")
            if not closing or end.strip():
                raise ValueError("reply JSONL fence must enclose the header and rows")
            return load_lines(body.encode("utf-8"))
        if stripped.startswith(("{", "[", "```")):
            return load_lines("\n".join(lines[i:]).encode("utf-8"))
    raise ValueError("missing reply header")


def annotations(data: bytes, header: dict[str, Any], files: dict[str, bytes]) -> tuple[list[Any], list[str]]:
    rows = _reply_rows(data)
    if not isinstance(rows[0], dict) or rows[0] != header or type(rows[0].get("schema_version")) is not int:
        raise ValueError("reply header schema, scope or digest mismatch")
    assignment = _reader_assignment(header, files)
    entries, sources, rules, evidence = (assignment[name] for name in ("entries", "sources", "rules", "evidence"))
    by_key = {}
    defects = []
    for row in rows[1:]:
        if not isinstance(row, list) or len(row) != 4 or not isinstance(row[0], str):
            raise ValueError("malformed reply row width or key")
        key, second, third, fourth = row
        if key not in entries or key in by_key:
            raise ValueError("unknown or duplicate reply key")
        entry = entries[key]
        if header["columns"] == A_COLUMNS:
            if not isinstance(second, str) or second not in entry["sources"] or second not in sources:
                raise ValueError("unknown or unassigned source ID")
            rule = _rule(rules.get(third) if isinstance(third, str) else third)
            evidence_id = fourth
            value = {**entry, "source": sources[second], "rule": rule}
        else:
            if second not in ("pass", "defect") or (second == "pass" and fourth is not None):
                raise ValueError("invalid visual verdict or finding")
            if second == "defect":
                if (not isinstance(fourth, dict) or fourth.keys() != {"id", "detail"}
                        or not _identifier(fourth["id"]) or not isinstance(fourth["detail"], str)
                        or not fourth["detail"].strip()):
                    raise ValueError("invalid defect finding")
                defects.append(fourth["id"])
            evidence_id = third
            value = {**entry, "verdict": second, "finding": fourth}
        if not isinstance(evidence_id, str) or evidence_id != entry["evidence"] or evidence_id not in evidence:
            raise ValueError("unknown or unassigned evidence ID")
        by_key[key] = {**value, "evidence": evidence[evidence_id]}
    if by_key.keys() != entries.keys():
        raise ValueError("missing assigned reply keys")
    return [by_key[key] for key in sorted(by_key)], sorted(set(defects))


def _reply_bytes(raw: bytes, receipt: dict[str, Any], packet_sha: str, reply_format: str) -> bytes:
    identities = ("request_id", "scope", "prompt_id", "response_record_id", "locator")
    if (type(receipt.get("rc")) is not int or receipt["rc"] != 0 or receipt.get("packet_sha256") != packet_sha
            or any(not isinstance(receipt.get(name), str) or not receipt[name].strip() for name in identities)):
        raise ValueError("unverified operator attribution receipt")
    if reply_format == "result-json":
        result = load_json(raw)
        if (not isinstance(result, dict) or result.get("status") != "verified"
                or any(result.get(name) != receipt[name] for name in identities[2:])
                or not isinstance(result.get("response"), str)):
            raise ValueError("held, foreign or mismatched retained reply")
        raw = result["response"].encode("utf-8")
    if digest(raw) != receipt.get("reply_sha256"):
        raise ValueError("reply digest mismatch")
    return raw


def ingest(read_root: Path, lane: str, batch: str, reply: Path, receipt: Path, out: Path,
           reply_format: str = "jsonl", bundle: Path | None = None) -> dict[str, Any]:
    manifest, packet_sha, files = read_seal(read_root, "packet")
    root_inputs = (read_root,) if bundle is None else (read_root, bundle)
    if bundle is not None and read_seal(bundle, "bundle")[1] != manifest["manifest_sha256"]:
        raise ValueError("reader packet belongs to a different bundle")
    out = _outside(out, *root_inputs)
    reply = _outside(reply, *root_inputs)
    receipt = _outside(receipt, *root_inputs)
    header = load_json(files["header.json"])
    if (header["lane"], header["batch"]) != (lane, batch) or any(manifest.get(k) != v for k, v in header.items()):
        raise ValueError(f"wrong packet lane, batch or header (expected {lane} batch {batch})")
    operator = load_json(_checked_path(receipt, directory=False).read_bytes())
    raw = _reply_bytes(_checked_path(reply, directory=False).read_bytes(), operator, packet_sha, reply_format)
    rows, defects = annotations(raw, header, files)
    meta = {"packet_sha256": packet_sha, **{name: operator[name] for name in
            ("request_id", "scope", "prompt_id", "response_record_id", "locator", "reply_sha256")},
            "count": len(rows), "defects": defects}
    output = {"annotations.jsonl": json_lines(rows), "header.json": files["header.json"]}
    try:
        seal = _publish(out, "ingest", meta, output)
    except OSError:
        if not os.path.lexists(out):
            raise
        previous, seal, previous_files = read_seal(out, "ingest")
        if previous_files != output or any(previous.get(key) != value for key, value in meta.items()):
            raise ValueError("conflicting ingest already exists") from None
    return {"count": len(rows), "digest": seal, "defects": defects}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("seed", help="seal a scenario matrix and synthetic SQLite fixture")
    start.add_argument("--cases", type=Path, required=True)
    start.add_argument("--fixture", type=Path, help="approved synthetic fixture directory with standalone fixture.sqlite")
    verify = sub.add_parser("check", help="verify a sealed root")
    verify.add_argument("--require-complete", action="store_true", help="fail while native frames are pending")
    take = sub.add_parser("capture", help="record offline CLI output and approved Windows viewport frames")
    take.add_argument("--expect-sha")
    take.add_argument("--role", choices=("release", "candidate"), default="candidate")
    take.add_argument("--frames", type=Path, help="bound native Windows frame observations")
    stage = sub.add_parser("packet", help="stage one sealed batch under its operator-approved read root")
    stage.add_argument("--capture", type=Path, required=True)
    stage.add_argument("--read-root", type=Path, required=True)
    stage.add_argument("--assignments", type=Path, help="JSON list of case or field IDs to include")
    accept = sub.add_parser("ingest", help="validate attributed reader JSONL and seal expanded rows")
    accept.add_argument("--packet", type=Path, help="approved packet root when --bundle names a seed bundle")
    accept.add_argument("--reply", type=Path, required=True)
    accept.add_argument("--receipt", type=Path, required=True, help="external operator attribution receipt")
    accept.add_argument("--reply-format", choices=("jsonl", "result-json"), default="jsonl")
    for command in (start, take):
        command.add_argument("--candidate", type=Path, default=ROOT)
    for command in (verify, take, accept):
        command.add_argument("--bundle", type=Path, required=True)
    for command in (start, take, accept):
        command.add_argument("--out", type=Path, required=True)
    for command in (take, stage, accept):
        command.add_argument("--lane", required=True)
    for command in (stage, accept):
        command.add_argument("--batch", required=True)
    args = parser.parse_args(argv)
    try:
        match args.command:
            case "seed":
                summary = seed(args.cases, args.out, args.candidate, args.fixture)
            case "check":
                summary = check(args.bundle, args.require_complete)
            case "capture":
                summary = capture(args.bundle, args.lane, args.out, args.candidate, args.expect_sha, args.role, args.frames)
            case "packet":
                summary = packet(args.capture, args.read_root, args.lane, args.batch, args.assignments)
            case "ingest":
                summary = ingest(args.packet or args.bundle, args.lane, args.batch, args.reply, args.receipt, args.out,
                                 args.reply_format, args.bundle if args.packet else None)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"residual view audit: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
