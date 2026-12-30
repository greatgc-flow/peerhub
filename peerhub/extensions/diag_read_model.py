"""Dashboard and quota-plan projections of committed diagnostic snapshots."""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from peerhub.core.text import clean_text, strip_controls
from peerhub.core.peer_kinds import ALIASES, peer_kind
from peerhub.core.quota_policy import PLAN_MIN_CLASS_SAMPLES
from peerhub.core.scalars import finite_number
from peerhub.core.quota_policy import PLAN_REST_PACE_PT, PLAN_SPEND_PACE_PT, QUOTA_TTL_SECONDS, format_pace
from peerhub.extensions.billing_port import billing_consumer
from peerhub.extensions.observation_model import (
    BILLING_KINDS, INCONCLUSIVE_QUOTA_STATES, QUOTA_PROBE_LOAD_DELAY, instant_us, is_peer_quota_load_delay,
)
from peerhub.extensions.quota_projection import (
    PaceSince, ProjectionState, observation_measured_at, observation_projection, parse_pace_since,
)
from peerhub.extensions.quota_read_model import PoolReading, PoolRow, project_pool_rows
from peerhub.extensions.quota_restarts import EarlyRestart, latest_early_restarts
from peerhub.extensions.quota_windows import (
    quota_reset_at,
    FAMILIES,
    WEEK_SECONDS,
    quota_observations,
    parse_window,
    pool_family,
)

if TYPE_CHECKING:
    from peerhub.extensions.diag import DiagnosticReport, Section
    from peerhub.extensions.pool_health import PaceGaps, PoolHealth

Obj = Mapping[str, object]


def as_object(value: object) -> Obj:
    return cast(Obj, value) if isinstance(value, Mapping) else {}


def object_items(value: object) -> list[Obj]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    seq = cast("Sequence[object]", value)
    return [cast(Obj, v) for v in seq if isinstance(v, Mapping)]


