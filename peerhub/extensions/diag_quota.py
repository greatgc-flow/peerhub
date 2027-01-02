"""PeerHub first-party extension: read-only quota / rate-limit / resource-pool evidence view (CLI `diag quota`, `diag health` observations summary).

Pure reader over `ReadonlyDiag.render` (read-only handle, one snapshot): it never probes, refreshes or writes evidence.
Honesty rules: states are reported exactly as Diag evaluates them (MEASURED/STALE/UNKNOWN/UNAVAILABLE/...); missing evidence is
an explicit UNKNOWN entry, never "unlimited"; only keys of MEASUREMENT_KEYS are passed through, numbers unconverted.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from peerhub.core.models import iso_timestamp
from peerhub.core.peer_kinds import ALIASES, CLI_PEER_ALIASES, QUOTA_ACCOUNT_SCOPE_PREFIX, quota_account_scope
from peerhub.core.quota_policy import format_left_percent, human_duration
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text
from peerhub.extensions.diag import REFRESH_OMITTED_KEY, DiagnosticReport, DiagReadOnlyError, ReadonlyDiag
from peerhub.extensions.observation_model import (
    QUOTA_MAX_AGE_SECONDS,
    FreshnessPolicy,
    MEASUREMENT_KEYS,
    ObservationCorruptError,
    account_text,
    QUOTA_NOTICE_AGE_SECONDS,
    QUOTA_PROBE_LOAD_DELAY,
    QUOTA_PROBE_LOAD_LABEL,
    effective_us,
    instant_us,
    oldest_measured_quota_age,
    row_to_observation,
    valid_epoch_seconds,
)
from peerhub.extensions.pool_health import pool_health
from peerhub.extensions.quota_windows import quota_observations, quota_reset_at
from peerhub.extensions.quota_projection import (
    limit_by_parent,
    observation_projection as projection,
    project_exhaustion,
    quota_used_fraction,
    scoped_parent_ref,
)

SCHEMA_VERSION = "1.0"
QUOTA_KINDS = ("quota", "rate_limit")
RESET_CREDIT_KIND = "reset_credit"
_SECONDS_PER_HOUR = 60 * 60
_SECONDS_PER_DAY = 24 * _SECONDS_PER_HOUR
RESET_CREDIT_WARN_SECONDS = 72 * _SECONDS_PER_HOUR  # an available credit expiring in strictly less than this is flagged WARN
POOL_KINDS = ("QUOTA", "RATE_LIMIT")  # registered pools of these kinds without evidence are listed as UNKNOWN
SOURCE_FUTURE_TOLERANCE_S = 2


def runtime_quota_scope(peer: str, *, config_root: str | Path | None = None,
                        env: Mapping[str, str] | None = None) -> str | None:
    """Resolve the launch environment's quota scope."""
    return quota_account_scope(peer, config_root=config_root, env=env, os_name=os.name)


def quota_capture_fields(row: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any]:
    """Project provenance from one row. The observation columns own both clocks and the source."""
    complete = payload.get("capture_complete")
    return {"source": row.get("source"), "observed_at": row.get("observed_at"), "captured_at": row.get("captured_at"),
            "account_scope": payload.get("account_scope"), "capture_complete": complete if isinstance(complete, bool) else None}


def quota_verdict(capture: Mapping[str, Any], *, account_scope: str | None, now: datetime,
                  max_age_s: float) -> tuple[str, str | None]:
    if reason := quota_scope_reason(capture.get("account_scope"), account_scope):
        return "unknown", reason
    if capture.get("capture_complete") is not True:
        return "unknown", "incomplete_capture"
    if capture.get("source") not in ("claude_cli_usage", "agy_cli_usage", "codex_app_server"):
        return "unknown", "source_unverified"
    for field, label, tolerance in (("observed_at", "source", SOURCE_FUTURE_TOLERANCE_S), ("captured_at", "capture", 0)):
        stamp = capture.get(field)
        try:
            if not isinstance(stamp, str) or datetime.fromisoformat(stamp.replace("z", "Z")).tzinfo is None:
                raise ValueError(field)
            age = (round(now.timestamp() * 1e6) - instant_us(stamp)) / 1e6
        except (ValueError, OverflowError):
            return "unknown", f"{label}_time_invalid"
        if age < -tolerance:
            return "unknown", f"{label}_future"
        if age > max_age_s:
            return "unknown", f"{label}_stale"
    if capture.get("state") != "MEASURED":
        return "unknown", "unmeasured"
    left = finite_number(capture.get("remaining_fraction"), overflow_is_missing=True)
    if left is None or not 0 <= left <= 1:
        return "unknown", "invalid_remaining"
    reset = finite_number(capture.get("resets_at"), overflow_is_missing=True)
    if reset is None:
        return "unknown", "invalid_reset"
    if reset <= now.timestamp():
        return "unknown", "reset_elapsed"
    return ("blocked" if left == 0 else "available"), None


