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
def packet_ingest(memory, monkeypatch):
    def ingest(path, capture, lane, keys=None, *, defects=None):
        packet = path.with_name(f"{path.name}-packet")
        assignments, reply, receipt = map(Path, ("assignments.json", "reply.jsonl", "receipt.json"))
        spool = {assignments: audit.json_bytes(keys)}
        with monkeypatch.context() as reader:
            reader.setattr(audit, "_checked_path", lambda path, *, directory:
                           SimpleNamespace(read_bytes=lambda: spool[path]))
            result = audit.packet(capture, packet, lane, "batch1", assignments if keys is not None else None)
            packet_files = memory[0][packet][2]
            header = audit.load_json(packet_files["header.json"])
            entries = audit.load_json(packet_files["assignment.json"])["entries"]
            if lane.startswith("A"):
                rows = [[key, entry["sources"][0], "r1", entry["evidence"]] for key, entry in entries.items()]
            else:
                rows = []
                for key, entry in entries.items():
                    finding = ({"id": defects[key], "detail": "Visible layout defect"}
                               if defects and key in defects else None)
                    rows.append([key, "defect" if finding else "pass", entry["evidence"], finding])
            spool[reply] = audit.json_lines([header, *rows])
            spool[receipt] = audit.json_bytes({"packet_sha256": result["digest"], "rc": 0,
                                             "reply_sha256": audit.digest(spool[reply]), "request_id": "request-1",
                                             "scope": "fixture", "prompt_id": "prompt-1",
                                             "response_record_id": "reply-1", "locator": "session@2"})
            audit.ingest(packet, lane, "batch1", reply, receipt, path)
        return path

    return ingest


@pytest.fixture
def field_ingest(packet_ingest):
    def ingest(path, capture, lane, keys=None):
        ids = None if keys is None else [f"k{i}" for i, key in enumerate(capture.fields, 1) if key in keys]
        return packet_ingest(path, capture.root, lane, ids)

    return ingest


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


def test_diag_plan_packet_includes_renderer_and_explicit_evidence_id(memory, packet_ingest):
    artifacts, trees, blobs = memory
    matrix = _matrix()
    matrix["cases"].append({"id": "diag-plan", "command": "diag", "argv": ["diag", "--plan", "--json"],
                            "lane": "A1", "stdout_kind": "json"})
    inventory = {"help": ["", "diag"], "explain": []}
    case = audit._plan_source_map(audit._select(audit.commands(matrix, inventory), "A1")[0])
    sources = {path: audit.read_locator(audit.ROOT, path) for path in case["sources"]}
    blobs[OLD].update(sources)
    files = _files([case], [_clip(case, '{"status":"OK"}')], OLD, sources,
                   **{"inventory.json": audit.json_bytes(inventory), "rules.json": audit.json_bytes({"r1": RULE})})
    bundle = audit._publish(BUNDLE, "bundle", {"clock": CLOCK}, {"cases.json": audit.json_bytes(matrix)})
    meta = _meta(OLD, trees[OLD], "A1", bundle)
    audit._publish(OLD_A, "capture", {**meta, "plan_source_map": True}, files)
    capture = field._capture(OLD_A, Path("git"), {"A1"}, BUNDLE)

    ingest = packet_ingest(Path("plan"), OLD_A, "A1")
    packet = artifacts[Path("plan-packet")][2]
    assert b'def render_plan(' in packet["source/peerhub/cli/view.py"]
    assert b'def render_plan_text(' in packet["source/peerhub/cli/diag_plan_view.py"]
    assert b'def plan_data(' in packet["source/peerhub/extensions/diag_read_model.py"]
    assert b'["field ID", "source ID", "rule ID", "evidence ID"]' in packet["CARD.md"]
    assert b"`evidence` property" in packet["CARD.md"]
    assert len(list(field._annotation_paths([ingest], [capture], audit.A_COLUMNS))) == len(capture.fields)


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


NATIVE_CASE = "B:native"


