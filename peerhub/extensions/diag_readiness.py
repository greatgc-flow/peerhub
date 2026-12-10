"""Cached readiness projection. Terminal certainty does not prove task success."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from peerhub.core.quota_policy import format_left_percent, human_duration
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text
from peerhub.extensions.adapters.api import API_TARGETS
from peerhub.extensions.adapters.common import classify_refusal_text
from peerhub.extensions.adapters.profiles import known_model_pools, list_profiles, profile_pool_mapping
from peerhub.extensions.diag import ReadonlyDiag
from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope, quota_observation_order, quota_scope_reason
from peerhub.extensions.quota_projection import limit_by_parent, scoped_parent_ref
from peerhub.extensions.quota_windows import quota_reset_at


def readiness_report(db_path: str | Path, *, read_at: float | None = None,
                     reader: ReadonlyDiag | None = None) -> dict[str, Any]:
    db = Path(db_path).resolve()
    now = time.time() if read_at is None else read_at
    workspace = db.parent.parent if db.parent.name == ".peerhub" else Path.cwd()
    try:
        profiles = configured_profiles(workspace) if db.is_file() else []
    except (ValueError, OSError) as exc:
        return dict(schema_version="1.0", read_at=now, status="FAILED", basis="cached",
                    pools={}, profiles=[], error=f"{type(exc).__name__}: {exc}")
    snapshot = (reader or ReadonlyDiag(db, quota_scope=probe_quota_scope)).readiness(
        [p["id"] for p in profiles], read_at=now)
    if snapshot["status"] != "OK":
        return {key: snapshot[key] for key in ("schema_version", "read_at", "status", "basis", "error")} | {"pools": {}, "profiles": []}
    return compose(profiles, snapshot["observations"], snapshot["deliveries"], snapshot["read_at"], complete=snapshot["complete"])


def configured_profiles(workspace: Path) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    registry = known_model_pools(workspace)
    for item in list_profiles(workspace, include_pool_source=True):
        if item["profile"].split(".", 1)[0] in API_TARGETS:  # ca, oa and ga (#378) have no quota pool: no readiness to cache
            continue
        fields = item["fields"]
        model, effort = fields["model"]["value"], fields["effort"]["value"]
        pools, verified = profile_pool_mapping(fields, registry)
        provider = item["profile"].split(".", 1)[0]
        refs = sorted({p if p.startswith("quota:") else f"quota:{provider}:{p}" for p in pools})
        binding = f"{item['profile']}/{model or 'default'}/{effort or 'default'}"
        profiles.append({"id": item["profile"], "configured_model": model, "configured_effort": effort,
                         "provenance": fields, "pools": refs, "mapping": "verified" if verified and refs else "unverified",
                         "binding": binding, "policy": None})  # #512: a read-only ag ask runs in plan mode, no consent needed
    return profiles


def _object(raw: object) -> dict[str, Any]:
    value = json.loads(str(raw))
    if not isinstance(value, dict):
        raise ValueError("expected stored JSON object")
    return cast(dict[str, Any], value)


def _matches_binding(recorded: str, configured: str) -> bool:
    # Native bindings append an opaque cwd/write-mode hash for session reuse.
    # Readiness compares the recorded profile/model/effort, independently of
    # where a store is inspected. Cached delivery never grants write consent.
    binding, separator, scope = recorded.rpartition("#")
    if separator and re.fullmatch(r"[0-9a-f]{12}", scope):
        recorded = binding
    return recorded == configured


def compose(profiles: list[dict[str, Any]], observations: list[dict[str, Any]],
            deliveries: list[dict[str, Any]], now: float, *, complete: bool) -> dict[str, Any]:
    pools: dict[str, Any] = {}
    scopes: dict[str, str | None] = {}
    for ref in sorted({ref for profile in profiles for ref in profile["pools"]}):
        items = [o for o in observations if o["resource_pool_ref"] == ref and o["kind"] in ("quota", "rate_limit")]
        local: list[dict[str, Any]] = []
        legacy: list[dict[str, Any]] = []
        for item in items:
            subject, payload = item.get("subject_ref"), item["payload"]
            if item["kind"] != "quota" or not payload.get("account_scope"):
                local.append(item)
                continue
            if not subject:
                continue
            if subject not in scopes:
                scopes[subject] = probe_quota_scope(subject)
            scope = scopes[subject]
            if not foreign_scope(payload, scope):
                local.append(item)
            elif quota_scope_reason(payload.get("account_scope"), scope) == "legacy_scope":
                legacy.append({**item, "state": "STALE" if item["state"] == "MEASURED" else item["state"]})
        item = max(local or legacy, key=quota_observation_order, default=None)
        view: dict[str, Any] = dict(state="UNKNOWN", remaining=None, reset_in=None, age=None, evidence=None)
        if item:
            view.update(state=item["state"], age=item["age_seconds"], evidence=f"observation:{item['observation_id']}")
            if item["state"] in ("MEASURED", "STALE"):
                payload = item["payload"]
                remaining = finite_number(payload.get("remaining_fraction"), overflow_is_missing=True)
                reset = quota_reset_at(item, payload, now)
                valid = remaining is not None and 0 <= remaining <= 1
                if item["state"] == "STALE":
                    if valid:
                        view["last_remaining"] = remaining
                else:
                    # Evidence can outlive its quota window, even within its freshness TTL.
                    if valid and (reset is None or reset > now):
                        view["remaining"] = remaining
                    if reset is not None:
                        view["reset_in"] = max(0, reset - now)
        pools[ref] = view
    # A scoped weekly pool (cc F-7D) is limited by its parent (C-7D) as the monitor's POOLS shows it: both configured, the
    # child's profiles a strict subset of the parent's, both MEASURED, the parent with less left (#394).
    for ref, view in pools.items():
        parent_ref = scoped_parent_ref(ref)
        parent = pools.get(parent_ref) if parent_ref else None
        child_members = {p["id"] for p in profiles if ref in p["pools"]}
        if (parent_ref is None or parent is None or view["state"] != "MEASURED" or parent["state"] != "MEASURED"
                or not child_members < {p["id"] for p in profiles if parent_ref in p["pools"]}):
            continue
        remaining, reset_in, limited = limit_by_parent(view["remaining"], view["reset_in"], parent["remaining"],
                                                       parent["reset_in"])
        if limited:
            view.update(own_remaining=view["remaining"], remaining=remaining, reset_in=reset_in, limited_by=parent_ref)
    latest: dict[str, dict[str, Any]] = {}
    corrupt = not complete
    for row in deliveries:
        try:
            meta = _object(row["metadata_json"])
            binding = meta.get("binding")
            if not isinstance(binding, str):
                raise ValueError("missing recorded binding")
            profile_id = binding.split("/", 1)[0]
            # Rows arrive newest first; never replace a newer failure with old success.
            latest.setdefault(profile_id, row)
        except (ValueError, TypeError):
            corrupt = True
    for profile in profiles:
        row = latest.get(profile["id"])
        last: dict[str, Any] = dict(outcome="unverified", age=None, error_class="UNKNOWN")
        refusal = False
        if row:
            last["evidence"] = f"delivery:{row['delivery_id']}"
            try:
                matching = _matches_binding(_object(row["metadata_json"])["binding"], profile["binding"])
                result = _object(row["result_json"]) if row["result_json"] is not None else None
                detail = _object(row["detail"]) if row["detail"] is not None else {}
                cause = detail.get("error_class") or detail.get("refusal_reason") or detail.get("reason")
                error_text = detail.get("error")
                if result:
                    error = result.get("error")
                    cause = cause or result.get("error_class") or result.get("reason") or (cast(dict[str, Any], error).get("code") if isinstance(error, dict) else None)
                    if isinstance(error, dict):
                        error_text = cast(dict[str, Any], error).get("message") or error_text
                if not cause and isinstance(error_text, str):
                    recognized = classify_refusal_text(error_text)
                    cause = recognized.get("reason") if recognized else None
                causes = {"quota_exhausted": "rate_limit", "usage_limit": "rate_limit", "rate_limit": "rate_limit",
                          "auth_failure": "auth_failure", "invalid_model": "invalid_model"}
                last["error_class"] = causes.get(cause, "UNKNOWN") if isinstance(cause, str) else "UNKNOWN"
                refusal = row["kind"] == "refusal_detected" or bool(result and result.get("task_outcome") == "NOT_EXECUTED")
                if not matching:
                    last["outcome"] = "binding_changed"
                elif refusal:
                    last["outcome"] = "refused"
                elif row["certainty"] == "TERMINAL" and result is not None and not result.get("error"):
                    last["outcome"] = "terminal"
                elif row["certainty"] in ("STARTED", "MAY_HAVE_STARTED"):
                    last["outcome"] = "uncertain"
                else:
                    last["outcome"] = "failed"
                at = row["terminal_at"] or row["appended_at"]
                recorded_at = datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
                if recorded_at > now:
                    raise ValueError("delivery evidence is in the future")
                last["age"] = now - recorded_at
            except (ValueError, TypeError, KeyError, OverflowError):
                corrupt = True
                last.update(outcome="unverified", error_class="UNKNOWN")
        required = [pools[ref] for ref in profile["pools"]]
        known = profile["mapping"] == "verified"
        exhausted = known and any(p["state"] == "MEASURED" and p["remaining"] == 0 for p in required)
        satisfied = known and all(p["state"] == "MEASURED" and p["remaining"] is not None and p["remaining"] > 0 for p in required)
        state = ("UNKNOWN" if corrupt else "EXHAUSTED" if exhausted else "UNKNOWN" if not satisfied else
                 "READY" if last["outcome"] == "terminal" and not profile["policy"] and last["age"] is not None else "UNVERIFIED")
        action = ("ask_uncertain" if last["outcome"] == "uncertain" else
                  "ask_refusal" if refusal else
                  "wait_reset" if exhausted and any(p["remaining"] == 0 and p["reset_in"] is not None for p in required) else
                  "ask_delivery_failed" if profile["policy"] else
                  "inspect_mapping" if not known else
                  "inspect_facts" if not satisfied or corrupt else
                  "verify_delivery" if state == "UNVERIFIED" else None)
        profile.update(state=state, last=last, next=None, action=action, stream_id=row["stream_id"] if row else None)
        del profile["binding"]
    return {"schema_version": "1.0", "read_at": now, "status": "OK", "basis": "cached",
            "pools": pools, "profiles": profiles, "error": None}


READINESS_ROWS = 15  # every packaged CLI profile fits (cx 4, cc 4, ag 7); more only via --json


def format_readiness(report: dict[str, Any]) -> str:
    lines = [
        f"cache read {report['status']} | READY {sum(p['state'] == 'READY' for p in report['profiles'])}",
        "STATE: READY=cached checks ok | UNVERIFIED=no cached ask | UNKNOWN=stale/missing cache | EXHAUSTED=0% left",
        "NEXT: ok=ready | facts->`peerhub observation refresh` | mapping->`peerhub profile show PROFILE` | delivery->`peerhub explain ask-basics`",
        "      health->`peerhub diag health --stream STREAM` | refusal->`peerhub diag quota` | consent=inspect execution policy | wait=until reset",
        "PROFILE POOLS STATE LAST NEXT",
    ]
    aliases = {ref: str(n) for n, ref in enumerate(report["pools"], 1)}
    for p in report["profiles"][:READINESS_ROWS]:
        last = p["last"]
        age = "?" if last["age"] is None else human_duration(last["age"])
        action = {"ask_uncertain": "health", "ask_refusal": "refusal", "ask_delivery_failed": "consent",
                  "wait_reset": "wait", "inspect_facts": "facts", "inspect_mapping": "mapping",
                  "verify_delivery": "delivery"}.get(p["next"]["code"], "facts") if p["next"] else "ok"
        if action == "health":
            argv = p["next"]["argv"]
            if "--stream" in argv:
                action += f" stream={clean_text(argv[argv.index('--stream') + 1])}"
        label = last["error_class"] if last["error_class"] != "UNKNOWN" else last["outcome"]
        outcome = "-" if last["age"] is None and "evidence" not in last else f"{label}@{age}"
        lines.append(f"{p['id']} {','.join(aliases[r] for r in p['pools']) or '?'} {p['state']} {outcome} {action}")
    if len(report["profiles"]) > READINESS_ROWS:
        lines.append(f"+{len(report['profiles']) - READINESS_ROWS} profiles, see --json")
    for ref, pool in report["pools"].items():
        own = pool.get("own_remaining", pool["remaining"])
        rem = "?" if own is None else format_left_percent(own)
        reset = "?" if pool["reset_in"] is None else human_duration(pool["reset_in"])
        age = "?" if pool["age"] is None else human_duration(pool["age"])
        limit = (f" effective={format_left_percent(pool['remaining'])} limited_by={aliases[pool['limited_by']]}"
                 if pool.get("limited_by") in aliases else "")
        last_rem = f" last_REM={format_left_percent(pool['last_remaining'])}" if "last_remaining" in pool else ""
        lines.append(f"{aliases[ref]}={ref} REM={rem} reset={reset} age={age} {pool['state']}{limit}{last_rem}")
    if report["error"]:
        lines.append(report["error"])
    return "\n".join(lines)
