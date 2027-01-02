"""Cache-aware resume estimate (#1295, part 1). No test calls a provider."""
from __future__ import annotations

import copy
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli.app import main
from peerhub.core.peer_kinds import config_root_key
from peerhub.extensions.ask import ask
from peerhub.extensions.stream_health import health_line, last_turn_cost
from peerhub.extensions.usage_normalization import normalize_provider_usage
from tests.communication.diag.test_monitor_context_coherence import CX_THREAD, _fixture_index
from tests.communication.fakes import FakeRuntimeTarget

CC_MODEL, CX_MODEL = "claude-opus-5-6", "gpt-6.2-sol"
NOW = float(int(time.time()))  # `last_turn_cost` reads the clock


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    monkeypatch.delenv("PEERHUB_REVIEW_RESUME_INPUT_TOKENS", raising=False)


def _layers(tmp_path: Path) -> list[tuple[str, dict[str, Any]]]:
    from peerhub.extensions.cache_estimate import load_layers

    return copy.deepcopy(load_layers(tmp_path))


class Store:
    """The few tables the estimate reads."""

    def __init__(self, path: str = ":memory:") -> None:
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE bridge_deliveries (delivery_id TEXT, session_handle TEXT, stream_id TEXT, "
                          "peer_id TEXT, seq INTEGER, session_snapshot_json TEXT, certainty TEXT)")
        self.conn.execute("CREATE TABLE bridge_evidence (seq INTEGER PRIMARY KEY, delivery_id TEXT, kind TEXT, detail TEXT)")
        self.conn.execute("CREATE TABLE bridge_session_history (session_handle TEXT, state TEXT, resumable INTEGER, "
                          "runtime_kind TEXT, vendor_session_id TEXT)")
        self.conn.execute("CREATE TABLE bridge_session_monitor_stats (session_handle TEXT, binding_json TEXT)")
        self.conn.execute("CREATE TABLE account_bindings (peer_id TEXT, provider TEXT, config_root TEXT)")
        self.seq = 0
        self.totals: dict[str, list[int]] = {}

    def session(self, handle: str, kind: str = "cc", model: str | None = CC_MODEL, *, root: Path | None = None,
                vendor: str = "native") -> None:
        binding = {"model": model, **({"codex_root_key": config_root_key(str(root))} if root else {})}
        self.conn.execute("INSERT INTO bridge_session_history VALUES (?,'ACTIVE',1,?,?)", (handle, kind, vendor))
        self.conn.execute("INSERT INTO bridge_session_monitor_stats VALUES (?,?)", (handle, json.dumps(binding)))
        self.conn.commit()

    def turn(self, delivery: str, handle: str, *, uncached: int = 0, read: int = 0, mode: str = "resumed",
             context: int | None = None, observed: float = NOW, kind: str = "cc", writes: tuple[int, int] | None = None,
             started: float | None = None, telemetry: bool = True, scope: str | None = None) -> None:
        """One delivery; the arguments are this turn's. cc stores them as they are, cx as session totals."""
        self.seq += 1
        self.conn.execute("INSERT INTO bridge_deliveries VALUES (?,?,'work','p',?,?,'TERMINAL')",
                          (delivery, handle, self.seq, json.dumps({"mode": mode})))
        turn = (uncached, read, *(writes or (0, 0)))
        total = self.totals.setdefault(handle, [0, 0, 0, 0])
        for index, value in enumerate(turn):
            total[index] = value if kind == "cc" else total[index] + value
        if started is not None:
            self.evidence(delivery, "session_call", {"started_at": started})
        if not telemetry:
            return
        reported = ({"input_tokens": total[0], "cache_read_input_tokens": total[1], "cache_creation_input_tokens": 0,
                     "output_tokens": 0} if kind == "cc"
                    else {"input_tokens": total[0] + total[1], "cached_input_tokens": total[1], "output_tokens": 0})
        usage: dict[str, Any] = {"scope": scope or ("delivery" if kind == "cc" else "session_cumulative"),
                                 "normalized": normalize_provider_usage(kind, reported),
                                 "coverage": {"state": "MEASURED"}}
        if writes is not None:
            usage["factors"] = {"tokens": {"cache_write_5m": total[2], "cache_write_1h": total[3]}}
        self.evidence(delivery, "session_telemetry", {
            "provider_kind": kind, "handle": handle, "generation": 1, "observed_at": observed,
            "last_input_tokens": context, "usage": usage})

    def evidence(self, delivery: str, kind: str, detail: dict[str, Any]) -> None:
        self.conn.execute("INSERT INTO bridge_evidence (delivery_id,kind,detail) VALUES (?,?,?)",
                          (delivery, kind, json.dumps(detail)))
        self.conn.commit()