def probe_capture(row: Mapping[str, Any]) -> bool:
    payload: Mapping[str, Any] = row["payload"]
    return any(key in payload for key in ("quota_capture_id", "account_scope", "capture_complete"))


def probe_quota_scope(peer: str, *, workspace: Path | None = None) -> str | None:
    """Resolve the local probe account, honoring probe-only config overrides."""
    return quota_account_scope(peer, probe=True, workspace=workspace)


PLAN_HISTORY_ROWS = 200


def plan_history(db_path: str | Path, peers: Iterable[str] | None = None) -> dict[str, list[tuple[float, str]]]:
    """#1114 (display only, X5): per peer the plans reported by stored account and quota observations, newest first, as
    (effective_at seconds, plan). Account rows give `plan`; quota rows give the `plan=` of their reason. A failed read is empty."""
    out: dict[str, list[tuple[float, str]]] = {}
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)) as conn:
            if peers is None:  # every stored peer; a provider that never reports a plan yields no history
                peers = [str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT subject_ref FROM observations WHERE kind IN ('account','quota')").fetchall()]
            for peer in peers:
                scope = probe_quota_scope(peer)
                rows = conn.execute(
                    "SELECT kind, state, payload_json, effective_at_us FROM observations WHERE subject_ref=? "
                    "AND kind IN ('account','quota') AND state IN ('MEASURED','ABSENT') "
                    "ORDER BY effective_at_us DESC, capture_seq DESC LIMIT ?", (peer, PLAN_HISTORY_ROWS)).fetchall()
                found: list[tuple[float, str]] = []
                for kind, state, text, at_us in rows:
                    try:
                        loaded: object = json.loads(text)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(loaded, dict):
                        continue
                    payload = cast(dict[str, Any], loaded)
                    if foreign_scope(payload, scope):
                        continue
                    if kind == "account":
                        plan = account_text(payload.get("plan")) if state == "MEASURED" and payload.get("plan_status") == "reported" else None
                    else:
                        reason = payload.get("reason")
                        match = re.search(r"\bplan=([^;\r\n]+)", reason) if isinstance(reason, str) else None
                        plan = account_text(match.group(1)) if match else None
                    if plan and plan.casefold() not in {"unknown", "na"}:
                        found.append((at_us / 1_000_000, plan))
                out[peer] = found
    except (sqlite3.Error, OSError):
        return {}
    return out


def foreign_scope(payload: Mapping[str, Any], scope: str | None) -> bool:
    """A row recorded under another account scope (#816). Unscoped rows and an unknown reader scope are never foreign."""
    recorded = payload.get("account_scope")
    return bool(scope) and isinstance(recorded, str) and bool(recorded) and recorded != scope


def quota_scope_reason(recorded: object, expected: str | None) -> str | None:
    if not expected or not isinstance(recorded, str) or not recorded:
        return "scope_unverified"
    if expected.startswith(QUOTA_ACCOUNT_SCOPE_PREFIX) and re.fullmatch(r"[0-9a-f]{64}", recorded):
        return "legacy_scope"
    return "scope_mismatch" if recorded != expected else None


def last_quota_reading(row: Mapping[str, Any], payload: Mapping[str, Any], read_at: float) -> dict[str, Any] | None:
    """A prior measurement's own value and reset, for display only."""
    left = finite_number(payload.get("remaining_fraction"), overflow_is_missing=True)
    age = finite_number(row.get("age_seconds"), overflow_is_missing=True)
    if left is None or age is None or not 0 <= left <= 1 or age < 0:
        return None
    reset = quota_reset_at(row, payload, read_at)
    return {"left_pct": left * 100, "age_seconds": age, "resets_at": reset if valid_epoch_seconds(reset) else None}


def current_probe_captures(rows: Iterable[Mapping[str, Any]], *,
                           scope_for: Callable[[str], str | None] | None = None) -> Iterable[Mapping[str, Any]]:
    """A newer attempt supersedes the earlier report, including omitted pools. With `scope_for` (subject -> the reading
    account's scope), another account's capture neither supersedes nor is current (#816)."""
    probes = [row for row in rows if row.get("kind") == "quota" and probe_capture(row)
              and not (scope_for and foreign_scope(row["payload"], scope_for(row["subject_ref"])))]
    latest: dict[str, Mapping[str, Any]] = {}
    for row in probes:
        subject = row["subject_ref"]
        if subject not in latest or quota_observation_order(row) > quota_observation_order(latest[subject]):
            latest[subject] = row
    for row in probes:
        newest = latest[row["subject_ref"]]
        capture_id = row["payload"].get("quota_capture_id")
        if row is newest or (capture_id and capture_id == newest["payload"].get("quota_capture_id")):
            yield row


def quota_capture_row(row: Mapping[str, Any]) -> dict[str, Any]:
    payload = row["payload"]
    return {**quota_capture_fields(row, payload), "state": row.get("stored_state", row.get("state")),
            "remaining_fraction": payload.get("remaining_fraction"), "resets_at": payload.get("resets_at")}


def _classify(rep: DiagnosticReport, db: str) -> tuple[str, str | None]:
    """('OK'|'UNAVAILABLE'|'FAILED'|'SCHEMA_VERSION', error)."""
    if not Path(db).is_file():
        return "UNAVAILABLE", f"database not found: {db}"
    if rep.status == "FAILED":
        err = rep.error or "unreadable"
        return ("SCHEMA_VERSION" if err.startswith("SchemaVersionError") else "FAILED"), err
    for sec in rep.sections.values():
        for e in sec.errors:
            if "no such table" in str(e.get("error", "")):
                return "UNAVAILABLE", f"observation tables missing in {db}: {e['error']}"
    return "OK", None


def _measurements(payload: dict[str, Any]) -> dict[str, Any]:
    return {k: payload[k] for k in sorted(payload) if k in MEASUREMENT_KEYS}


def _derived(meas: dict[str, Any]) -> dict[str, Any]:
    remaining = meas.get("remaining_fraction")
    used = quota_used_fraction(remaining)
    if used == 1 and remaining != 0:
        return {}  # the computed complement lost the observed reserve
    return {"used_fraction": used} if used is not None else {}


def quota_observation_order(it: Mapping[str, Any]) -> tuple[int, int]:
    stamp = it.get("captured_at") if it.get("captured_at") is not None else it.get("observed_at")
    try:
        us = instant_us(stamp) if isinstance(stamp, str) and stamp else 0
    except Exception:
        us = 0
    seq = it.get("capture_seq")
    return (us, int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else 0)


def _row_scope(item: Mapping[str, Any]) -> str | None:
    scope = item.get("payload", {}).get("account_scope")
    return scope if isinstance(scope, str) and scope else None


def _filter_superseded_unpooled_quota(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hide pool-less non-MEASURED quota rows once a newer MEASURED quota observation exists for the same peer and
    account scope; another account's reading does not hide this one's (#823). Unscoped rows hide and are hidden as before."""
    newest_measured: dict[tuple[str, str | None], tuple[int, int]] = {}
    for it in items:
        if it.get("kind") == "quota" and it.get("stored_state") == "MEASURED" and it.get("resource_pool_ref") is not None:
            key = (str(it.get("subject_ref") or ""), _row_scope(it))
            order = quota_observation_order(it)
            if order > newest_measured.get(key, (-1, -1)):
                newest_measured[key] = order

    def superseded(it: Mapping[str, Any]) -> bool:
        peer, scope, order = str(it.get("subject_ref") or ""), _row_scope(it), quota_observation_order(it)
        return any(newer > order for (other, other_scope), newer in newest_measured.items()
                   if other == peer and (scope is None or other_scope is None or other_scope == scope))

    return [
        it for it in items
        if not (
            it.get("kind") == "quota"
            and it.get("resource_pool_ref") is None
            and it.get("stored_state") != "MEASURED"
            and superseded(it)
        )
    ]

def _ts(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 253402300800 else None


def _reset_credit_view(it: dict[str, Any], now: float) -> dict[str, Any]:
    """One reset_credit observation -> display dict. Hours are derived at READ time from `now`; ids are shown only as a short hash.
    Counts/credits are shown only for MEASURED/STALE evidence (UNKNOWN/ERROR never display a count)."""
    p: dict[str, Any] = it["payload"]
    count: object = p.get("available_count")
    shown = it["state"] in ("MEASURED", "STALE") and isinstance(count, int) and not isinstance(count, bool)
    credits: list[dict[str, Any]] = []
    raw_credits: object = p.get("credits")
    if shown and isinstance(raw_credits, list):
        for raw in cast("list[Any]", raw_credits):
            if not isinstance(raw, dict):
                continue
            c = cast("dict[str, Any]", raw)
            exp = _ts(c.get("expires_at"))
            if exp is None:
                continue
            left = exp - now
            credits.append({"id_hash": hashlib.sha256(str(c.get("id_ref")).encode()).hexdigest()[:12], "reset_type": c.get("reset_type"),
                            "status": c.get("status"), "granted_at": c.get("granted_at"), "expires_at": iso_timestamp(exp),
                            "hours_until_expiry": left / _SECONDS_PER_HOUR, "title": c.get("title"),
                            "warn": c.get("status") == "available" and left < RESET_CREDIT_WARN_SECONDS})
    nearest = _ts(p.get("nearest_expires_at")) if shown else None
    left_n = None if nearest is None else nearest - now
    return {"subject_ref": it["subject_ref"], "resource_pool_ref": it["resource_pool_ref"], "state": it["state"], "age_seconds": it["age_seconds"],
            "source": it["source"], "condition": p.get("condition"), "available_count": count if shown else None,
            "nearest_expires_at": None if nearest is None else iso_timestamp(nearest),
            "hours_until_nearest_expiry": None if left_n is None else left_n / _SECONDS_PER_HOUR,
            "warn": left_n is not None and left_n < RESET_CREDIT_WARN_SECONDS, "credits": credits}


def read_quota_snapshot(db_path: str | Path, *, read_at: float | None = None, policy: FreshnessPolicy | None = None,
                        include_quota_samples: bool = False) -> DiagnosticReport:
    """Read pools and observations together on the diagnostic read-only connection."""
    reader = ReadonlyDiag(db_path, policy=policy, quota_scope=probe_quota_scope)  # #852: own aged reading stays
    sections = ["resource_pools", "observations"]
    if include_quota_samples:
        return reader.render(sections, read_at=read_at, include_quota_samples=True)
    return reader.render(sections, read_at=read_at)


def _quota_failure_code(reason: object) -> str | None:
    return reason if isinstance(reason, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", reason) else None


def quota_report(db_path: str | Path, *, peer: str | None = None, pool: str | None = None, max_age_seconds: int | None = None,
                 read_at: float | None = None, policy: FreshnessPolicy | None = None,
                 account_scope: str | None = None) -> dict[str, Any]:
    now = time.time() if read_at is None else read_at
    db = str(db_path)
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "status": "OK", "source_db": db, "read_at": now,
                           "filters": {"peer": peer, "pool": pool}, "overall": "UNKNOWN", "pools": [], "reset_credits": [], "error": None}
    if max_age_seconds is not None:
        out["hidden_count"] = 0
    if not Path(db).is_file():  # never open (and thereby never create) a missing database
        out.update(status="UNAVAILABLE", error=f"database not found: {db}")
        return out
    rep = read_quota_snapshot(db, policy=policy, read_at=now)
    status, err = _classify(rep, db)
    if status != "OK":
        out.update(status=status, error=err)
        return out
    errors: list[str] = []
    groups: dict[str | None, list[dict[str, Any]]] = {}
    resets: list[dict[str, Any]] = []
    obs = rep.sections["observations"]
    scopes: dict[str, str | None] = {}

    def scope_for(subject: str) -> str | None:
        if subject not in scopes:
            scopes[subject] = account_scope or probe_quota_scope(subject)  # the scope this process's probe records
        return scopes[subject]

    current_probes = {id(row) for row in current_probe_captures(obs.data.get("items", []), scope_for=scope_for)}
    frame_time = datetime.fromtimestamp(now, UTC)
    ttl = (policy or FreshnessPolicy()).ttl_for("quota")
    readings = [*obs.data.get("items", []), *obs.data.get("conclusive_priors", [])]
    retired = {(item.get("subject_ref"), item.get("resource_pool_ref")) for item in quota_observations(readings)
               if item.get("display_retired")}
    errors += [str(e.get("error")) for e in obs.errors]
    for it in _filter_superseded_unpooled_quota(obs.data.get("items", [])):
        if it["kind"] == RESET_CREDIT_KIND:
            if (peer is None or it["subject_ref"] == peer) and (pool is None or it["resource_pool_ref"] == pool):
                resets.append(_reset_credit_view(it, now))
            continue
        if it["kind"] not in QUOTA_KINDS:
            continue
        if peer is not None and it["subject_ref"] != peer:
            continue
        items = groups.setdefault(it["resource_pool_ref"], [])
        meas = _measurements(it["payload"])
        der = _derived(meas)
        evidence_state = it["state"]
        stored_reason = it["payload"].get("reason")
        if it["kind"] == "quota" and evidence_state in {"ERROR", "UNAVAILABLE"}:
            stored_reason = _quota_failure_code(stored_reason) or _quota_failure_code(it["payload"].get("condition"))
        elif evidence_state != "ABSENT" and stored_reason != QUOTA_PROBE_LOAD_DELAY:
            stored_reason = None
        provenance: dict[str, Any] = {}
        if it["kind"] == "quota":
            provenance = quota_capture_fields(it, it["payload"])
        if provenance and probe_capture(it):
            scope = scope_for(it["subject_ref"])
            state, reason = quota_verdict(quota_capture_row(it), account_scope=scope, now=frame_time, max_age_s=ttl)
            if id(it) not in current_probes and not foreign_scope(it["payload"], scope):
                state, reason = "unknown", "capture_superseded"
            if reason == "legacy_scope" and evidence_state == "MEASURED":
                evidence_state = "STALE"
            provenance.update(quota_state=state, quota_reason=reason,
                              account_match=(scope == provenance["account_scope"] if scope and provenance["account_scope"] else None))
        items.append({
            "subject_ref": it["subject_ref"], "resource_pool_ref": it["resource_pool_ref"], "kind": it["kind"], "state": evidence_state,
            "age_seconds": it["age_seconds"], "source": it["source"], "measurements": meas, "derived": der,
            "window": {k: it["payload"][k] for k in ("window_started_at", "resets_at", "pace_since") if k in it["payload"]},
            "projection": projection({**it, "state": evidence_state}, now),
            **provenance,
            **({"historical_only": True} if provenance.get("quota_reason") == "legacy_scope"
               or (it["subject_ref"], it["resource_pool_ref"]) in retired else {}),
            **({"reason": stored_reason} if stored_reason else {}),
            **({REFRESH_OMITTED_KEY: it[REFRESH_OMITTED_KEY]} if it.get(REFRESH_OMITTED_KEY) is not None else {})})
    _limit_scoped(groups, now)  # before the output filters, so a filtered-out parent still caps its child
    for ref, items in list(groups.items()):
        if pool is not None and ref != pool:
            del groups[ref]
        elif max_age_seconds is not None:  # an emptied group stays as a key until after the synthesis below
            ages = [(item, _num(item["age_seconds"])) for item in items]
            out["hidden_count"] += sum(age is not None and age > max_age_seconds for _, age in ages)
            groups[ref] = [item for item, age in ages if age is not None and age <= max_age_seconds]
    if peer is None:  # a registered pool with no quota/rate_limit evidence is explicit UNKNOWN (never unlimited)
        for p in rep.sections["resource_pools"].data.get("pools", []):
            pid = p["resource_pool_id"]
            if p["kind"] in POOL_KINDS and pid not in groups and (pool is None or pool == pid):
                groups[pid] = [{"subject_ref": None, "resource_pool_ref": pid, "kind": p["kind"].lower(), "state": "UNKNOWN", "age_seconds": None,
                                "source": None, "measurements": {}, "derived": {},
                                "projection": project_exhaustion(None, None, None, None, now, evidence_state="UNKNOWN")}]
    # A pool with filtered evidence must not be synthesized as a pool with no evidence.
    groups = {ref: items for ref, items in groups.items() if items}
    pools: list[dict[str, Any]] = [{"resource_pool_ref": k, "items": groups[k]} for k in sorted(groups, key=lambda x: (x is None, x or ""))]
    out["pools"] = pools
    out["reset_credits"] = resets
    if errors:
        out["error"] = "; ".join(errors)
        out["status"] = "PARTIAL"
    out["overall"] = "OK" if any(i["state"] in ("MEASURED", "STALE") for g in pools for i in g["items"]) else "UNKNOWN"
    return out


def quota_items(db_path: str | Path, *, peer: str | None = None) -> list[dict[str, Any]]:
    """Read quota items for scheduling with the advisory age limit inclusive."""
    # Observation freshness compares age >= TTL at microsecond precision. Keep readings exactly at the age limit fresh.
    policy = FreshnessPolicy(by_kind={"quota": QUOTA_MAX_AGE_SECONDS + .000001})
    report = quota_report(db_path, peer=peer, policy=policy)
    return [item for group in report["pools"] for item in group["items"] if item["kind"] == "quota"]


def has_recent_quota(db_path: str | Path, peer: str, *, max_age_seconds: float = QUOTA_MAX_AGE_SECONDS,
                     read_at: float | None = None, scope: str | None = None) -> bool:
    """Look up recent quota evidence for one subject without building a diagnostic report."""
    now_us = round((time.time() if read_at is None else read_at) * 1_000_000)
    cutoff_us = now_us - round(max_age_seconds * 1_000_000)
    provider = ALIASES.get(peer, peer)
    subjects = (provider, CLI_PEER_ALIASES.get(provider, provider))
    try:
        # Reuse the diagnostic snapshot's schema, integrity and read-only checks.
        with closing(ReadonlyDiag(db_path)._open()) as conn:  # pyright: ignore[reportPrivateUsage]
            has_rollups = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_rollups'").fetchone()
            scope = scope if scope is not None else probe_quota_scope(peer)
            # The rollup keeps one newest row per pool whatever its account; a known scope reads the window itself so
            # another account's newer row cannot hide this account's reading (#823).
            if has_rollups and scope is None:
                rows = conn.execute(
                    "SELECT o.* FROM observation_rollups AS h JOIN observations AS o ON o.capture_seq=h.latest_capture_seq "
                    "WHERE h.subject_ref IN (?, ?) AND h.kind='quota' AND o.effective_at_us BETWEEN ? AND ?",
                    (*subjects, cutoff_us, now_us))
            else:
                # Uses the subject/kind/effective-time index. A newer future row for a pool masks an old one.
                rows = conn.execute(
                    "SELECT * FROM observations WHERE subject_ref IN (?, ?) AND kind='quota' AND effective_at_us>=? "
                    "ORDER BY effective_at_us DESC, capture_seq DESC", (*subjects, cutoff_us))
            seen: set[tuple[str, str | None]] = set()
            for row in rows:
                try:
                    obs, _ = row_to_observation(row)
                except ObservationCorruptError:
                    continue
                if foreign_scope(obs.payload, scope):
                    continue  # another account's probe is no evidence that this account was read (#816)
                pool = (obs.subject_ref, obs.resource_pool_ref)
                if pool not in seen and cutoff_us <= effective_us(obs) <= now_us:
                    return True
                seen.add(pool)
    except (OSError, sqlite3.Error, DiagReadOnlyError, SchemaVersionError):
        return False
    return False


def quota_probe_failures(db_path: str | Path, peer: str, *, read_at: float | None = None,
                         max_age_seconds: float = QUOTA_MAX_AGE_SECONDS) -> tuple[int, float | None]:
    """Count consecutive failed captures and report the age of the newest failure (#1245)."""
    streak, age = quota_probe_outcome(db_path, peer, read_at=read_at, max_age_seconds=max_age_seconds)
    return streak, age if streak else None


def quota_probe_outcome(db_path: str | Path, peer: str, *, read_at: float | None = None,
                        max_age_seconds: float = QUOTA_MAX_AGE_SECONDS, scope: str | None = None) -> tuple[int, float | None]:
    """Return the failure streak and age of the newest capture across same-account aliases.

    A probe is one `quota_capture_id`; it failed when every row it wrote is in a provider's failure state.
    The count stops at the first probe that wrote any other state, so a good reading restarts it. A fact read only: it never
    makes an old reading fresh. Unreadable evidence counts as no failure, so it can never delay a probe.
    """
    from peerhub.extensions.adapters.common import ProviderSpec
    from peerhub.extensions.adapters.registry import SPECS

    now_us = round((time.time() if read_at is None else read_at) * 1_000_000)
    cutoff_us = now_us - round(max_age_seconds * 1_000_000)
    provider = ALIASES.get(peer, peer)
    spec = SPECS.get(provider)
    failure_states = spec.quota_failure_states if spec is not None else ProviderSpec.quota_failure_states
    subjects = (provider, CLI_PEER_ALIASES.get(provider, provider))
    probes: dict[str, list[tuple[bool, int]]] = {}
    try:
        with closing(ReadonlyDiag(db_path)._open()) as conn:  # pyright: ignore[reportPrivateUsage]
            scope = scope if scope is not None else probe_quota_scope(peer)
            rows = conn.execute(
                "SELECT * FROM observations WHERE subject_ref IN (?, ?) AND kind='quota' AND effective_at_us BETWEEN ? AND ? "
                "AND (? IS NULL OR COALESCE(NULLIF(CASE WHEN json_valid(payload_json) "
                "THEN json_extract(payload_json, '$.account_scope') END, ''), ?) = ?) "
                "ORDER BY effective_at_us DESC, capture_seq DESC LIMIT ?",
                (*subjects, cutoff_us, now_us, scope, scope, scope, PLAN_HISTORY_ROWS))
            for row in rows:
                try:
                    obs, _ = row_to_observation(row)
                except ObservationCorruptError:
                    continue
                at = effective_us(obs)
                if foreign_scope(obs.payload, scope) or not cutoff_us <= at <= now_us:
                    continue
                key = str(obs.payload.get("quota_capture_id") or obs.observation_id)
                probes.setdefault(key, []).append((obs.state.value in failure_states, at))
    except (OSError, sqlite3.Error, DiagReadOnlyError, SchemaVersionError):
        return 0, None
    streak = 0
    newest: int | None = None
    for rows_of_probe in probes.values():  # dicts keep the newest-first order of their first row
        if newest is None:
            newest = max(at for _, at in rows_of_probe)
        if not all(failed for failed, _ in rows_of_probe):
            break
        streak += 1
    return streak, None if newest is None else max(0.0, (now_us - newest) / 1_000_000)


def _num(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _scoped_reading(item: Mapping[str, Any]) -> dict[str, Any]:
    """An item as `pool_health` reads it. No TTL: the shown state decides staleness."""
    return {"resource_pool_ref": item["resource_pool_ref"], "state": item["state"], "age_seconds": item["age_seconds"],
            "payload": {**item["measurements"], **item["window"]}}


def _limit_scoped(groups: dict[str | None, list[dict[str, Any]]], now: float) -> None:
    """A scoped weekly pool (cc F-7D) is also limited by its parent (C-7D) of the same subject: when `pool_health` applies
    the cap (both current and measured, neither window reset) and the parent has less left, the item gets an additive `effective` (left = the parent's, reset = the nearer, `limited_by`).
    The pool's own `measurements` and `window` stay as measured; nothing is added when the parent is not lower."""
    for ref, items in groups.items():
        parent_ref = scoped_parent_ref(ref) if ref else None
        for item in items:
            parent = next((p for p in groups.get(parent_ref, []) if p["subject_ref"] == item["subject_ref"]
                           and p.get("account_scope") == item.get("account_scope") and not p.get("historical_only")), None)
            if parent is None or pool_health(_scoped_reading(item), _scoped_reading(parent), now)["limited_by"] is None:
                continue
            left, reset = _num(item["measurements"].get("remaining_fraction")), _num(item["window"].get("resets_at"))
            parent_left = _num(parent["measurements"].get("remaining_fraction"))
            effective_left, effective_reset, limited = limit_by_parent(left, reset, parent_left,
                                                                       _num(parent["window"].get("resets_at")))
            if limited:
                item["effective"] = {"remaining_fraction": effective_left, "resets_at": effective_reset,
                                     "limited_by": parent_ref}


def observations_summary(db_path: str | Path, *, read_at: float | None = None) -> dict[str, Any]:
    """Counts of the latest observation per subject/kind/pool by evaluated state, from `db_path` (read-only)."""
    db = str(db_path)
    out: dict[str, Any] = {"source_db": db, "status": "OK", "latest_total": 0, "by_state": {}, "error": None}
    if not Path(db).is_file():
        out.update(status="UNAVAILABLE", error=f"database not found: {db}")
        return out
    rep = ReadonlyDiag(db).render(["observations"], read_at=read_at)
    status, err = _classify(rep, db)
    if status != "OK":
        out.update(status="UNAVAILABLE" if status == "UNAVAILABLE" else "ERROR", error=err)
        return out
    sec = rep.sections["observations"]
    by: dict[str, int] = {}
    for it in _filter_superseded_unpooled_quota(sec.data.get("items", [])):
        by[it["state"]] = by.get(it["state"], 0) + 1
    out.update(latest_total=sum(by.values()), by_state=dict(sorted(by.items())))
    if sec.errors:
        out.update(status="ERROR", error="; ".join(str(e.get("error")) for e in sec.errors))
    return out


def quota_failure_detail(peer: str, reason: object) -> str:
    code = _quota_failure_code(reason) or "probe_failed"
    target = f" --peers {peer}" if ALIASES.get(peer) in CLI_PEER_ALIASES else ""
    return f"reason={code} | next: peerhub observation refresh{target}"


def format_quota_table(rep: dict[str, Any], *, max_age_seconds: int | None = None) -> str:
    lines = [f"quota/rate-limit evidence (read-only, no refresh) source={rep['source_db']} status={rep['status']} overall={rep['overall']}"]
    if max_age_seconds is not None:
        lines[0] += f" | hidden: {rep['hidden_count']} older than {max_age_seconds}s"
    readings = [i for group in rep["pools"] for i in group["items"] if not i.get("historical_only")]
    age = oldest_measured_quota_age(readings)
    if notice := quota_stale_line(age, readings):
        lines.insert(0, notice)
    if rep["error"]:
        lines.append(f"  note: {rep['error']}")
    if not rep["pools"]:
        lines.append("  UNKNOWN: no quota/rate_limit evidence (this is not 'unlimited')")
    for g in rep["pools"]:
        lines.append(f"pool {g['resource_pool_ref'] or '(none)'}")
        for i in g["items"]:
            age = "-" if i["age_seconds"] is None else human_duration(i["age_seconds"])
            meas = " ".join(f"{k}={v:.15g}" if isinstance(v, float) else f"{k}={v}" for k, v in i["measurements"].items()) or "(no measurement)"
            # Derive the display from the same precision used for remaining_fraction.
            der = ""
            if "used_fraction" in i["derived"]:
                remaining = Decimal(str(i["measurements"]["remaining_fraction"]))
                der = f" used_fraction={1 - remaining:.15g} (derived)"
            eff = i.get("effective")
            limit = f" effective={format_left_percent(eff['remaining_fraction'])} (limited by {eff['limited_by']})" if eff else ""
            state = QUOTA_PROBE_LOAD_LABEL if i.get("reason") == QUOTA_PROBE_LOAD_DELAY else i["state"]
            if i.get("historical_only"):
                meas = "historical only; last observed " + meas
            elif state == "STALE":
                meas = "last observed " + meas
            elif i.get("reason") and state == "ABSENT":
                meas = clean_text(i["reason"])
            if i["kind"] == "quota" and i["state"] in {"ERROR", "UNAVAILABLE"}:
                refresh = " | " + quota_failure_detail(i["subject_ref"] or "", i.get("reason"))
            elif state == "STALE" and i.get(REFRESH_OMITTED_KEY) is not None:
                refresh = " | not reported by the last refresh"  # #1201: another refresh would omit it again
            elif state == "STALE" and i.get("subject_ref") and not i.get("historical_only"):
                refresh = f" | refresh: peerhub observation refresh --peers {i['subject_ref']}"
            else:
                refresh = ""
            verdict = f" | quota={i['quota_state']}" if i.get("account_scope") and "quota_state" in i else ""
            if verdict and i.get("quota_reason"):
                verdict += f" ({i['quota_reason']})"
            lines.append(f"  {i['subject_ref'] or '-':<16} {i['kind']:<10} {state:<11} age={age:<8} src={i['source'] or '-'}  "
                         f"{meas}{der}{limit}{verdict}{refresh}")
    if rep["reset_credits"]:
        lines.append("")
    lines.extend(_reset_credit_lines(rep["reset_credits"], "reset credits (spare window restarts; not quota left)", "  "))
    return "\n".join(lines)


def quota_stale_line(age: float | None, readings: Iterable[Mapping[str, Any]] = (), *, elapsed: float = 0) -> str:
    hint = " -> peerhub observation refresh"
    if age is None:
        return "quota: no reading" + hint
    if age <= QUOTA_NOTICE_AGE_SECONDS:
        return ""
    duration = f"{int(age // _SECONDS_PER_DAY)}d" if age >= _SECONDS_PER_DAY else f"{int(age // _SECONDS_PER_HOUR)}h"
    targets = {(clean_text(peer), clean_text(pool).rsplit(":", 1)[-1]) for row in readings
               if (peer := row.get("subject_ref") or row.get("peer_id")) and (pool := row.get("resource_pool_ref") or row.get("pool_ref"))
               and (measured_age := oldest_measured_quota_age((row,))) is not None
               and measured_age + elapsed > QUOTA_NOTICE_AGE_SECONDS}
    if targets:
        hint += " --peers " + " ".join(sorted({peer for peer, _ in targets}))
        hint += " (last observed: " + ", ".join(f"{peer}:{pool}" for peer, pool in sorted(targets)) + ")"
    return f"quota {duration} old" + hint


def _reset_credit_lines(items: list[dict[str, Any]], header: str, indent: str) -> list[str]:
    if not items:
        return []
    lines = [header]
    for i in items:
        age = "-" if i["age_seconds"] is None else human_duration(i["age_seconds"])
        if i["available_count"] is None:
            detail = f"reset_credits=UNKNOWN{' condition=' + i['condition'] if i['condition'] else ''}"
        else:
            hrs = i["hours_until_nearest_expiry"]
            exp_dur = f" ({human_duration(max(0.0, hrs * _SECONDS_PER_HOUR))})" if hrs is not None else ""
            detail = f"reset_credits={i['available_count']} nearest={i['nearest_expires_at'] or '-'}{exp_dur}"
            detail += " WARN: expires in <72h" if i["warn"] else ""
        lines.append(f"{indent}{i['subject_ref']:<8} {i['state']:<9} age={age:<6} {detail}")
        for c in i["credits"]:
            c_dur = human_duration(max(0.0, c["hours_until_expiry"] * _SECONDS_PER_HOUR))
            lines.append(f"{indent}  {c['id_hash']} {c['status']} {c['title']} expires={c['expires_at']} ({c_dur})"
                         + (" WARN" if c["warn"] else ""))
    return lines
