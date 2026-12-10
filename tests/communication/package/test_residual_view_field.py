from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import residual_view_audit as audit
from tools import residual_view_field as field

OLD, NEW = "a" * 40, "b" * 40
OLD_TREE, NEW_TREE = "c" * 40, "d" * 40
SOURCE = "fixture/views.py"
CALLEE = "fixture/query.py"
CALLER = b"from .query import read\n\ndef render():\n    return read()\n"
BUNDLE, OLD_A, NEW_A = map(Path, ("bundle", "old-a", "new-a"))
RULE = dict.fromkeys(audit.RULE_PROPERTIES, "synthetic contract")
CLOCK = 120


def _files(cases, clips, sha, sources, **extras):
    fields = []
    for i, (case, clip) in enumerate(zip(cases, clips, strict=True), 1):
        for name, instances in audit._observed_fields(case, clip).items():
            fields.append({"key": [(case["argv"] or ["root"])[0], case["lane"], case["id"], name],
                           "instances": instances, "sources": case["sources"],
                           "evidence": {"path": "captures.jsonl", "line": i}})
    locators = {name: {"path": f"source/{name}", "original_path": name, "source_sha": sha,
                       "lines": [1, len(raw.splitlines())], "sha256": audit.digest(raw)} for name, raw in sources.items()}
    return {**extras, "commands.jsonl": audit.json_lines(cases), "captures.jsonl": audit.json_lines(clips),
            "fields.jsonl": audit.json_lines(fields), "sources.json": audit.json_bytes(locators),
            **{f"source/{name}": raw for name, raw in sources.items()}}


def _clip(case, stdout):
    return {"id": case["id"], "rc": case["expected_rc"], "stdout": stdout, "stderr": "", "elapsed_ns": 500,
            "reads": 1, "consumed_bytes": len(stdout.encode()),
            "renderer": {"platform": "win32", "mode": "pipe", "tty": False, "width": 100, "height": 30}}


def _meta(sha, tree, lane, bundle_sha=None, tasks=None):
    return {"source_sha": sha, "tree": tree, "role": "release" if sha == audit.RELEASE_SHA else "candidate",
            "lane": lane, "bundle_sha256": bundle_sha or "1" * 64, "fixture_sha256": audit._fixture_digest({}),
            "protocol_sha256": audit.digest(audit.KIT.read_bytes()), "clock": CLOCK, "real_peer_starts": 0,
            "tasks_sha256": tasks}


@pytest.fixture
def memory(monkeypatch):
    artifacts = {}
    trees = {OLD: OLD_TREE, NEW: NEW_TREE, audit.RELEASE_SHA: "e" * 40}
    blobs = {sha: {SOURCE: CALLER, CALLEE: b"def read():\n    return 24\n"} for sha in trees}

    def publish(path, kind, meta, files):
        manifest = {**meta, "kind": kind, "schema_version": 1,
                    "files": {name: audit.digest(data) for name, data in files.items()}}
        assert path not in artifacts
        seal = audit.digest(audit.json_bytes(manifest))
        artifacts[path] = (manifest, seal, files)
        return seal

    def read(path, kind):
        manifest, seal, files = artifacts[path]
        assert manifest["kind"] == kind
        return manifest, seal, files

    def git(_root, *args):
        if args[0] == "rev-parse":
            sha, _, spec = args[1].partition("^{")
            return f"{trees[sha] if spec == 'tree}' else sha}\n".encode()
        if args[0] == "rev-list":
            return f"{NEW} {'f' * 40}\n".encode()
        if args[0] == "ls-tree":
            return "".join(f"100644 blob {audit.digest(raw)}\t{path}\0" for path, raw in blobs[args[2]].items()).encode()
        if ":" in args[2]:
            sha, path = args[2].split(":", 1)
            return blobs[sha][path]
        return next(raw for tree in blobs.values() for raw in tree.values() if audit.digest(raw) == args[2])

    monkeypatch.setattr(field, "_git", git)
    monkeypatch.setattr(audit, "_publish", publish)
    monkeypatch.setattr(audit, "read_seal", read)
    monkeypatch.setattr(audit, "_outside", lambda path, *roots: path)
    monkeypatch.setattr(audit, "_checkout", lambda git, sha: (git, sha, trees[sha]))
    return artifacts, trees, blobs


