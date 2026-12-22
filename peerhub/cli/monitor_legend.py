"""Labels and legends for the human monitor views."""
from __future__ import annotations

from peerhub.core.quota_policy import LOW_QUOTA_FRACTION, PLAN_REST_PACE_PT, PLAN_SPEND_PACE_PT
from peerhub.core.monitor_groups import LEAD_CONTEXT_MARK_PCT

POOLS_HEADING = "POOLS"
LEAD_COUNT_LEGEND = "Title: +N? = N unregistered leads | +? = incomplete lead coverage"
QUOTA_NA = "n/a"
NO_VALUE_STATES = frozenset({QUOTA_NA, "?", "reset"})  # pool states whose LEFT cell shows no value
RESET_PENDING_NOTE = "reset · refresh pending"
CONTEXT_ESTIMATE_LABEL = "est"
SUPERSEDED_MARK = "(superseded)"
POOL_MARGIN_COLUMN = "MARGIN"
POOL_MARGIN_LEGEND = f"{POOL_MARGIN_COLUMN}=EXH-RESET, - = early"
POOL_LEGEND = (
    "PACE(pp)=EVN-LEFT, 0=even burn (|), "
    f"<=-{PLAN_SPEND_PACE_PT:g} spend, >+{PLAN_REST_PACE_PT:g} rest!\n"
    f"EXH/RESET ! = early | {POOL_MARGIN_LEGEND}\n"
    "? = too little data | EVN=even-burn left"
)

POOL_STATE_LEGEND = (
    f"ok enough | low >0-{LOW_QUOTA_FRACTION:.0%} | fast >{LOW_QUOTA_FRACTION:.0%} + threat (2+ samples)"
    " | out 0% | blocked parent pool out | aged stale | reset passed | n/a plan no longer reports it (diag quota may keep an older value)"
    " | ? unknown"
)

_TOKENS_LEGEND = (
    "TOKENS: per-profile window | in/out and wr = input/output and cache write totals"
    " | cache read = share of prompt tokens read from cache | hit = asks with cache reads / all asks"
    " | uses = asks per fresh session | fresh-in = median fresh prompt tokens"
)

_MONITOR_LEGEND = (
    POOL_STATE_LEGEND,
    "TIME: the header time is the snapshot time (when the store was read), not the time quota was measured",
    "SYSTEM: CPU and GPU utilization | RAM free/total | GPU memory used/total | RUN total and by provider"
    " | expanded DISK shows free/total on the store volume",
    "LEADS: label | state (?busy = alive not confirmed, - = no session) | age of the last activity"
    f" | ctx = context of the model's maximum input (! {LEAD_CONTEXT_MARK_PCT}% or more; "
    "106k = token count in thousands when window size is unknown; ? no estimate) | running asks | model | title"
    " | cache r/w and out = latest measured turn tokens | start = first measured turn input + output",
)

_CONTEXT_LEGEND = (
    "CTX est: estimated context of a cc session at the end of its last ask (percent of the model's maximum input, with"
    " its age); not a live measurement"
)


def monitor_legend(*, usage: bool) -> tuple[str, ...]:
    tokens = (_TOKENS_LEGEND,) if usage else ()
    return (*_MONITOR_LEGEND, *tokens, _CONTEXT_LEGEND)


MONITOR_LEGEND = monitor_legend(usage=True)


# The top-to-bottom order below the title (#430). Compact ends with TOKENS.
# Detail section keys are monitor group IDs.
FRAME_SECTIONS = {
    "alerts": "ALERTS",
    "system": "SYSTEM",
    "decide": "DECIDE",
    "pools": POOLS_HEADING,
    "running": "RUNNING",
    "actors": "SESSIONS",
    "recent": "RECENT",
    "leads": "LEADS",
    "tokens": "TOKENS",
    "capacity": "QUOTA",
    "peers": "PEERS",
    "execution": "EXECUTION",
    "sessions": "SESSIONS",
    "usage": "USAGE",
    "context": "CONTEXT",
}
_FRAME_SECTION_KEYS = tuple(key for key in FRAME_SECTIONS if key != "alerts")
FRAME_SECTION_ORDER = _FRAME_SECTION_KEYS[:_FRAME_SECTION_KEYS.index("tokens") + 1]
FRAME_SECTION_HEADS = {key: FRAME_SECTIONS[key] for key in FRAME_SECTION_ORDER}
DASHBOARD_HEADS = tuple(FRAME_SECTION_HEADS.values())
SCOPED_SECTION_ORDER = tuple(key for key in FRAME_SECTION_ORDER if key != "system")
FRAME_HEADS = tuple(FRAME_SECTIONS[key] for key in SCOPED_SECTION_ORDER if key not in {"actors", "tokens"})
FRAME_DETAIL_ORDER = _FRAME_SECTION_KEYS[len(FRAME_SECTION_ORDER):]