def _publish_b_capture(memory, path, sha, topics, formatter="visible output\n", *, native=False,
                       omitted=(), pending_native=()):
    artifacts, trees, blobs = memory
    inventory = {"help": [""], "explain": topics}
    matrix = _matrix()
    if native:
        matrix["cases"].append({"id": NATIVE_CASE, "command": "", "argv": [], "tty": True,
                                "sources": [SOURCE, CALLEE]})
    cases = [case for case in audit._select(audit.commands(matrix, inventory), "B") if case["id"] not in omitted]
    if BUNDLE not in artifacts:
        audit._publish(BUNDLE, "bundle", {"clock": CLOCK}, {"cases.json": audit.json_bytes(matrix)})
    clips = [_clip(case, formatter if case["id"] == "B:default" else case["id"] + "\n") for case in cases]
    for case, clip in zip(cases, clips, strict=True):
        if case["tty"]:
            clip["renderer"].update(tty=True, mode="tty")
            clip.update(frame="visible native frame\n", real_peer_starts=0)
    sources = dict.fromkeys({source for case in cases for source in case["sources"]}, b"VALUE = 1\n")
    blobs[sha].update(sources)
    files = _files(cases, clips, sha, sources, **{"inventory.json": audit.json_bytes(inventory),
                                                "rules.json": audit.json_bytes(matrix.get("rules", {}))})
    meta = _meta(sha, trees[sha], "B", artifacts[BUNDLE][1])
    if pending_native:
        meta["pending_native"] = list(pending_native)
    audit._publish(path, "capture", meta, files)


def _b_capture(memory, path, sha, topics, **kwargs):
    _publish_b_capture(memory, path, sha, topics, **kwargs)
    return field._capture(path, Path("git"), {"B"}, BUNDLE)


def test_native_db_paths_are_normalized_only_in_comparison(memory):
    capture = _b_capture(memory, Path("capture"), OLD, [], native=True)
    clip = capture.clips[NATIVE_CASE]
    first = r"C:\Users\runner\Temp\tmp000001\fixture.sqlite"
    second = r"D:\runner\Temp\tmp000002\fixture.sqlite"
    original = f"DB:flag ({first})\nOther path D:\\work\\fixture.sqlite\n"
    clip["frame"] = original
    witness = field._visual_identity(capture, NATIVE_CASE)
    assert clip["frame"] == original
    clip["frame"] = original.replace(first, second)
    assert field._visual_identity(capture, NATIVE_CASE) == witness
    clip["frame"] = clip["frame"].replace("Other path", "Other location")
    assert field._visual_identity(capture, NATIVE_CASE) != witness

    custom = r"D:\scratch\abcd\fixture.sqlite"
    clip["frame"] = original.replace(first, custom)
    assert field._visual_identity(capture, NATIVE_CASE) != witness
    capture.meta["native_fixture_db"] = custom
    assert field._visual_identity(capture, NATIVE_CASE) == witness
    clip["frame"] = original.replace(first, custom.replace("\\fixture", "\\\nfixture"))
    assert capture.evidence(NATIVE_CASE)["frame"] == original.replace(first, "<fixture-db>\n")
    assert capture.evidence(NATIVE_CASE, normalize_native_db=False)["frame"] == clip["frame"]
    with pytest.raises(ValueError, match="root-relative locator"):
        audit._frame_fixture_db(r"D:\scratch\..\fixture.sqlite")


def _merge_args(memory, monkeypatch, packet_ingest, *, same_tree=False, defects=None, reviewed_sha=OLD):
    _, trees, _ = memory
    if same_tree:
        trees[NEW] = trees[OLD]
    reviewed = _b_capture(memory, Path.cwd(), reviewed_sha, ["old"])
    verdict = packet_ingest(Path("IB3"), reviewed.root, "B3", defects=defects)
    receipt = {"reviewed_sha": reviewed_sha, "reviewed_tree": trees[reviewed_sha],
               "merged_sha": NEW, "merged_tree": trees[NEW]}
    monkeypatch.setattr(field, "_json", lambda _: receipt)
    return BUNDLE, reviewed.root, [verdict], Path("merge-receipt.json"), Path("git"), NEW


