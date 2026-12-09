from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import residual_view_audit as audit

CASES = audit.ROOT / "tests/communication/fixtures/residual_views/cases.json"
SHA = "a" * 40
SOURCE = "peerhub/cli/app.py"


def test_parser_and_explain_coverage_detects_dropped_case():
    inventory = audit._inventory()
    matrix = audit.load_json(CASES.read_bytes())
    commands = audit.commands(matrix, inventory)
    assert {tuple(row["argv"][:-1]) for row in commands if row["id"].startswith("B:help:")} == {
        tuple(path.split()) for path in inventory["help"]
    }
    assert [row["id"] for row in commands if row["id"].startswith("B:explain:")] == [
        f"B:explain:{topic}" for topic in inventory["explain"]
    ]
    assert any(row["id"] == "B:help:peer show" for row in commands)
    with pytest.raises(ValueError, match="missing or conflicting output cases.*future command"):
        audit.commands(matrix, {**inventory, "help": [*inventory["help"], "future command"]})
    matrix["cases"] = [case for case in matrix["cases"] if case["command"] != "peer show"]
    with pytest.raises(ValueError, match="missing or conflicting output cases.*peer show"):
        audit.commands(matrix, inventory)


def test_locator_requires_an_approved_root():
    assert audit.read_locator(audit.ROOT, SOURCE).startswith(b'"""PeerHub CLI')
    for path in ("../README.md", "/README.md", r"peerhub\cli\app.py", "D:/README.md", "peerhub/NUL.txt"):
        with pytest.raises(ValueError, match="root-relative locator"):
            audit.read_locator(audit.ROOT, path)


def test_reparse_component_is_refused_before_following_it(monkeypatch):
    lstat = Path.lstat
    blocked = audit.ROOT / "peerhub" / "cli"

    def fake_lstat(path):
        if path == blocked:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    with pytest.raises(ValueError, match="symlink or reparse point"):
        audit.read_locator(audit.ROOT, SOURCE)


def test_capture_guard_blocks_process_network_and_external_database(monkeypatch):
    for event in ("subprocess.Popen", "_winapi.CreateProcess", "os.startfile", "socket.connect", "socket.getaddrinfo"):
        with pytest.raises(audit.CaptureEffect, match="offline capture blocked"):
            audit.offline_guard(event, ())
    monkeypatch.chdir(audit.ROOT)
    approved = audit.ROOT / "tests"
    with pytest.raises(audit.CaptureEffect, match="external path"):
        audit._isolate(approved, "sqlite3.connect", ((audit.ROOT / "unapproved.db").as_uri() + "?mode=ro",))
    with pytest.raises(audit.CaptureEffect, match="external path"):
        audit._isolate(approved, "open", (audit.ROOT / "README.md", "w", os.O_WRONLY))
    audit._isolate(approved, "sqlite3.connect", ((approved / "disposable.db").as_uri() + "?mode=ro",))


def test_json_array_paths_preserve_every_instance():
    case = audit._command("obs", ["diag", "--json"], 1, stdout_kind="json",
                          expected_keys=["exit", "stdout/items[]/age", "stdout/items~2~3"])
    output = {"rc": 0, "stdout": '{"items":[{"age":null},{"age":5}],"items[]":0}', "stderr": ""}
    assert audit._observed_fields(case, output) == {
        "exit": ["/rc"], "stdout/items[]/age": ["/items/0/age", "/items/1/age"], "stdout/items~2~3": ["/items[]"],
    }


def test_windows_viewport_requires_bound_native_observation():
    case = audit._command("viewport", ["monitor", "--snapshot"], 1, tty=True, mode="rich")
    binding = {"source_sha": SHA, "clock": 1}
    renderer = {"platform": "win32", "mode": "rich", "tty": True, "width": 100, "height": 30}
    frame = {"id": "viewport", "renderer": renderer, "frame": "Visible row", "real_peer_starts": 0}
    native = {"binding": binding, "frames": {"viewport": frame}}
    assert audit._frames(native, binding, [case]) == {"viewport": frame}
    with pytest.raises(ValueError, match="approved Windows runner"):
        audit._frames(None, binding, [case])
    with pytest.raises(ValueError, match="binding or case coverage"):
        audit._frames(native, {**binding, "clock": 2}, [case])
    for update in ({"tty": False}, {"height": 31}, {"platform": "linux"}):
        bad = {**native, "frames": {"viewport": {**frame, "renderer": {**renderer, **update}}}}
        with pytest.raises(ValueError, match="incomplete Windows viewport"):
            audit._frames(bad, binding, [case])


