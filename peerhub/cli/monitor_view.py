"""Prepare a schema 2.0 monitor payload for human rendering."""
from __future__ import annotations

import os
from typing import Any

from peerhub.cli.monitor_compact import (
    COMPACT_MAX_BYTES,
    COMPACT_MAX_LINES,
    FrameFacts,
    build_frame,
    frame_bytes,
)
from peerhub.cli.monitor_document import Row, build_document, document_lines, frame_columns
from peerhub.cli.monitor_expanded import detail_sections, fit_with_details
from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS, as_dict, cell_width
from peerhub.cli.monitor_links import (
    GUIDE_TEXT,
    file_link_url,
    guide_link_url,
    guide_text_url,
    monitor_links_enabled,
    osc_link,
)
from peerhub.cli.monitor_format import pool_key
from peerhub.cli.monitor_quota_view import display_retired_windows, with_retained_quota


def render_frame(payload: dict[str, Any], *, view: str, color: bool, unicode: bool,
                 width: int, height: int | None, expand: bool, keep: str | None,
                 section_details: bool = True, adaptive: bool = False,
                 pool_priority: dict[tuple[str, str], int] | None = None) -> list[str]:
    """Build and fit the human frame using the requested detail level."""
    # Keep the terminal's autowrap column free. Only the compact header and activity have a width cap.
    compact = not (expand or adaptive)
    pool_width = max(int(compact), width - 1)
    target = frame_columns(width, compact)
    if not target or (height is not None and height <= FRAME_TRAILING_ROWS):
        return []
    facts = FrameFacts.read(payload)
    rich = view == "rich"
    paint = color and rich and "NO_COLOR" not in os.environ
    if expand and not adaptive and height is None:  # static --expand prints every row of the document (design 08 D3)
        return document_lines(build_document(payload, facts, layout="expand", width=width, rich=rich, paint=paint,
                                             unicode=unicode, keep=keep, section_details=section_details))
    if compact:  # the compact pipe prints the compact document (design 08 D1)
        return document_lines(build_document(payload, facts, layout="compact", width=width, height=height, rich=rich,
                                             paint=paint, unicode=unicode, keep=keep))
    if expand:  # bounded --expand prints the top of the document, cut to the height (design 08 D3)
        return document_lines(build_document(payload, facts, layout="expand", width=width, height=height, rich=rich,
                                             paint=paint, unicode=unicode, keep=keep, section_details=section_details,
                                             bounded=True))
    # The adaptive frame without a key reader admits entries by priority (#799: it moves to the document next).
    details = detail_sections(payload, facts)
    if pool_priority is None:
        pool_priority = _pool_priority(facts)
    frame = build_frame(payload, facts, rich=rich, paint=paint, unicode=unicode, width=target,
                        height=height, keep=keep, expand=False, pool_width=pool_width,
                        quota_refresh_peers=details.quota_refresh_peers, pool_priority=pool_priority)
    return fit_with_details(frame, payload, facts, details, rich=rich, paint=paint, unicode=unicode,
                            target=target, height=height, keep=keep)


def _pool_priority(facts: FrameFacts) -> dict[tuple[str, str], int]:
    return {pool_key(row): {"out": 0, "low": 1}.get(row["state"], 2 if row["aged"] else 3) for row in facts.pools}


def prepare_payload(payload: dict[str, Any], *, view: str, links: bool,
                    adaptive: bool = False) -> tuple[dict[str, Any], dict[tuple[str, str], int] | None]:
    """The payload as every human layout reads it, and the pool priority of the last read (adaptive frames)."""
    enabled = view == "rich" and links and monitor_links_enabled(os.environ)
    guide_url = guide_link_url(os.environ) if enabled else None
    store = as_dict(payload.get("store_selection"))
    priority = None
    if adaptive and payload.get("display_elapsed_seconds"):
        # Display ages and reset countdowns advance while the priority of the last read stays fixed.
        read = {**payload, "display_elapsed_seconds": 0.0}
        priority = _pool_priority(FrameFacts.read(with_retained_quota(display_retired_windows(read))))
    return {**with_retained_quota(display_retired_windows(payload)),
            "_guide_url": guide_url,
            "_state_doc_url": guide_text_url({}) if enabled else None,
            "_db_url": file_link_url(store.get("path")) if enabled else None,
            "_profile_urls": payload.get("_profile_urls") if enabled else None,
            "_file_links": enabled and os.environ.get("PEERHUB_MONITOR_TEXT", "").strip().lower() != "off"}, priority


def document_rows(payload: dict[str, Any], *, view: str = "rich", color: bool = False, unicode: bool = True,
                  width: int = 100, height: int | None = None, expand: bool = False, text_encoding: str | None = None,
                  links: bool = False, adaptive: bool = True, folds: dict[str, bool] | None = None) -> list[Row]:
    """The document the live viewport windows. `height` is the frame height, as for `render_grouped_frame`."""
    payload, _ = prepare_payload(payload, view=view, links=links, adaptive=adaptive)
    rich = view == "rich"
    layout = "expand" if expand else "adaptive" if adaptive else "compact"
    return build_document(payload, FrameFacts.read(payload), layout=layout, width=width, height=height, folds=folds,
                          rich=rich, paint=color and rich and "NO_COLOR" not in os.environ, unicode=unicode,
                          keep=text_encoding)


def render_grouped_frame(payload: dict[str, Any], *, view: str = "rich", color: bool = False,
                         unicode: bool = True, width: int = 100, height: int | None = None,
                         expand: bool = False, text_encoding: str | None = None,
                         links: bool = False, tty: bool = False, adaptive: bool = False) -> str:
    """Prepare and render a monitor snapshot at the requested detail level.

    `text_encoding` is the output's encoding: without `unicode`, text cells keep what it can encode (A5).
    `links` indicates a VT terminal for the rich view. The link opt-out applies to both views.
    The plain Guide trailer uses a spare line when the header has no Guide link."""
    payload, priority = prepare_payload(payload, view=view, links=links, adaptive=adaptive)
    guide_url = payload["_guide_url"]
    lines = render_frame(payload, view=view, color=color, unicode=unicode, width=width, height=height,
                         expand=expand, keep=text_encoding, adaptive=adaptive, pool_priority=priority)
    columns = frame_columns(width, not (expand or adaptive))
    room = height is None or len(lines) < height - FRAME_TRAILING_ROWS
    if lines and room and not (guide_url and any(osc_link(guide_url, GUIDE_TEXT) in line for line in lines)):
        guide = f"{GUIDE_TEXT}: {guide_text_url(os.environ)}"
        if not (expand or adaptive):
            room = len(lines) < COMPACT_MAX_LINES and frame_bytes([*lines, guide]) <= COMPACT_MAX_BYTES
        if room and cell_width(guide) <= columns:
            lines.append(guide)
    return "\n".join(lines) + "\n" if lines else ""