def _a_capture(memory, path, sha, late=False):
    _, trees, blobs = memory
    cases = [audit._command(name, [name, "--json"], CLOCK, lane=lane, stdout_kind="json", sources=sources)
             for name, lane, sources in (("diag", "A1", [SOURCE]), ("monitor", "A2", [SOURCE, CALLEE]))]
    extra = ', "stale_reason":"old capture"' if late else ""
    clips = [_clip(cases[0], '{"left":24}'), _clip(cases[1], '{"rows":[{"age":1},{"age":2}]' + extra + '}')]
    files = _files(cases, clips, sha, {name: blobs[sha][name] for name in (SOURCE, CALLEE)},
                   **{"rules.json": audit.json_bytes({"r1": RULE})})
    audit._publish(path, "capture", _meta(sha, trees[sha], "A"), files)
    return field._field_capture(path, Path("git"))


@pytest.fixture
def field_ingest(memory, monkeypatch):
    def ingest(path, capture, lane, keys=None):
        packet = path.with_name(f"{path.name}-packet")
        assignments, reply, receipt = map(Path, ("assignments.json", "reply.jsonl", "receipt.json"))
        spool = {assignments: audit.json_bytes([f"k{i}" for i, key in enumerate(capture.fields, 1)
                                                if keys is not None and key in keys])}
        with monkeypatch.context() as reader:
            reader.setattr(audit, "_checked_path", lambda path, *, directory:
                           SimpleNamespace(read_bytes=lambda: spool[path]))
            result = audit.packet(capture.root, packet, lane, "batch1", assignments if keys is not None else None)
            packet_files = memory[0][packet][2]
            header = audit.load_json(packet_files["header.json"])
            entries = audit.load_json(packet_files["assignment.json"])["entries"]
            rows = [[key, entry["sources"][0], "r1", entry["evidence"]] for key, entry in entries.items()]
            spool[reply] = audit.json_lines([header, *rows])
            spool[receipt] = audit.json_bytes({"packet_sha256": result["digest"], "rc": 0,
                                             "reply_sha256": audit.digest(spool[reply]), "request_id": "request-1",
                                             "scope": "fixture", "prompt_id": "prompt-1",
                                             "response_record_id": "reply-1", "locator": "session@2"})
            audit.ingest(packet, lane, "batch1", reply, receipt, path)
        return path

    return ingest


def _visual_ingest(path, capture, cases, lane):
    rows = []
    for case_id in cases:
        line = list(capture.cases).index(case_id) + 1
        evidence = {"path": "clips.jsonl", "line": len(rows) + 1, "original_line": line,
                    "source_sha": capture.meta["source_sha"], "capture_sha256": capture.seal}
        case = capture.cases[case_id]
        value = {"case": case, "sources": case["sources"], "verdict": "pass", "finding": None}
        rows.append({**value, "evidence": evidence, "line": line})
    header = {"schema_version": 1, "columns": audit.B_COLUMNS, "source_sha": capture.meta["source_sha"],
              "capture_sha256": capture.seal, "manifest_sha256": capture.meta["bundle_sha256"],
              "lane": lane, "batch": "batch1"}
    audit._publish(path, "ingest", {"count": len(rows), "packet_sha256": "4" * 64, "reply_sha256": "5" * 64,
                                    "defects": []},
                   {"header.json": audit.json_bytes(header), "annotations.jsonl": audit.json_lines(rows)})
    return path


def _bindings(key):
    return {"key": list(key), "roots": [[SOURCE, "render"]],
            "dependencies": [[SOURCE, "render"], [SOURCE, "read"], [CALLEE, "read"]], "witnesses": [],
            "semantics": {"selector": key[3], "scope": "fixture", "scenario": key[2],
                          "null": "unknown source", "shape": "scalar"}}


def _baseline(capture, field_ingest):
    ingests = [field_ingest(Path(lane), capture, lane) for lane in ("A1", "A2")]
    changes = [{"key": list(key), "status": "new"} for key in capture.fields]
    rows = field._field_rows(capture, Path("git"), {}, changes, ingests, [],
                             {key: _bindings(key) for key in capture.fields}, {})
    path = Path("baseline")
    audit._publish(path, "field-ledger", {**capture.binding, "count": len(rows), "capture_sha256": capture.seal},
                   {"ledger.jsonl": audit.json_lines(rows)})
    return path


