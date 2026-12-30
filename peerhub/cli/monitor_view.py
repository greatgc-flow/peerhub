"""Prepare a schema 2.0 monitor payload for human rendering."""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from peerhub.cli.monitor_compact import (
    COMPACT_MAX_BYTES,
    COMPACT_MAX_LINES,
    FrameFacts,
    frame_bytes,
)
from peerhub.cli.monitor_document import Row, build_document, document_lines, frame_columns
from peerhub.cli.monitor_format import pool_order
from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS, as_dict, cell_width, dict_items
from peerhub.cli.monitor_links import (
    GUIDE_TEXT,
    file_link_url,
    guide_link_url,
    guide_text_url,
    monitor_links_enabled,
    osc_link,
)
from peerhub.cli.monitor_quota_view import (
    compact_pool, display_retired_windows, frame_consumers, with_retained_quota,
)
from peerhub.core.scalars import finite_number
from peerhub.extensions.monitor_view_model import build_monitor_view_model, persisted_refresh


def project_monitor(payload: dict[str, Any], *,
                    quota_scope: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """Prepare quota once and attach the shared facts at the frame's current clock."""
    display = display_retired_windows(payload, quota_scope=quota_scope)
    capacity = as_dict(as_dict(as_dict(display.get("groups")).get("capacity")).get("data"))
    observations = dict_items(display.get("_human_observations", capacity.get("observations")))
    if quota_scope is None:
        display = with_retained_quota(display)
    read_at = finite_number(display.get("read_at"))
    if read_at is None:
        return display
    now = read_at + (finite_number(display.get("display_elapsed_seconds")) or 0)
    model = build_monitor_view_model({**display, "_persisted_refresh": persisted_refresh(observations)},
                                     read_at=now, profile_inputs=frame_consumers(display),
                                     store_selection=as_dict(display.get("store_selection")),
                                     refresh=display.get("_refresh_outcomes"), scoped_statusline=quota_scope is not None)
    return {**display, "decision": model.decision, "_monitor_model": model}


def decision_payload(payload: dict[str, Any], profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Attach only the public projection, preserving all legacy grouped evidence."""
    projected = project_monitor({**payload, "configured_profiles": profiles})
    public = {key: value for key, value in payload.items() if key not in {
        "_human_observations", "_human_quota_accounts", "_refresh_outcomes", "_decision_read_errors",
    }}
    groups = as_dict(public.get("groups"))
    cleaned: dict[str, Any] = {}
    for name in ("activity", "context"):
        section = as_dict(groups.get(name))
        data = as_dict(section.get("data"))
        if "_lead_tally" in data or "_run_health" in data:
            cleaned[name] = {**section, "data": {key: value for key, value in data.items()
                                                 if key not in {"_lead_tally", "_run_health"}}}
    if cleaned:
        public["groups"] = {**groups, **cleaned}
    if "decision" in projected:
        public["decision"] = projected["decision"]
    return public


def frame_facts(payload: dict[str, Any]) -> FrameFacts:
    model = payload.get("_monitor_model")
    if model is None:
        return FrameFacts.read(payload)
    groups = as_dict(payload.get("groups"))
    capacity = as_dict(as_dict(groups.get("capacity")).get("data"))
    observations = dict_items(payload.get("_human_observations", capacity.get("observations")))
    quota = [item for item in observations if item.get("kind", "quota") == "quota" and item.get("pool_ref")]
    rows = [compact_pool(row) for row in model.pools]
    rows.sort(key=lambda row: pool_order(str(row["peer"]), str(row["pool"])))
    return FrameFacts(groups, finite_number(payload.get("read_at")),
                      finite_number(payload.get("display_elapsed_seconds")) or 0,
                      frame_consumers(payload), observations, quota, rows)


def render_frame(payload: dict[str, Any], *, view: str, color: bool, unicode: bool,
                 width: int, height: int | None, expand: bool, keep: str | None,
                 section_details: bool = True, adaptive: bool = False) -> list[str]:
    """Build and fit the human frame using the requested detail level."""
    # Keep the terminal's autowrap column free. Only the compact header and activity have a width cap.
    compact = not (expand or adaptive)
    if not frame_columns(width, compact) or (height is not None and height <= FRAME_TRAILING_ROWS):
        return []
    facts = frame_facts(payload)
    rich = view == "rich"
    paint = color and rich and "NO_COLOR" not in os.environ
    if expand and not adaptive and height is None:  # static --expand prints every row of the document (design 08 D3)
        return document_lines(build_document(payload, facts, layout="expand", width=width, rich=rich, paint=paint,
                                             unicode=unicode, keep=keep, section_details=section_details))
    if compact:  # the compact pipe prints the compact document (design 08 D1)
        return document_lines(build_document(payload, facts, layout="compact", width=width, height=height, rich=rich,
                                             paint=paint, unicode=unicode, keep=keep))
    # Bounded --expand prints the top of its document, cut to the height (design 08 D3); the adaptive frame without a
    # key reader prints its document with the height's folds, without the viewport's footer.
    return document_lines(build_document(payload, facts, layout="expand" if expand else "adaptive", width=width,
                                         height=height, rich=rich, paint=paint, unicode=unicode, keep=keep,
                                         section_details=section_details, bounded=True))


def prepare_payload(payload: dict[str, Any], *, view: str, links: bool,
                    quota_scope: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """The payload as every human layout reads it."""
    enabled = view == "rich" and links and monitor_links_enabled(os.environ)
    guide_url = guide_link_url(os.environ) if enabled else None
    store = as_dict(payload.get("store_selection"))
    return {**project_monitor(payload, quota_scope=quota_scope),
            "_guide_url": guide_url,
            "_state_doc_url": guide_text_url({}) if enabled else None,
            "_db_url": file_link_url(store.get("path")) if enabled else None,
            "_profile_urls": payload.get("_profile_urls") if enabled else None,
            "_file_links": enabled and os.environ.get("PEERHUB_MONITOR_TEXT", "").strip().lower() != "off"}


def document_rows(payload: dict[str, Any], *, view: str = "rich", color: bool = False, unicode: bool = True,
                  width: int = 100, height: int | None = None, expand: bool = False, text_encoding: str | None = None,
                  links: bool = False, adaptive: bool = True, folds: dict[str, bool] | None = None) -> list[Row]:
    """The document the live viewport windows. `height` is the frame height, as for `render_grouped_frame`."""
    payload = prepare_payload(payload, view=view, links=links)
    rich = view == "rich"
    layout = "expand" if expand else "adaptive" if adaptive else "compact"
    return build_document(payload, frame_facts(payload), layout=layout, width=width, height=height, folds=folds,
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
    payload = prepare_payload(payload, view=view, links=links)
    guide_url = payload["_guide_url"]
    lines = render_frame(payload, view=view, color=color, unicode=unicode, width=width, height=height,
                         expand=expand, keep=text_encoding, adaptive=adaptive)
    columns = frame_columns(width, not (expand or adaptive))
    room = height is None or len(lines) < height - FRAME_TRAILING_ROWS
    if lines and room and not (guide_url and any(osc_link(guide_url, GUIDE_TEXT) in line for line in lines)):
        guide = f"{GUIDE_TEXT}: {guide_text_url(os.environ)}"
        if not (expand or adaptive):
            room = len(lines) < COMPACT_MAX_LINES and frame_bytes([*lines, guide]) <= COMPACT_MAX_BYTES
        if room and cell_width(guide) <= columns:
            lines.append(guide)
    return "\n".join(lines) + "\n" if lines else ""