def _indexed_review(memory, monkeypatch, omitted, pending):
    memory[1][NEW] = OLD_TREE
    reviewed = _b_capture(memory, Path.cwd() / "reviewed", OLD, ["old"], native=True)
    baseline = Path.cwd() / "baseline"
    _publish_b_capture(memory, baseline, OLD, ["old"], native=True, omitted=omitted, pending_native=pending)
    index, receipt = Path("review-index.json"), Path("merge-receipt.json")
    entries = {"capture": reviewed.root.name, "annotation_captures": [baseline.name]}
    inputs = {index: entries,
              receipt: {"reviewed_sha": OLD, "reviewed_tree": OLD_TREE, "merged_sha": NEW, "merged_tree": OLD_TREE}}
    monkeypatch.setattr(field, "_json", inputs.__getitem__)
    return reviewed, baseline, index, receipt, entries


def test_merged_b_accepts_real_ingests_from_pending_native_baseline(memory, monkeypatch, packet_ingest):
    reviewed, baseline, index, receipt, entries = _indexed_review(memory, monkeypatch, [NATIVE_CASE], [NATIVE_CASE])
    inherited = packet_ingest(Path.cwd() / "I3", baseline, "B1a")
    exact = packet_ingest(Path("IB3"), reviewed.root, "B3", [NATIVE_CASE])
    _, exact_seal, files = audit.read_seal(exact, "ingest")
    (row,) = audit.load_lines(files["annotations.jsonl"])
    assert "line" not in row and row["sources"] == ["s2", "s1"]
    assert (row["evidence"]["line"], row["evidence"]["original_line"]) == (1, reviewed.case_lines[NATIVE_CASE])
    assert row["evidence"]["original_line"] > 1

    entries["verdicts"] = [inherited.name]
    out = Path("clean")
    proof = field.merged_b(BUNDLE, index, [exact], receipt, Path("git"), NEW, out)
    assert proof["status"] == "pass" and proof["count"] == len(reviewed.cases)
    rows = {item["id"]: item for item in audit.load_lines(memory[0][out][2]["cases.jsonl"])}
    assert rows["B:default"]["verdict"]["ingest_sha256"] == memory[0][inherited][1]
    assert rows[NATIVE_CASE]["verdict"]["ingest_sha256"] == exact_seal

    entries["capture"] = baseline.name
    with pytest.raises(ValueError, match="does not cover the bundle's scenario inventory"):
        field.merged_b(BUNDLE, index, [exact], receipt, Path("git"), NEW, Path("incomplete-review"))


def test_merged_b_uses_latest_matching_ingest_in_index_order(memory, monkeypatch, packet_ingest):
    reviewed, baseline, index, receipt, entries = _indexed_review(memory, monkeypatch, [], [])
    case = "B:default"
    first = packet_ingest(Path.cwd() / "I3", baseline, "B1a", defects={case: "layout"})
    fixed = packet_ingest(Path.cwd() / "IB3", reviewed.root, "B3", [case])
    stale = _b_capture(memory, Path.cwd() / "stale", NEW, ["old"], formatter="stale layout\n", native=True)
    stale_ingest = packet_ingest(Path.cwd() / "IB3-stale", stale.root, "B3", [case], defects={case: "other"})
    entries["annotation_captures"].append(stale.root.name)
    entries["verdicts"] = [first.name, fixed.name, stale_ingest.name]
    out = Path("clean")
    assert field.merged_b(BUNDLE, index, [], receipt, Path("git"), NEW, out)["status"] == "pass"
    files = memory[0][out][2]
    rows = {row["id"]: row for row in audit.load_lines(files["cases.jsonl"])}
    assert rows[case]["verdict"]["ingest_sha256"] == memory[0][fixed][1]
    assert audit.load_lines(files["superseded.jsonl"]) == [
        {"case": case, "capture_sha256": memory[0][baseline][1], "ingest_sha256": memory[0][first][1],
         "source_sha": OLD, "verdict": "defect", "defect": "layout", "superseded_by_ingest_sha256": memory[0][fixed][1]}
    ]
    waivers, _ = _waiver_file(monkeypatch, LAYOUT_WAIVER)
    out = Path("superseded")
    proof = field.merged_b(BUNDLE, index, [], receipt, Path("git"), NEW, out, waivers=waivers)
    assert proof["status"] == "pass" and proof["retired_waivers"] == 1
    assert audit.load_lines(memory[0][out][2]["retired_waivers.jsonl"]) == [
        {"waiver": LAYOUT_WAIVER, "verdict": rows[case]["verdict"]}
    ]
    entries["verdicts"] = [fixed.name, stale_ingest.name, first.name]
    with pytest.raises(ValueError, match="missing clean reviewed visual verdicts.*B:default"):
        field.merged_b(BUNDLE, index, [], receipt, Path("git"), NEW, Path("reversed"))