def _assignment(columns):
    header = {"schema_version": 1, "lane": "A1" if columns == audit.A_COLUMNS else "B1a", "batch": "b1",
              "manifest_sha256": "b" * 64, "capture_sha256": "c" * 64, "source_sha": SHA, "columns": columns}
    key = ["diag", "A1", "plan", "stdout/pick"]
    rule = dict.fromkeys(audit.RULE_PROPERTIES, "synthetic")
    assignment = {"entries": {"k1": {"key": key, "sources": ["s1"], "evidence": "e1"}},
                  "sources": {"s1": {"path": "source.txt", "source_sha": SHA, "lines": [1, 1]}},
                  "rules": {"r1": rule}, "evidence": {"e1": {"path": "clips.jsonl", "source_sha": SHA, "line": 1}}}
    files = {"source.txt": b"source\n", "clips.jsonl": b"{}\n", "assignment.json": audit.json_bytes(assignment)}
    return header, files, assignment


@pytest.mark.parametrize(("rows", "error"), [
    ([], "missing assigned"),
    ([["k1", "s1", "r1"]], "row width"),
    ([["bad", "s1", "r1", "e1"]], "unknown or duplicate"),
    ([["k1", "s1", "r1", "e1"]] * 2, "unknown or duplicate"),
    ([["k1", "../source", "r1", "e1"]], "source ID"),
    ([["k1", "s1", "r1", "e2"]], "evidence ID"),
    ([["k1", "s1", {"scope": "test"}, "e1"]], "rule properties"),
])
def test_malformed_reply_rows_are_rejected(rows, error):
    header, files, _ = _assignment(audit.A_COLUMNS)
    with pytest.raises(ValueError, match=error):
        audit.annotations(audit.json_lines([header, *rows]), header, files)


def test_annotation_expands_bound_locators_and_rejects_mismatched_header():
    header, files, assignment = _assignment(audit.A_COLUMNS)
    row = ["k1", "s1", "r1", "e1"]
    notes, defects = audit.annotations(audit.json_lines([header, row]), header, files)
    assert notes[0]["source"] == assignment["sources"]["s1"]
    assert notes[0]["rule"] == assignment["rules"]["r1"]
    assert notes[0]["evidence"] == assignment["evidence"]["e1"]
    assert defects == []
    with pytest.raises(ValueError, match="header schema"):
        audit.annotations(audit.json_lines([{**header, "batch": "other"}, row]), header, files)
    with pytest.raises(ValueError, match="duplicate JSON"):
        audit.annotations(b'{"lane":"A1","lane":"B"}\n', header, files)
    assignment["sources"]["s1"]["path"] = "../source.txt"
    with pytest.raises(ValueError, match="root-relative locator"):
        audit.annotations(audit.json_lines([header, row]), header,
                          {**files, "assignment.json": audit.json_bytes(assignment)})


def test_visual_verdict_reports_defect_id_and_requires_detail():
    header, files, _ = _assignment(audit.B_COLUMNS)
    row = ["k1", "defect", "e1", {"id": "layout-1", "detail": "Last line is clipped."}]
    _, defects = audit.annotations(audit.json_lines([header, row]), header, files)
    assert defects == ["layout-1"]
    row[-1] = {"id": "layout-1"}
    with pytest.raises(ValueError, match="defect finding"):
        audit.annotations(audit.json_lines([header, row]), header, files)


def _operator(packet_sha, reply):
    return {"packet_sha256": packet_sha, "reply_sha256": audit.digest(reply), "rc": 0, "request_id": "request-1",
            "scope": "operator-scope", "prompt_id": "prompt-1", "response_record_id": "reply-1", "locator": "s@2"}


def test_recovered_reply_requires_verified_exact_ids_and_body_digest():
    raw = b"sealed reply\n"
    packet_sha = "d" * 64
    receipt = _operator(packet_sha, raw)
    retained = {"status": "verified", "prompt_id": "prompt-1", "response_record_id": "reply-1", "locator": "s@2",
                "response": raw.decode()}
    assert audit._reply_bytes(audit.json_bytes(retained), receipt, packet_sha, "result-json") == raw
    for changed in ({"status": "held"}, {"prompt_id": "other"}, {"response_record_id": "other"},
                    {"locator": "other@2"}, {"response": None}):
        with pytest.raises(ValueError, match="held, foreign or mismatched"):
            audit._reply_bytes(audit.json_bytes({**retained, **changed}), receipt, packet_sha, "result-json")
    with pytest.raises(ValueError, match="digest mismatch"):
        audit._reply_bytes(audit.json_bytes({**retained, "response": "different"}), receipt, packet_sha, "result-json")


