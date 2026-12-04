"""Context facts rendered in monitor rows."""
import sqlite3
from contextlib import closing

from peerhub.cli.monitor_leads_view import compact_leads
from peerhub.cli.monitor_sections import group_lines
from peerhub.extensions.monitor_read_model import efficiency_index, resolve_efficiency_ref
from peerhub.extensions.monitor_read_model import _inspect_last_ask  # pyright: ignore[reportPrivateUsage]


def test_efficiency_refs_survive_order_and_expire_on_membership_change() -> None:
    first = {"context": {"tokens": 0}}
    second = {"context": {"tokens": None}}
    entries = [("abcd123400000000", first), ("abcd1234ffffffff", second)]
    index = efficiency_index("lead", "scope", entries)
    refs = [actor["ref"] for actor in index["actors"]]
    assert len({ref.rsplit("-", 1)[-1] for ref in refs}) == 2
    reordered = efficiency_index("lead", "scope", list(reversed(entries)))
    assert resolve_efficiency_ref(refs[0].upper(), reordered)["actor"]["context"]["tokens"] == 0
    full = refs[0].rsplit("-", 1)[0] + "-" + entries[0][0]
    assert resolve_efficiency_ref(full, reordered)["actor"]["ref"] == refs[0]
    short = refs[0].rsplit("-", 1)[0] + "-abcd1234"
    assert resolve_efficiency_ref(short, index)["reason"] == "ambiguous"
    assert resolve_efficiency_ref(refs[0], efficiency_index("lead", "scope", entries[:1]))["reason"] == "expired"
    assert resolve_efficiency_ref(refs[0], efficiency_index("lead", "other", entries))["reason"] == "scope_mismatch"




def test_occupancy_views_keep_the_threshold_and_token_only_facts() -> None:
    item = {"context_tokens": 8000, "context_window": 10000, "context_pct": 80, "alive": True, "state": "busy"}
    groups = {"activity": {"data": {"leads": [{"label": "Lead", "running": 1, "session": item}]}}}
    for rich in (False, True):
        for width in (40, 60, 80, 118, 140):
            for percent, printed in ((0, "0%"), (80, "80%!"), (100, "100%!"), (79.99, "79%")):
                item["context_pct"] = percent
                rows, count = compact_leads(groups, 10, width, unicode=rich, rich=rich)
                assert rows is not None and count == 1
                assert printed in rows[1] and "1 run" in rows[1]
                if percent < 80:
                    assert "!" not in rows[1]
            item.update(context_pct=84, context_growth=1200)
            rows, _ = compact_leads(groups, 10, width, unicode=rich, rich=rich)
            assert rows is not None
            if width >= 80:
                assert ("ctx ■■■■□ 84%" if rich else "ctx ####. 84%") in rows[1]
                assert "+1.2k/call" in rows[1]
        context = {"state": "MEASURED", "source": "ag.stream.last_call", "last_input_tokens": 0, "observed_at": 9}
        rows, _ = group_lines("context", {"data": {"sessions": [{"peer_id": "ag", "context": context}]}},
                              width=80, unicode=rich, rich=rich, read_at=10)
        assert "0 last-call input tokens, 1s ago" in rows[0]
        assert "window unknown" in rows[0] and "%" not in rows[0]
        estimated = {"state": "ESTIMATED", "percent": 84, "occupancy_tokens": 8400, "window_tokens": 10000,
                     "observed_at": 9}
        session = {"peer_id": "cc", "uses": 9, "telemetry": {"context": estimated}}
        rows, _ = group_lines("sessions", {"data": {"items": [session]}}, width=118, unicode=rich, rich=rich,
                              expand=True, read_at=10)
        assert any(("ctx ■■■■□ 84%" if rich else "ctx ####. 84%") in row and "turns 9" in row for row in rows)


def test_last_ask_uses_the_session_baseline_and_preserves_reported_zero() -> None:
    actor: dict[str, object] = {}
    index = efficiency_index("peer_session", "scope", [("abcd123400000000", actor)])
    published = index["actors"][0]
    usage = {"scope": "session_cumulative", "coverage": {"state": "MEASURED"},
             "normalized": {"provider_input_tokens": 64, "output_tokens": 0}}
    session = {"handle": "session", "provider": "cx", "telemetry": {"usage": usage}}
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE bridge_deliveries (delivery_id, seq, session_handle, stream_id, peer_id, session_snapshot_json)")
        conn.execute("INSERT INTO bridge_deliveries VALUES (?, 1, 'session', 's', 'cx', ?)",
                     ("delivery", '{"mode":"resumed"}'))
        _inspect_last_ask(conn, published["ref"], index, [session], {"session": "delivery"})
        assert published["last_ask"] == {"input_tokens": None, "output_tokens": None, "reason": "incomplete_ask_usage"}
        conn.execute("UPDATE bridge_deliveries SET session_snapshot_json=?", ('{"mode":"fresh"}',))
        _inspect_last_ask(conn, published["ref"], index, [session], {"session": "delivery"})
        assert published["last_ask"] == {"input_tokens": 64, "output_tokens": 0, "reason": None}
