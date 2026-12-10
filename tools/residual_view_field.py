"""Check complete F0a field ledgers, paired workflows and merged visual coverage.

Inputs and outputs belong in operator-owned scratch. JSON indexes refer to roots
relative to the index's directory. `field-check` accepts F0a --ingest roots and
optional --annotation-capture partitions. Omit --baseline and --delta for the first
ledger; otherwise pass both and use --removals for approved {key, reason} JSONL.

Optional --bindings JSONL rows have key, roots, dependencies, witnesses and
semantics. Name a dependency as [Git path, qualified symbol], or use null for
an entire data blob. Each witness has from, reference and to (a list of targets).
Use the Python reference as written (AST unparsed) for indirect calls and reads.
Declare additional edges for runtime dispatch, SQL, schemas and configuration.
Semantics contains selector, scope, scenario, null and shape. A fresh annotation
without a closure proof is valid for its exact capture and must be reread on replay.
Pass --bindings to both diff and check to request rereads for changed semantics.

`verify` takes a JSON index with stage (A5 or A6), candidate_sha, components
(integration SHAs), release, candidate, fields and ledger. The release and
candidate entries have capture, capture_sha256 and decisions (one pass verdict
with decision and reason per task, checked by the operator against both rounds).
A6 also takes merged_b. Set tradeoffs to a task-to-owner-approval map for read
or byte increases. `merged-b` takes the operator's merge JSON with
reviewed_sha, reviewed_tree, merged_sha and merged_tree. Its --review is a full B
capture or a JSON index with capture, plus optional annotation_captures and
verdicts in review order (B1 batches, then B3 rounds, then any --verdict inputs).
Equal SHAs bind a release cut and require verdicts on the exact sealed capture.
The latest verdict matching the current visual identity wins. The proof lists
earlier verdicts in superseded.jsonl. Use --waivers FILE with a JSON list of
{case, defect, issue, reason} for reviewed defects approved for release. A
waiver covers a winning defect by exact case and defect ID. A waiver whose case
has a winning pass is recorded with that verdict in retired_waivers.jsonl.
Each waiver gives a non-empty reason and references an issue such as "#877".
The proof seals the waiver file and records its SHA-256. Use --merged-capture
for a sealed recapture, or --frames for native evidence when recapturing.
A recapture is retained at OUT/capture for replay with --merged-capture.
--read-root publishes the pending F0a packet.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, TypeVar

from tools import residual_view_audit as audit
from tools.release_receipt import is_commit_sha

Key = tuple[str, str, str, str]
Symbol = tuple[str, str | None]
T = TypeVar("T")
Identity = TypeVar("Identity", bound=Hashable)
BINDING = ("source_sha", "tree", "bundle_sha256", "fixture_sha256", "protocol_sha256", "clock")
CONTRACT = BINDING[2:]
SEMANTICS = {"selector", "scope", "scenario", "null", "shape"}
SAFE_BUILTINS = frozenset("abs all any bool bytes dict enumerate float int isinstance len list max min range "
                          "reversed round set sorted str sum tuple zip None True False".split())


def _rows(data: bytes) -> list[Any]:
    return audit.load_lines(data) if data else []


def _index(rows: Iterable[T], key: Callable[[T], Identity]) -> dict[Identity, T]:
    result = {}
    for row in rows:
        identity = key(row)
        if identity in result:
            raise ValueError(f"duplicate audit identity: {identity}")
        result[identity] = row
    return result


def _key(row: dict[str, Any]) -> Key:
    key = row["key"]
    if not isinstance(key, list) or len(key) != 4 or not all(isinstance(x, str) and x for x in key):
        raise ValueError("invalid field key")
    return key[0], key[1], key[2], key[3]


def _sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _json(path: Path) -> Any:
    return audit.load_json(audit._checked_path(path, directory=False).read_bytes())


def _indexed_path(index: Path, name: str) -> Path:
    return index.absolute().parent.joinpath(*audit._relative(name))


def _git(root: Path, *args: str) -> bytes:
    # Evidence must describe the actual objects even in a repo with replace refs.
    return audit._git(root, "--no-replace-objects", *args)


def _tree(root: Path, sha: str) -> str:
    if not is_commit_sha(sha) or _git(root, "rev-parse", f"{sha}^{{commit}}").decode().strip() != sha:
        raise ValueError("expected a full, exact Git commit SHA")
    return _git(root, "rev-parse", f"{sha}^{{tree}}").decode().strip()


@dataclass
class Capture:
    root: Path
    meta: dict[str, Any]
    seal: str
    cases: dict[str, dict[str, Any]]
    clips: dict[str, dict[str, Any]]
    fields: dict[Key, dict[str, Any]]
    sources: dict[str, Any]
    files: dict[str, bytes]

    @property
    def binding(self) -> dict[str, Any]:
        return {name: self.meta[name] for name in BINDING}

    @cached_property
    def case_lines(self) -> dict[str, int]:
        return {case: i for i, case in enumerate(self.cases, 1)}

    @cached_property
    def json_outputs(self) -> dict[tuple[str, str], Any]:
        return {(case_id, channel): audit.load_json(self.clips[case_id][channel])
                for case_id, case in self.cases.items() for channel in ("stdout", "stderr")
                if case[f"{channel}_kind"] == "json"}

    def evidence(self, case: str, *, normalize_native_db: bool = True) -> dict[str, Any]:
        clip = self.clips[case]
        witness = {name: clip[name] for name in ("rc", "stdout", "stderr", "renderer")}
        if self.cases[case]["tty"]:
            witness["frame"] = clip["frame"]
        if "frame" in witness and normalize_native_db:
            fixture_db = (audit._frame_fixture_db(self.meta["native_fixture_db"])
                          if "native_fixture_db" in self.meta else None)
            for name in ("stdout", "stderr", "frame"):
                witness[name] = audit._normalize_native_db(clip[name], fixture_db)
        return witness


def _capture(path: Path, git: Path, lanes: set[str], bundle: Path | None = None, *,
             allow_pending_native: bool = False) -> Capture:
    meta, seal, files = audit.read_seal(path, "capture")
    sha = meta["source_sha"]
    if (meta["lane"] not in lanes or type(meta["real_peer_starts"]) is not int or meta["real_peer_starts"] != 0
            or not all(_sha256(meta[name]) for name in CONTRACT[:-1]) or type(meta["clock"]) not in (int, float)
            or meta["role"] != ("release" if sha == audit.RELEASE_SHA else "candidate")
            or meta["tree"] != _tree(git, sha)):
        raise ValueError("capture lane, role or exact Git tree mismatch")
    cases = _index(_rows(files["commands.jsonl"]), lambda row: row["id"])
    clips = _index(_rows(files["captures.jsonl"]), lambda row: row["id"])
    if not cases or list(cases) != list(clips):
        raise ValueError("missing or out-of-order command captures")
    if bundle is not None:
        sealed, checksum, inputs = audit.read_seal(bundle, "bundle")
        matrix = audit.load_json(inputs["cases.json"])
        inventory = audit.load_json(files["inventory.json"])
        expected = audit._select(audit.commands(matrix, inventory), meta["lane"])
        if meta.get("plan_source_map") is True:
            expected = [audit._plan_source_map(case) for case in expected]
        pending = meta.get("pending_native", [])
        missing_native = {case["id"] for case in expected
                          if allow_pending_native and case["tty"] and case["id"] not in cases}
        if (checksum != meta["bundle_sha256"] or audit._fixture_digest(inputs) != meta["fixture_sha256"]
                or sealed["clock"] != matrix["clock"] or sealed["clock"] != meta["clock"]
                or not isinstance(pending, list) or len(pending) != len(missing_native) or set(pending) != missing_native
                or [case for case in expected if case["id"] not in missing_native] != list(cases.values())):
            raise ValueError("capture does not cover the bundle's scenario inventory")
    if any(case["clock"] != meta["clock"] for case in cases.values()):
        raise ValueError("capture clock mismatch")
    audit._frames({"binding": {name: meta[name] for name in BINDING},
                   "frames": {key: clips[key] for key, case in cases.items() if case["tty"]}},
                  {name: meta[name] for name in BINDING}, list(cases.values()))
    if "native_fixture_db" in meta:
        audit._frame_fixture_db(meta["native_fixture_db"])
    sources = audit.load_json(files["sources.json"])
    if sources.keys() != {source for case in cases.values() for source in case["sources"]}:
        raise ValueError("capture source inventory mismatch")
    for source, locator in sources.items():
        audit._relative(source)
        data = files[locator["path"]]
        if (locator != {"path": f"source/{source}", "original_path": source, "source_sha": sha,
                        "lines": [1, len(data.splitlines())], "sha256": audit.digest(data)}
                or data != _git(git, "cat-file", "blob", f"{sha}:{source}")):
            raise ValueError(f"capture source digest or Git provenance mismatch: {source}")
    derived = []
    for line, (case_id, case) in enumerate(cases.items(), 1):
        clip = clips[case_id]
        if not case["tty"] and (clip["renderer"].get("tty") is not False
                                or clip["renderer"].get("mode") != "pipe"
                                or not clip["renderer"].get("platform")
                                or any(clip["renderer"].get(k) != case[k] for k in ("width", "height"))):
            raise ValueError("invalid pipe renderer witness")
        for path_key, instances in audit._observed_fields(case, clip).items():
            derived.append({"key": [(case["argv"] or ["root"])[0], case["lane"], case_id, path_key],
                            "instances": instances, "evidence": {"path": "captures.jsonl", "line": line},
                            "sources": case["sources"]})
    if _rows(files["fields.jsonl"]) != derived:
        raise ValueError("missing or changed emitted field keys or instances")
    return Capture(path, meta, seal, cases, clips, _index(derived, _key), sources, files)


class Unproved(ValueError):
    """The declared dependency graph cannot yet establish equivalence."""


def _symbol(value: Any) -> Symbol:
    path, name = value
    audit._relative(path)
    if name is not None and (not path.endswith(".py") or not all(x.isidentifier() for x in name.split("."))):
        raise ValueError("invalid qualified Python symbol")
    return path, name


class GitSymbols:
    def __init__(self, root: Path, sha: str):
        self.root = root
        self.sha = sha
        self.blobs: dict[str, str] = {}
        for record in _git(root, "ls-tree", "-rz", sha).decode().split("\0"):
            if record:
                metadata, path = record.split("\t", 1)
                mode, _, oid = metadata.split()
                if mode in {"100644", "100755"}:
                    self.blobs[path] = oid
        self.contents: dict[str, bytes] = {}
        self.python: dict[str, tuple[dict[str, ast.stmt], dict[str, str], bool]] = {}

    def blob(self, path: str) -> bytes:
        if path not in self.blobs:
            raise Unproved(f"missing regular Git blob: {path}")
        if path not in self.contents:
            self.contents[path] = _git(self.root, "cat-file", "blob", self.blobs[path])
        return self.contents[path]

    def module(self, path: str) -> tuple[dict[str, ast.stmt], dict[str, str], bool]:
        if path in self.python:
            return self.python[path]
        nodes: dict[str, ast.stmt] = {}
        imports: dict[str, str] = {}
        ambiguous: set[str] = set()
        wildcard = False

        def record(name: str, node: ast.stmt, target: str | None = None) -> None:
            if name in nodes:
                ambiguous.add(name)
            nodes[name] = node
            if target is not None:
                imports[name] = target

        def scan(body: list[ast.stmt], prefix: str = "") -> None:
            nonlocal wildcard
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = prefix + node.name
                    record(name, node)
                    if isinstance(node, ast.ClassDef):
                        scan(node.body, name + ".")
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name):
                            record(prefix + target.id, node)
                elif not prefix and isinstance(node, (ast.Import, ast.ImportFrom)):
                    module = ""
                    if isinstance(node, ast.ImportFrom):
                        parent = path.split("/")[:-1]
                        base = parent[:len(parent) - node.level + 1] if node.level else []
                        module = ".".join([*base, node.module or ""]).strip(".")
                    for item in node.names:
                        if item.name == "*":
                            wildcard = True
                            continue
                        target = f"{module}.{item.name}" if module else item.name
                        local = item.asname or item.name.split(".")[0]
                        record(local, node, target if item.asname or isinstance(node, ast.ImportFrom) else local)
                elif not prefix and not isinstance(node, ast.Expr):
                    # Conditional declarations can shadow any referenced module global.
                    for child in ast.walk(node):
                        if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                            ambiguous.add(child.id)
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            ambiguous.add(child.name)
                        if isinstance(child, (ast.Import, ast.ImportFrom)):
                            for alias in child.names:
                                ambiguous.add(alias.asname or alias.name.split(".")[0])
                            wildcard |= any(alias.name == "*" for alias in child.names)

        try:
            scan(ast.parse(self.blob(path)).body)
        except SyntaxError as exc:
            raise Unproved(f"cannot resolve Python dependencies in {path}") from exc
        for name in ambiguous:
            nodes.pop(name, None)
            imports.pop(name, None)
        self.python[path] = nodes, imports, wildcard
        return self.python[path]

    def imported(self, qualified: str) -> Symbol | None:
        parts = qualified.split(".")
        for count in range(len(parts), 0, -1):
            stem = "/".join(parts[:count])
            for path in (f"{stem}.py", f"{stem}/__init__.py"):
                if path in self.blobs:
                    suffix = ".".join(parts[count:])
                    return path, suffix or None
        return None

    def resolve(self, symbol: Symbol) -> tuple[str, set[Symbol], set[str]]:
        path, name = symbol
        raw = self.blob(path)
        if name is None:
            return audit.digest(raw), set(), set()
        nodes, imports, wildcard = self.module(path)
        node = nodes.get(name)
        if node is None:
            raise Unproved(f"missing or ambiguous symbol: {path}:{name}")
        lines = raw.splitlines(keepends=True)
        start = min([node.lineno, *(dec.lineno for dec in getattr(node, "decorator_list", ()))])
        fingerprint = audit.digest(b"".join(lines[start - 1:node.end_lineno]))
        if name in imports:
            alternate = self.imported(imports[name])
            return fingerprint, {alternate} if alternate is not None and alternate[1] is not None else set(), set()
        children = list(ast.walk(node))
        locals_ = {n.arg for n in children if isinstance(n, ast.arg)}
        locals_.update(n.id for n in children if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        for item in children:
            if isinstance(item, ast.Global):
                locals_.difference_update(item.names)
        definition_scope: set[ast.AST] = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definition_scope.update(ast.walk(node.args))
            for expression in [*node.decorator_list, node.returns]:
                if expression is not None:
                    definition_scope.update(ast.walk(expression))
        if isinstance(node, ast.ClassDef):
            for base in [*node.bases, *node.keywords, *node.decorator_list]:
                definition_scope.update(ast.walk(base))
        calls = {n.func for n in children if isinstance(n, ast.Call)}
        attributes = {n.value for n in children if isinstance(n, ast.Attribute)}
        edges: set[Symbol] = set()
        unresolved = {"<module wildcard imports>"} if wildcard else set()
        for ref in children:
            if ref in attributes or not (ref in calls or isinstance(ref, (ast.Name, ast.Attribute))
                                         and isinstance(ref.ctx, ast.Load)):
                continue
            reference = ast.unparse(ref)
            first, _, suffix = reference.partition(".")
            local = first in locals_ and ref not in definition_scope
            if first in imports and not local:
                edges.add((path, first))
                target = self.imported(".".join(filter(None, (imports[first], suffix))))
                if target is not None:
                    target_path, target_name = target
                    if target_name is not None and target_name in self.module(target_path)[0]:
                        edges.add(target)
                        continue
            elif not local and first in nodes:
                if reference in nodes:
                    edges.add((path, reference))
                    continue
                edges.add((path, first))
            elif (first in {"self", "cls"} and "." in name
                  and (method := f"{name.rsplit('.', 1)[0]}.{suffix}") in nodes):
                # Record the local method and require a witness for runtime overrides.
                edges.add((path, method))
            elif not suffix and isinstance(ref, ast.Name) and (local and ref not in calls
                                                              or first in SAFE_BUILTINS and not wildcard):
                continue
            unresolved.add(reference)
        return fingerprint, edges, unresolved


def _closure(view: GitSymbols, declaration: dict[str, Any], field: dict[str, Any]) -> list[dict[str, Any]]:
    roots = set(map(_symbol, declaration["roots"]))
    declared = set(map(_symbol, declaration["dependencies"]))
    semantics = declaration["semantics"]
    if (not roots or not roots <= declared or any(name is None or path not in field["sources"] for path, name in roots)
            or semantics.keys() != SEMANTICS or semantics["scenario"] != field["key"][2]
            or any(value is None or value == "" for value in semantics.values())):
        raise Unproved("incomplete root symbols or field semantics")
    witnesses = defaultdict(dict)
    for edge in declaration["witnesses"]:
        source, reference = _symbol(edge["from"]), edge["reference"]
        targets = set(map(_symbol, edge["to"]))
        if source not in declared or not isinstance(reference, str) or not reference or not targets:
            raise Unproved("invalid dependency witness edge")
        if reference in witnesses[source] or not targets <= declared:
            raise Unproved(f"duplicate or undeclared witness target: {reference}")
        witnesses[source][reference] = targets
    pending, reached = set(roots), {}
    while pending:
        symbol = min(pending, key=audit.json_bytes)
        pending.remove(symbol)
        if symbol not in declared:
            raise Unproved(f"undeclared dependency: {symbol}")
        digest, edges, unresolved = view.resolve(symbol)
        supplied = witnesses[symbol]
        if missing := unresolved - supplied.keys():
            raise Unproved(f"unwitnessed references in {symbol}: {', '.join(sorted(missing))}")
        edges.update(target for targets in supplied.values() for target in targets)
        reached[symbol] = {"symbol": list(symbol), "sha256": digest,
                           "edges": [list(edge) for edge in sorted(edges, key=audit.json_bytes)]}
        pending.update(edges - reached.keys())
    if reached.keys() != declared:
        raise Unproved("unreachable declared dependencies")
    return [reached[symbol] for symbol in sorted(reached, key=audit.json_bytes)]


def _same_contract(left: Capture, right: Capture) -> bool:
    return all(left.meta[name] == right.meta[name] for name in CONTRACT)


def _annotation_paths(paths: Sequence[Path], captures: list[Capture], columns: list[str]) -> Iterator[tuple[Capture, str, dict[str, Any]]]:
    by_seal = {capture.seal: capture for capture in captures}
    is_field = columns == audit.A_COLUMNS
    for path in paths:
        meta, seal, files = audit.read_seal(path, "ingest")
        header = audit.load_json(files["header.json"])
        capture = by_seal.get(header.get("capture_sha256"))
        rows = _rows(files["annotations.jsonl"])
        if (capture is None or header["columns"] != columns or header["schema_version"] != audit.VERSION
                or header["source_sha"] != capture.meta["source_sha"]
                or header["manifest_sha256"] != capture.meta["bundle_sha256"]
                or not header["lane"].startswith("A" if is_field else "B")
                or not rows or len(rows) != meta["count"] or not _sha256(meta["packet_sha256"])
                or not _sha256(meta["reply_sha256"])):
            raise ValueError("annotation capture, schema or ingest receipt mismatch")
        # Ingest preserves every assignment, so the capture can reconstruct the
        # packet's batch-local source IDs and clip lines from those assignments.
        case_ids = [_key(row)[2] if is_field else row["case"]["id"] for row in rows]
        sources = sorted({source for case_id in case_ids for source in capture.cases[case_id]["sources"]})
        lines = sorted({capture.case_lines[case_id] for case_id in case_ids})
        packet_sources = {source: f"s{i}" for i, source in enumerate(sources, 1)}
        packet_lines = {line: i for i, line in enumerate(lines, 1)}
        for row, case_id in zip(rows, case_ids, strict=True):
            case = capture.cases[case_id]
            line = capture.case_lines[case_id]
            evidence = row["evidence"]
            if (evidence["source_sha"] != header["source_sha"] or evidence["capture_sha256"] != capture.seal
                    or evidence["path"] != "clips.jsonl" or type(evidence["line"]) is not int or evidence["line"] < 1
                    or evidence["original_line"] != line):
                raise ValueError("annotation evidence does not identify the captured case")
            expected_sources = [packet_sources[path] for path in case["sources"]]
            if is_field:
                field = capture.fields[_key(row)]
                source = row["source"]["original_path"]
                if (case["lane"] != header["lane"] or field["evidence"]["line"] != line
                        or evidence["line"] != packet_lines[line] or row["instances"] != field["instances"]
                        or row["sources"] != expected_sources
                        or source not in field["sources"] or row["source"] != capture.sources[source]
                        or meta["defects"]):
                    raise ValueError("field annotation source or instance provenance mismatch")
                audit._rule(row["rule"])
            else:
                finding = row["finding"]
                if (row["case"] != case or row["sources"] != expected_sources
                        or evidence["line"] != packet_lines[line] or row["verdict"] not in {"pass", "defect"}
                        or (row["verdict"] == "pass") != (finding is None)):
                    raise ValueError("invalid visual annotation provenance")
                if finding is not None and (not isinstance(finding, dict) or finding.keys() != {"id", "detail"}
                                            or not audit._identifier(finding["id"])
                                            or not isinstance(finding["detail"], str) or not finding["detail"].strip()):
                    raise ValueError("invalid defect finding")
            yield capture, seal, row


def _field_shape(capture: Capture, key: Key) -> dict[str, Any]:
    field = capture.fields[key]
    case, clip = capture.cases[key[2]], capture.clips[key[2]]
    channel = re.split(r"[/\[]", key[3], maxsplit=1)[0]
    shapes = []
    if channel in {"stdout", "stderr"} and case[f"{channel}_kind"] == "json":
        data = capture.json_outputs[key[2], channel]
        for pointer in field["instances"]:
            value = data
            for part in pointer.split("/")[1:]:
                part = part.replace("~1", "/").replace("~0", "~")
                value = value[int(part)] if isinstance(value, list) else value[part]
            shapes.append(type(value).__name__)
    return {"case_sha256": audit.digest(audit.json_bytes(case)), "renderer": clip["renderer"],
            "instances": field["instances"], "types": shapes}


def _ledger(path: Path, git: Path) -> tuple[dict[str, Any], str, dict[Key, dict[str, Any]]]:
    meta, seal, files = audit.read_seal(path, "field-ledger")
    if (meta["tree"] != _tree(git, meta["source_sha"]) or not _sha256(meta["capture_sha256"])
            or not all(_sha256(meta[name]) for name in CONTRACT[:-1])
            or type(meta["clock"]) not in (int, float)):
        raise ValueError("ledger capture or Git tree mismatch")
    rows = _index(_rows(files["ledger.jsonl"]), _key)
    if not rows or meta["count"] != len(rows):
        raise ValueError("incomplete field ledger")
    return meta, seal, rows


def _field_delta(baseline: Path, capture: Capture, git: Path, declarations: dict[Key, Any] | None = None
                 ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[Key, dict[str, Any]]]:
    meta, ledger_sha, old = _ledger(baseline, git)
    matching_contract = all(meta[name] == capture.meta[name] for name in CONTRACT)
    previous_view = current_view = None
    delta = []
    for key in sorted(old.keys() | capture.fields.keys()):
        entry: dict[str, Any] = {"key": list(key)}
        if key not in capture.fields:
            status = "removed"
        elif key not in old:
            status = "new"
        elif not matching_contract or old[key]["shape"] != _field_shape(capture, key):
            status = "changed"
        elif old[key]["declaration"] is None:
            status = "unproved"
        else:
            declaration = old[key]["declaration"]
            if previous_view is None:
                previous_view = GitSymbols(git, meta["source_sha"])
                current_view = GitSymbols(git, capture.meta["source_sha"])
            assert current_view is not None
            try:
                before = _closure(previous_view, declaration, old[key])
                if before != old[key]["symbols"]:
                    raise ValueError("baseline ledger symbol digest mismatch")
                after = _closure(current_view, declaration, capture.fields[key])
                entry.update(before_symbols=before, after_symbols=after)
                status = "reuse" if before == after else "changed"
            except Unproved as exc:
                status = "unproved"
                entry["reason"] = str(exc)
        if status == "reuse" and declarations and key in declarations and declarations[key] != old[key]["declaration"]:
            status = "changed"
            entry["declaration_sha256"] = audit.digest(audit.json_bytes(declarations[key]))
        delta.append({**entry, "status": status})
    binding = {**capture.binding, "capture_sha256": capture.seal, "baseline_sha256": ledger_sha,
               "baseline_source_sha": meta["source_sha"], "baseline_tree": meta["tree"]}
    return binding, delta, old


def _delta_files(capture: Capture, delta: list[dict[str, Any]]) -> dict[str, bytes]:
    wanted = {_key(row) for row in delta if row["status"] in {"new", "changed", "unproved"}}
    files = {"delta.jsonl": audit.json_lines(delta)}
    for lane in ("A1", "A2"):
        # F0a packet assignment IDs are the global ordinals in this capture.
        files[f"assignments-{lane}.json"] = audit.json_bytes([
            f"k{i}" for i, key in enumerate(capture.fields, 1) if key in wanted and key[1] == lane])
    return files


def _field_capture(path: Path, git: Path, bundle: Path | None = None) -> Capture:
    capture = _capture(path, git, {"A"}, bundle)
    if {case["lane"] for case in capture.cases.values()} != {"A1", "A2"}:
        raise ValueError("full A capture must cover A1 and A2")
    return capture


def _read_key_rows(path: Path | None) -> dict[Key, Any]:
    return _index(_rows(audit._checked_path(path, directory=False).read_bytes()), _key) if path else {}


def field_diff(baseline: Path, capture: Path, out: Path, git: Path = audit.ROOT,
               bindings: Path | None = None) -> dict[str, Any]:
    current = _field_capture(capture, git)
    binding, delta, _ = _field_delta(baseline, current, git, _read_key_rows(bindings))
    seal = audit._publish(audit._outside(out, baseline, capture, git), "field-delta", binding,
                          _delta_files(current, delta))
    return {**binding, "digest": seal,
            "counts": {name: sum(row["status"] == name for row in delta)
                       for name in ("reuse", "new", "changed", "unproved", "removed")}}


def _field_rows(current: Capture, git: Path, old: dict[Key, dict[str, Any]], delta: list[dict[str, Any]],
                ingests: Sequence[Path], partitions: list[Capture], declarations: dict[Key, Any],
                removals: dict[Key, Any]) -> list[dict[str, Any]]:
    reread = {_key(row) for row in delta if row["status"] in {"new", "changed", "unproved"}}
    removed = {_key(row) for row in delta if row["status"] == "removed"}
    if removed != removals.keys() or any(not isinstance(row["reason"], str) or not row["reason"].strip()
                                        for row in removals.values()):
        raise ValueError("every removed key requires its approved contract reason")
    fresh = {}
    for capture, seal, note in _annotation_paths(ingests, [current, *partitions], audit.A_COLUMNS):
        key = _key(note)
        if (key not in reread or key in fresh or capture.binding != current.binding
                or _field_shape(capture, key) != _field_shape(current, key)
                or capture.evidence(key[2]) != current.evidence(key[2])):
            raise ValueError(f"duplicate, stale or unexpected field annotation: {key}")
        fresh[key] = (seal, note)
    if fresh.keys() != reread or declarations.keys() - current.fields.keys():
        raise ValueError(f"missing required current field annotations or unexpected binding: {sorted(reread - fresh.keys())}")
    view = GitSymbols(git, current.meta["source_sha"]) if declarations else None
    result = []
    for entry in delta:
        key = _key(entry)
        if key in removed:
            continue
        field = current.fields[key]
        if entry["status"] == "reuse":
            prior = old[key]
            source, rule, declaration, symbols, ingest = (prior["source"]["original_path"], prior["rule"],
                                                           prior["declaration"], entry["after_symbols"],
                                                           prior["ingest_sha256"])
        else:
            ingest, note = fresh[key]
            source, rule, declaration = note["source"]["original_path"], note["rule"], declarations.get(key)
            if declaration is not None:
                assert view is not None
                if not any(path == source for path, _ in map(_symbol, declaration["roots"])):
                    raise ValueError("accepted source is absent from the declared root symbols")
                symbols = _closure(view, declaration, field)
            else:
                symbols = []
        result.append({**field, "shape": _field_shape(current, key), "source": current.sources[source],
                       "rule": rule, "declaration": declaration, "symbols": symbols, "ingest_sha256": ingest})
    if {_key(row) for row in result} != current.fields.keys():
        raise ValueError("ledger does not cover the current field instances")
    return result


def field_check(capture: Path, out: Path, *, git: Path = audit.ROOT, baseline: Path | None = None,
                delta: Path | None = None, ingests: Sequence[Path] = (), annotation_captures: Sequence[Path] = (),
                bindings: Path | None = None, removals: Path | None = None) -> dict[str, Any]:
    current = _field_capture(capture, git)
    if (baseline is None) != (delta is None):
        raise ValueError("field-check requires both baseline and delta for replay")
    old = {}
    lineage = {}
    declarations, removal_records = _read_key_rows(bindings), _read_key_rows(removals)
    if baseline is not None:
        assert delta is not None
        binding, changes, old = _field_delta(baseline, current, git, declarations)
        recorded, delta_sha, files = audit.read_seal(delta, "field-delta")
        if any(recorded.get(key) != value for key, value in binding.items()) or files != _delta_files(current, changes):
            raise ValueError("stale or wrong field delta digest")
        lineage = {"baseline_sha256": binding["baseline_sha256"], "delta_sha256": delta_sha}
    else:
        changes = [{"key": list(key), "status": "new"} for key in sorted(current.fields)]
    partitions = [_capture(path, git, {"A", "A1", "A2"}) for path in annotation_captures]
    rows = _field_rows(current, git, old, changes, ingests, partitions, declarations, removal_records)
    meta = {**current.binding, **lineage, "capture_sha256": current.seal, "count": len(rows)}
    roots = [git, capture, *ingests, *annotation_captures]
    roots.extend(path for path in (baseline, delta) if path is not None)
    seal = audit._publish(audit._outside(out, *roots), "field-ledger", meta, {
        "ledger.jsonl": audit.json_lines(rows), "removals.jsonl": audit.json_lines(list(removal_records.values())),
    })
    return {**meta, "digest": seal}


def _visual_identity(capture: Capture, case_id: str) -> str:
    case = capture.cases[case_id]
    return audit.digest(audit.json_bytes({"case": case, "output": capture.evidence(case_id),
                                        "sources": {path: capture.sources[path]["sha256"] for path in case["sources"]}}))


def _sha_sensitive(capture: Capture, case_id: str) -> bool:
    sha = capture.meta["source_sha"]
    return (bool(capture.cases[case_id].get("sha_derived"))
            or sha[:7] in audit.json_bytes(capture.evidence(case_id, normalize_native_db=False)).decode().lower())


VisualNote = tuple[Capture, str, dict[str, Any]]
WaiverKey = tuple[str, str]


def _visual_notes(paths: Sequence[Path], captures: list[Capture]) -> dict[str, VisualNote]:
    return _index(_annotation_paths(paths, captures, audit.B_COLUMNS), lambda item: item[2]["case"]["id"])


def _load_waivers(path: Path) -> tuple[dict[WaiverKey, dict[str, str]], bytes]:
    raw = audit._checked_path(path, directory=False).read_bytes()
    rows = audit.load_json(raw)
    if not isinstance(rows, list):
        raise ValueError("visual waivers must be a JSON list")
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != {"case", "defect", "issue", "reason"}
                or any(not isinstance(value, str) or not value.strip() for value in row.values())
                or not audit._identifier(row["defect"]) or not re.fullmatch(r"#[1-9][0-9]*", row["issue"])):
            raise ValueError("invalid visual waiver: expected case, defect, #issue and non-empty reason")
    return _index(rows, lambda row: (row["case"], row["defect"])), raw


def _verdict_evidence(entry: VisualNote) -> dict[str, str]:
    capture, seal, note = entry
    result = {"capture_sha256": capture.seal, "ingest_sha256": seal,
              "source_sha": capture.meta["source_sha"], "verdict": note["verdict"]}
    if note["finding"] is not None:
        result["defect"] = note["finding"]["id"]
    return result


def _covered_verdict(entry: VisualNote, waivers: dict[WaiverKey, dict[str, str]]) -> dict[str, Any] | None:
    evidence: dict[str, Any] = _verdict_evidence(entry)
    if evidence["verdict"] == "pass":
        return evidence
    key = (entry[2]["case"]["id"], evidence["defect"])
    if key not in waivers:
        return None
    evidence["waiver"] = waivers[key]
    return evidence


def _reviewed_coverage(reviewed: Capture, verdicts: Sequence[Path], partitions: list[Capture],
                       baseline: Sequence[Path], waivers: dict[WaiverKey, dict[str, str]],
                       *, exact_capture: bool = False) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    histories: dict[str, list[VisualNote]] = defaultdict(list)
    for paths, captures in ((baseline, partitions), (verdicts, [reviewed])):
        for path in paths:
            for case_id, entry in _visual_notes([path], captures).items():
                histories[case_id].append(entry)
    result = {}
    superseded = []
    for case_id in sorted(reviewed.cases):
        identity = _visual_identity(reviewed, case_id)
        history = histories[case_id]
        for index in reversed(range(len(history))):
            capture, seal, _ = history[index]
            if (not _same_contract(capture, reviewed) or _visual_identity(capture, case_id) != identity
                    or (capture.meta["source_sha"] != reviewed.meta["source_sha"] and _sha_sensitive(capture, case_id))):
                continue
            if exact_capture and capture.seal != reviewed.seal:
                break
            covered = _covered_verdict(history[index], waivers)
            if covered is not None:
                result[case_id] = covered
            superseded.extend({"case": case_id, **_verdict_evidence(entry), "superseded_by_ingest_sha256": seal}
                              for entry in history[:index])
            break
    if result.keys() != reviewed.cases.keys():
        raise ValueError(f"missing clean reviewed visual verdicts: {sorted(reviewed.cases.keys() - result.keys())}")
    return result, superseded


def _merge_binding(record: dict[str, Any], git: Path, expect_sha: str) -> dict[str, str]:
    reviewed, merged = record["reviewed_sha"], record["merged_sha"]
    # Like release CI, bind the recorded source and target identities to actual
    # Git trees. Its hosted PR/CI lookup proves a synthetic test checkout, which
    # carries different authority from a reviewed visual capture.
    if merged != expect_sha:
        raise ValueError("merge binding must name the expected SHA")
    reviewed_tree, merged_tree = _tree(git, reviewed), _tree(git, merged)
    if (record["reviewed_tree"], record["merged_tree"]) != (reviewed_tree, merged_tree):
        raise ValueError("merge receipt tree mismatch")
    binding = {"reviewed_sha": reviewed, "reviewed_tree": reviewed_tree, "merged_sha": merged, "merged_tree": merged_tree}
    if reviewed == merged:
        return {**binding, "binding_kind": "release-cut"}
    parents = _git(git, "rev-list", "--parents", "-n", "1", merged).decode().split()
    if len(parents) != 2:
        raise ValueError("expected a single-parent squash commit")
    return binding


def _visual_delta(reviewed: Capture, current: Capture, accepted: dict[str, dict[str, Any]],
                  fresh: dict[str, VisualNote], merged_sha: str,
                  waivers: dict[WaiverKey, dict[str, str]]) -> list[dict[str, Any]]:
    delta = []
    for case_id in sorted(reviewed.cases.keys() | current.cases.keys()):
        if case_id not in current.cases:
            delta.append({"id": case_id, "status": "removed", "before_sha256": _visual_identity(reviewed, case_id)})
            continue
        after = _visual_identity(current, case_id)
        before = _visual_identity(reviewed, case_id) if case_id in reviewed.cases else None
        same = (_same_contract(reviewed, current) and before == after
                and (merged_sha == reviewed.meta["source_sha"] or not _sha_sensitive(reviewed, case_id)))
        item = {"id": case_id, "before_sha256": before, "after_sha256": after}
        if same:
            if case_id in fresh:
                raise ValueError(f"merged delta verdict has an unexpected case: {case_id}")
            item.update(status="reuse", verdict=accepted[case_id])
        elif case_id in fresh and (covered := _covered_verdict(fresh[case_id], waivers)) is not None:
            item.update(status="reviewed", verdict=covered)
        else:
            item["status"] = "pending"
        delta.append(item)
    return delta


def merged_b(bundle: Path, review: Path, verdicts: Sequence[Path], merge: Path, candidate: Path, expect_sha: str,
             out: Path, *, merged_capture: Path | None = None, delta_verdicts: Sequence[Path] = (),
             frames: Path | None = None, read_root: Path | None = None, waivers: Path | None = None) -> dict[str, Any]:
    git, _, _ = audit._checkout(candidate, expect_sha)
    binding = _merge_binding(_json(merge), git, expect_sha)
    release_cut = binding.get("binding_kind") == "release-cut"
    review_path = review
    partitions: list[Capture] = []
    baseline: list[Path] = []
    if not review.is_dir():
        index = _json(review)
        review_path = _indexed_path(review, index["capture"])
        partitions = [_capture(_indexed_path(review, name), git, {"B", "B1a", "B1b", "B1b1", "B1b2"}, bundle,
                               allow_pending_native=True)
                      for name in index.get("annotation_captures", [])]
        baseline = [_indexed_path(review, name) for name in index.get("verdicts", [])]
    reviewed = _capture(review_path, git, {"B"}, bundle)
    if (reviewed.meta["source_sha"], reviewed.meta["tree"]) != (binding["reviewed_sha"], binding["reviewed_tree"]):
        raise ValueError("review capture does not match the merge binding")
    waiver_rows, waiver_bytes = _load_waivers(waivers) if waivers is not None else ({}, None)
    accepted, superseded = _reviewed_coverage(reviewed, verdicts, [reviewed, *partitions], baseline,
                                             waiver_rows, exact_capture=release_cut)
    ingest_paths = [path.absolute() for path in (*verdicts, *baseline)]
    if len(set(ingest_paths)) != len(ingest_paths):
        raise ValueError("the same visual verdict ingest is listed more than once")
    roots = [git, bundle, review_path, *verdicts, *baseline, *delta_verdicts, *(c.root for c in partitions)]
    if merged_capture is not None:
        roots.append(merged_capture)
    out = audit._outside(out, *roots)
    if read_root is not None:
        if out == read_root.absolute() or out.is_relative_to(read_root.absolute()) or read_root.absolute().is_relative_to(out):
            raise ValueError("merged proof and reader packet roots overlap")
        read_root = audit._outside(read_root, *roots)
    protocol_changed = reviewed.meta["protocol_sha256"] != audit.digest(audit.KIT.read_bytes())
    if release_cut and protocol_changed:
        raise ValueError("release cut requires a review capture with the current protocol")
    recapture = not release_cut and (binding["reviewed_tree"] != binding["merged_tree"] or protocol_changed
                                     or any(_sha_sensitive(reviewed, case_id) for case_id in reviewed.cases))
    if delta_verdicts and merged_capture is None:
        raise ValueError("use the same sealed merged capture when replaying its delta verdicts")
    staging = TemporaryDirectory(prefix="residual-merged-", dir=out.parent) if recapture and merged_capture is None else nullcontext()
    with staging as scratch:
        if scratch is not None:
            capture_path = Path(scratch) / "capture"
            audit.capture(bundle, "B", capture_path, git, expect_sha, frames=frames)
        else:
            capture_path = merged_capture
        current = _capture(capture_path, git, {"B"}, bundle) if capture_path is not None else reviewed
        if release_cut and current.seal != reviewed.seal:
            raise ValueError("release cut requires the same sealed review and merged capture")
        if current is not reviewed and (current.meta["source_sha"], current.meta["tree"]) != (expect_sha, binding["merged_tree"]):
            raise ValueError("recapture does not match the expected squash SHA and tree")
        fresh = _visual_notes(delta_verdicts, [current])
        delta = _visual_delta(reviewed, current, accepted, fresh, expect_sha, waiver_rows)
        final_verdicts = {row["id"]: row["verdict"] for row in delta if "verdict" in row}
        earlier_defects = {(case_id, verdict["defect"]) for case_id, verdict in accepted.items() if "defect" in verdict}
        earlier_defects.update((row["case"], row["defect"]) for row in superseded if "defect" in row)
        retired, unused = [], []
        for key, waiver in sorted(waiver_rows.items()):
            verdict = final_verdicts.get(key[0], {})
            if verdict.get("verdict") == "pass" and key in earlier_defects:
                retired.append({"waiver": waiver, "verdict": verdict})
            elif verdict.get("waiver") != waiver:
                unused.append(key)
        if unused:
            raise ValueError(f"unused visual waivers: {unused}")
        pending = [row["id"] for row in delta if row["status"] == "pending"]
        meta = {**binding, **{name: current.meta[name] for name in CONTRACT}, "status": "hold" if pending else "pass",
                "review_capture_sha256": reviewed.seal, "capture_sha256": current.seal,
                "capture_source_sha": current.meta["source_sha"], "count": len(current.cases), "pending": len(pending)}
        files = {"cases.jsonl": audit.json_lines(delta), "assignments.json": audit.json_bytes(pending),
                 "inventory.json": current.files["inventory.json"], "commands.jsonl": current.files["commands.jsonl"]}
        if superseded:
            files["superseded.jsonl"] = audit.json_lines(superseded)
        if waiver_bytes is not None:
            meta["waivers_sha256"] = audit.digest(waiver_bytes)
            files["waivers.json"] = waiver_bytes
        if retired:
            meta["retired_waivers"] = len(retired)
            files["retired_waivers.jsonl"] = audit.json_lines(retired)
        if scratch is not None:
            # Keep the original manifest bytes so packet and replay share the seal.
            files.update({f"capture/{name}": data for name, data in current.files.items()})
            files[f"capture/{audit.MANIFEST}"] = audit.read_locator(current.root, audit.MANIFEST)
        seal = audit._publish(out, "merged-b", meta, files)
        if pending and read_root is not None:
            packet_capture = out / "capture" if scratch is not None else current.root
            audit.packet(packet_capture, read_root, "Bm", "merged", out / "assignments.json")
    return {**meta, "digest": seal}


def _workflow(capture: Capture, receipt: dict[str, Any]) -> dict[str, list[dict[str, int]]]:
    cases = list(capture.cases)
    decisions = receipt["decisions"]
    rows = _rows(capture.files["measurements.jsonl"])
    if (receipt["capture_sha256"] != capture.seal or set(cases) != set(audit.TASKS) or decisions.keys() != set(cases)
            or capture.meta["tasks_sha256"] != audit.digest(audit.json_lines(list(capture.cases.values())))
            or [row["id"] for row in rows] != cases + cases[::-1]):
        raise ValueError("workflow receipt, task contract or forward/reverse schedule mismatch")
    amounts: defaultdict[str, list[dict[str, int]]] = defaultdict(list)
    for i, row in enumerate(rows):
        case = row["id"]
        decision = decisions[case]
        if (decision["verdict"] != "pass" or any(not isinstance(decision[name], str) or not decision[name].strip()
                                                for name in ("decision", "reason"))):
            raise ValueError(f"workflow decision requires a verified pass: {case}")
        if i < len(cases) and row != capture.clips[case]:
            raise ValueError("workflow display capture differs from its measurement")
        audit._observed_fields(capture.cases[case], row)
        if (any(type(row[name]) is not int or row[name] < 0 for name in ("elapsed_ns", "reads", "consumed_bytes"))
                or row["reads"] < 1 or row["renderer"] != capture.clips[case]["renderer"]):
            raise ValueError(f"invalid workflow metrics or renderer: {case}")
        amounts[case].append({name: row[name] for name in ("reads", "consumed_bytes", "elapsed_ns")})
    return dict(amounts)


def _paired(release: Capture, candidate: Capture, expect_sha: str, release_receipt: dict[str, Any],
            candidate_receipt: dict[str, Any]) -> tuple[dict[str, list[dict[str, int]]], dict[str, list[dict[str, int]]]]:
    if (release.meta["role"] != "release" or release.meta["source_sha"] != audit.RELEASE_SHA
            or candidate.meta["role"] != "candidate" or candidate.meta["source_sha"] != expect_sha
            or expect_sha == audit.RELEASE_SHA or not _same_contract(release, candidate)
            or release.cases != candidate.cases or release.meta["tasks_sha256"] != candidate.meta["tasks_sha256"]):
        raise ValueError("paired workflows require the pinned release and exact candidate with matching contracts")
    return _workflow(release, release_receipt), _workflow(candidate, candidate_receipt)


def _verified_ledger(path: Path, fields: Capture, git: Path) -> str:
    meta, seal, rows = _ledger(path, git)
    if (any(meta[name] != value for name, value in fields.binding.items())
            or meta["capture_sha256"] != fields.seal or rows.keys() != fields.fields.keys()):
        raise ValueError("full candidate ledger keys or exact capture mismatch")
    view = None
    for key, field in fields.fields.items():
        row = rows[key]
        source = row["source"]["original_path"]
        if (any(row[name] != value for name, value in field.items()) or row["shape"] != _field_shape(fields, key)
                or source not in field["sources"] or row["source"] != fields.sources[source] or not _sha256(row["ingest_sha256"])):
            raise ValueError(f"candidate ledger field provenance or instance mismatch: {key}")
        audit._rule(row["rule"])
        if row["declaration"] is not None:
            if view is None:
                view = GitSymbols(git, fields.meta["source_sha"])
            if _closure(view, row["declaration"], field) != row["symbols"]:
                raise ValueError(f"candidate ledger symbol digest mismatch: {key}")
        elif row["symbols"]:
            raise ValueError(f"unexpected unbound symbol digests: {key}")
    return seal


def _verified_visual(path: Path, fields: Capture, bundle: Path | None = None) -> str:
    meta, seal, files = audit.read_seal(path, "merged-b")
    rows = _index(_rows(files["cases.jsonl"]), lambda row: row["id"])
    visible = [row for row in rows.values() if row["status"] != "removed"]
    commands = _index(_rows(files["commands.jsonl"]), lambda row: row["id"])
    if bundle is not None:
        _, bundle_sha, inputs = audit.read_seal(bundle, "bundle")
        matrix, inventory = audit.load_json(inputs["cases.json"]), audit.load_json(files["inventory.json"])
        if (bundle_sha != meta["bundle_sha256"]
                or audit._select(audit.commands(matrix, inventory), "B") != list(commands.values())):
            raise ValueError("merged visual case inventory does not match the sealed bundle")
    if (meta["status"] != "pass" or meta["pending"] != 0 or audit.load_json(files["assignments.json"]) != []
            or meta["merged_sha"] != fields.meta["source_sha"] or meta["merged_tree"] != fields.meta["tree"]
            or any(meta[name] != fields.meta[name] for name in CONTRACT) or meta["count"] != len(visible)
            or {row["id"] for row in visible} != commands.keys()
            or not visible or any(row["status"] not in {"reuse", "reviewed"} or not _sha256(row["after_sha256"])
                                  or not _sha256(row["verdict"]["ingest_sha256"]) for row in visible)):
        raise ValueError("merged visual coverage is held or belongs to another capture contract or SHA")
    if meta.get("binding_kind") is not None or meta.get("reviewed_sha") == meta["merged_sha"]:
        if (meta.get("binding_kind") != "release-cut"
                or meta["reviewed_sha"] != meta["merged_sha"]
                or meta["reviewed_tree"] != meta["merged_tree"]
                or meta["review_capture_sha256"] != meta["capture_sha256"]
                or meta["capture_source_sha"] != meta["merged_sha"]
                or any(row["verdict"]["capture_sha256"] != meta["capture_sha256"]
                       or row["verdict"]["source_sha"] != meta["merged_sha"] for row in visible)):
            raise ValueError("invalid release-cut visual binding")
    return seal


def verify(bundle: Path, inputs: Path, out: Path, git: Path = audit.ROOT) -> dict[str, Any]:
    index = _json(inputs)
    stage, sha, components = index["stage"], index["candidate_sha"], index["components"]
    if stage not in {"A5", "A6"} or not components or not isinstance(components, dict):
        raise ValueError("verify requires an A5/A6 stage and component integration SHAs")
    tree = _tree(git, sha)
    for component in components.values():
        _tree(git, component)
        _git(git, "merge-base", "--is-ancestor", component, sha)
    release_path, candidate_path = (_indexed_path(inputs, index[role]["capture"]) for role in ("release", "candidate"))
    release = _capture(release_path, git, {"workflow"}, bundle)
    candidate = _capture(candidate_path, git, {"workflow"}, bundle)
    before, after = _paired(release, candidate, sha, index["release"], index["candidate"])
    increases = {case for case in before if any(new[name] > old[name]
                 for old, new in zip(before[case], after[case], strict=True) for name in ("reads", "consumed_bytes"))}
    approvals = index.get("tradeoffs", {})
    if increases - approvals.keys() or approvals.keys() - before.keys() or any(
            not isinstance(reason, str) or not reason.strip() for reason in approvals.values()):
        raise ValueError(f"owner approval missing for workflow read/byte increases: {sorted(increases - approvals.keys())}")
    fields = _field_capture(_indexed_path(inputs, index["fields"]), git, bundle)
    if fields.binding != candidate.binding:
        raise ValueError("candidate field and workflow capture bindings differ")
    ledger = _indexed_path(inputs, index["ledger"])
    ledger_sha = _verified_ledger(ledger, fields, git)
    roots = [git, bundle, release_path, candidate_path, fields.root, ledger]
    visual_sha = None
    if stage == "A6":
        visual = _indexed_path(inputs, index["merged_b"])
        visual_sha = _verified_visual(visual, fields, bundle)
        roots.append(visual)
    meta = {**candidate.binding, "stage": stage, "status": "pass", "tree": tree, "components": components,
            "release_source_sha": release.meta["source_sha"], "release_tree": release.meta["tree"],
            "release_capture_sha256": release.seal, "candidate_capture_sha256": candidate.seal,
            "tasks_sha256": candidate.meta["tasks_sha256"], "field_capture_sha256": fields.seal,
            "ledger_sha256": ledger_sha, "merged_b_sha256": visual_sha, "count": len(fields.fields)}
    seal = audit._publish(audit._outside(out, *roots), "view-verification", meta, {
        "workflows.json": audit.json_bytes({"release": before, "candidate": after, "approved_tradeoffs": approvals,
                                            "decisions": {role: index[role]["decisions"] for role in ("release", "candidate")}}),
    })
    return {**meta, "digest": seal}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("field-diff", help="classify full candidate field coverage")
    check = commands.add_parser("field-check", help="seal a complete exact-SHA field ledger")
    paired = commands.add_parser("verify", help="verify paired workflows and A5/A6 coverage")
    merged = commands.add_parser("merged-b", help="bind visual coverage to the squash or release cut")
    for command in (diff, check, paired, merged):
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--candidate", type=Path, default=audit.ROOT, help="Git checkout with the pinned objects")
    for command in (diff, check):
        command.add_argument("--capture", type=Path, required=True)
        command.add_argument("--baseline", type=Path, required=command is diff)
        command.add_argument("--bindings", type=Path)
    for option in ("delta", "removals"):
        check.add_argument(f"--{option}", type=Path)
    for option in ("ingest", "annotation-capture"):
        check.add_argument(f"--{option}", type=Path, action="append", default=[])
    for command in (paired, merged):
        command.add_argument("--bundle", type=Path, required=True)
    paired.add_argument("--inputs", type=Path, required=True)
    for option in ("review", "merge"):
        merged.add_argument(f"--{option}", type=Path, required=True)
    merged.add_argument("--expect-sha", required=True)
    for option in ("merged-capture", "frames", "read-root"):
        merged.add_argument(f"--{option}", type=Path)
    merged.add_argument("--waivers", type=Path, help="JSON waivers for exact reviewed cases and defect IDs")
    for option in ("verdict", "delta-verdict"):
        merged.add_argument(f"--{option}", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    try:
        match args.command:
            case "field-diff":
                result = field_diff(args.baseline, args.capture, args.out, args.candidate, args.bindings)
            case "field-check":
                result = field_check(args.capture, args.out, git=args.candidate, baseline=args.baseline,
                                     delta=args.delta, ingests=args.ingest, annotation_captures=args.annotation_capture,
                                     bindings=args.bindings, removals=args.removals)
            case "verify":
                result = verify(args.bundle, args.inputs, args.out, args.candidate)
            case "merged-b":
                result = merged_b(args.bundle, args.review, args.verdict, args.merge, args.candidate, args.expect_sha,
                                  args.out, merged_capture=args.merged_capture, delta_verdicts=args.delta_verdict,
                                  frames=args.frames, read_root=args.read_root, waivers=args.waivers)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"residual view field: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return int(result.get("status") == "hold")


if __name__ == "__main__":
    raise SystemExit(main())