def _scenario(context: int = 200_000, turn_input: int = 3_200_000, *, idle: float = 60, fresh: int = 48_000,
              others: int = 4, model: str | None = CC_MODEL, store: Store | None = None) -> Store:
    """`others` one-turn sessions plus the session `s` (a fresh turn, then the resumed turn `d2`)."""
    store = store or Store()
    for number in range(others):
        store.session(f"f{number}")
        store.turn(f"f{number}", f"f{number}", uncached=fresh, mode="fresh")
    store.session("s", model=model)
    store.turn("d1", "s", uncached=fresh, mode="fresh")
    store.turn("d2", "s", read=turn_input, context=context, observed=NOW - idle)
    return store


def _estimate(store: Store, layers: list[tuple[str, dict[str, Any]]], delivery: str = "d2",
              now: float = NOW) -> dict[str, Any] | None:
    from peerhub.extensions.cache_estimate import session_estimate

    return session_estimate(store.conn, delivery, layers, now, {})


def _any_minute(text: str) -> str:
    """The printed text without its minute: the product reads the clock, and a slow host takes minutes for one test."""
    return re.sub(r"idle \d+m", "idle 0m", text)


def test_warm_large_context_advises_fresh(tmp_path: Path) -> None:
    estimate = _estimate(_scenario(600_000, 9_600_000), _layers(tmp_path))
    assert estimate is not None
    assert estimate == {"unit": "usd", "state": "warm", "idle_seconds": 60, "resume_low": pytest.approx(1.92),
                        "resume_high": pytest.approx(1.92), "fresh": pytest.approx(0.528), "verdict": "fresh"}


def test_under_2x_gives_no_verdict(tmp_path: Path) -> None:
    store = _scenario()
    estimate = _estimate(store, _layers(tmp_path))
    assert estimate is not None and estimate["verdict"] is None
    assert estimate["resume_low"] == pytest.approx(0.64)
    cost = last_turn_cost(store.conn, "d2", workspace=tmp_path)
    assert cost["last_turn_input_tokens"] == 3_200_000 and cost["resume_costly"] is False
    assert cost["estimate"] is not None and _any_minute(cost["resume_estimate"]).startswith("resume ~$0.64 (warm, idle 0m)")


def test_cold_flips_to_fresh(tmp_path: Path) -> None:
    estimate = _estimate(_scenario(idle=3601), _layers(tmp_path))
    assert estimate is not None
    assert (estimate["state"], estimate["verdict"]) == ("cold", "fresh")
    assert estimate["resume_low"] == estimate["resume_high"] == pytest.approx(2.2)


def test_small_context_advises_resume(tmp_path: Path) -> None:
    estimate = _estimate(_scenario(100_000, 100_000), _layers(tmp_path))
    assert estimate is not None and estimate["verdict"] == "resume"


def test_read_rate_moves_break_even(tmp_path: Path) -> None:
    store, layers = _scenario(300_000, 4_800_000), _layers(tmp_path)
    assert (_estimate(store, layers) or {})["verdict"] is None
    layers[0][1]["model_rates"][CC_MODEL]["cached"] = 0.4
    assert (_estimate(store, layers) or {})["verdict"] == "fresh"


def test_boundaries(tmp_path: Path) -> None:
    layers = _layers(tmp_path)
    layers[0][1]["model_rates"][CC_MODEL]["cached"] = 0.25  # exact in binary: warm = C/4, cold fresh = 8R
    assert (_estimate(_scenario(64_000, 64_000, fresh=1000), layers) or {})["verdict"] == "fresh"
    assert (_estimate(_scenario(16_000, 16_000, fresh=1000), layers) or {})["verdict"] == "resume"
    at_ttl = _estimate(_scenario(idle=3600), layers)
    assert at_ttl is not None and at_ttl["state"] == "cold"
    assert (_estimate(_scenario(idle=3599), layers) or {})["state"] == "warm"