def test_field_check_accepts_packet_ingests(memory, field_ingest):
    capture = _a_capture(memory, OLD_A, OLD)
    ingests = [field_ingest(Path(lane), capture, lane) for lane in ("A1", "A2")]
    _, ingest_seal, files = audit.read_seal(ingests[1], "ingest")
    row = audit.load_lines(files["annotations.jsonl"])[0]
    assert "line" not in row and row["sources"] == ["s2", "s1"]
    assert (row["evidence"]["line"], row["evidence"]["original_line"]) == (1, 2)

    ledger = Path("ledger")
    result = field.field_check(OLD_A, ledger, ingests=ingests)
    assert result["count"] == len(capture.fields)
    assert field._verified_ledger(ledger, capture, Path("git")) == result["digest"]
    rows = audit.load_lines(memory[0][ledger][2]["ledger.jsonl"])
    for row in (row for row in rows if row["key"][1] == "A2"):
        assert row["sources"] == [SOURCE, CALLEE]
        assert row["evidence"] == {"path": "captures.jsonl", "line": 2}
        assert row["source"] == capture.sources[SOURCE]
        assert row["ingest_sha256"] == ingest_seal


@pytest.mark.parametrize("locator", ["sources", "clip_line"])
def test_field_check_rejects_changed_packet_locators(memory, field_ingest, locator):
    capture = _a_capture(memory, OLD_A, OLD)
    ingest = field_ingest(Path("A2"), capture, "A2")
    manifest, _, files = audit.read_seal(ingest, "ingest")
    rows = audit.load_lines(files["annotations.jsonl"])
    if locator == "sources":
        rows[0]["sources"].reverse()
    else:
        rows[0]["evidence"]["line"] = rows[0]["evidence"]["original_line"]
    changed = Path("changed")
    audit._publish(changed, "ingest", manifest, {**files, "annotations.jsonl": audit.json_lines(rows)})
    ledger = Path("ledger")
    with pytest.raises(ValueError, match="field annotation source or instance provenance mismatch"):
        field.field_check(OLD_A, ledger, ingests=[changed])
    assert ledger not in memory[0]


def test_late_field_outside_workflows_holds_until_exact_annotation(memory, field_ingest):
    baseline = _baseline(_a_capture(memory, OLD_A, OLD), field_ingest)
    current = _a_capture(memory, NEW_A, NEW, late=True)
    delta, ledger = Path("delta"), Path("ledger")
    summary = field.field_diff(baseline, NEW_A, delta)
    assert summary["baseline_tree"] == OLD_TREE and summary["tree"] == NEW_TREE
    assert summary["counts"] == {"reuse": 4, "new": 1, "changed": 0, "unproved": 0, "removed": 0}
    added = ("monitor", "A2", "monitor", "stdout/stale_reason")
    assert audit.load_json(memory[0][delta][2]["assignments-A2.json"]) == ["k5"]
    with pytest.raises(ValueError, match="missing required current field annotations.*stale_reason"):
        field.field_check(NEW_A, ledger, baseline=baseline, delta=delta)
    assert ledger not in memory[0]
    ingest = field_ingest(Path("late"), current, "A2", [added])
    field.field_check(NEW_A, ledger, baseline=baseline, delta=delta, ingests=[ingest])
    field._verified_ledger(ledger, current, Path("git"))
    rows = {_item["key"][3]: _item for _item in audit.load_lines(memory[0][ledger][2]["ledger.jsonl"])}
    assert rows["stdout/rows[]/age"]["instances"] == ["/rows/0/age", "/rows/1/age"]
    assert rows["stdout/rows[]/age"]["source"]["source_sha"] == NEW


def test_changed_imported_callee_under_identical_caller_and_output_requires_reread(memory, field_ingest):
    baseline = _baseline(_a_capture(memory, OLD_A, OLD), field_ingest)
    memory[2][NEW][CALLEE] = b"def read():\n    return 20 + 4\n"
    candidate = _a_capture(memory, NEW_A, NEW)
    binding, delta, _ = field._field_delta(baseline, candidate, Path("git"))
    assert binding["baseline_tree"] == OLD_TREE and binding["tree"] == NEW_TREE
    assert {row["status"] for row in delta} == {"changed"}
    for row in delta:
        before, after = ({tuple(item["symbol"]): item["sha256"] for item in row[name]}
                         for name in ("before_symbols", "after_symbols"))
        assert before[SOURCE, "render"] == after[SOURCE, "render"] == audit.digest(b"def render():\n    return read()\n")
        assert before[CALLEE, "read"] == audit.digest(memory[2][OLD][CALLEE])
        assert after[CALLEE, "read"] == audit.digest(memory[2][NEW][CALLEE])


