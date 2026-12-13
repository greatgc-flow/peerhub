"""Pins for the M0 workload validation and statistics."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tools import m0_bench as m0
from tools.ci_local import PrePRCheck


def paired_rows(
    case: str,
    baseline: Callable[[int, int], float | list[int]],
    candidate: Callable[[int, int], float | list[int]],
) -> list[dict[str, Any]]:
    timings = {"baseline": baseline, "candidate": candidate}
    return [
        {"case": case, "block": block, "slot": slot, "side": side,
         "time_ms": timings[side](block, slot)}
        for block in range(m0.BLOCKS)
        for slot in range(m0.SLOTS)
        for side in m0.side_order(block, slot, paired=True)
    ]


def test_known_paired_ratios_and_family_confidence() -> None:
    registration = {"seed": 927, "comparisons": [
        {"case": "target", "metric": "time_ms", "quantile": 0.5, "limit": 0.80},
        {"case": "control", "metric": "time_ms", "quantile": 0.95, "limit": 1.05},
    ]}

    def baseline(block: int, slot: int) -> int:
        return 10 + block * 20 + slot * 2

    rows = paired_rows("target", baseline, lambda b, s: baseline(b, s) * 0.75)
    rows += paired_rows("control", baseline, baseline)
    report = m0.compare(registration, [{"rows": rows}])
    target, control = report["attempts"][0]["results"]
    assert report["status"] == "PASS"
    assert report["coverage"] == pytest.approx(0.975)
    assert report["resamples"] == 10_000
    assert target["ratio"] == target["upper_ratio"] == 0.75
    assert target["block_ratios"] == [0.75] * 3
    assert target["change_percent"] == -25
    assert target["change_ms"] == -17
    assert control["ratio"] == control["upper_ratio"] == 1


def test_watch_weights_each_watch_once_despite_correlated_frames() -> None:
    def baseline(_block: int, slot: int) -> list[int]:
        # Fast watches contribute many correlated frames, slow watches few.
        return [1] * 500 if slot < 36 else [10] * 3

    def candidate(block: int, slot: int) -> list[int]:
        return baseline(block, slot) if slot < 36 else [12]

    rows = paired_rows("watch_keyboard", baseline, candidate)
    report = m0.compare({"seed": 23, "comparisons": [
        {"case": "watch_keyboard", "metric": "time_ms", "quantile": 0.95,
         "limit": 1.05, "per_watch_median": True},
    ]}, [{"rows": rows}])
    result = report["attempts"][0]["results"][0]
    assert result["baseline"]["n"] == 120
    assert result["baseline"]["p95_ms"] == 10
    assert result["candidate"]["p95_ms"] == 12
    assert report["status"] == "FAIL"


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "swapped"])
def test_incomplete_or_reordered_pairs_are_rejected(mutation: str) -> None:
    rows = paired_rows("control", lambda *_: 10, lambda *_: 10)
    assert [row["side"] for row in rows[0:4]] == ["baseline", "candidate", "candidate", "baseline"]
    assert [row["side"] for row in rows[80:84]] == ["candidate", "baseline", "baseline", "candidate"]
    if mutation == "missing":
        rows.pop()
    elif mutation == "duplicate":
        rows[-1] = rows[-2]
    else:
        rows[0], rows[1] = rows[1], rows[0]
    with pytest.raises(ValueError, match="incomplete, duplicate, or out-of-order"):
        m0.paired_blocks(rows, {"case": "control", "metric": "time_ms"})


def test_pooled_target_does_not_replace_two_block_improvements() -> None:
    rows = paired_rows(
        "target", lambda block, _slot: (20, 10, 15)[block],
        lambda block, _slot: (3, 9, 13)[block],
    )
    report = m0.compare({"seed": 10, "comparisons": [
        {"case": "target", "metric": "time_ms", "quantile": 0.5, "limit": 0.80},
    ]}, [{"rows": rows}])
    result = report["attempts"][0]["results"][0]
    assert result["ratio"] == 9 / 15
    assert report["status"] == "FAIL"


def test_preregistered_repeat_spends_error_budget_up_front_and_exhausts_it() -> None:
    rows = paired_rows("control", lambda *_: 10, lambda _b, s: 20 if s >= 38 else 10)
    registration = {"seed": 71, "allow_repeat": True, "comparisons": [
        {"case": "control", "metric": "time_ms", "quantile": 0.95, "limit": 1.05},
    ]}
    first_attempt = {"run_id": "first", "rows": rows}
    second_attempt = {"run_id": "second", "rows": paired_rows(
        "control", lambda *_: 11, lambda _b, s: 21 if s >= 38 else 11,
    )}
    first = m0.compare(registration, [first_attempt])
    assert first["coverage"] == pytest.approx(0.975)
    assert first["status"] == "INCONCLUSIVE"
    assert m0.compare(registration, [first_attempt, second_attempt])["status"] == "FAIL"
    with pytest.raises(ValueError, match="distinct run IDs"):
        m0.compare(registration, [first_attempt, first_attempt])


def test_phase_transcript_requires_every_successful_phase_and_exact_collection() -> None:
    node = m0.NODES["ask"][0]
    events = [
        ["nodes", [node]],
        ["phase", node, "setup", 0.012, "passed"],
        ["phase", node, "call", 0.003, "passed"],
        ["phase", node, "teardown", 0.001, "passed"],
    ]

    def transcript() -> bytes:
        return "\n".join("." + m0.MARKER + json.dumps(event) for event in events).encode()

    assert m0.phase_sample(transcript(), (node,), "ask") == {"phase_ms": 3}
    assert m0.phase_sample(transcript(), (node,), "architecture") == {"phase_ms": 15}
    events.pop()
    with pytest.raises(ValueError, match="incomplete phase"):
        m0.phase_sample(transcript(), (node,), "ask")
    events[0][1] = ["unexpected"]
    with pytest.raises(ValueError, match="collected nodes changed"):
        m0.phase_sample(transcript(), (node,), "ask")


def test_frozen_pre_pr_workload_has_generation_hash_patterns_and_focused_nodes() -> None:
    manifest = m0.freeze()
    checks = {check["name"]: check for check in manifest["checks"]}
    assert manifest["changed_paths"] == ("peerhub/cli/app.py", "peerhub/cli/monitor.py")
    assert checks["focused-tests"]["args"][-2:] == (m0.ARCH, m0.MONITOR)
    assert checks["generate-monitor-snapshots"]["outputs"]
    assert "monitor-goldens" in checks and "pyright" in checks


def test_replay_uses_production_check_executor_and_stops_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    check = {"name": "check", "args": ["-m", "tool"], "outputs": ["generated.json"]}
    calls: list[PrePRCheck] = []
    monkeypatch.setattr(m0, "read_json", lambda _path: {"checks": [check, check]})

    def run(_root: Path, entry: PrePRCheck) -> int:
        calls.append(entry)
        return 7

    monkeypatch.setattr("tools.ci_local.run_pre_pr_check", run)
    assert m0.host_replay("manifest.json") == 7
    assert calls == [PrePRCheck("check", ("-m", "tool"), ("generated.json",))]


@pytest.mark.parametrize("mode", ["replay", "actual"])
def test_pre_pr_archives_five_timed_gate_runs_and_untimed_evidence(
    monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    manifest = {
        "focused": [m0.ARCH, m0.MONITOR],
        "checks": [
            {"name": "focused-tests", "args": ["-m", "pytest", m0.ARCH], "outputs": []},
            {"name": "generate", "args": ["-m", "generator"], "outputs": ["generated.json"]},
        ],
    }
    transcript = (m0.MARKER + json.dumps(["nodes", ["expected::node"]])).encode()
    gated: list[Path] = []
    monkeypatch.setattr(m0, "read_json", lambda _path: manifest)

    def execute(
        root: Path, argv: list[str], _env: dict[str, str], *, timeout: int = 120,
    ) -> tuple[float, bytes, bytes]:
        if "host_actual_checks" in argv[1]:
            assert mode == "actual"
            return 100, json.dumps(manifest["checks"]).encode(), b""
        if "host_hashes" in argv[1]:
            assert argv[-1] == "generated.json"
            return 100, b'{"generated.json": "hash"}', b""
        assert timeout == 3600
        gated.append(root)
        if mode == "actual":
            assert argv == ["-m", "tools.ci_local", "pre-pr", "--base", "origin/main",
                            "--test", m0.ARCH, "--test", m0.MONITOR]
            return 8, b"Running focused-tests\r\n" + transcript + b"\r\nRunning generate\r\n", b""
        assert "host_replay" in argv[1]
        return 7, transcript, b""

    monkeypatch.setattr(m0, "execute", execute)
    checkouts = [Path(f"checkout-{i}") for i in range(5)]
    report = m0.pre_pr(mode, checkouts, Path("manifest.json"), "origin/main")
    assert gated == checkouts
    assert report["summary"]["n"] == 5
    assert report["summary"]["p50_ms"] == (8 if mode == "actual" else 7)
    assert report["rows"][0]["collected_nodes"] == [["expected::node"]]
    assert report["rows"][0]["generated_sha256"] == {"generated.json": "hash"}
