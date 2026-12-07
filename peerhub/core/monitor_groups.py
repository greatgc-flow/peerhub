"""Monitor vocabulary shared with or without extensions: parser group choices and the lead context mark."""
from __future__ import annotations

LEAD_CONTEXT_MARK_PCT = 80  # a lead session at this share of its model's maximum input is marked `!` and, when alive, first

GROUP_DESCRIPTIONS = {
    "overview": "Snapshot status and alerts",
    "activity": "Running and recent asks",
    "peers": "Peer profiles, quota, and session summaries",
    "execution": "Delivery certainty and outstanding work",
    "sessions": "Retained sessions and their bindings",
    "usage": "Recorded token usage and costs",
    "context": "Session context estimates",
    "capacity": "Quota pools and account status",
    "runtime": "Runtime profiles and launch evidence",
    "coverage": "Evidence coverage and sampling",
    "store": "Store identity and read status",
    "system": "PeerHub version and local RAM, CPU, and disk",
    "all": "Include every group",
}
GROUP_IDS: tuple[str, ...] = tuple(group for group in GROUP_DESCRIPTIONS if group != "all")
DEFAULT_GROUPS: tuple[str, ...] = ("overview", "activity", "peers", "execution", "sessions", "usage", "context", "capacity", "coverage", "system")