def test_moving_unrelated_lines_does_not_change_symbol_digest(memory, field_ingest):
    baseline = _baseline(_a_capture(memory, OLD_A, OLD), field_ingest)
    memory[2][NEW][CALLEE] = b"# unrelated header\n\n" + memory[2][OLD][CALLEE]
    candidate = _a_capture(memory, NEW_A, NEW)
    assert {row["status"] for row in field._field_delta(baseline, candidate, Path("git"))[1]} == {"reuse"}


def test_reexport_and_default_expression_resolve_to_transitive_symbols(memory):
    api = "fixture/api.py"
    memory[2][OLD].update({SOURCE: b"from .api import read\n\ndef render(value=read()):\n    read = value\n    return read\n",
                           api: b"from .query import read\n"})
    capture = _a_capture(memory, OLD_A, OLD)
    key = next(iter(capture.fields))
    declaration = _bindings(key)
    view = field.GitSymbols(Path("git"), OLD)
    with pytest.raises(field.Unproved, match="undeclared dependency.*api.py"):
        field._closure(view, declaration, capture.fields[key])
    declaration["dependencies"].append([api, "read"])
    assert [CALLEE, "read"] in [entry["symbol"] for entry in field._closure(view, declaration, capture.fields[key])]


def test_field_removal_requires_contract_reason(memory, field_ingest):
    baseline = _baseline(_a_capture(memory, OLD_A, OLD, late=True), field_ingest)
    current = _a_capture(memory, NEW_A, NEW)
    _, delta, old = field._field_delta(baseline, current, Path("git"))
    key = ("monitor", "A2", "monitor", "stdout/stale_reason")
    assert [row for row in delta if row["status"] == "removed"] == [{"key": list(key), "status": "removed"}]
    with pytest.raises(ValueError, match="approved contract reason"):
        field._field_rows(current, Path("git"), old, delta, [], [], {}, {})
    rows = field._field_rows(current, Path("git"), old, delta, [], [], {},
                             {key: {"key": list(key), "reason": "Removed from the approved fixture contract"}})
    assert {tuple(row["key"]) for row in rows} == current.fields.keys()


def test_dynamic_dispatch_requires_explicit_reachable_sql_witness(memory):
    memory[2][OLD][SOURCE] = b"def render(connection):\n    return connection.execute('query')\n"
    memory[2][OLD][CALLEE] = b'SQL = "select 1"\n'
    capture = _a_capture(memory, OLD_A, OLD)
    key = next(iter(capture.fields))
    declaration = _bindings(key)
    declaration["dependencies"] = [[SOURCE, "render"], [CALLEE, "SQL"]]
    view = field.GitSymbols(Path("git"), OLD)
    with pytest.raises(field.Unproved, match=r"connection\.execute"):
        field._closure(view, declaration, capture.fields[key])
    declaration["witnesses"] = [{"from": [SOURCE, "render"], "reference": "connection.execute", "to": [[CALLEE, "SQL"]]}]
    assert field._closure(view, declaration, capture.fields[key])[0]["sha256"] == audit.digest(memory[2][OLD][CALLEE])


def test_wrong_sha_field_ingest_and_omitted_instance_are_rejected(memory, field_ingest):
    old = _a_capture(memory, OLD_A, OLD)
    current = _a_capture(memory, NEW_A, NEW)
    key = ("monitor", "A2", "monitor", "stdout/rows[]/age")
    wrong = field_ingest(Path("wrong"), old, "A2", [key])
    with pytest.raises(ValueError, match="annotation capture"):
        list(field._annotation_paths([wrong], [current], audit.A_COLUMNS))
    files = memory[0][NEW_A][2]
    rows = audit.load_lines(files["fields.jsonl"])
    rows[-1]["instances"].pop()
    files["fields.jsonl"] = audit.json_lines(rows)
    with pytest.raises(ValueError, match="field keys or instances"):
        field._field_capture(NEW_A, Path("git"))