def _cx_store(root: Path, fresh: int, *, idle: float = 7200, vendor: str = CX_THREAD,
              turn_input: int = 55_424) -> Store:
    store = Store()
    for number in range(5):
        store.session(f"f{number}", "cx", CX_MODEL)
        store.turn(f"f{number}", f"f{number}", uncached=fresh, mode="fresh", kind="cx")
    store.session("s", "cx", CX_MODEL, root=root, vendor=vendor)
    store.turn("d1", "s", uncached=fresh, mode="fresh", kind="cx")
    store.turn("d2", "s", read=turn_input, observed=NOW - idle, kind="cx")
    return store


def test_unknown_after_ttl_needs_both_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.cache_estimate import estimate_text

    root = tmp_path / "codex"
    _fixture_index(root)
    monkeypatch.setenv("CODEX_HOME", str(root))
    layers = _layers(tmp_path)
    verdicts: dict[int, object] = {}
    for fresh in (1000, 2000, 200_000):
        estimate = _estimate(_cx_store(root, fresh), layers)
        assert estimate is not None and estimate["state"] == "unknown" and estimate["unit"] == "credits"
        assert estimate["resume_low"] < estimate["resume_high"]
        assert " cr.." in estimate_text(estimate) and "(idle 2h00m)" in estimate_text(estimate)
        verdicts[fresh] = estimate["verdict"]
    assert verdicts == {1000: "fresh", 2000: None, 200_000: "resume"}


@pytest.mark.parametrize("missing", ["ttl_seconds", "write", "rate", "context", "turn_input", "samples", "model"])
def test_missing_fact_is_silent(tmp_path: Path, missing: str) -> None:
    layers = _layers(tmp_path)
    assert _estimate(_scenario(), layers) is not None
    if missing in ("ttl_seconds", "write"):
        del layers[0][1]["cache"]["cc"][missing]
    elif missing == "rate":
        del layers[0][1]["model_rates"][CC_MODEL]
    store = _scenario(None if missing == "context" else 200_000,  # type: ignore[arg-type]
                      0 if missing == "turn_input" else 3_200_000,
                      others=3 if missing == "samples" else 4,
                      model=None if missing == "model" else CC_MODEL)
    assert _estimate(store, layers) is None
    store = Store()
    store.session("x")
    store.turn("x", "x", uncached=1, mode="fresh")
    assert last_turn_cost(store.conn, "x", workspace=tmp_path)["resume_estimate"] is None


def test_stale_or_dead_session_is_silent(tmp_path: Path) -> None:
    layers = _layers(tmp_path)
    assert _estimate(_scenario(idle=-5), layers) is None
    for column, value in (("state", "LOST"), ("resumable", 0)):
        store = _scenario()
        store.conn.execute(f"UPDATE bridge_session_history SET {column}=? WHERE session_handle='s'", (value,))
        assert _estimate(store, layers) is None
    store = _scenario()
    store.turn("d3", "s", telemetry=False)
    assert _estimate(store, layers, "d3") is None
    assert _estimate(store, layers, "d2") is None  # older telemetry would overstate the idle time


def test_t_is_the_delta_of_two_deliveries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """cx counts the session: the delta is 10 calls of 55,424, the raw total (60k more) would be 11."""
    root = tmp_path / "codex"
    _fixture_index(root)
    monkeypatch.setenv("CODEX_HOME", str(root))
    store = _cx_store(root, 60_000, idle=60, turn_input=554_240)
    estimate = _estimate(store, _layers(tmp_path))
    assert estimate is not None and estimate["resume_low"] == pytest.approx(10 * 55_424 * 2.5 / 1e6)


@pytest.mark.parametrize("scope", ["delivery", "session_cumulative"])  # the second: a cc row stored before per-ask
def test_cc_counters_are_the_asks_own(tmp_path: Path, scope: str) -> None:
    store = _scenario(fresh=60_000)
    store.turn("d3", "s", read=1_000_000, context=100_000, scope=scope)
    estimate = _estimate(store, _layers(tmp_path), "d3")  # less input than d2 read, so no difference exists
    assert estimate is not None and estimate["resume_low"] == pytest.approx(10 * 100_000 * 0.2 / 1e6)


