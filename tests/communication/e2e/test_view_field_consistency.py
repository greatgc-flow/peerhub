"""Pin cross-view reads and the A5 verifier's exact coverage boundary."""
from pathlib import Path
from typing import Any

import pytest

from tools import residual_view_audit as audit
from tools import residual_view_field as field

CASES = audit.ROOT / "tests/communication/fixtures/residual_views/cases.json"
RELEASE = "f55e10b99da105efd2ce4aa8f09ec7c8eedcd0b4"
CANDIDATE = "a" * 40
OTHER = "b" * 40
TREE = "c" * 40
RULE = dict.fromkeys(audit.RULE_PROPERTIES, "synthetic observation")


def test_sealed_fixture_cross_view_consistency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Exercise the real offline worker from the working tree, including before the PR is committed.
    monkeypatch.setattr(audit, "_checkout", lambda root, _sha: (root, CANDIDATE, TREE))
    monkeypatch.setattr(audit, "_git", lambda root, *args: audit.read_locator(root, args[-1].split(":", 1)[1]))
    monkeypatch.setattr(field, "_tree", lambda _root, _sha: TREE)
    bundle, output = tmp_path / "bundle", tmp_path / "capture"
    audit.seed(CASES, bundle)
    result = audit.capture(bundle, "A", output, expect_sha=CANDIDATE)
    assert result["pending_native"] == ["A2:monitor-adaptive", "A2:monitor-rich", "A2:monitor-scroll"]
    with pytest.raises(ValueError, match="bundle's scenario inventory"):
        field._field_capture(output, audit.ROOT, bundle)  # pyright: ignore[reportPrivateUsage]

    capture = field._field_capture(output, audit.ROOT)  # pyright: ignore[reportPrivateUsage]
    _, _, bundled = audit.read_seal(bundle, "bundle")
    expected_ids = {case["id"] for case in audit.load_lines(bundled["commands.jsonl"])
                    if case["lane"] in {"A1", "A2"} and not case["tty"]}
    assert capture.cases.keys() == expected_ids
    assert {key[2] for key in capture.fields} == expected_ids

    plan = capture.json_outputs["A1:diag-monitor-default", "stdout"]["monitor"]
    snapshot = capture.json_outputs["A2:monitor-snapshot-json", "stdout"]
    for name in ("schema_version", "selected_groups", "available_groups", "read_at", "store_selection"):
        assert plan[name] == snapshot[name], name
    assert snapshot["read_at"] == capture.meta["clock"]
    # System load is sampled independently by each command.
    assert {key: group for key, group in plan["groups"].items() if key != "system"} == {
        key: group for key, group in snapshot["groups"].items() if key != "system"
    }
    running = capture.json_outputs["A1:diag-running", "stdout"]
    assert running["read_at"] == snapshot["read_at"]
    assert running["rows"] == snapshot["groups"]["activity"]["data"]["asks"] == []
    compact = capture.clips["A2:monitor-compact-pipe"]["stdout"]
    assert "RUNNING 0" in compact.splitlines()
    missing = {"reason": "unknown_id", "records_returned": 0}
    for case_id in ("A1:show-missing", "A1:result-prompt-missing", "A1:result-reply-missing",
                    "A1:result-position-missing", "A1:result-run-missing", "A1:download-missing"):
        assert capture.clips[case_id]["rc"] == 1
        assert capture.json_outputs[case_id, "stdout"] == missing


def _capture(root: Path, sha: str, lane: str, clock: int, cases: list[dict[str, Any]],
             clips: list[dict[str, Any]]) -> field.Capture:
    case_map = {case["id"]: case for case in cases}
    fields = {}
    for i, (case, clip) in enumerate(zip(cases, clips, strict=True), 1):
        for name, instances in audit._observed_fields(case, clip).items():  # pyright: ignore[reportPrivateUsage]
            key = (case["argv"][0], case["lane"], case["id"], name)
            fields[key] = {"key": list(key), "instances": instances, "sources": case["sources"],
                           "evidence": {"path": "captures.jsonl", "line": i}}
    binding = {"source_sha": sha, "tree": TREE, "clock": clock, "bundle_sha256": "1" * 64,
               "fixture_sha256": "2" * 64, "protocol_sha256": "3" * 64}
    meta = {**binding, "lane": lane, "role": "release" if sha == RELEASE else "candidate",
            "tasks_sha256": audit.digest(audit.json_lines(cases))}
    sources = {name: {"original_path": name} for case in cases for name in case["sources"]}
    return field.Capture(root, meta, audit.digest(audit.json_bytes(meta)), case_map,
                         {clip["id"]: clip for clip in clips}, fields, sources,
                         {"measurements.jsonl": audit.json_lines(clips + clips[::-1])})


def _clip(case: dict[str, Any], stdout: str) -> dict[str, Any]:
    stderr = "unknown ask ID\n" if case["stderr_kind"] == "text" else ""
    return {"id": case["id"], "rc": case["expected_rc"], "stdout": stdout, "stderr": stderr, "elapsed_ns": 500,
            "reads": 1, "consumed_bytes": len(stdout.encode()) + len(stderr.encode()), "renderer": {"mode": "pipe"}}