def test_seed_check_and_capture_use_disposable_sqlite_copies(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "_checkout", lambda candidate, expect: (candidate, SHA, "b" * 40))
    monkeypatch.setattr(audit, "_git", lambda root, *args: audit.read_locator(root, args[-1].split(":", 1)[1]))
    bundle = tmp_path / "bundle"
    audit.seed(CASES, bundle)
    before = audit.read_seal(bundle, "bundle")
    audit.check(bundle)
    expected = audit.load_lines(before[2]["commands.jsonl"])
    mutation = next(case for case in expected if case["id"] == "B:peer-register")
    look_up = audit._command("B:mutation-absent", ["peer", "get", "--peer", "disposable", "--json"], mutation["clock"],
                             expected_rc=1, stdout_kind="empty", stderr_kind="text")
    monkeypatch.setattr(audit, "_select", lambda _cases, _lane: [mutation, look_up])
    output = tmp_path / "capture"
    audit.capture(bundle, "B", output, expect_sha=SHA)
    capture, _, clips = audit.read_seal(output, "capture")
    outputs = audit.load_lines(clips["captures.jsonl"])
    assert [row["rc"] for row in outputs] == [0, 1]
    assert audit.load_json(outputs[0]["stdout"])["peer_id"] == "disposable"
    assert "peer_not_found" in outputs[1]["stderr"]
    assert capture["real_peer_starts"] == 0
    assert audit.read_seal(bundle, "bundle") == before
    with pytest.raises(FileExistsError, match="already exists"):
        audit._publish(bundle, "bundle", {}, {})
    with pytest.raises(ValueError, match="overlaps"):
        audit.capture(bundle, "B", bundle / "dest", expect_sha=SHA)

    incomplete = tmp_path / "incomplete"
    audit._publish(incomplete, "bundle", before[0], {**before[2], "commands.jsonl": audit.json_lines(expected[1:])})
    with pytest.raises(ValueError, match="missing or changed command"):
        audit.check(incomplete)


def test_capture_child_denies_a_real_process_before_it_starts(tmp_path, monkeypatch):
    # Use the real child bootstrap, with a minimal trusted test harness that attempts a launch.
    harness = tmp_path / "test_worker.py"
    harness.write_text(
        "import subprocess, sys\nfrom tools.residual_view_audit import offline_guard\n"
        "def worker_main():\n    sys.addaudithook(offline_guard)\n"
        "    subprocess.run([sys.executable, '-c', \"open('peer-started', 'w').close()\"], check=True)\n",
        encoding="utf-8", newline="\n",
    )
    monkeypatch.setattr(audit, "KIT", harness)
    with pytest.raises(ValueError, match="offline capture blocked subprocess.Popen"):
        audit._worker(audit.ROOT, {}, tmp_path)
    assert not (tmp_path / "peer-started").exists()


def test_packet_and_ingest_are_atomic_with_idempotent_retry(tmp_path):
    capture = tmp_path / "capture"
    case = audit._command("help", ["--help"], 1)
    audit._publish(capture, "capture", {"bundle_sha256": "b" * 64, "source_sha": SHA}, {
        "commands.jsonl": audit.json_lines([case]), "captures.jsonl": audit.json_lines([{"id": "help", "stdout": "help"}]),
        "sources.json": audit.json_bytes({SOURCE: {"path": "source.txt", "source_sha": SHA, "lines": [1, 1]}}),
        "rules.json": b"{}\n", "source.txt": b"source\n",
    })
    root = tmp_path / "reader"
    sealed = audit.packet(capture, root, "B1a", "batch-1")
    assert sealed == {"digest": audit.check(root)["digest"], "count": 1}
    header = audit.load_json(audit.read_locator(root, "header.json"))
    reply = tmp_path / "spooled.reply"
    receipt = tmp_path / "receipt.json"
    out = tmp_path / "ledger"

    def write_reply(rows):
        raw = audit.json_lines([header, *rows])
        reply.write_bytes(raw)
        receipt.write_bytes(audit.json_bytes(_operator(sealed["digest"], raw)))

    write_reply([["help", "pass", "e1"]])
    with pytest.raises(ValueError, match="row width"):
        audit.ingest(root, "B1a", "batch-1", reply, receipt, out)
    assert not out.exists()
    write_reply([["help", "pass", "e1", None]])
    accepted = audit.ingest(root, "B1a", "batch-1", reply, receipt, out)
    assert audit.ingest(root, "B1a", "batch-1", reply, receipt, out) == accepted
    write_reply([["help", "defect", "e1", {"id": "B-1", "detail": "Broken usage"}]])
    with pytest.raises(ValueError, match="conflicting ingest"):
        audit.ingest(root, "B1a", "batch-1", reply, receipt, out)
    assert audit.check(out)["digest"] == accepted["digest"]
    assert audit.check(root)["digest"] == sealed["digest"]
    with pytest.raises(ValueError, match="overlaps"):
        audit.ingest(root, "B1a", "batch-1", root / "reply", receipt, tmp_path / "other")