def test_merged_b_rejects_duplicate_cases_within_ingest(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, same_tree=True)
    manifest, _, files = audit.read_seal(args[2][0], "ingest")
    rows = audit.load_lines(files["annotations.jsonl"])
    rows.append(rows[0])
    duplicate = Path("duplicate")
    audit._publish(duplicate, "ingest", {**manifest, "count": len(rows)},
                   {**files, "annotations.jsonl": audit.json_lines(rows)})
    bundle, review, _, merge, git, sha = args
    with pytest.raises(ValueError, match="duplicate audit identity"):
        field.merged_b(bundle, review, [duplicate], merge, git, sha, Path("invalid"))


LAYOUT_WAIVER = {"case": "B:default", "defect": "layout", "issue": "#877", "reason": "Tracked for repair"}


def _waiver_file(monkeypatch, *rows):
    raw = audit.json_bytes(list(rows)) + b"\n"
    monkeypatch.setattr(audit, "_checked_path", lambda path, *, directory: SimpleNamespace(read_bytes=lambda: raw))
    return Path("waivers.json"), audit.digest(raw)


def test_merged_b_waives_exact_reviewed_defect_in_cli_proof(memory, monkeypatch, packet_ingest, capsys):
    bundle, review, verdicts, receipt, git, sha = _merge_args(
        memory, monkeypatch, packet_ingest, same_tree=True, defects={"B:default": "layout"})
    waivers, digest = _waiver_file(monkeypatch, LAYOUT_WAIVER)
    out = Path("clean")
    assert field.main(["merged-b", "--bundle", str(bundle), "--review", str(review), "--verdict", str(verdicts[0]),
                       "--merge", str(receipt), "--candidate", str(git), "--expect-sha", sha,
                       "--out", str(out), "--waivers", str(waivers)]) == 0
    proof = audit.load_json(capsys.readouterr().out)
    assert proof["status"] == "pass" and proof["waivers_sha256"] == digest
    manifest, _, files = memory[0][out]
    assert manifest["waivers_sha256"] == digest
    assert audit.digest(files["waivers.json"]) == digest
    assert audit.load_json(files["waivers.json"]) == [LAYOUT_WAIVER]
    rows = {row["id"]: row for row in audit.load_lines(files["cases.jsonl"])}
    assert rows["B:default"]["verdict"]["waiver"] == LAYOUT_WAIVER
    assert "waiver" not in rows["B:explain:old"]["verdict"]


@pytest.mark.parametrize(("change", "error"), [
    ({"case": "B:explain:old"}, "missing clean reviewed visual verdicts"),
    ({"defect": "another-layout"}, "missing clean reviewed visual verdicts"),
    ({"reason": " "}, "invalid visual waiver"),
    ({"issue": "877"}, "invalid visual waiver"),
], ids=["wrong-case", "wrong-defect", "blank-reason", "invalid-issue"])
def test_merged_b_rejects_invalid_or_mismatched_waiver(memory, monkeypatch, packet_ingest, change, error):
    args = _merge_args(memory, monkeypatch, packet_ingest, same_tree=True, defects={"B:default": "layout"})
    waivers, _ = _waiver_file(monkeypatch, {**LAYOUT_WAIVER, **change})
    with pytest.raises(ValueError, match=error):
        field.merged_b(*args, Path("invalid"), waivers=waivers)


