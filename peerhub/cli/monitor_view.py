"""Prepare a schema 2.0 monitor payload for human rendering."""
from __future__ import annotations

import os
from typing import Any

from peerhub.cli.monitor_compact import (
    COMPACT_MAX_BYTES,
    COMPACT_MAX_LINES,
    COMPACT_WIDTH,
    FrameFacts,
    build_frame,
    fit_compact,
    frame_line_ladder,
)
from peerhub.cli.monitor_expanded import detail_sections, fit_details
from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS, as_dict, cell_width
from peerhub.cli.monitor_links import (
    GUIDE_TEXT,
    file_link_url,
    guide_link_url,
    guide_text_url,
    monitor_links_enabled,
    osc_link,
)
from peerhub.cli.monitor_quota_view import display_retired_windows, with_retained_quota


def render_frame(payload: dict[str, Any], *, view: str, color: bool, unicode: bool,
                 width: int, height: int | None, expand: bool, keep: str | None,
                 section_details: bool = True) -> list[str]:
    """Build and fit the human frame using the requested detail level."""
    # Keep the terminal's autowrap column free. Only the compact header and activity have a width cap.
    pool_width = max(0 if expand else 1, width - 1)
    target = pool_width if expand else min(COMPACT_WIDTH - 1, pool_width)
    if not target or (height is not None and height <= FRAME_TRAILING_ROWS):
        return []
    facts = FrameFacts.read(payload)
    details = detail_sections(payload, facts) if expand else None
    frame = build_frame(payload, facts, view=view, color=color, unicode=unicode, width=target,
                        height=height, keep=keep, expand=expand, pool_width=pool_width,
                        detail_groups=details.selected if details else (),
                        quota_refresh_peers=details.quota_refresh_peers if details else ())
    if details:
        frame.pools_total = 0  # the expanded hidden-row hint counts the trim
    ladder = frame_line_ladder(frame, target, unicode, keep, pool_width=pool_width)
    if details:
        return fit_details(frame, ladder, payload, facts, details, view=view, color=color, unicode=unicode,
                           target=target, height=height, keep=keep, expand=section_details)
    return fit_compact(ladder, frame.verdict, width=target, height=height, unicode=unicode)


def render_grouped_frame(payload: dict[str, Any], *, view: str = "rich", color: bool = False,
                         unicode: bool = True, width: int = 100, height: int | None = None,
                         expand: bool = False, text_encoding: str | None = None,
                         links: bool = False, tty: bool = False) -> str:
    """Prepare and render a monitor snapshot at the requested detail level.

    `text_encoding` is the output's encoding: without `unicode`, text cells keep what it can encode (A5).
    `links` indicates a VT terminal for the rich view. The link opt-out applies to both views.
    The plain Guide trailer uses a spare line when the header has no Guide link."""
    enabled = view == "rich" and links and monitor_links_enabled(os.environ)
    guide_url = guide_link_url(os.environ) if enabled else None
    store = as_dict(payload.get("store_selection"))
    payload = {**with_retained_quota(display_retired_windows(payload)),
               "_guide_url": guide_url,
               "_state_doc_url": guide_text_url({}) if enabled else None,
               "_db_url": file_link_url(store.get("path")) if enabled else None,
               "_profile_urls": payload.get("_profile_urls") if enabled else None,
               "_file_links": enabled and os.environ.get("PEERHUB_MONITOR_TEXT", "").strip().lower() != "off"}
    lines = render_frame(payload, view=view, color=color, unicode=unicode, width=width, height=height,
                         expand=expand, keep=text_encoding)
    screen = "\n".join(lines) + "\n" if lines else ""
    columns = max(0, width - 1) if expand else max(1, min(COMPACT_WIDTH, width) - 1)
    guide_rendered = guide_url is not None and osc_link(guide_url, GUIDE_TEXT) in screen
    if screen and not guide_rendered:
        guide = f"{GUIDE_TEXT}: {guide_text_url(os.environ)}"
        line_count = screen.count("\n")
        room = height is None or line_count < height - FRAME_TRAILING_ROWS
        if not expand:
            room = (room and line_count < COMPACT_MAX_LINES
                    and len((screen + guide).encode("utf-8")) < COMPACT_MAX_BYTES)
        if room and cell_width(guide) <= columns:
            return screen + guide + "\n"
    return screen