def _matrix():
    return {"schema_version": 1, "clock": CLOCK, "not_applicable": {}, "cases": [
        {"id": task, "command": "", "argv": [], "lane": "workflow", "sources": [SOURCE],
         "task": {"decision": "unknown", "optional_reads": [], "cutoff": "one call"}} for task in audit.TASKS]}


def _b_capture(memory, path, sha, topics, formatter="visible output\n"):
    artifacts, trees, blobs = memory
    inventory = {"help": [""], "explain": topics}
    matrix = _matrix()
    cases = audit._select(audit.commands(matrix, inventory), "B")
    if BUNDLE not in artifacts:
        audit._publish(BUNDLE, "bundle", {"clock": CLOCK}, {"cases.json": audit.json_bytes(matrix)})
    clips = [_clip(case, formatter if case["id"] == "B:default" else case["id"] + "\n") for case in cases]
    sources = dict.fromkeys({source for case in cases for source in case["sources"]}, b"VALUE = 1\n")
    blobs[sha].update(sources)
    files = _files(cases, clips, sha, sources, **{"inventory.json": audit.json_bytes(inventory)})
    audit._publish(path, "capture", _meta(sha, trees[sha], "B", artifacts[BUNDLE][1]), files)
    return field._capture(path, Path("git"), {"B"}, BUNDLE)


def _merge_args(memory, monkeypatch, *, same_tree=False):
    _, trees, _ = memory
    if same_tree:
        trees[NEW] = trees[OLD]
    reviewed = _b_capture(memory, Path.cwd(), OLD, ["old"])
    verdict = _visual_ingest(Path("IB3"), reviewed, reviewed.cases, "B3")
    receipt = {"reviewed_sha": OLD, "reviewed_tree": trees[OLD], "merged_sha": NEW, "merged_tree": trees[NEW]}
    monkeypatch.setattr(field, "_json", lambda _: receipt)
    return BUNDLE, reviewed.root, [verdict], Path("merge-receipt.json"), Path("git"), NEW


def test_behind_main_added_explain_holds_a6_until_merged_verdict(memory, monkeypatch):
    args = _merge_args(memory, monkeypatch)
    capture_path = Path("merged-capture")
    capture = _b_capture(memory, capture_path, NEW, ["old", "late-topic"])
    out = Path("held")
    proof = field.merged_b(*args, out, merged_capture=capture_path)
    assert (proof["reviewed_tree"], proof["merged_tree"], proof["status"]) == (OLD_TREE, NEW_TREE, "hold")
    assert audit.load_json(memory[0][out][2]["assignments.json"]) == ["B:explain:late-topic"]
    with pytest.raises(ValueError, match="merged visual coverage is held"):
        field._verified_visual(out, capture)
    with pytest.raises(ValueError, match="annotation capture"):
        field.merged_b(*args, Path("stale"), merged_capture=capture_path, delta_verdicts=args[2])
    read = _visual_ingest(Path("IB3m"), capture, ["B:explain:late-topic"], "Bm")
    proof = field.merged_b(*args, Path("clean"), merged_capture=capture_path, delta_verdicts=[read])
    assert proof["status"] == "pass"
    assert field._verified_visual(Path("clean"), capture) == proof["digest"]


def test_tree_equal_squash_carries_visual_verdicts_to_new_sha(memory, monkeypatch):
    args = _merge_args(memory, monkeypatch, same_tree=True)
    monkeypatch.setattr(audit, "capture", lambda *a, **kw: pytest.fail("equal tree should carry clean verdicts"))
    proof = field.merged_b(*args, Path("clean"))
    assert proof["status"] == "pass" and proof["pending"] == 0
    assert proof["reviewed_tree"] == proof["merged_tree"] == OLD_TREE
    assert proof["reviewed_sha"] == OLD and proof["merged_sha"] == NEW and proof["capture_source_sha"] == OLD


def test_same_inventory_with_changed_formatter_requires_reread(memory, monkeypatch):
    args = _merge_args(memory, monkeypatch)
    new = _b_capture(memory, Path("merged-capture"), NEW, ["old"], formatter="different layout\n")
    proof = field.merged_b(*args, Path("held"), merged_capture=new.root)
    assert proof["status"] == "hold"
    assert audit.load_json(memory[0][Path("held")][2]["assignments.json"]) == ["B:default"]