def test_merged_b_rejects_waiver_for_superseded_defect_on_still_failing_case(memory, monkeypatch, packet_ingest):
    bundle, review, verdicts, receipt, git, sha = _merge_args(
        memory, monkeypatch, packet_ingest, same_tree=True, defects={"B:default": "another-layout"})
    earlier = packet_ingest(Path("IB2"), review, "B2", ["B:default"], defects={"B:default": "layout"})
    waivers, _ = _waiver_file(monkeypatch, LAYOUT_WAIVER, {**LAYOUT_WAIVER, "defect": "another-layout"})
    with pytest.raises(ValueError, match=r"unused visual waivers: \[\('B:default', 'layout'\)\]"):
        field.merged_b(bundle, review, [earlier, *verdicts], receipt, git, sha, Path("invalid"), waivers=waivers)


def test_merged_b_rejects_waiver_for_unrecorded_defect_on_passing_case(memory, monkeypatch, packet_ingest):
    bundle, review, verdicts, receipt, git, sha = _merge_args(memory, monkeypatch, packet_ingest, reviewed_sha=NEW)
    earlier = packet_ingest(Path("IB2"), review, "B2", ["B:default"], defects={"B:default": "another-layout"})
    waivers, _ = _waiver_file(monkeypatch, LAYOUT_WAIVER)
    with pytest.raises(ValueError, match=r"unused visual waivers: \[\('B:default', 'layout'\)\]"):
        field.merged_b(bundle, review, [earlier, *verdicts], receipt, git, sha, Path("invalid"), waivers=waivers)


def test_merged_b_retires_waiver_at_release_cut(memory, monkeypatch, packet_ingest):
    bundle, review, verdicts, receipt, git, sha = _merge_args(memory, monkeypatch, packet_ingest, reviewed_sha=NEW)
    earlier = packet_ingest(Path("IB2"), review, "B2", ["B:default"], defects={"B:default": "layout"})
    waivers, _ = _waiver_file(monkeypatch, LAYOUT_WAIVER)
    out = Path("retired")
    proof = field.merged_b(bundle, review, [earlier, *verdicts], receipt, git, sha, out, waivers=waivers)
    assert proof["status"] == "pass" and proof["retired_waivers"] == 1
    files = memory[0][out][2]
    rows = {row["id"]: row for row in audit.load_lines(files["cases.jsonl"])}
    verdict = rows["B:default"]["verdict"]
    assert verdict["verdict"] == "pass" and "waiver" not in verdict
    assert audit.load_lines(files["retired_waivers.jsonl"]) == [{"waiver": LAYOUT_WAIVER, "verdict": verdict}]


def test_merged_b_rejects_waiver_for_never_reviewed_case(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, reviewed_sha=NEW)
    waivers, _ = _waiver_file(monkeypatch, {**LAYOUT_WAIVER, "case": "B:never-reviewed"})
    with pytest.raises(ValueError, match="unused visual waivers.*B:never-reviewed"):
        field.merged_b(*args, Path("invalid"), waivers=waivers)


def test_merged_b_requires_waiver_for_reviewed_defect(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, same_tree=True, defects={"B:default": "layout"})
    with pytest.raises(ValueError, match="missing clean reviewed visual verdicts.*B:default"):
        field.merged_b(*args, Path("invalid"))


@pytest.mark.parametrize(("omitted", "pending"), [
    ([NATIVE_CASE], []),
    ([NATIVE_CASE, "B:default"], [NATIVE_CASE]),
    ([NATIVE_CASE, "B:default"], ["B:default", NATIVE_CASE]),
], ids=["unrecorded-native", "unrecorded-pipe", "recorded-pipe"])
def test_merged_b_rejects_invalid_baseline_coverage(memory, monkeypatch, omitted, pending):
    _, _, index, receipt, _ = _indexed_review(memory, monkeypatch, omitted, pending)
    with pytest.raises(ValueError, match="does not cover the bundle's scenario inventory"):
        field.merged_b(BUNDLE, index, [], receipt, Path("git"), NEW, Path("invalid-baseline"))