@pytest.mark.parametrize("scope", ["delivery", "session_cumulative"])
def test_cc_five_minute_writes(tmp_path: Path, scope: str) -> None:
    def store(first: tuple[int, int], second: tuple[int, int] | None) -> Store:
        built = _scenario(others=4)
        built.session("w")
        built.turn("w1", "w", uncached=48_000, mode="fresh", writes=first, scope=scope)
        built.turn("w2", "w", read=3_200_000, context=200_000, observed=NOW - 400, writes=second, scope=scope)
        return built

    layers = _layers(tmp_path)
    five = store((5000, 0), (3000, 0))  # fewer than the turn before: still this turn's own 5-minute writes
    assert _estimate(five, layers, "w2") is None
    assert _estimate(store((0, 1000), (500, 0)), layers, "w2") is None
    assert _estimate(store((0, 1000), (500, 1)), layers, "w2") is not None
    assert _estimate(store((500, 0), (0, 1000)), layers, "w2") is not None
    assert _estimate(store((0, 1000), None), layers, "w2") is not None  # a missing counter does not silence
    layers[0][1]["cache"]["cc"].update(ttl_seconds=300, write=1.25)
    estimate = _estimate(five, layers, "w2")
    assert estimate is not None and estimate["state"] == "cold"


def test_cx_context_from_rollout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "codex"
    _fixture_index(root)
    layers = _layers(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(root))
    store = _cx_store(root, 1000, idle=60)
    estimate = _estimate(store, layers)
    assert estimate is not None and estimate["resume_low"] == pytest.approx(55_424 * 2.5 / 1e6)
    cost = last_turn_cost(store.conn, "d2", workspace=tmp_path)
    assert cost["context_tokens"] is None and cost["estimate"] is not None

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "other"))  # not the default root any more
    assert _estimate(store, layers) is None
    store.conn.execute("INSERT INTO account_bindings VALUES ('p','cx',?)", (str(root),))
    assert _estimate(store, layers) == estimate
    assert _estimate(_cx_store(tmp_path / "wrong", 1000, idle=60), layers) is None


@pytest.mark.parametrize(("raw", "costly"), [("100", True), ("abc", False), ("-1", False)])
def test_env_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                    raw: str, costly: bool) -> None:
    from peerhub.extensions import ask as ask_module

    monkeypatch.setenv("PEERHUB_REVIEW_RESUME_INPUT_TOKENS", raw)
    store = _scenario()
    cost = last_turn_cost(store.conn, "d2", workspace=tmp_path)
    assert cost["resume_costly"] is costly
    line = health_line({"verdict": "OK", "action": "resume", "facts": cost})
    assert ("3200000 input tokens; consider --fresh" in line) is costly
    reply = {"status": "completed", "certainty": "TERMINAL", "response": "ok", "peer_id": "cc", "stream_id": "work",
             "peer_resume_budget": cost}
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: reply)
    main(["--db", str(tmp_path / "unused.db"), "ask", "cc", "x", "--stream", "work"])
    assert ("resume_costly: last turn used 3200000" in capsys.readouterr().err) is costly
    if costly:
        assert cost["estimate"]["verdict"] is None and cost["resume_estimate"] in line


# --- through real asks -------------------------------------------------------------------------------------------


class ScriptedClaude(FakeRuntimeTarget):
    runtime_kind = "cc"

    def __init__(self) -> None:
        super().__init__(fingerprint="adapter:cc:v1", binding="cc.standard/claude-opus-5-6/low")

    def session_binding(self) -> dict[str, Any]:
        return {"profile": "cc.standard", "model": CC_MODEL, "effort": "low", "writable": False}


