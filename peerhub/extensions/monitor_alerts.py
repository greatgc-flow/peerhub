"""Synthesize monitor alerts and report the coverage of their sources."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

from peerhub.extensions.liveness import ORPHAN_RUNNING
from peerhub.extensions.monitor_activity import BAD_ASK_STATES
from peerhub.extensions.monitor_queries import ACTIVITY_SCOPE_CAP, ALERT_WINDOW_S
from peerhub.extensions.monitor_quota import QuotaSnapshot, capacity_source
from peerhub.core.scalars import finite_number
from peerhub.extensions.monitor_values import fit_line


TOKEN_EXPIRY_WARN_S = 48 * 3600


def _alert(code: str, kind: str, subject: str, age_s: float | None, severity: str, ask: object = None) -> dict[str, Any]:
    """`id` = `code:ask-or-subject`, stable for the same incident; `ask` is the ID `monitor open` reads (#544)."""
    named = ask if isinstance(ask, str) and ask else None
    return {"code": code, "kind": kind, "subject": subject, "age_s": age_s, "severity": severity,
            "id": f"{code}:{named or subject}", **({"ask": named} if named else {})}


def alert_ask(alerts: Iterable[dict[str, Any]], alert_id: str) -> tuple[str | None, str]:
    """(the ask ID, "") of the one alert whose `id` is `alert_id`, else (None, why): no match, several, or no ask (#544)."""
    found = [alert for alert in alerts if alert.get("id") == alert_id]
    if not found:
        return None, f"no current alert has the id {alert_id!r}"
    if len(found) > 1:
        return None, f"{len(found)} alerts share the id {alert_id!r}"
    ask = found[0].get("ask")
    return (ask, "") if isinstance(ask, str) and ask else (None, f"alert {alert_id!r} names no ask")


def pool_out_alerts(pools: Iterable[str]) -> list[dict[str, Any]]:
    return [_alert("a3", "pool_out", pool, None, "high") for pool in pools]


def build_alerts(*, asks: list[dict[str, Any]] | None, pools: list[dict[str, Any]] | None,
                 accounts: list[dict[str, Any]] | None, facts_report: dict[str, Any] | None,
                 failures: list[tuple[str, str]], now: float) -> list[dict[str, Any]]:
    """Alerts in severity order: a6 failure; a2 gone; a2 overdue; a1; a5 login or expired token; a3 pool out; then the low ones
    (a5 token expiring within 48 hours, a6 facts needs_recheck). A source that was not read (None) gives no alert."""
    failed = [_alert("a6", "store", f"{group}: {reason}", None, "high") for group, reason in failures]
    gone: list[dict[str, Any]] = []
    overdue: list[dict[str, Any]] = []
    ended_badly: list[dict[str, Any]] = []
    for row in asks or []:
        if row.get("superseded"):
            continue
        subject = f"{row.get('profile') or row.get('peer') or '?'} {row.get('name') or '?'}"
        state = row.get("state")
        if state == ORPHAN_RUNNING:
            gone.append(_alert("a2", ORPHAN_RUNNING, subject, row.get("elapsed_s"), "high", row.get("ask")))
        elif state == "run" and row.get("alive") is False:
            gone.append(_alert("a2", "gone", subject, row.get("elapsed_s"), "high", row.get("ask")))
        elif state == "overdue":
            left = finite_number(row.get("lease_left_s"), overflow_is_missing=True)
            if left is not None and -left <= ALERT_WINDOW_S:
                overdue.append(_alert("a2", "overdue", subject, max(0.0, -left), "high", row.get("ask")))
        elif state in BAD_ASK_STATES and row.get("note") != "other generation":  # A4: no alert at all for another lineage
            ended = finite_number(row.get("ended_at"), overflow_is_missing=True)
            if ended is not None and now - ended <= ALERT_WINDOW_S:
                ended_badly.append(_alert("a1", str(state), subject, row.get("age_s"), "high", row.get("ask")))
    login: list[dict[str, Any]] = []
    expiring: list[dict[str, Any]] = []
    for account in accounts or []:
        peer = str(account.get("peer_id") or "?")
        if account.get("logged_in") is False:
            login.append(_alert("a5", "login", peer, None, "high"))
            continue
        expires = finite_number(account.get("login_token_expires_at"), overflow_is_missing=True)
        if expires is not None and expires <= now:
            login.append(_alert("a5", "token_expired", peer, now - expires, "high"))
        elif expires is not None and expires - now <= TOKEN_EXPIRY_WARN_S:
            expiring.append(_alert("a5", "token_expiring", peer, None, "low"))
    out_pools = pool_out_alerts(str(p["pool"]) for p in pools or [] if p.get("state") == "out")
    facts: list[dict[str, Any]] = []
    if isinstance(facts_report, dict) and facts_report.get("status") == "needs_recheck":
        raw_reasons: object = facts_report.get("reasons")
        reasons = [str(r) for r in cast(list[object], raw_reasons)] if isinstance(raw_reasons, list) else []
        facts.append(_alert("a6", "facts", fit_line(", ".join(reasons) or "needs_recheck", 120), None, "low"))
    return failed + gone + overdue + ended_badly + login + out_pools + expiring + facts


def merge_activity_frame(snapshot: dict[str, Any], activity: dict[str, Any]) -> dict[str, Any]:
    """Replace the activity evidence while retaining the full read's clock and other sources."""
    errors = {key: value for key, value in snapshot["errors"].items() if key != "activity"}
    if "activity" in activity["errors"]:
        errors["activity"] = activity["errors"]["activity"]
    sources = {**snapshot["alert_sources"], "activity": activity["alert_sources"]["activity"]}
    reasons = {key: value for key, value in sources.get("reasons", {}).items() if key != "activity"}
    if "activity" in activity["alert_sources"].get("reasons", {}):
        reasons["activity"] = activity["alert_sources"]["reasons"]["activity"]
    if reasons:
        sources["reasons"] = reasons
    else:
        sources.pop("reasons", None)

    failures: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    for alert in snapshot["alerts"]:
        if alert["code"] == "a6" and alert["kind"] == "store":
            if not alert["subject"].startswith("activity: "):
                failures.append(alert)
        elif alert["code"] not in ("a1", "a2"):
            others.append(alert)
    # The activity-only read supplies store failures first, then activity incidents.
    merged = {key: value for key, value in snapshot.items() if key != "decision"}
    return {**merged, "groups": {**snapshot["groups"], "activity": activity["groups"]["activity"]},
            "_activity_read_at": activity.get("read_at"),
            "status": "PARTIAL" if errors else "OK", "errors": errors, "alert_sources": sources,
            "alerts": failures + activity["alerts"] + others}


def alert_source_status(groups: list[str], errors: dict[str, str], activity_data: dict[str, Any] | None,
                        quota: QuotaSnapshot, pools: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Report how completely each alert source was read."""
    capacity_read = bool(set(groups) & {"capacity", "peers"})
    capacity_failed = "capacity" in errors

    no_evidence = capacity_read and quota.never_refreshed  # never a quota refresh: not read, but not a store failure

    def source(selected: bool, failed: bool, cut: bool) -> str:
        return "not_selected" if not selected else "error" if failed else "truncated" if cut else "read"

    def quota_source(state: str) -> str:
        return "no_evidence" if no_evidence else state
    capacity_state = source(capacity_read, capacity_failed, quota.truncated)
    alert_sources: dict[str, Any] = {
        # Only the scope cap weakens the source: superseded rows never alert, so their cap stays in data.truncated.
        "activity": source("activity" in groups, "activity" in errors or bool(activity_data and activity_data["reason"]),
                           bool(activity_data and activity_data["scopes_total"] > ACTIVITY_SCOPE_CAP)),
        "capacity": quota_source(capacity_source(pools) if capacity_state == "read" and pools is not None else capacity_state),
        "accounts": quota_source(source(capacity_read, capacity_failed, quota.accounts_truncated)),
        "facts": quota_source(source(capacity_read, capacity_failed, False)),
    }
    if no_evidence:
        alert_sources["reasons"] = {"capacity": "no quota evidence"}
    return alert_sources