@pytest.mark.parametrize("locator", ["sources", "clip_line"])
def test_visual_ingest_rejects_changed_packet_locators(memory, packet_ingest, locator):
    capture = _b_capture(memory, Path("reviewed"), OLD, ["old"], native=True)
    ingest = packet_ingest(Path("IB3"), capture.root, "B3", [NATIVE_CASE])
    manifest, _, files = audit.read_seal(ingest, "ingest")
    rows = audit.load_lines(files["annotations.jsonl"])
    if locator == "sources":
        rows[0]["sources"].reverse()
    else:
        rows[0]["evidence"]["line"] = rows[0]["evidence"]["original_line"]
    changed = Path("changed")
    audit._publish(changed, "ingest", manifest, {**files, "annotations.jsonl": audit.json_lines(rows)})
    with pytest.raises(ValueError, match="invalid visual annotation provenance"):
        field._visual_notes([changed], [capture])


def test_behind_main_added_explain_holds_a6_until_merged_verdict(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest)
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
    read = packet_ingest(Path("IB3m"), capture.root, "Bm", ["B:explain:late-topic"])
    proof = field.merged_b(*args, Path("clean"), merged_capture=capture_path, delta_verdicts=[read])
    assert proof["status"] == "pass"
    assert field._verified_visual(Path("clean"), capture) == proof["digest"]


def test_merged_b_waives_only_a_reviewed_merged_delta_defect(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest)
    current = _b_capture(memory, Path("merged-capture"), NEW, ["old"], formatter="different layout\n")
    fresh = packet_ingest(Path("IB3m"), current.root, "Bm", ["B:default"], defects={"B:default": "layout"})
    assert field.merged_b(*args, Path("held"), merged_capture=current.root, delta_verdicts=[fresh])["status"] == "hold"
    waivers, _ = _waiver_file(monkeypatch, LAYOUT_WAIVER)
    with pytest.raises(ValueError, match="unused visual waivers"):
        field.merged_b(*args, Path("unreviewed"), merged_capture=current.root, waivers=waivers)
    out = Path("clean")
    proof = field.merged_b(*args, out, merged_capture=current.root, delta_verdicts=[fresh], waivers=waivers)
    assert proof["status"] == "pass"
    assert field._verified_visual(out, current) == proof["digest"]


def test_tree_equal_squash_carries_visual_verdicts_to_new_sha(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, same_tree=True)
    monkeypatch.setattr(audit, "capture", lambda *a, **kw: pytest.fail("equal tree should carry clean verdicts"))
    proof = field.merged_b(*args, Path("clean"))
    assert proof["status"] == "pass" and proof["pending"] == 0
    assert proof["reviewed_tree"] == proof["merged_tree"] == OLD_TREE
    assert proof["reviewed_sha"] == OLD and proof["merged_sha"] == NEW and proof["capture_source_sha"] == OLD


def test_merged_b_binds_release_cut_to_exact_capture(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, reviewed_sha=NEW)
    git = field._git

    def no_squash_parent_check(root, *argv):
        assert argv[0] != "rev-list"
        return git(root, *argv)

    monkeypatch.setattr(field, "_git", no_squash_parent_check)
    out = Path("cut")
    proof = field.merged_b(*args, out)
    assert proof["status"] == "pass" and proof["binding_kind"] == "release-cut"
    assert proof["reviewed_sha"] == proof["merged_sha"] == proof["capture_source_sha"] == NEW
    assert proof["reviewed_tree"] == proof["merged_tree"] == NEW_TREE
    assert proof["review_capture_sha256"] == proof["capture_sha256"] == memory[0][args[1]][1]
    capture = field._capture(args[1], args[4], {"B"}, BUNDLE)
    assert field._verified_visual(out, capture, BUNDLE) == proof["digest"]
    manifest, _, files = memory[0][out]
    audit._publish(Path("unmarked-cut"), "merged-b",
                   {key: value for key, value in manifest.items() if key != "binding_kind"}, files)
    with pytest.raises(ValueError, match="invalid release-cut visual binding"):
        field._verified_visual(Path("unmarked-cut"), capture, BUNDLE)