def _script(runtime: ScriptedClaude, uncached: int, read: int, context: int) -> None:
    reported = {"input_tokens": uncached, "cache_read_input_tokens": read, "cache_creation_input_tokens": 0,
                "output_tokens": 1}
    telemetry = {"schema_version": 1, "scope": "delivery", "source": "cc.result.usage", "reported": reported,
                 "normalized": normalize_provider_usage("cc", reported), "coverage": {"state": "MEASURED"},
                 "context": {"tokens": context, "window": 1_000_000}}
    runtime.script_deliver(("started", "turn"), ("terminal", {
        "response": "ok", "vendor_session": {"id": "native-1"}, "provider_telemetry": telemetry}))


def _asks(tmp_path: Path, context: int, turn_input: int) -> tuple[dict[str, Any], dict[str, Any], ScriptedClaude]:
    """Five fresh asks of 48k, then one resume of the last of them."""
    workspace = tmp_path / "work"
    workspace.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "store" / "core.db"
    runtime = ScriptedClaude()
    options = dict(db_path=db, peer_id="cc", runtime=runtime, workspace=workspace, stream_id="work")
    for number in range(5):
        _script(runtime, 48_000, 0, 48_000)
        ask(prompt=f"fresh {number}", fresh=True, **options)
    _script(runtime, 48_000, turn_input, context)
    result = ask(prompt="more", **options)
    assert result["session"]["mode"] == "resumed"
    return result, options, runtime