def report_number(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def section_data(rep: DiagnosticReport, name: str) -> Obj:
    sec = rep.sections.get(name)
    return as_object(sec.data) if sec is not None else {}


class QuotaRow:
    def __init__(self, item: Obj) -> None:
        self.item = item
        payload = as_object(item.get("payload"))
        subject = item.get("subject_ref")
        self.subject_ref = subject if isinstance(subject, str) else None
        self.peer = strip_controls(subject or "?")
        self.ref = strip_controls(item.get("resource_pool_ref") or "?")
        self.pool = self.ref.rsplit(":", 1)[-1]
        self.state = strip_controls(item.get("state") or "UNKNOWN")
        self.age = report_number(item.get("age_seconds"))
        self.ttl = report_number(item.get("ttl_seconds"))
        self.reason = strip_controls(payload.get("reason") or "")
        rf = report_number(payload.get("remaining_fraction"))
        self.left_fraction = rf if rf is not None and 0 <= rf <= 1 and self.state in ("MEASURED", "STALE") else None
        self.used = 1 - rf if self.left_fraction is not None and rf is not None else None
        self.na = False
        self.limited_by: str | None = None
        self.forecast: ProjectionState = "unknown"
        self.exhaustion_at: float | None = None
        self.diff: float | None = None
        self.left: float | None = None
        start, reset = report_number(payload.get("window_started_at")), report_number(payload.get("resets_at"))
        self.span = reset - start if reset is not None and start is not None and reset > start else float("inf")
        # A declared suffix supplies a display/sort window for a registered
        # unmeasured pool, never an anchor for projection arithmetic.
        suffix = re.search(r"(\d+)([HD])$", self.pool.upper())
        if self.span == float("inf") and suffix and int(suffix[1]) > 0:
            self.span = float(int(suffix[1]) * (3600 if suffix[2] == "H" else 86400))


def _fresh_fraction(item: Obj) -> float | None:
    """The remaining fraction of a fresh measurement still inside its window (a reading past its reset is not current)."""
    payload = as_object(item.get("payload"))
    remaining = finite_number(payload.get("remaining_fraction"), overflow_is_missing=True)
    if item.get("state") != "MEASURED" or remaining is None or not 0 <= remaining <= 1:
        return None
    age = finite_number(item.get("age_seconds"), overflow_is_missing=True)
    observed = item.get("observed_at")
    basis = item.get("captured_at") or observed  # age runs from the capture when there is one
    if age is not None and isinstance(observed, str) and isinstance(basis, str):
        try:
            now = instant_us(basis) / 1_000_000 + age
        except (ValueError, OverflowError):
            return remaining
        resets = quota_reset_at({"observed_at": observed}, payload, now)  # absolute or relative to the observation
        if resets is not None and resets <= now:
            return None
    return remaining


def _better_reading(item: Obj, old: Obj) -> bool:
    """Which reading of one shared pool to show: a report that could not tell (UNKNOWN or ERROR, e.g. a partial probe) never
    displaces a known one (#498), two fresh measurements keep the stricter one (an alias reporter, #504), else the newer
    wins (a complete report that the window is ABSENT still displaces)."""
    if item.get("_plan_reset_gate") != old.get("_plan_reset_gate"):
        return item.get("_plan_reset_gate") is True
    known = item.get("state") not in INCONCLUSIVE_QUOTA_STATES
    old_known = old.get("state") not in INCONCLUSIVE_QUOTA_STATES
    if known != old_known:
        return known
    fresh, old_fresh = _fresh_fraction(item), _fresh_fraction(old)
    if fresh is not None and old_fresh is not None and fresh != old_fresh:
        return fresh < old_fresh
    return str(item.get("observed_at") or "") > str(old.get("observed_at") or "")


def _select_quota_rows(items: list[Obj], pools: list[Obj]) -> list[QuotaRow]:
    # A probe without a pool belongs to F. Collapse shared pool evidence to one row.
    selected: dict[str, Obj] = {}
    for item in items:
        ref = item.get("resource_pool_ref")
        if item.get("kind") in ("quota", "rate_limit") and ref:
            key = str(ref)
            old = selected.get(key)
            if old is None or _better_reading(item, old):
                selected[key] = item
    for pool in pools:
        ref = pool.get("resource_pool_id")
        if ref and pool.get("kind") in ("QUOTA", "RATE_LIMIT"):
            selected.setdefault(str(ref), {"subject_ref": pool.get("provider"), "resource_pool_ref": ref, "state": "UNKNOWN", "payload": {}})
    return sorted((QuotaRow(i) for i in selected.values()), key=lambda r: (r.peer, _family(r.pool), r.span, r.ref))


def _quota_consumers(rows: list[QuotaRow], items: list[Obj],
                     profiles_by_pool: Mapping[str, list[str]] | None) -> dict[str, list[str]]:
    if profiles_by_pool is None:
        return {row.ref: [] for row in rows}
    # Selecting the displayed reading must not discard the configured consumers
    # of another reporter for the very same account-scoped pool.
    reporters: dict[str, set[str]] = {}
    for item in items:
        ref, subject = item.get("resource_pool_ref"), item.get("subject_ref")
        if item.get("kind") in ("quota", "rate_limit") and isinstance(ref, str) and isinstance(subject, str):
            reporters.setdefault(ref, set()).add(subject)
    result: dict[str, list[str]] = {}
    for row in rows:
        raw_ref = row.item.get("resource_pool_ref")
        subjects: set[str] = {row.subject_ref} if row.subject_ref is not None else set()
        if isinstance(raw_ref, str):
            subjects.update(reporters.get(raw_ref, ()))
        result[row.ref] = [profile for profile in profiles_by_pool.get(row.pool, [])
                           if profile.partition(".")[0] in subjects]
    return result


def _project_quota_rows(rows: list[QuotaRow], read_at: float, consumers: Mapping[str, list[str]], *,
                        require_consumers: bool) -> list[PoolRow]:
    readings = [PoolReading(peer=r.peer, pool=r.pool, pool_ref=r.ref, reading=r.item,
                            profiles=tuple(consumers[r.ref]), retired=bool(r.item.get("display_retired")))
                for r in rows]
    return project_pool_rows(readings, read_at, require_consumers=require_consumers)


def quota_rows(items: list[Obj], pools: list[Obj], read_at: float, *,
               profiles_by_pool: Mapping[str, list[str]] | None = None) -> list[QuotaRow]:
    rows = _select_quota_rows(items, pools)
    projected = _project_quota_rows(rows, read_at, _quota_consumers(rows, items, profiles_by_pool),
                                    require_consumers=profiles_by_pool is not None)
    for row, pool in zip(rows, projected):
        health = pool.health
        row.na = health["state"] == "n/a"
        row.left = health["reset_in_seconds"]
        row.diff = health["pace_pt"]
        row.forecast = "expired" if health["state"] == "reset" else health["forecast"]
        exhaust = health["exhaust_in_seconds"]
        row.exhaustion_at = None if exhaust is None else read_at + exhaust
        if health["limited_by"] is not None:
            row.limited_by = strip_controls(health["limited_by"]).rsplit(":", 1)[-1]
            row.left_fraction = health["remaining_fraction"]
    return rows


def own_scope_items(items: list[Obj]) -> list[Obj]:
    """Drop rows another account recorded (#826), so this account's plan row and gate never take the other account's
    reading. The reader scope is the one this process's probe records; unscoped rows and an unknown scope stay."""
    from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope

    scopes: dict[str, str | None] = {}

    def foreign(item: Obj) -> bool:
        subject = str(item.get("subject_ref") or "")
        if subject not in scopes:
            scopes[subject] = probe_quota_scope(subject)
        return foreign_scope(as_object(item.get("payload")), scopes[subject])

    return [item for item in items if not foreign(item)]


def dashboard_quota_rows(report: DiagnosticReport, *,
                         profiles_by_pool: Mapping[str, list[str]] | None = None) -> list[QuotaRow]:
    items = own_scope_items(plan_observations(report))
    items.extend(item for item in object_items(section_data(report, "observations").get("items"))
                 if item.get("kind") == "rate_limit")
    pools = object_items(section_data(report, "resource_pools").get("pools"))
    return quota_rows(items, pools, report.read_at, profiles_by_pool=profiles_by_pool)


def _family(pool: str) -> str:
    """A pool's family without its window suffix: G-5H and G-7D are both G."""
    return re.sub(r"-?\d+[HD]$", "", pool.upper())


def threat_summary(rows: list[QuotaRow]) -> dict[str, object]:
    fresh = sum(r.forecast in ("threat", "on_pace", "insufficient", "exhausted") for r in rows)
    stale = [r for r in rows if r.state == "STALE"]
    na = sum(1 for r in rows if r.na)
    threats = [r for r in rows if r.forecast == "threat"]
    exhausted = [r for r in rows if r.forecast == "exhausted"]
    oldest = max((r.age for r in stale if r.age is not None), default=None)
    state = "threat" if threats or exhausted else "clear" if fresh else "unknown"
    reason = None if fresh else "evidence is stale" if stale else "evidence is missing or invalid"
    return {"state": state, "reason": reason, "fresh_pools": fresh, "stale_pools": len(stale),
            "unknown_pools": max(0, len(rows) - fresh - len(stale) - na), "oldest_stale_seconds": oldest,
            "threatened_pools": [r.ref for r in threats], "exhausted_pools": [r.ref for r in exhausted]}


def _payload_fields(payload: Obj, keys: tuple[str, ...]) -> dict[str, object]:
    """Allow only scalar values; permitted keys cannot carry nested secrets."""
    return {k: payload[k] for k in keys if k in payload
            and (payload[k] is None or isinstance(payload[k], (str, int, float, bool)))}


def _scrub_payload(kind: object, payload: object) -> dict[str, object]:
    if not isinstance(payload, Mapping):
        return {}
    p = cast(Mapping[str, object], payload)
    if isinstance(kind, str) and kind in BILLING_KINDS:
        billing = billing_consumer()
        return billing.billing_payload(kind, p) if billing is not None else {}
    if kind == "reset_credit":
        out = _payload_fields(p, ("available_count", "nearest_expires_at", "condition", "reason", "evidence_ref"))
        raw_credits = p.get("credits")
        if isinstance(raw_credits, Sequence) and not isinstance(raw_credits, (str, bytes)):
            creds: list[dict[str, object]] = []
            for c in object_items(cast(Sequence[object], raw_credits)):
                cred: dict[str, object] = {}
                id_val = c.get("id_ref")
                if id_val is not None:
                    cred["id_hash"] = hashlib.sha256(str(id_val).encode()).hexdigest()[:12]
                else:
                    id_hash = c.get("id_hash")
                    if isinstance(id_hash, str) and re.fullmatch(r"[0-9a-f]{12}", id_hash):
                        cred["id_hash"] = id_hash
                cred.update(_payload_fields(c, ("reset_type", "status", "granted_at", "expires_at", "title")))
                creds.append(cred)
            out["credits"] = creds
        return out
    if kind == "activity":
        return _payload_fields(p, ("operation_elapsed_seconds", "status", "certainty", "record_id", "reason", "condition"))
    if kind in ("quota", "rate_limit"):
        out = _payload_fields(p, ("remaining_fraction", "remaining_step", "window_started_at", "resets_at", "reset_in_seconds",
                                   "evidence_ref", "condition", "reason", "consumed_tokens", "num_turns", "error_type",
                                   "requests_per_minute", "tokens_per_minute", "window_seconds"))
        if kind == "quota" and (baseline := parse_pace_since(p.get("pace_since"))) is not None:
            out["pace_since"] = baseline
        return out
    if kind in ("reachability", "cli_version", "runtime_capability", "session", "execution_failure"):
        return _payload_fields(p, ("condition", "reason", "evidence_ref", "ok", "version", "status", "error_type"))
    return {}


def _serialize_obs_item(item: object, read_at: float) -> dict[str, object]:
    if not isinstance(item, Mapping):
        return {}
    it = cast(Mapping[str, object], item)
    kind = it.get("kind")
    obs: dict[str, object] = {
        k: it[k]
        for k in (
            "observation_id",
            "subject_ref",
            "kind",
            "resource_pool_ref",
            "source",
            "stored_state",
            "state",
            "age_seconds",
            "ttl_seconds",
            "basis",
            "skew_seconds",
            "capture_seq",
            "observed_at",
            "captured_at",
        )
        if k in it
    }
    obs["payload"] = _scrub_payload(kind, it.get("payload"))
    if kind in ("quota", "rate_limit"):
        basis = obs
        relative = as_object(obs["payload"]).get("reset_in_seconds", it.get("reset_in_seconds"))
        payload_obj = obs.get("payload")
        if isinstance(relative, (int, float)) and isinstance(payload_obj, dict) and obs.get("observed_at"):
            payload = cast(dict[str, Any], payload_obj)
            if payload.get("resets_at") is None:  # a relative reset counts in the projection, as in the summary
                from peerhub.extensions.observation_model import instant_us
                try:
                    anchor = instant_us(str(obs["observed_at"])) / 1_000_000
                    basis = {**obs, "payload": {**payload, "resets_at": anchor + float(relative)}}
                except (ValueError, OverflowError):
                    pass
        obs["projection"] = observation_projection(basis, read_at)
    return obs


def plan_reset_credits(report: DiagnosticReport, peers: frozenset[str],
                       profile_facts: Mapping[str, dict[str, Any]] | None,
                       profile_kinds: frozenset[str] | None = None) -> tuple[list[dict[str, object]], list[str]]:
    """Build one credit row per reporting peer and provider with this capability. A configured family without a
    reading gets an `unknown` row when the selected peers (aliases resolved) include it."""
    from peerhub.extensions.adapters import SPECS

    pools = object_items(section_data(report, "resource_pools").get("pools"))
    providers = {pool.get("resource_pool_id"): pool.get("provider") for pool in pools}
    rows: dict[tuple[str, str], dict[str, object]] = {}
    rules: set[str] = set()
    for item in object_items(section_data(report, "observations").get("items")):
        subject, kind = item.get("subject_ref"), item.get("kind")
        if kind not in ("quota", "reset_credit") or not isinstance(subject, str) or (peers and subject not in peers):
            continue
        ref = item.get("resource_pool_ref")
        provider = providers.get(ref) if isinstance(ref, str) else None
        provider = peer_kind(provider if isinstance(provider, str) else None, subject)
        spec = SPECS.get(provider or "")
        if spec is None or spec.reset_credit_rule is None:
            continue
        key = subject, spec.kind
        rules.add(spec.reset_credit_rule)
        if kind == "reset_credit":
            rows[key] = {"provider": spec.kind, **_serialize_obs_item(item, report.read_at)}
        else:
            rows.setdefault(key, {"subject_ref": subject, "provider": spec.kind, "state": "UNKNOWN", "payload": {}})
    reported = {provider for _, provider in rows}
    configured = {name.partition(".")[0] for name, fact in (profile_facts or {}).items() if fact.get("pools")}
    configured.update(str(pool["provider"]) for pool in pools if pool.get("kind") == "QUOTA" and pool.get("provider"))
    for subject in sorted(configured & plan_profile_kinds(peers, profile_kinds) if peers else configured):
        spec = SPECS.get(peer_kind(None, subject) or "")
        if spec is not None and spec.reset_credit_rule is not None and spec.kind not in reported:
            rows[subject, spec.kind] = {"subject_ref": subject, "provider": spec.kind, "state": "UNKNOWN", "payload": {}}
            rules.add(spec.reset_credit_rule)
            reported.add(spec.kind)
    return [rows[key] for key in sorted(rows)], sorted(rules)


def diagnostic_early_restarts(report: DiagnosticReport, peers: frozenset[str] = frozenset()) -> list[Obj]:
    events = cast(list[EarlyRestart], object_items(section_data(report, "observations").get("early_restarts")))
    return list(latest_early_restarts(event for event in events if not peers or event["peer"] in peers))


def _serialize_section(name: str, sec: Section, read_at: float, *, include_billing: bool,
                       include_streams: bool) -> dict[str, object]:
    errors: list[dict[str, object]] = [
        _payload_fields(e, ("error_type", "observation_id", "capture_seq", "status", "condition"))
        for e in sec.errors
    ]
    # Raw exception messages and log lines can contain provider payloads.
    for error in errors:
        error["error"] = "diagnostic section unavailable" if sec.status == "UNAVAILABLE" else "diagnostic section error"
    raw_data: Obj = sec.data
    data: dict[str, object] = {}
    if name == "peers":
        keys = ("peer_id", "display_name", "adapter_ref", "created_at") + (("billing",) if include_billing else ())
        data["peers"] = [
            {k: p[k] for k in keys if k in p}
            for p in object_items(raw_data.get("peers"))
        ]
    elif name == "streams" and include_streams:
        data["streams"] = [
            {k: s[k] for k in ("stream_id", "title", "state", "revision", "head_position", "record_count", "members", "offsets") if k in s}
            for s in object_items(raw_data.get("streams"))
        ]
    elif name == "resource_pools":
        data["pools"] = [
            {k: p[k] for k in ("resource_pool_id", "provider", "kind", "observation_count") if k in p}
            for p in object_items(raw_data.get("pools"))
        ]
    elif name == "activity":
        if "window" in raw_data:
            data["window"] = raw_data["window"]
        data["peers"] = [
            _payload_fields(p, ("peer", "asks", "ok", "uncertain", "failed", "median_seconds", "last_status", "last_seconds", "last_age_seconds"))
            for p in object_items(raw_data.get("peers"))
        ]
    elif name == "log":
        data = {k: raw_data[k] for k in ("size_bytes",) if k in raw_data}
    elif name == "observations":
        data["items"] = [_serialize_obs_item(it, read_at) for it in object_items(raw_data.get("items"))
                         if include_billing or it.get("kind") not in BILLING_KINDS]
    return {"name": sec.name, "status": sec.status, "data": data, "errors": errors}


def dashboard_data(report: DiagnosticReport, *, include_billing: bool = True,
                   profiles_by_pool: Mapping[str, list[str]] | None = None, include_streams: bool = True) -> dict[str, object]:
    """Dashboard JSON uses the same evidence coverage and projections as text."""
    sections_dict = {
        name: _serialize_section(name, sec, report.read_at, include_billing=include_billing, include_streams=include_streams)
        for name, sec in report.sections.items()
    }
    data: dict[str, object] = {
        "schema_version": "1.0",
        "status": report.status,
        "read_at": report.read_at,
        "snapshot": _payload_fields(report.snapshot, ("records_total", "observations_total")),
        "sections": sections_dict,
        "error": "diagnostic snapshot failed" if report.error is not None else None,
    }
    rows = dashboard_quota_rows(report, profiles_by_pool=profiles_by_pool)
    data["threats"] = threat_summary(rows)
    data["forecast_basis"] = "conditional window-average (cond)"
    data["early_restarts"] = diagnostic_early_restarts(report)
    return data


PLAN_STALE_TAG = "(stale)"  # one spelling, shown first in the reason of a stale window
PLAN_PACE_LEGEND = f"spend PACE<=-{PLAN_SPEND_PACE_PT:.0f} | hold | rest PACE>+{PLAN_REST_PACE_PT:.0f}"
PLAN_LEGEND = PLAN_PACE_LEGEND + "/exhausts early | blocked 0%/unknown | - n/a | TARGET=left%/h"
PLAN_GATE_TAG = "gate"
_PLAN_ZERO_REASONS = {"out": "out", "aged": "stale zero; refresh"}
_PLAN_RESET_ADVICE = ("hold", "window reset; refresh")
_PLAN_RANK = {"spend": 0, "hold": 1, "rest": 2, "blocked": 3}
_PlanWindow = tuple[QuotaRow, float | None, str, str]
_PlanPool = tuple[str | None, dict[str, object], "PoolHealth"]


def plan_gate_reason(pool: object, reason: object) -> str:
    return f"{PLAN_GATE_TAG}: {strip_controls(pool)} {strip_controls(reason)}"


def plan_budget(left: float | None, reset: float | None) -> float | None:
    hours = reset / 3600 if reset is not None and reset > 0 else None
    return left / hours if left is not None and hours else None


def _pace_inputs(row: QuotaRow, facts: PoolHealth, frame_time: float) -> Obj | None:
    """The sample-time inputs of the same projection used for the pool's PACE."""
    if facts["pace_pt"] is None:
        return None
    payload = as_object(row.item.get("payload"))
    observed = observation_measured_at(row.item)
    start = report_number(payload.get("window_started_at"))
    if start is not None and observed is not None and facts["remaining_fraction"] == 1:
        start = min(start, observed)  # An unused window can have a provisional start after the sample.
    return {"resource_pool_ref": row.ref, "remaining_fraction": facts["remaining_fraction"],
            "measured_at": observed, "window_started_at": start,
            "resets_at": quota_reset_at(row.item, payload, frame_time)}


def plan_action(left_pct: float | None, pace_pt: float | None, forecast: str) -> tuple[str, str]:
    """#339: one window's action from stored evidence and the existing PACE/forecast; never re-derived."""
    if forecast == "expired":
        return _PLAN_RESET_ADVICE
    if left_pct is None:
        return "blocked", "left unknown; refresh"
    if left_pct <= 0 or forecast == "exhausted":
        return "blocked", _PLAN_ZERO_REASONS["out"]
    if forecast == "stale":
        return "hold", "quota reading aged; refresh"
    if forecast == "threat":
        return "rest", "forecast exhausts before reset"
    if pace_pt is None:
        return "hold", "PACE unknown"
    from peerhub.extensions.pool_health import pace_band

    band = pace_band(pace_pt)
    if band == "rest":
        return "rest", f"PACE {format_pace(pace_pt)} > {PLAN_REST_PACE_PT:+.0f}"
    if band == "spend":
        return "spend", f"{format_pace(pace_pt).lstrip('-')}pp above even share"
    return "hold", "on pace"


def _plan_scope(row: QuotaRow) -> tuple[str | None, str]:
    return row.subject_ref, row.ref.rpartition(":")[0]


def _plan_family(row: QuotaRow) -> tuple[str, str]:
    """A pool family inside one account scope; alias reporters of that account share it (#504)."""
    return _plan_scope(row)[1], _family(row.pool)


def _plan_pool_facts(own: list[_PlanWindow], out: list[dict[str, object]],
                     projected: list[PoolRow], rows_by_ref: Mapping[str, QuotaRow]) -> dict[str, QuotaRow]:
    families: dict[tuple[str, str], list[_PlanWindow]] = {}
    parents: dict[str, QuotaRow] = {}
    for entry in own:
        families.setdefault(_plan_family(entry[0]), []).append(entry)
    for (r, _, _, _), row, pool in zip(own, out, projected):
        siblings = families[_plan_family(r)]
        family = pool_family(r.pool)
        window = parse_window(r.pool)[0]
        parent = None
        if pool.parent is not None:
            parent = rows_by_ref[pool.parent["pool_ref"]]
        elif window < WEEK_SECONDS and family != "?":
            parent = next((s for s, _, action, _ in siblings
                           if action != "n/a" and parse_window(s.pool)[0] == WEEK_SECONDS), None)
        if parent is not None:
            parents[r.ref] = parent
        row.update(age_seconds=r.age, ttl_seconds=r.ttl if r.ttl is not None else QUOTA_TTL_SECONDS,
                   family=FAMILIES.get(family, "?"), parent=None if parent is None else parent.pool)
    return parents


def plan_observations(report: DiagnosticReport, *, current_only: bool = False) -> list[Obj]:
    data = section_data(report, "observations")
    items = object_items(data.get("items"))
    if current_only:
        # Release decisions need explicit latest readings, including explicit ABSENT rows.
        return [item for item in items if item.get("kind") == "quota"]
    # #504: a pool whose newest probe could not tell keeps its last conclusive reading as a candidate.
    return quota_observations(items + object_items(data.get("conclusive_priors")))


def _plan_reading_key(item: Obj) -> tuple[str, object]:
    return str(item.get("subject_ref") or ""), item.get("resource_pool_ref")


def _local_plan_readings(readings: list[Obj], scopes: Mapping[str, str | None]) -> tuple[list[Obj], list[Obj]]:
    from peerhub.extensions.diag_quota import foreign_scope, quota_scope_reason

    rejected: dict[object, Obj] = {}
    local: list[Obj] = []
    for item in readings:
        subject, ref = _plan_reading_key(item)
        payload = as_object(item.get("payload"))
        if not foreign_scope(payload, scopes[subject]):
            local.append(item)
        elif ref:
            reason = quota_scope_reason(payload.get("account_scope"), scopes[subject])
            if reason == "legacy_scope":
                # A path hash cannot prove which account produced the reading. Keep only its age.
                rejected.setdefault(ref, {"kind": "quota", "subject_ref": subject, "resource_pool_ref": ref,
                                          "state": "STALE", "payload": {}, "quota_reason": reason,
                                          "age_seconds": item.get("age_seconds")})
            else:
                rejected[ref] = {"kind": "quota", "subject_ref": subject, "resource_pool_ref": ref,
                                 "state": "UNKNOWN", "payload": {}, "quota_reason": reason}
    local_refs = {row.get("resource_pool_ref") for row in local}
    return local, [item for ref, item in rejected.items() if ref not in local_refs]


def _after_scoped_probe(item: Obj, attempt: Obj, prior: Obj | None, read_at: float) -> Obj:
    from peerhub.extensions.diag_quota import last_quota_reading, quota_observation_order

    state = attempt.get("stored_state", attempt.get("state"))
    order = quota_observation_order(attempt)
    if (state not in INCONCLUSIVE_QUOTA_STATES or order < quota_observation_order(item)
            or item.get("stored_state", item.get("state")) == "ABSENT" or item.get("display_retired")):
        return item
    last = (last_quota_reading(prior, as_object(prior.get("payload")), read_at)
            if prior is not None and quota_observation_order(prior) < order else None)
    reason = as_object(attempt.get("payload")).get("reason")
    return {**item, "state": "UNKNOWN", "stored_state": "UNKNOWN", "payload": {},
            "age_seconds": attempt.get("age_seconds"), "last_observation": last,
            **({"probe_reason": clean_text(reason)[:80]} if isinstance(reason, str) and reason else {}),
            "quota_reason": "probe_failed" if state == "ERROR" else "probe_incomplete"}


def _scoped_plan_observations(report: DiagnosticReport, *, current_only: bool) -> list[Obj]:
    from peerhub.extensions.diag_quota import probe_quota_scope, quota_observation_order, quota_scope_reason

    current = plan_observations(report, current_only=True)
    readings = current if current_only else plan_observations(report)
    scopes = {subject: probe_quota_scope(subject) for subject in dict.fromkeys(_plan_reading_key(item)[0] for item in readings)}
    local, rejected = _local_plan_readings(readings, scopes)

    def verified(item: Obj) -> bool:
        return quota_scope_reason(as_object(item.get("payload")).get("account_scope"),
                                  scopes.get(_plan_reading_key(item)[0])) is None

    # A failed capture can supersede a reading for display only when the active scope is proved.
    attempts = {_plan_reading_key(item): item for item in sorted(current, key=quota_observation_order) if verified(item)}
    conclusive = {_plan_reading_key(item): item for item in sorted(local, key=quota_observation_order)
                  if verified(item) and item.get("state") in {"MEASURED", "STALE"}
                  and item.get("stored_state", item.get("state")) in {"MEASURED", "STALE"}}
    result: list[Obj] = []
    for item in local:
        key = subject, ref = _plan_reading_key(item)
        pool_attempt = attempts.get(key)
        peer_attempt = attempts.get((subject, None))
        attempt = max((row for row in (pool_attempt, peer_attempt) if row is not None),
                      key=quota_observation_order, default=None)
        if not ref or attempt is None:
            result.append(item)
            continue
        prior = conclusive.get(key)
        if (attempt is peer_attempt and prior is item
                and quota_observation_order(attempt) > quota_observation_order(item)
                and is_peer_quota_load_delay(attempt.get("resource_pool_ref"), as_object(attempt.get("payload")).get("reason"))):
            # The peer-wide delay says nothing about the pool. Respect any pool-specific failure and the reading's age.
            if pool_attempt is not None:
                item = _after_scoped_probe(item, pool_attempt, prior, report.read_at)
            result.append({**item, "probe_reason": QUOTA_PROBE_LOAD_DELAY})
        else:
            result.append(_after_scoped_probe(item, attempt, prior, report.read_at))
    return result + rejected


def _plan_gate_windows(own: list[_PlanWindow], consumers: Mapping[str, list[str]],
                       exhausted: Mapping[str, _PlanWindow], stale_refs: set[str],
                       profiles_by_pool: Mapping[str, list[str]] | None) -> dict[str, list[_PlanWindow]]:
    accounts: dict[str, list[_PlanWindow]] = {}
    for entry in own:
        row = entry[0]
        if row.ref in stale_refs and row.ref not in exhausted:
            continue
        gate = exhausted.get(row.ref, entry)
        if gate[2] != "n/a" and gate[2:] != _PLAN_RESET_ADVICE and gate[0].subject_ref is not None:
            accounts.setdefault(_plan_scope(row)[1], []).append(gate)
    gates: dict[str, list[_PlanWindow]] = {}
    for r, _, action, _ in own:
        if action == "n/a":
            continue
        account = _plan_scope(r)[1]
        profiles = set(consumers[r.ref])
        gates[r.ref] = [
            # Accounts are scoped by pool ref, so an alias reporter of the same account gates too (#504).
            entry for entry in accounts.get(account, []) if (other := entry[0]) is not r
            and (_family(r.pool) == _family(other.pool) if profiles_by_pool is None
                 else profiles.intersection(profiles_by_pool.get(other.pool, [])))
        ]
    return gates


def _plan_advice(window: _PlanWindow, parent: QuotaRow | None, facts: PoolHealth, own_health: PoolHealth,
                 windows: list[_PlanWindow], exhausted: Mapping[str, _PlanWindow], *,
                 use_family: bool) -> dict[str, object]:
    r, left, own_action, own_reason = window
    if own_action == "n/a":
        return {"action": own_action, "reason": own_reason, "binding": None, "gates": []}
    if (own_action, own_reason) == _PLAN_RESET_ADVICE:
        return {"action": own_action, "reason": own_reason, "binding": r.pool, "gates": []}

    # When the parent only changes the state, the effective pace is still the child's.
    # The parent's own reading votes through the gate list in that case.
    effective_parent_ref = facts["limited_by"] if facts["remaining_fraction"] != own_health["remaining_fraction"] else None
    applicable = [entry for entry in windows if entry[0].ref in exhausted
                  or (entry[0].ref != effective_parent_ref and entry[2] != "blocked")]
    gate = max(applicable, key=lambda entry: (_PLAN_RANK[entry[2]], entry[0].span), default=None)
    parent_vote = None
    if parent is not None and effective_parent_ref and parent.ref not in exhausted:
        parent_vote = (parent, facts["left_pct"], *plan_action(facts["left_pct"], facts["pace_pt"], facts["forecast"]))

    # Equal actions prefer the effective parent, then the pool's own evidence.
    # In particular, another exhausted gate cannot replace a zero's refresh reason.
    decided = max((vote for vote in (parent_vote, window, gate) if vote is not None),
                  key=lambda vote: _PLAN_RANK[vote[2]])
    source, _, action, why = decided
    if source is r:
        reason = why
    elif decided is parent_vote or (use_family and action != "blocked"):
        reason = f"{source.pool}: {why}"
    else:
        reason = plan_gate_reason(source.pool, why)
    if left != 0 and own_health["stale"] and r.used is not None:
        reason = f"{PLAN_STALE_TAG} {reason}"

    shown = [entry for entry in applicable if not use_family or entry[0].ref in exhausted]
    if parse_window(r.pool)[0] == WEEK_SECONDS:
        # A blocked sibling is already in applicable if it is freshly exhausted.
        # Unknown or stale-zero siblings show their own status without advertising a gate.
        shown.extend(entry for entry in windows if entry not in shown
                     and _plan_family(r) == _plan_family(entry[0]) and entry[2] == "rest")
    if parent_vote is not None:
        shown.append(parent_vote)
    if decided is gate and decided not in shown:
        shown.append(decided)
    return {"action": action, "reason": reason, "binding": source.pool,
            "gates": [{"pool": other.pool, "action": action, "reason": why}
                      for other, _, action, why in shown]}


def plan_pools(report: DiagnosticReport, *,
                profiles_by_pool: Mapping[str, list[str]] | None = None,
                current_only: bool = False) -> list[_PlanPool]:
    from peerhub.extensions.diag import REFRESH_OMITTED_KEY
    from peerhub.extensions.diag_quota import last_quota_reading
    from peerhub.extensions.observation_model import DISABLED_REASON
    from peerhub.extensions.pool_health import pool_health

    items = _scoped_plan_observations(report, current_only=current_only)
    pools = [p for p in object_items(section_data(report, "resource_pools").get("pools")) if p.get("kind") == "QUOTA"]
    read_at = report.read_at
    rows = _select_quota_rows(items, pools)
    consumers = _quota_consumers(rows, items, profiles_by_pool)
    projected = _project_quota_rows(rows, read_at, consumers, require_consumers=profiles_by_pool is not None)
    healths = {r.ref: row.own_health for r, row in zip(rows, projected)}
    rows_by_ref = {r.ref: r for r in rows}
    use_family = profiles_by_pool is None  # library callers without profile metadata
    own: list[_PlanWindow] = []
    for r in rows:
        facts = healths[r.ref]
        left, state = facts["left_pct"], facts["state"]
        if state == "n/a":
            # The monitor's n/a: the plan omits the window or the provider disabled it; not a budget, never a gate.
            own.append((r, None, "n/a", "n/a (disabled by provider)" if r.reason.startswith(DISABLED_REASON) else "n/a (plan omits)"))
        elif state == "reset":
            own.append((r, left, *_PLAN_RESET_ADVICE))
        elif left == 0:
            own.append((r, left, "blocked", _PLAN_ZERO_REASONS[state]))
        else:
            own.append((r, left, *plan_action(left, facts["pace_pt"], facts["forecast"])))
    out: list[dict[str, object]] = []
    for r, left, _, _ in own:
        facts = healths[r.ref]
        reset = None if facts["state"] == "n/a" else facts["reset_in_seconds"]
        row: dict[str, object] = {"peer": r.peer, "pool": r.pool, "resource_pool_ref": r.ref, "left_pct": left,
                                  "resets_in_seconds": reset, "target_pct_per_hour": plan_budget(left, reset),
                                  "pace_pt": facts["pace_pt"], "forecast": facts["forecast"]}
        if reason := r.item.get("quota_reason"):
            row.update(quota_reason=reason, last_observation=r.item.get("last_observation"))
        elif r.item.get("kind") is None:
            row.update(quota_reason="no_observation", last_observation=None)
        elif left is not None and (facts["stale"] or facts["state"] == "reset"):
            payload = as_object(r.item.get("payload"))
            if payload.get("account_scope"):
                row.update(quota_reason="reset_elapsed" if facts["state"] == "reset" else "reading_aged",
                           last_observation=last_quota_reading(r.item, payload, read_at))
        if probe_reason := r.item.get("probe_reason"):
            row["probe_reason"] = probe_reason
        if (omitted := r.item.get(REFRESH_OMITTED_KEY)) is not None:
            row[REFRESH_OMITTED_KEY] = omitted  # #1201: the newest refresh left this pool out; do not suggest another
        step = facts["remaining_step"]
        if step is not None:
            row["remaining_step"] = step
        out.append(row)
    # Display chooses one reading per pool. A fresh zero from any reporter can still gate that account.
    exhausted = {entry[0].ref: entry for entry in own if healths[entry[0].ref]["state"] == "out"}
    for item in items:
        ref = strip_controls(item.get("resource_pool_ref") or "")
        if ref and ref not in exhausted and as_object(item.get("payload")).get("remaining_fraction") == 0:
            facts = pool_health(item, None, read_at)
            if facts["state"] == "out":
                exhausted[ref] = (QuotaRow(item), facts["left_pct"], "blocked", _PLAN_ZERO_REASONS["out"])
    routing_parents = _plan_pool_facts(own, out, projected, rows_by_ref)
    # A stale sibling cannot supply the action of a fresh pool.
    stale_refs = {ref for ref, health in healths.items() if health['stale']}
    gates = _plan_gate_windows(own, consumers, exhausted, stale_refs, profiles_by_pool)
    result: list[_PlanPool] = []
    for window, row, pool in zip(own, out, projected):
        r = window[0]
        own_health = healths[r.ref]
        parent = rows_by_ref[pool.parent["pool_ref"]] if pool.parent is not None else None
        facts: PoolHealth = pool.health
        if parent is not None and pool.parent is not None and pool.parent["reading"] is not parent.item:
            # Stored refs that differ only in stripped controls can collide in the plan's display index.
            facts = pool_health(r.item, parent.item, read_at)
        row.update(_plan_advice(window, parent, facts, own_health, gates.get(r.ref, []), exhausted,
                                use_family=use_family))
        # Route on the weekly PACE while keeping each window's own evidence and gates.
        routing_parent = routing_parents.get(r.ref)
        if routing_parent is not None:
            routing_parent = routing_parents.get(routing_parent.ref, routing_parent)
        routing_health = own_health if routing_parent is None else healths[routing_parent.ref]
        if routing_parent is not None and routing_health["state"] == "?" and facts["state"] in {"ok", "low", "fast", "aged"}:
            facts = {**facts, "state": "?"}
            if row["action"] != "blocked":
                row.update(action="blocked", binding=routing_parent.pool, reason=f"{routing_parent.pool}: left unknown; refresh")
        row.update(
            routing_pace_pt=routing_health["pace_pt"],
            fast=own_health["state"] == "fast",
            even_left_pct=facts["even_left_pct"], exhaust_in_seconds=facts["exhaust_in_seconds"],
            exhaust_margin_seconds=facts["exhaust_margin_seconds"],
            exhaust_before_reset=facts["exhaust_before_reset"], stale=facts["stale"],
            limited_by=facts["limited_by"], own_left_pct=facts["own_left_pct"],
            effective_left_pct=facts["left_pct"],
            health={"state": facts["state"], "pace_band": facts["pace_band"], "reserve": facts["reserve"],
                    "effective_pace_pt": facts["pace_pt"], "effective_reset_in_seconds": facts["reset_in_seconds"]},
        )
        if routing_parent is not None:
            row["_routing_pool_ref"] = routing_parent.ref
        if "pace_since" in routing_health:
            row["pace_since"] = routing_health["pace_since"]
        own_inputs = _pace_inputs(r, own_health, read_at)
        effective_inputs = (_pace_inputs(parent, healths[parent.ref], read_at)
                            if parent is not None and facts["remaining_fraction"] != own_health["remaining_fraction"]
                            else own_inputs)
        row["pace_inputs"] = {"own": own_inputs, "effective": effective_inputs}
        if facts["remaining_step"] is not None:
            row["effective_remaining_step"] = facts["remaining_step"]
        if profiles_by_pool is not None:
            row["profiles"] = consumers[r.ref]
        result.append((r.subject_ref, row, facts))
    return result


def plan_gaps(pools: list[_PlanPool]) -> PaceGaps:
    from peerhub.extensions.pool_health import pace_gaps

    by_name: dict[str, PoolHealth | None] = {}
    for _, row, health in pools:
        name = str(row["pool"])
        by_name[name] = None if name in by_name else health  # duplicate account names are ambiguous
    return pace_gaps({name: health for name, health in by_name.items() if health is not None})


def plan_profile_facts(catalog: list[dict[str, Any]], stats: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_profile = {row["profile"]: row for row in stats}
    result: dict[str, dict[str, Any]] = {}
    for entry in catalog:
        name, card = entry["profile"], entry["card"]
        fact: dict[str, Any] = {"pools": entry["mapped_pools"], "mapping": entry["mapping"],
                                "tier": entry.get("tier", "standard"),
                                "card": {k: card[k]["value"] for k in ("use_for", "avoid_for") if k in card}
                                if card is not None else None}
        if "rate" in entry:
            fact.update(rate=entry["rate"], bench=entry["bench"], cost_effort=entry.get("cost_effort"))
        if alias_of := entry["fields"].get("alias_of", {}).get("value"):
            fact["alias_of"] = alias_of
        if row := by_profile.get(name):
            replies = row["replies"]
            n = replies["usable"] + replies["failed"]
            if n >= PLAN_MIN_CLASS_SAMPLES and row["usable_pct"] is not None:
                fact.update(usable_pct=row["usable_pct"], finished=n)
        result[name] = fact
    return result


PLAN_ORDER = "pool group, then profile id"
EXCLUDED_LABEL = "excluded (workspace policy)"


def plan_profile_kinds(peers: frozenset[str], resolved: frozenset[str] | None) -> frozenset[str]:
    """Profile families for the selected subjects. Quota evidence stays scoped to the subjects themselves."""
    return resolved if resolved is not None else frozenset(ALIASES.get(peer, peer) for peer in peers)


def plan_pool_kind(row: Obj) -> str:
    """A shared pool can be reported by an alias of its collector."""
    peer = str(row["peer"])
    ref = str(row["resource_pool_ref"]).split(":")
    if len(ref) >= 3 and ref[0] == "quota" and ref[1] in ALIASES:
        return ALIASES[ref[1]]
    return ALIASES.get(peer, peer)


def plan_group(row: Obj, excluded: frozenset[str]) -> str:
    if plan_pool_kind(row) in excluded:
        return EXCLUDED_LABEL
    if row["action"] == "n/a":
        return "n/a"
    if row["stale"] or row["forecast"] == "expired":
        return "stale"
    if row["left_pct"] is None:
        return "unknown"
    if row["action"] in ("rest", "blocked"):
        return str(row["action"])
    return "eligible"


def _fresh_window(item: Obj, read_at: float) -> tuple[float, float, float | None, PaceSince | None, bool] | None:
    """Return a fresh window and whether its usage can be replayed only at reset."""
    from peerhub.extensions.pool_health import pool_health

    if item.get("kind") != "quota":
        return None
    facts = pool_health(item, None, read_at)
    remaining = facts["remaining_fraction"]
    payload = as_object(item.get("payload"))
    start = report_number(payload.get("window_started_at"))
    if remaining is None or facts["stale"] or start is None:
        return None
    observed = observation_measured_at(item)
    waits_for_reset = remaining != 1 and observed is not None and observed < start
    reset = quota_reset_at(item, payload, read_at)
    if reset is None and not waits_for_reset:
        return None
    return remaining, start, reset, facts.get("pace_since"), waits_for_reset


def plan_reading_windows(report: DiagnosticReport) -> list[Obj]:
    """#1283: every fresh stored window, also of a second reporter of an account, whose reading the plan does not show
    now but can gate or be shown after a reset. `moves` marks one that `plan_report_after` moves before its reset."""
    result: list[Obj] = []
    for item in own_scope_items(plan_observations(report)):
        window = _fresh_window(item, report.read_at)
        if window is None:
            continue
        remaining, start, reset, baseline, waits_for_reset = window
        if reset is None:
            continue
        result.append({"resource_pool_ref": strip_controls(item.get("resource_pool_ref") or "?"),
                       "remaining_fraction": remaining, "window_started_at": start, "resets_at": reset,
                       "pace_since": baseline, "moves": not waits_for_reset and (baseline is not None or remaining != 1)})
    return result


def _reading_after(item: Obj, at: float, read_at: float) -> Obj:
    """Replay fresh windows, with inconsistent used readings gating their pool until reset."""
    if (window := _fresh_window(item, read_at)) is None:
        return item
    remaining, start, reset, baseline, waits_for_reset = window
    if reset is None or (waits_for_reset and at < reset):
        return {**item, "state": "UNKNOWN", "_plan_reset_gate": True}
    payload = dict(as_object(item.get("payload")))
    payload.pop("pace_since", None)
    if reset <= at:
        remaining, start, reset = 1, read_at, read_at + (reset - start)
    elif baseline is not None or remaining != 1:
        shift = at - read_at
        start, reset = start - shift, reset - shift
        if baseline is not None:
            payload["pace_since"] = {**baseline, "at": baseline["at"] - shift}
    else:
        return item
    moved = {**payload, "remaining_fraction": remaining, "window_started_at": start,
             "resets_at": reset}
    return {**{key: value for key, value in item.items() if key != "resets_at"},
            "payload": moved, "_plan_measured_at": read_at}


def plan_report_after(report: DiagnosticReport, at: float) -> DiagnosticReport:
    """#1283: the stored report as a fresh reading at `at` with the same use would show it to the plan rules.

    Translate the window and synthetic sample by `at - read_at`. The sample lands at `read_at`, preserving both
    PACE at `at` and the time left until reset. The stored reading's age and order stay. A window whose reset has
    passed by `at` is full again."""
    section = report.sections.get("observations")
    if section is None:
        return report
    data = dict(section.data)
    for key in ("items", "conclusive_priors"):
        if key in data:
            data[key] = [_reading_after(item, at, report.read_at) for item in object_items(data[key])]
    return replace(report, sections={**report.sections, "observations": replace(section, data=data)})


def plan_data(report: DiagnosticReport, store_selection: Mapping[str, object],
              load: Mapping[str, object] | None = None,
              profiles_by_pool: Mapping[str, list[str]] | None = None, *, peers: frozenset[str] = frozenset(),
              profile_kinds: frozenset[str] | None = None, profile_facts: Mapping[str, dict[str, Any]] | None = None,
              exclusions: Mapping[str, list[str]] | None = None,
              task_class: str | None = None, monitor: Mapping[str, object] | None = None) -> dict[str, object]:
    """Project the JSON plan from the stored snapshot."""
    pools = [pool for pool in plan_pools(report, profiles_by_pool=profiles_by_pool)
             if not peers or pool[0] in peers]
    data: dict[str, object] = {"schema_version": "1.0", "status": report.status, "read_at": report.read_at,
                               "store_selection": dict(store_selection)}
    data.update(legend=PLAN_LEGEND, pools=[dict(row) for _, row, _ in pools],
                gaps=plan_gaps(pools), early_restarts=diagnostic_early_restarts(report, peers))
    credits, credit_rules = plan_reset_credits(report, peers, profile_facts, profile_kinds)
    data["reset_credits"] = credits
    if credit_rules:
        data["reset_credit_legend"] = credit_rules
    if monitor is not None:
        data["monitor"] = dict(monitor)
    if load is not None:
        data["load"] = dict(load)  # additive: sampled now, unlike the stored pools
    if profile_facts is not None:
        excluded = frozenset(exclusions or ())
        kinds = plan_profile_kinds(peers, profile_kinds)
        data.update(order=PLAN_ORDER, exclude_peers=dict(exclusions or {}), task_class=task_class,
                    min_class_samples=PLAN_MIN_CLASS_SAMPLES,
                    profiles={name: {**fact, "excluded": name.partition(".")[0] in excluded}
                              for name, fact in profile_facts.items() if not peers or name.partition(".")[0] in kinds})
        for row in cast(list[dict[str, Any]], data["pools"]):
            row["group"] = plan_group(row, excluded)
    return data