def test_merged_b_rejects_release_cut_tree_mismatch(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, reviewed_sha=NEW)
    field._json(args[3])["reviewed_tree"] = OLD_TREE
    with pytest.raises(ValueError, match="merge receipt tree mismatch"):
        field.merged_b(*args, Path("wrong-tree"))


def test_merged_b_rejects_release_cut_recapture_with_different_seal(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, reviewed_sha=NEW)
    current = _b_capture(memory, Path("different-capture"), NEW, ["old"], formatter="changed layout\n")
    with pytest.raises(ValueError, match="same sealed review and merged capture"):
        field.merged_b(*args, Path("wrong-capture"), merged_capture=current.root)


def test_merged_b_rejects_release_cut_verdicts_from_different_capture(memory, monkeypatch, packet_ingest):
    reviewed, baseline, index, receipt, entries = _indexed_review(memory, monkeypatch, [NATIVE_CASE], [NATIVE_CASE])
    field._json(receipt)["merged_sha"] = OLD
    inherited = packet_ingest(Path.cwd() / "I3", baseline, "B1a")
    entries["verdicts"] = [inherited.name]
    native = packet_ingest(Path("IB3-native"), reviewed.root, "B3", [NATIVE_CASE])
    with pytest.raises(ValueError, match="missing clean reviewed visual verdicts.*B:default"):
        field.merged_b(BUNDLE, index, [native], receipt, Path("git"), OLD, Path("wrong-verdicts"))
    exact = packet_ingest(Path("IB3-all"), reviewed.root, "B3")
    assert field.merged_b(BUNDLE, index, [exact], receipt, Path("git"), OLD, Path("cut"))["status"] == "pass"


def test_same_inventory_with_changed_formatter_requires_reread(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest)
    new = _b_capture(memory, Path("merged-capture"), NEW, ["old"], formatter="different layout\n")
    proof = field.merged_b(*args, Path("held"), merged_capture=new.root)
    assert proof["status"] == "hold"
    assert audit.load_json(memory[0][Path("held")][2]["assignments.json"]) == ["B:default"]


def test_forged_tree_and_wrong_merged_capture_fail(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest)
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


def test_merged_b_retires_waiver_after_merged_delta_pass(memory, monkeypatch, packet_ingest):
    args = _merge_args(memory, monkeypatch, packet_ingest, defects={"B:default": "layout"})
    current = _b_capture(memory, Path("merged-capture"), NEW, ["old"], formatter="different layout\n")
    fresh = packet_ingest(Path("IB3m"), current.root, "Bm", ["B:default"])
    waivers, _ = _waiver_file(monkeypatch, LAYOUT_WAIVER)
    out = Path("retired")
    proof = field.merged_b(*args, out, merged_capture=current.root, delta_verdicts=[fresh], waivers=waivers)
    assert proof["status"] == "pass" and proof["retired_waivers"] == 1
    [retired] = audit.load_lines(memory[0][out][2]["retired_waivers.jsonl"])
    assert retired["waiver"] == LAYOUT_WAIVER
    assert retired["verdict"]["verdict"] == "pass"
    assert retired["verdict"]["ingest_sha256"] == memory[0][fresh][1]


def test_merged_b_rejects_a_verdict_ingest_listed_twice(memory, monkeypatch, packet_ingest):
    bundle, review, verdicts, receipt, git, sha = _merge_args(memory, monkeypatch, packet_ingest, same_tree=True)
    with pytest.raises(ValueError, match="listed more than once"):
        field.merged_b(bundle, review, [*verdicts, *verdicts], receipt, git, sha, Path("twice"))
