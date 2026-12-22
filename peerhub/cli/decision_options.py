"""Caller-supplied pace ceilings for planning and monitoring."""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from peerhub.core.peer_kinds import QUOTA_CAPABLE_PEERS
from peerhub.core.scalars import finite_number


@dataclass(frozen=True)
class PaceCeiling:
    limits: Mapping[str, float]
    until: float | None

    def limit(self, peer: str, read_at: float) -> float | None:
        if self.until is not None and read_at >= self.until:
            return None
        return self.limits.get(peer.casefold(), self.limits.get(""))


def add_pace_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-pace-pp", action="append", metavar="N|PEER=N",
                        help="Block pools above this pace in percentage points (repeatable)")
    parser.add_argument("--pace-until", metavar="TIME", help="Pace ceiling expires at this ISO 8601 timestamp with offset")


def parse_pace_ceiling(parser: argparse.ArgumentParser, args: argparse.Namespace) -> PaceCeiling | None:
    raw_limits: list[str] | None = getattr(args, "max_pace_pp", None)
    raw_until: str | None = getattr(args, "pace_until", None)
    if not raw_limits:
        if raw_until is not None:
            parser.error("--pace-until requires --max-pace-pp")
        return None
    limits: dict[str, float] = {}
    until: float | None = None
    try:
        for raw in raw_limits:
            peer, sep, value = raw.partition("=")
            key = peer.strip().casefold() if sep else ""
            if key and key not in QUOTA_CAPABLE_PEERS:
                parser.error(f"--max-pace-pp: unknown peer {key!r}; use {', '.join(sorted(QUOTA_CAPABLE_PEERS))}")
            limit = finite_number(float(value if sep else peer))
            if (sep and not key) or key in limits or limit is None:
                raise ValueError
            limits[key] = limit
    except ValueError:
        parser.error("--max-pace-pp requires finite N or PEER=N, once per scope")
    if raw_until is not None:
        try:
            expiry = datetime.fromisoformat(raw_until)
            if expiry.utcoffset() is None:
                raise ValueError
            until = expiry.timestamp()
        except (ValueError, OverflowError, OSError):
            parser.error("--pace-until requires an ISO 8601 timestamp with a timezone")
    return PaceCeiling(limits, until)