@pytest.mark.parametrize("fault", ["none", "late-field", "missing-instance", "duplicate-release", "wrong-candidate-sha"])
def test_a5_requires_full_ledger_and_exact_paired_shas(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    # Model already-sealed inputs at the verifier's I/O boundary. Both workflow rounds stay identical.
    matrix = audit.load_json(CASES.read_bytes())
    clock = matrix["clock"]
    inventory = {"help": sorted({case["command"] for case in matrix["cases"]}), "explain": []}
    cases = {case["id"]: case for case in audit.commands(matrix, inventory)}
    tasks = [cases[identifier] for identifier in audit.TASKS]
    workflow_stdout = ("PICK profile=-\n", '{"records_returned":0}', '{"rows":[]}', '{"stream_id":"audit"}')
    clips = [_clip(case, stdout) for case, stdout in zip(tasks, workflow_stdout, strict=True)]
    inputs = Path("A5-inputs.json").absolute()
    release, candidate = (_capture(inputs.parent / role, sha, "workflow", clock, tasks, clips)
                          for role, sha in (("release", RELEASE), ("candidate", CANDIDATE)))
    a_cases = [cases["A1:diag-plan"], cases["A2:monitor-snapshot-json"]]
    a_clips = [_clip(a_cases[0], '{"pick":null}'),
               _clip(a_cases[1], '{"pools":[{"remaining":24},{"remaining":null}],"stale_reason":"aged"}')]
    fields = _capture(inputs.parent / "fields", CANDIDATE, "A", clock, a_cases, a_clips)
    rows = {}
    for key, emitted in fields.fields.items():
        rows[key] = {**emitted, "source": fields.sources[emitted["sources"][0]], "ingest_sha256": "4" * 64,
                     "shape": field._field_shape(fields, key), "rule": RULE,  # pyright: ignore[reportPrivateUsage]
                     "declaration": None, "symbols": []}
    late = ("monitor", "A2", "A2:monitor-snapshot-json", "stdout/stale_reason")
    if fault == "late-field":
        del rows[late]
    if fault == "missing-instance":
        repeated = ("monitor", "A2", "A2:monitor-snapshot-json", "stdout/pools[]/remaining")
        rows[repeated] = {**rows[repeated], "instances": ["/pools/0/remaining"]}

    def receipt(capture: field.Capture) -> dict[str, Any]:
        return {"capture": capture.root.name, "capture_sha256": capture.seal, "decisions": {
            case["id"]: {"verdict": "pass", "decision": case["task"]["decision"], "reason": "synthetic control"}
            for case in tasks}}

    captures = {capture.root: capture for capture in (release, candidate)}
    index = {"stage": "A5", "candidate_sha": OTHER if fault == "wrong-candidate-sha" else CANDIDATE,
             "components": {"V": OTHER}, "fields": fields.root.name, "ledger": "ledger",
             "release": receipt(candidate if fault == "duplicate-release" else release), "candidate": receipt(candidate)}
    # Git and artifact transport are mocked; verify, the pairing rules, and the ledger checks are real.
    monkeypatch.setattr(field, "_json", lambda _path: index)
    monkeypatch.setattr(field, "_tree", lambda _root, _sha: TREE)
    monkeypatch.setattr(field, "_git", lambda _root, *_args: b"")
    monkeypatch.setattr(field, "_capture", lambda path, *_args: captures[path])
    monkeypatch.setattr(field, "_field_capture", lambda *_args: fields)
    monkeypatch.setattr(field, "_ledger", lambda *_args: ({**fields.binding, "capture_sha256": fields.seal}, "5" * 64, rows))
    monkeypatch.setattr(audit, "_outside", lambda path, *_roots: path)
    verdicts: list[dict[str, Any]] = []

    def publish(_path: Path, kind: str, meta: dict[str, Any], files: dict[str, bytes]) -> str:
        assert kind == "view-verification"
        verdicts.append({**meta, **audit.load_json(files["workflows.json"])})
        return "6" * 64

    monkeypatch.setattr(audit, "_publish", publish)
    errors = {"late-field": "full candidate ledger keys", "missing-instance": "field provenance or instance mismatch",
              "duplicate-release": "pinned release and exact candidate", "wrong-candidate-sha": "pinned release and exact candidate"}
    if fault in errors:
        with pytest.raises(ValueError, match=errors[fault]):
            field.verify(Path("bundle"), inputs, Path("verdict"))
        assert not verdicts
        return

    result = field.verify(Path("bundle"), inputs, Path("verdict"))
    assert result["status"] == "pass" and result["count"] == len(fields.fields)
    assert result["release_source_sha"] == RELEASE and result["source_sha"] == CANDIDATE
    assert result["field_capture_sha256"] == fields.seal and result["ledger_sha256"] == "5" * 64
    assert len(verdicts) == 1
    verdict = verdicts[0]
    assert verdict["release"] == verdict["candidate"]
    assert set(verdict["release"]) == set(audit.TASKS)
    assert all(len(rounds) == 2 for rounds in verdict["release"].values())