def test_capture_is_host_independent_for_store_discovery_and_settings(tmp_path, monkeypatch):
    # explain and monitor discover a store without --db; diag permissions walks up to ancestor settings files.
    monkeypatch.setattr(audit, "_checkout", lambda candidate, expect: (candidate, SHA, "b" * 40))
    monkeypatch.setattr(audit, "_git", lambda root, *args: audit.read_locator(root, args[-1].split(":", 1)[1]))
    host = tmp_path / ".claude"
    host.mkdir()
    (host / "settings.json").write_text('{"permissions": {"allow": ["Bash(rm -rf /host/marker)"]}}', encoding="utf-8")
    bundle = tmp_path / "bundle"
    audit.seed(CASES, bundle)
    wanted = {"A1:diag-permissions", "B:explain:setup", "A2:monitor-compact-pipe"}
    cases = [c for c in audit.load_lines(audit.read_seal(bundle, "bundle")[2]["commands.jsonl"]) if c["id"] in wanted]
    assert {c["id"] for c in cases} == wanted
    assert next(c for c in cases if c["id"] == "A1:diag-permissions")["expected_rc"] == 4
    monkeypatch.setattr(audit, "_select", lambda _cases, _lane: cases)
    output = tmp_path / "scratch" / "capture"
    output.parent.mkdir()
    audit.capture(bundle, "B", output, expect_sha=SHA)  # a wrong rc or a blocked process raises
    rows = audit.load_lines(audit.read_seal(output, "capture")[2]["captures.jsonl"])
    assert {r["id"] for r in rows} == wanted
    # The monitor wraps its store path at the terminal width, so its text carries the scratch location; it is declared.
    flagged = {c["id"] for c in cases if c.get("host_dependent")}
    assert flagged == {"A2:monitor-compact-pipe"}
    text = "".join(r["stdout"] + r["stderr"] for r in rows if r["id"] not in flagged)
    assert "/host/marker" not in text
    assert str(tmp_path) not in text and str(tmp_path).replace("\\", "\\\\") not in text


def test_capture_without_frames_leaves_native_cases_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "_checkout", lambda candidate, expect: (candidate, SHA, "b" * 40))
    monkeypatch.setattr(audit, "_git", lambda root, *args: audit.read_locator(root, args[-1].split(":", 1)[1]))
    bundle = tmp_path / "bundle"
    audit.seed(CASES, bundle)
    cases = audit.load_lines(audit.read_seal(bundle, "bundle")[2]["commands.jsonl"])
    tty = [c for c in cases if c["tty"]]
    pipe = next(c for c in cases if c["id"] == "B:version")
    assert {c["id"] for c in tty} == {"A2:monitor-adaptive", "A2:monitor-rich", "A2:monitor-scroll"}
    monkeypatch.setattr(audit, "_select", lambda _cases, _lane: [pipe, *tty])
    output = tmp_path / "scratch" / "capture"
    output.parent.mkdir()
    summary = audit.capture(bundle, "B", output, expect_sha=SHA)
    assert summary["pending_native"] == sorted(c["id"] for c in tty)
    manifest, _, files = audit.read_seal(output, "capture")
    assert manifest["pending_native"] == summary["pending_native"]
    assert [r["id"] for r in audit.load_lines(files["captures.jsonl"])] == ["B:version"]
    assert [c["id"] for c in audit.load_lines(files["commands.jsonl"])] == ["B:version"]
    report = audit.check(output)
    assert report["complete"] is False and report["pending_native"] == summary["pending_native"]
    with pytest.raises(ValueError, match="incomplete: 3 native cases pending"):
        audit.check(output, require_complete=True)
