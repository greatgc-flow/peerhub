"""Render the monitor's grouped detail rows and labels."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, TypeVar, cast

from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_alert_view import alert_label, alert_rows
from peerhub.cli.monitor_layout import (
    as_dict,
    compact_age,
    pack_fields,
    dict_items,
    format_count,
    format_bytes,
    omitted_rows,
    peer_label,
    visible_fields,
    view_separator,
    wrap_text,
)
from peerhub.cli.monitor_legend import CONTEXT_ESTIMATE_LABEL, FRAME_DETAIL_ORDER, FRAME_SECTIONS
from peerhub.cli.monitor_leads_view import context_cell
from peerhub.cli.quota_format import format_left_percent
from peerhub.core.monitor_groups import GROUP_IDS
from peerhub.extensions.monitor_sessions import context_estimate_age


def _sample_note(gid: str, data: dict[str, Any]) -> str:
    """`sample N/M` for a section that read a capped sample (M = the total, when the read model counted it)."""
    if gid not in {"execution", "sessions", "usage", "context"} or not data.get("truncated"):
        return ""
    read = finite_number(data.get("sample_size"))
    if read is None:
        read = next((len(cast(list[object], value)) for value in data.values() if isinstance(value, list)), None)
    total = finite_number(data.get("sample_total"))
    return f"sample {format_count(read)}" + (f"/{format_count(total)}" if total is not None and total >= (read or 0) else "")


def group_label(gid: str, group: dict[str, Any], status: str) -> str:
    if gid == "alerts":
        return alert_label(as_dict(group.get("data")))
    head = FRAME_SECTIONS[gid] if gid in FRAME_DETAIL_ORDER else gid.upper()
    label = f"{head} [{status}]"
    note = _sample_note(gid, as_dict(group.get("data")))
    label += f" | {note}" if note else ""
    return label if gid in GROUP_IDS else label + " [unrecognized group]"


def _input_excludes_cache(item: dict[str, Any]) -> bool:
    """agy reports input without its cached part (#502); other peers include it."""
    return (item.get("provider") or item.get("runtime_kind") or item.get("peer_id")) == "ag"


def _prompt_input(inputs: float | None, cached: float | None, excludes_cache: bool) -> float | None:
    return inputs + cached if excludes_cache and inputs is not None and cached is not None and cached >= 0 else inputs


T = TypeVar("T")


def top_three(ranked: list[T], peer: Callable[[T], str], equal: Callable[[T, T], bool]) -> list[T]:
    """The first three of an already ranked list; among equal ranks, a peer not yet picked goes first."""
    pool, picked = list(ranked), list[T]()
    while pool and len(picked) < 3:
        ties = [item for item in pool if equal(item, pool[0])]
        seen = {peer(item) for item in picked}
        choice = next((item for item in ties if peer(item) not in seen), ties[0])
        picked.append(choice)
        pool.remove(choice)
    return picked


def _token_values(telemetry: dict[str, Any]) -> tuple[object, float | None, float | None, float | None]:
    normalized, reported = as_dict(telemetry.get("normalized")), as_dict(telemetry.get("reported"))
    tokens = normalized.get("provider_total_tokens", reported.get("total_tokens"))
    inputs = finite_number(normalized.get("provider_input_tokens", reported.get("input_tokens")))
    outputs = finite_number(normalized.get("output_tokens", reported.get("output_tokens")))
    # cx and ag report cached_input_tokens, cc cache_read_input_tokens.
    cache_read = next((value for key in ("cached_input_tokens", "cache_read_input_tokens")
                       if (value := normalized.get(key, reported.get(key))) is not None), None)
    return tokens, inputs, outputs, finite_number(cache_read)


def _usage_values(telemetry: dict[str, Any], excludes_cache: bool) -> tuple[float | None, float | None, float | None]:
    total, reported_inputs, outputs, cached = _token_values(telemetry)
    tokens = finite_number(total)
    if tokens is None and reported_inputs is not None and outputs is not None and reported_inputs >= 0 and outputs >= 0:
        tokens = reported_inputs + outputs
    inputs = _prompt_input(reported_inputs, cached, excludes_cache)
    if inputs is None or inputs <= 0 or cached is None or not 0 <= cached <= inputs:
        inputs = cached = None
    return tokens if tokens is not None and tokens >= 0 else None, inputs, cached


def _session_usage(item: dict[str, Any], receipt: object
                   ) -> tuple[float | None, float | None, float | None, bool]:
    """A session's tokens, input and cached input, and whether the token count covers all of it.

    `session_total` is the sum of a per-ask peer's asks; without it the latest receipt is the session's total.
    """
    if "session_total" not in item:
        tokens, inputs, cached = _usage_values(as_dict(receipt), _input_excludes_cache(item))
        return tokens, inputs, cached, tokens is not None
    total = as_dict(item.get("session_total"))
    return (finite_number(total.get("tokens")), finite_number(total.get("input_tokens")),
            finite_number(total.get("cached_input_tokens")), total.get("complete") is True)


def _token_text(tokens: object, complete: bool) -> str:
    """A token count; `>=` marks a partial sum, which is a lower bound."""
    text = format_count(tokens)
    return text if complete or tokens is None else f">={text}"


def _estimated_context(context: dict[str, Any], now: float | None, *, meter: bool = False,
                       unicode: bool = True) -> str | None:
    percent = finite_number(context.get("percent"))
    if context.get("state") != "ESTIMATED" or percent is None or not 0 <= percent <= 100:
        return None
    occupancy = context_cell(percent, None, unicode, meter=True) if meter else f"{int(percent)}%"
    age = context_estimate_age(finite_number(context.get("observed_at")), now)
    freshness = "age ?" if age is None else f"{compact_age(age)} ago"
    return f"{occupancy} {CONTEXT_ESTIMATE_LABEL}, {freshness}"


def _session_context(context: dict[str, Any], now: float | None, unicode: bool) -> str:
    if context.get("state") == "MEASURED":
        cell = context_cell(finite_number(context.get("percent")), context.get("last_input_tokens"), unicode, meter=True)
        return f"{cell} (catalog)" if context.get("window_source") == "catalog" else cell
    return _estimated_context(context, now, meter=True, unicode=unicode) or "ctx ?"


def billing_summary(peer: dict[str, Any]) -> str | None:
    billing = as_dict(peer.get("billing"))
    if not billing:
        return None
    facts = dict_items(billing.get("observations"))
    usage = next((fact for fact in facts if fact.get("kind") == "billing_usage"), None)
    if usage is not None and usage.get("status") == "unreconciled":
        return "billing unreconciled"
    if billing.get("status") == "ERROR":
        return "billing read error"
    return "billing evidence" if facts else None


@dataclass(frozen=True)
class SectionStyle:
    width: int
    unicode: bool
    elapsed_seconds: float
    read_at: float | None
    expand: bool
    color: bool
    bounded: bool
    keep: str | None
    rich: bool
    guide_url: str | None
    profile_urls: Mapping[str, Any] | None
    adaptive: bool = False

    @property
    def sep(self) -> str:
        return view_separator(self.unicode)

    @property
    def bar(self) -> str:
        return view_separator(self.unicode, self.rich)

    @property
    def now(self) -> float | None:
        return None if self.read_at is None else self.read_at + self.elapsed_seconds


def _field_table(fields: list[list[str]], names: Sequence[str], sep: str, width: int, *, keep: int) -> list[str]:
    shown = visible_fields(fields, sep, width, keep)
    rows = [sep.join(field for field in row[:shown] if field) for row in fields]
    omitted = [name for i, name in enumerate(names) if i >= shown and any(row[i] for row in fields)]
    return rows + omitted_rows(omitted, width)


def _peers_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    width, sep = style.width, style.sep
    bar, now = style.bar, style.now
    bounded, rich = style.bounded, style.rich
    read_at, elapsed_seconds = style.read_at, style.elapsed_seconds
    rows: list[str] = []
    session_sample_truncated = data.get("session_sample_truncated", data.get("truncated"))
    peer_items = [
        item for item in dict_items(data.get("peers"))
        if item.get("provider_kind", True) is not None or item.get("session") is not None or session_sample_truncated
    ]
    narrow = width < 48
    narrow_peers: list[list[str]] = []
    if not peer_items:
        rows.append("No peer evidence")
    for item in peer_items:
        pid = clean_text(item.get("peer_id") or "?")
        has_provider = item.get("provider_kind", True) is not None
        quota, profile, session, context = (as_dict(item.get(key)) for key in ("quota", "profile", "session", "context"))

        unknown = "unk" if narrow else "unknown"
        quota_text = billing_summary(item)
        if quota_text is None:
            q_state = clean_text(quota.get("state") or "").upper()
            pool = clean_text(quota.get("pool_ref") or "").rsplit(":", 1)[-1]
            left = finite_number(quota.get("remaining_fraction"))
            if left is None and (percent := finite_number(quota.get("percent"))) is not None:
                left = percent / 100
            if pool == "not_reported":
                quota_text = "? not reported" if narrow else "? (not reported)"
            elif q_state == "INCOMPLETE" or pool == "incomplete":
                quota_text = "incomplete"
            elif q_state == "STALE":
                quota_text = "STALE"
            elif q_state != "MEASURED" or left is None or not 0 <= left <= 1:
                quota_text = unknown
            else:
                if clean_text(quota.get("scope") or "") in {"unmapped", "account-wide"}:
                    pool = f"{pool} unmapped".lstrip()
                quota_text = format_left_percent(left) + (f" ({pool})" if pool else "")
                age = finite_number(quota.get("age_seconds"))
                if not narrow and age is not None and (age := age + elapsed_seconds) >= 60:
                    quota_text += f" ({int(age // 60)}m ago)"
            quota_text = ("quota " if narrow else "quota: ") + quota_text

        if isinstance(item.get("profile"), Mapping):
            name = clean_text(profile.get("name") or "")
            if not name:
                name = clean_text(profile.get("profile") or "unknown")
                if model := clean_text(profile.get("model") or ""):
                    name += f"/{model}"
            layer = clean_text(profile.get("source") or profile.get("config_layer") or "unknown")
            layer = ({"workspace": "ws", "global": "glob", "packaged": "pkg default"}.get(layer, layer[:4])
                     if narrow else "packaged default" if layer == "packaged" else layer)
            profile_text = f"{name} [{layer}]"
        else:
            profile_text = "unk [unk]" if narrow else "unknown [unknown]"

        session_text = unknown
        if item.get("session") is None:
            session_text = "sample truncated" if session_sample_truncated else "none"
        elif isinstance(item.get("session"), Mapping):
            mode = clean_text(session.get("execution_mode") or session.get("mode") or "").lower()
            mode = {"reuse": "reused", "reused": "reused", "fresh": "fresh"}.get(mode, "unknown")
            generation = session.get("generation")
            if generation is not None or mode != "unknown":
                gen = format_count(generation) if generation is not None else "unknown"
                session_text = f"{mode} gen {gen}"

        context_text = _estimated_context(context, now)
        percent = finite_number(context.get("percent"))
        if clean_text(context.get("state") or "").upper() == "MEASURED" and percent is not None:
            tokens = context.get("tokens") or context.get("occupancy_tokens")
            count = (f"{int(tokens) // 1000}k" if isinstance(tokens, (int, float)) and tokens >= 1000
                     else clean_text(tokens) if tokens is not None else "")
            context_text = f"{count} ({percent:.0f}%)" if count else f"{percent:.0f}%"

        if narrow:
            heading, profile = (f"{pid}: {quota_text}", profile_text) if has_provider else (pid, "")
            narrow_peers.append([heading, profile, session_text, f"ctx: {context_text}" if context_text else ""])
        else:
            if has_provider:
                rows.append(f"{pid:<3} {quota_text} -> {profile_text}")
            prefix = f"{pid} " if bounded or not has_provider else "    "
            rows.append(f"{prefix}-> latest session: {session_text}{' -> context: ' + context_text if context_text else ''}")

    rows.extend(_field_table(narrow_peers, ("peer", "profile", "session", "ctx"), bar, width - 2, keep=1))

    if bounded:
        rows = [row for row in rows if "-> latest session:" not in row] + [
            row for row in rows if "-> latest session:" in row]
    if data.get("peer_sample_truncated"):  # #394: a capped list says so
        total = finite_number(data.get("peers_total"))
        rows.append(f"showing {len(peer_items)} of {format_count(total)} peers" if total is not None
                    else f"showing {len(peer_items)} peers; more are not shown")
    revision = clean_text(data["defaults_revision"]) if data.get("defaults_revision") else "unknown"
    observed = "date unknown"
    if data.get("observed_at"):
        stamp = clean_text(data["observed_at"])
        age = "age unknown"
        if read_at is not None:
            try:
                days = (datetime.fromtimestamp(read_at, timezone.utc).date() - date.fromisoformat(stamp)).days
                age = "future" if days < 0 else f"{days}d ago"
            except (ValueError, OSError, OverflowError):
                pass
        observed = f"{stamp}, {age}"
    facts = [f"Model facts: profile defaults rev {revision} ({observed}){sep}"
             f"sources: codex debug models{bar}agy models{bar}claude: known ids"]
    if isinstance(raw_report := data.get("facts_report"), dict):
        report = cast(dict[str, Any], raw_report)
        status = clean_text(report.get("status") or "")
        fact = f"Facts: {status or 'unknown'}"
        checked = str(report.get("checked_at") or "")
        if status == "needs_recheck":
            pools = report.get("unknown_pools")
            reasons = report.get("reasons")
            if isinstance(reasons, list) and reasons:
                labels = [str(reason) for reason in cast(list[object], reasons)]
                if isinstance(pools, list) and pools:
                    unknown = ", ".join(map(str, cast(list[object], pools)))
                    labels = [f"{reason}: {unknown}" if reason == "ag: unknown_pool" else reason for reason in labels]
                fact += f" ({', '.join(labels)})"
            fact += " - refresh-model-profiles"
            checked = clean_text(checked[:10])
        if status in {"ok", "needs_recheck"} and checked:
            fact += f" (version check {checked[:10]})"
        facts.append(fact)
    for fact in facts:  # wrapped, never cut: the source list is the fact (#877 e319)
        rows.extend(wrap_text(fact, max(1, width if rich else width - 1)))
    return rows


def _execution_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    width, sep = style.width, style.sep
    scopes = dict_items(data.get("scopes"))
    if not scopes:
        return ["No delivery evidence"]
    totals = {key: 0 for key in ("not_started", "may_have_started", "started", "terminal")}
    latency_ns = latency_count = 0
    for scope in scopes:
        for key in totals:
            totals[key] += int(finite_number(as_dict(scope.get("certainty")).get(key)) or 0)
        latency = as_dict(scope.get("latency_30d"))
        latency_ns += int(finite_number(latency.get("sum_ns")) or 0)
        latency_count += int(finite_number(latency.get("count")) or 0)
    sampled = bool(data.get("truncated"))  # #394: the counts of a sample are not the store's totals
    scope = f"{sum(totals.values())} deliveries across {len(scopes)} scopes" + (", sample only" if sampled else "")
    counts = ", ".join(f"{key.replace('_', ' ')} {format_count(value)}" for key, value in totals.items())
    rows = wrap_text(f"Delivery certainty ({scope}): {counts}", max(1, width - 1))
    if sampled and data.get("_running_asks") is not None:  # the leases, which the sample does not decide
        rows.append(f"Running asks now: {format_count(data['_running_asks'])} (leases, not sampled)")
    avg = latency_ns / latency_count / 1_000_000_000 if latency_count else None
    rows.append(f"Measured delivery latency: {avg:.2f}s avg{sep}{latency_count} samples" if avg is not None
                else "Measured delivery latency: unknown")
    return rows


def _sessions_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    width, unicode, sep = style.width, style.unicode, style.sep
    now, expand, bounded = style.now, style.expand, style.bounded
    rows: list[str] = []
    sessions = dict_items(data.get("items"))
    if not sessions:
        return [f"Retained sessions: {format_count(data.get('sample_size', 0))}"]
    if style.adaptive:
        shown_sessions = sorted(sessions, key=lambda item: (peer_label(item), str(item.get("handle") or "")))
    elif expand:  # a summary per peer, then the three most-used sessions; the full list stays in --json
        for peer in sorted({peer_label(item) for item in sessions}):
            mine = [item for item in sessions if peer_label(item) == peer]
            resumed = sum((finite_number(item.get("generation")) or 0) > 1 for item in mine)
            rows.append(f"{peer}: {len(mine)} sampled{sep}{resumed} resumed (gen > 1)")
        shown_sessions = top_three(
            sorted(sessions, key=lambda item: (-(finite_number(item.get("uses")) or 0), clean_text(item.get("handle") or ""))),
            peer_label, lambda a, b: (finite_number(a.get("uses")) or 0) == (finite_number(b.get("uses")) or 0))
    else:
        shown_sessions = sessions[:2]
    field_rows: list[list[str]] = []
    for session in shown_sessions:
        binding = as_dict(session.get("configured_binding"))
        profile = clean_text(binding.get("profile") or "profile unknown")
        model = clean_text(binding.get("model") or "model unknown")
        effort = clean_text(binding.get("effort") or "effort unknown")
        resume = "resumable" if session.get("resumable") else "not resumable"
        handle = clean_text(session.get("handle") or "") if expand else ""
        uses = f"turns {format_count(session.get('uses'))}" if expand else ""
        context = as_dict(as_dict(session.get("telemetry")).get("context"))
        context_text = _session_context(context, now, unicode) if expand else ""
        fields = [f"{peer_label(session)} {clean_text(session.get('state') or 'UNKNOWN')}", handle,
                  context_text, f"gen {format_count(session.get('generation'))}",
                  uses, f"{profile} / {model} ({effort})", resume]
        if bounded and expand:
            tokens, inputs, cached, complete = _session_usage(session, as_dict(session.get("telemetry")).get("usage"))
            usage_text = f"tok {_token_text(tokens, complete)}"
            if inputs is not None and cached is not None:
                usage_text += f"{sep}cache {cached / inputs * 100:.0f}%"
            fields.insert(2, usage_text)
        field_rows.append(fields)
    if style.adaptive:
        return [sep.join(field for field in fields if field) for fields in field_rows]
    names = ["peer", "handle", "ctx", "gen", "turns", "profile", "resumable"]
    if bounded and expand:
        names.insert(2, "usage")
    rows.extend(_field_table(field_rows, names, sep, width - 2, keep=2))
    cap, tail = (3, "in --json") if expand else (2, "not shown")
    if len(sessions) > cap:
        rows.append(f"+{len(sessions) - cap} sessions {tail}")
    return rows


def _usage_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    width, sep, expand = style.width, style.sep, style.expand
    bounded = style.bounded
    rows: list[str] = []
    sessions = dict_items(data.get("sessions"))
    if sessions and (bounded or expand):
        for peer in sorted({peer_label(item) for item in sessions}):
            values = [_session_usage(item, item.get("telemetry")) for item in sessions if peer_label(item) == peer]
            measured = [tokens for tokens, _, _, _ in values if tokens is not None]
            whole = sum(complete for _, _, _, complete in values)  # a partial sum counts, its session is "without"
            inputs = sum(inputs or 0 for _, inputs, _, _ in values)
            cached = sum(cached or 0 for _, _, cached, _ in values)
            cache_part = f"{sep}cache {cached / inputs * 100:.0f}%" if inputs > 0 else ""
            total = sum(measured) if measured else None
            fields = [f"{peer} provider-reported tokens: {_token_text(total, whole == len(values))}",
                      f"sessions {whole} with/{len(values) - whole} without usage",
                      *([cache_part.removeprefix(sep)] if cache_part else [])]
            rows.extend(pack_fields(fields, max(1, width - 1), sep))  # whole fields, never cut at 60 columns
        if expand:  # the three heaviest sessions by provider input
            heavy = sorted(((_session_usage(item, item.get("telemetry")), item) for item in sessions),
                           key=lambda pair: (-(pair[0][1] or 0), clean_text(pair[1].get("handle") or "")))
            for (_, inputs, cached, complete), item in top_three(heavy, lambda pair: peer_label(pair[1]),
                                                                 lambda a, b: (a[0][1] or 0) == (b[0][1] or 0)):
                if inputs:
                    share = f"{sep}cache {(cached or 0) / inputs * 100:.0f}%" if cached is not None else ""
                    rows.extend(pack_fields([f"heaviest {peer_label(item)} {clean_text(item.get('handle') or '?')}:"
                                             f" input {_token_text(inputs, complete)}",
                                             *([share.removeprefix(sep)] if share else [])],
                                            max(1, width - 1), sep))
    elif sessions:  # compact, unbounded: the first two sessions
        for session in sessions[:2]:
            tokens, in_tok, out_tok, cached_tok = _token_values(as_dict(session.get("telemetry")))
            if tokens is None and in_tok is not None and out_tok is not None and in_tok >= 0 and out_tok >= 0:
                tokens = int(in_tok + out_tok)
            in_tok = _prompt_input(in_tok, cached_tok, _input_excludes_cache(session))
            complete = True
            if "session_total" in session:
                tokens, in_tok, cached_tok, complete = _session_usage(session, None)
            cache_part = ""
            if cached_tok is not None and in_tok is not None and in_tok > 0 and 0 <= cached_tok <= in_tok:
                cache_part = f"{sep}cache {cached_tok / in_tok * 100:.0f}%"
            rows.append(f"{peer_label(session)} provider-reported tokens: {_token_text(tokens, complete)}{cache_part}")
        if len(sessions) > 2:
            rows.append(f"+{len(sessions) - 2} sessions not shown")
    else:
        rows.append("Provider-reported usage: unknown")
    coverage = dict_items(data.get("coverage_by_scope"))
    complete = sum(1 for item in coverage if item.get("complete") is True)
    if coverage:
        rows.append(f"Telemetry coverage: {complete}/{len(coverage)} sampled peer/stream scopes complete")
    return rows


def _context_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    width, unicode, sep = style.width, style.unicode, style.sep
    now, expand = style.now, style.expand
    rows: list[str] = []
    sessions = dict_items(data.get("sessions"))
    if sessions:
        for session in sessions if expand else sessions[:2]:
            context = as_dict(session.get("context"))
            percent = finite_number(context.get("percent"))
            state = clean_text(context.get("state") or "UNKNOWN").upper()
            if estimate := _estimated_context(context, now, meter=True, unicode=unicode):
                rows.append(f"{peer_label(session)} {estimate}{sep}"
                            f"{format_count(context.get('occupancy_tokens'))} of {format_count(context.get('window_tokens'))} tokens")
            elif state == "MEASURED" and context.get("last_input_tokens") is not None:
                age = context_estimate_age(finite_number(context.get("observed_at")), now)
                sample = f", {compact_age(age)} ago" if age is not None else ""
                size, basis = context.get("window_tokens"), context.get("window_source")
                limit = f"{format_count(size)} token {basis} window" if size is not None else "window unknown"
                rows.append(f"{peer_label(session)} {format_count(context.get('last_input_tokens'))} last-call input tokens"
                            f"{sample}{sep}{limit}")
            elif percent is not None and 0 <= percent <= 100 and state != "ESTIMATED":
                rows.append(f"{peer_label(session)} {context_cell(percent, None, unicode, meter=True)}{sep}{state}")
            else:
                rows.append(f"{peer_label(session)} UNKNOWN{sep}{clean_text(context.get('reason') or 'context occupancy unreported')}")
            ref = session.get("_efficiency_ref")
            if expand and isinstance(ref, str) and len(ref) + len("inspect ") <= width:
                selector = f"inspect {ref}"
                if len(rows[-1]) + len(sep) + len(selector) <= width:
                    rows[-1] += f"{sep}{selector}"
                else:
                    rows.append(selector)
        if not expand and len(sessions) > 2:
            rows.append(f"+{len(sessions) - 2} sessions not shown")
    else:
        rows.append("Runtime context occupancy: unknown")
    return rows


def _runtime_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    sep, expand = style.sep, style.expand
    rows: list[str] = []
    sessions = dict_items(data.get("sessions"))
    if not sessions:
        return ["Runtime profile provenance: no sessions"]
    for session in sessions if expand else sessions[:2]:
        binding = as_dict(session.get("configured_binding"))
        current = as_dict(session.get("current_profile"))
        fields = as_dict(current.get("fields"))
        if fields:
            now_used: list[str] = []
            for key in ("model", "effort"):
                field = as_dict(fields.get(key))
                now_used.append(f"{key} {clean_text(field.get('value') or 'cli default')} "
                                f"({clean_text(field.get('source') or 'unknown')})")
            config = "current " + sep.join(now_used)
        else:
            config = f"current unknown: {clean_text(current.get('reason') or 'not reported')}"
        rows.append(f"{peer_label(session)} profile {clean_text(binding.get('profile') or 'unknown')}{sep}{config}")
    if not expand and len(sessions) > 2:
        rows.append(f"+{len(sessions) - 2} runtime sessions not shown")
    return rows


def _store_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    return [f"Schema {format_count(data.get('schema_version'))}{style.sep}database {format_bytes(data.get('database_size_bytes'))}"]


def _alerts_rows(data: dict[str, Any], style: SectionStyle) -> list[str]:
    return alert_rows(data, style.unicode, style.keep, style.bar)


_SECTION_ROWS: dict[str, Callable[[dict[str, Any], SectionStyle], list[str]]] = {
    "peers": _peers_rows,
    "execution": _execution_rows,
    "sessions": _sessions_rows,
    "usage": _usage_rows,
    "context": _context_rows,
    "runtime": _runtime_rows,
    "store": _store_rows,
    "alerts": _alerts_rows,
}


def group_lines(group_id: str, group: dict[str, Any], *, width: int, unicode: bool,
                elapsed_seconds: float = 0.0, read_at: float | None = None,
                expand: bool = False, color: bool = False, bounded: bool = False,
                keep: str | None = None, rich: bool = False, guide_url: str | None = None,
                profile_urls: Mapping[str, Any] | None = None, adaptive: bool = False) -> tuple[list[str], int]:
    """Render a detail section, with the reserved table prefix length."""
    data = as_dict(group.get("data"))
    if group.get("data") is None:
        return ["data unavailable"], 0
    style = SectionStyle(width, unicode, elapsed_seconds, read_at, expand, color, bounded, keep, rich, guide_url,
                         profile_urls, adaptive)
    builder = _SECTION_ROWS.get(group_id)
    rows = builder(data, style) if builder else _fallback_rows(data)
    return [row for row in rows if not row.startswith("Coverage:")] or ["No data"], 0


def _fallback_rows(data: dict[str, Any], prefix: str = "", depth: int = 0) -> list[str]:
    if depth >= 2:
        return []
    rows: list[str] = []
    for key, value in list(data.items())[:4]:
        label = f"{prefix}{clean_text(key).replace('_', ' ')}"
        if isinstance(value, Mapping):
            rows.extend(_fallback_rows(as_dict(cast(Mapping[str, Any], value)), f"{label} · ", depth + 1))
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            rows.append(f"{label}: {format_count(len(cast(Sequence[Any], value)))} items")
        elif value is None:
            rows.append(f"{label}: unknown")
        else:
            rows.append(f"{label}: {clean_text(value)}")
    return [row for row in rows if not row.startswith("Coverage:")] or ["No data"]