def _health_text(db: Path, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert main(["--db", str(db), "diag", "health", "--stream", "work"]) == 0
    return capsys.readouterr().out


def test_prints_only_when_costly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                 capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions import ask as ask_module

    def stderr_of(result: dict[str, Any], db: Path) -> str:
        with monkeypatch.context() as patch:
            patch.setattr(ask_module, "ask", lambda *args, **kwargs: result)
            main(["--db", str(db), "ask", "cc", "x", "--stream", "work"])
        return capsys.readouterr().err

    result, options, _ = _asks(tmp_path / "large", 600_000, 9_600_000)
    text = "resume ~$1.92 (warm, idle 0m) | fresh ~$0.53"
    assert _any_minute(result["peer_resume_budget"]["resume_estimate"]) == text
    assert f"Advisory: resume_costly: {text}; consider --fresh." in _any_minute(stderr_of(result, options["db_path"]))
    assert f"resume_costly: {text}; consider --fresh" in _any_minute(_health_text(options["db_path"], capsys))

    result, options, _ = _asks(tmp_path / "small", 10_000, 600_000)  # over the old 500k rule
    assert "peer_resume_budget" not in result
    assert "resume_costly" not in stderr_of(result, options["db_path"])
    health = _health_text(options["db_path"], capsys)
    line = next(line for line in health.splitlines() if line.startswith("health:"))
    assert "costly" not in line and "resume ~" not in line


@pytest.mark.parametrize("broken", ["cache = 1\n", "[cache.cc]\nwrite = -1\n",
                                    f'[model_rates."{CC_MODEL}"]\ninput = -1\n'])
def test_broken_config_keeps_reply(tmp_path: Path, broken: str) -> None:
    config = tmp_path / "work" / ".peerhub" / "config"
    config.mkdir(parents=True)
    (config / "models.toml").write_text(broken, encoding="utf-8")
    result, _, _ = _asks(tmp_path, 600_000, 9_600_000)
    assert result["response"] == "ok"


def test_dry_run_and_session_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  capsys: pytest.CaptureFixture[str]) -> None:
    _, options, _ = _asks(tmp_path, 600_000, 9_600_000)
    text = "resume ~$1.92 (warm, idle 0m) | fresh ~$0.53"
    preview = ask(prompt="next", dry_run=True, **options)  # an unscripted delivery would fail
    assert _any_minute(preview["peer_resume_budget"]["resume_estimate"]) == text
    assert preview["peer_resume_budget"]["estimate"]["verdict"] == "fresh"

    monkeypatch.chdir(options["workspace"])
    capsys.readouterr()
    command = ["--db", str(options["db_path"]), "session"]
    assert main([*command, "list", "--format", "json"]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert sum(_any_minute(item["resume_estimate"] or "") == text for item in items) == 1
    assert all("resume_estimate" in item for item in items)
    assert main([*command, "list"]) == 0
    assert f"  {text}" in _any_minute(capsys.readouterr().out)
    assert main([*command, "show", preview["session_handle"], "--format", "json"]) == 0
    assert "resume_estimate" not in json.loads(capsys.readouterr().out)["session"]
    from tools.cache_backtest import main as backtest

    assert backtest([str(options["db_path"])]) == 0  # the schema a real ask writes; before the turn: `resume`
    assert "cc resumed turns: 1, with an estimate: 1" in capsys.readouterr().out
    with closing(sqlite3.connect(options["db_path"])) as conn, conn:
        conn.execute("UPDATE bridge_session_history SET state='LOST'")
    assert main([*command, "list", "--format", "json"]) == 0
    assert {item["resume_estimate"] for item in json.loads(capsys.readouterr().out)["items"]} == {None}


def test_backtest_reports_verdicts_and_silent_turns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tools.cache_backtest import main as backtest

    path = tmp_path / "core.db"
    now = time.time()
    store = Store(str(path))
    for number in range(5):
        store.session(f"f{number}")
        store.turn(f"f{number}", f"f{number}", uncached=48_000, mode="fresh", observed=now - 9000)
    for handle, model, context in (("large", CC_MODEL, 600_000), ("plain", None, 600_000), ("other", "x-1", 600_000),
                                   ("empty", CC_MODEL, 600_000)):
        store.session(handle, model=model)
        store.turn(f"{handle}1", handle, uncached=48_000, mode="fresh", observed=now - 8000)
        store.turn(f"{handle}2", handle, read=0 if handle == "empty" else 9_600_000, context=context,
                   observed=now - 7900, started=now - 7950)
        store.turn(f"{handle}3", handle, uncached=500, read=9_600_000, context=context, observed=now - 7800,
                   started=now - 7850)
        store.turn(f"{handle}4", handle, uncached=700, read=1000, context=context, observed=now - 100,
                   started=now - 200)
    store.conn.close()
    before = path.read_bytes()

    assert backtest([str(path), "--workspace", str(tmp_path)]) == 1  # fresh on more than 20% of estimates
    out = capsys.readouterr().out
    for expected in ("no_model", "no_rate", "no_turn_input", "modelled", "GATE FAIL", "warm", "cold",
                     "cx verdicts are not backtested"):
        assert expected in out
    assert path.read_bytes() == before
    assert backtest([str(tmp_path / "missing.db")]) == 2
def test_lead_cache_line(monkeypatch):
    from peerhub.cli.diag_plan_view import decision_environment
    from peerhub.extensions import cache_estimate

    monkeypatch.setattr(cache_estimate, "load_layers", lambda: [("fixture", {
        "cache": {"cc": {"ttl_seconds": 3600, "write": 2.0, "after_ttl": "cold",
                         "source": "https://example.com/rates", "checked": "2026-12-22"}},
        "model_rates": {"fixture": {"input": 4.0, "cached": .2, "output": 5.0, "unit": "usd",
                                    "source": "https://example.com/rates", "checked": "2026-12-22"}},
    })])
    session = {"id": "abcd1234", "tool": "cc", "alive": True, "state": None,
               "context_tokens": 210_000, "model": "fixture", "context_at": 0}
    leads = [{"session": session}, {"session": {**session, "id": "smaller", "context_tokens": 110_000}},
             {"session": {**session, "context_tokens": 800_000, "model": "missing"}}]
    frame = {"read_at": 2880, "groups": {"activity": {"data": {"leads": leads}}}}
    note = decision_environment(frame)[1]["cache_line"]
    assert note == (
        "LEAD abcd1234 210k, cache ends in 12m: compact if pausing (~$0.04, then ~$1.68)")
    assert len(note) < 80
    frame["read_at"] = 2699
    assert "cache_line" not in decision_environment(frame)[1]
    frame["read_at"] = 6000
    assert "expired 40m ago" in decision_environment(frame)[1]["cache_line"]
    session["compacted_since_sample"] = True
    assert "smaller" in decision_environment(frame)[1]["cache_line"]
    leads[1]["session"]["state"] = "busy"
    assert "cache_line" not in decision_environment(frame)[1]
    monkeypatch.setattr(cache_estimate, "load_layers", lambda: [("fixture", {"cache": False})])
    session.pop("compacted_since_sample")
    assert "cache_line" not in decision_environment(frame)[1]