def test_forged_tree_and_wrong_merged_capture_fail(memory, monkeypatch):
    args = _merge_args(memory, monkeypatch)
    with pytest.raises(ValueError, match="recapture does not match"):
        field.merged_b(*args, Path("wrong"), merged_capture=args[1])
    receipt = field._json(Path("merge-receipt.json"))
    receipt["merged_tree"] = OLD_TREE
    with pytest.raises(ValueError, match="merge receipt tree mismatch"):
        field.merged_b(*args, Path("wrong"))


def test_repeated_candidate_cannot_replace_release_workflow(memory):
    _, trees, blobs = memory
    cases = audit._select(audit.commands(_matrix(), {"help": [""], "explain": []}), "workflow")
    clips = [_clip(case, "unknown\n") for case in cases]
    tasks = audit.digest(audit.json_lines(cases))
    decisions = {task: {"verdict": "pass", "decision": "unknown", "reason": "approved fixture"} for task in audit.TASKS}
    captures = []
    receipts = []
    for sha in (audit.RELEASE_SHA, NEW):
        path = Path(sha)
        files = _files(cases, clips, sha, {SOURCE: blobs[sha][SOURCE]},
                       **{"measurements.jsonl": audit.json_lines(clips + clips[::-1])})
        seal = audit._publish(path, "capture", _meta(sha, trees[sha], "workflow", tasks=tasks), files)
        captures.append(field._capture(path, Path("git"), {"workflow"}))
        receipts.append({"capture_sha256": seal, "decisions": decisions})
    before, after = field._paired(*captures, NEW, *receipts)
    assert before == after and set(before) == set(audit.TASKS)
    with pytest.raises(ValueError, match="pinned release and exact candidate"):
        field._paired(captures[1], captures[1], NEW, receipts[1], receipts[1])
    with pytest.raises(ValueError, match="workflow receipt"):
        field._paired(*captures, NEW, receipts[1], receipts[1])


def test_behind_main_squash_binds_real_git_trees(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True,
                              timeout=30).stdout.decode().strip()

    git("init", "-b", "main")
    git("config", "user.name", "Synthetic author")
    git("config", "user.email", "synthetic@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("config", "core.autocrlf", "false")
    git("commit", "--allow-empty", "-m", "Base")
    git("checkout", "-b", "review")
    (tmp_path / "reviewed.txt").write_bytes(b"Reviewed change\n")
    git("add", "reviewed.txt")
    git("commit", "-m", "Reviewed change")
    reviewed = git("rev-parse", "HEAD")
    git("checkout", "main")
    (tmp_path / "explain.txt").write_bytes(b"late-topic\n")
    git("add", "explain.txt")
    git("commit", "-m", "Move main with a new topic")
    git("merge", "--squash", "review")
    git("commit", "-m", "Squash reviewed change")
    merged = git("rev-parse", "HEAD")
    receipt = {"reviewed_sha": reviewed, "reviewed_tree": git("rev-parse", f"{reviewed}^{{tree}}"),
               "merged_sha": merged, "merged_tree": git("rev-parse", f"{merged}^{{tree}}")}
    assert field._merge_binding(receipt, tmp_path, merged) == receipt
    assert receipt["reviewed_tree"] != receipt["merged_tree"]
    with pytest.raises(ValueError, match="merge receipt tree mismatch"):
        field._merge_binding({**receipt, "merged_tree": receipt["reviewed_tree"]}, tmp_path, merged)


def test_field_check_accepts_a_full_lane_a_annotation_capture(memory, field_ingest):
    """A completed capture's ingests annotate a recapture that only adds fields."""
    old = _a_capture(memory, OLD_A, OLD)
    current = _a_capture(memory, NEW_A, OLD, late=True)
    # The unchanged A1 case keeps its annotation from the old capture; the changed A2 case is reread.
    ingests = [field_ingest(Path("A1"), old, "A1"), field_ingest(Path("A2"), current, "A2")]
    ledger = Path("ledger")
    result = field.field_check(NEW_A, ledger, ingests=ingests, annotation_captures=[OLD_A])
    assert result["count"] == len(current.fields)
    assert field._verified_ledger(ledger, current, Path("git")) == result["digest"]
