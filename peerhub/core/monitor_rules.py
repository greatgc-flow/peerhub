"""Monitor alert thresholds that core text (the offline lessons) must name; the ONE source (CONTRIBUTING rule 13).

Core-only mode loads the lessons without the extensions, so these constants live here and the extensions import them."""
from __future__ import annotations

ALERT_WINDOW_S = 1800  # ONE window: the a1 rule, the a2 overdue rule, the order of ended rows, the text selection, the a8 lookback
SPIKE_CONSECUTIVE = 3  # N: the newest N terminal asks of a family were all reply_complete=false (within ALERT_WINDOW_S)
SPIKE_WINDOW_S = 900  # W: the ratio rule looks at the last 15 minutes
SPIKE_MIN_ASKS = 3  # M: the ratio rule needs at least this many terminal asks in W
SPIKE_RATIO_PCT = 30  # P: and strictly more than this percentage of them reply_complete=false
SPIKE_RULE_TEXT = (f"the newest {SPIKE_CONSECUTIVE} asks of a family within {ALERT_WINDOW_S // 60} minutes, or more than "
                   f"{SPIKE_RATIO_PCT}% of at least {SPIKE_MIN_ASKS} asks in {SPIKE_WINDOW_S // 60} minutes")
