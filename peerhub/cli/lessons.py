"""Offline lesson lookup and generated reference, sourced from packaged TOML."""
from __future__ import annotations

from importlib.resources import files
import re
import textwrap
import tomllib
from typing import NotRequired, TypedDict, cast


class Lesson(TypedDict):
    id: str
    title: str
    keywords: list[str]
    symptom: str
    fix: str
    issue: str
    guide_order: NotRequired[int]
    aliases: NotRequired[list[str]]
    updated: NotRequired[str]  # the release that last changed the lesson (#518), or "unreleased" (#1287)


def load_lessons() -> list[Lesson]:
    data = tomllib.loads(files("peerhub.config_data").joinpath("lessons.toml").read_text(encoding="utf-8"))
    lessons = cast(list[Lesson], data["lessons"])
    for lesson in lessons:
        if lesson["id"] == "exit-codes":
            from peerhub._exit_codes import DIAG_EXIT_BY_STATUS
            from peerhub.cli.recovery import REGISTRY, RESULT_STATUS_REGISTRY

            lesson["fix"] = lesson["fix"].format(
                ask={status: entry.exit_code for status, entry in RESULT_STATUS_REGISTRY.items()},
                error={code: entry.exit_code for code, entry in REGISTRY.items()},
                diag=DIAG_EXIT_BY_STATUS,
            )
        elif lesson["id"] == "monitor-states":
            from peerhub.cli.monitor_legend import POOL_STATE_LEGEND, RESET_PENDING_NOTE
            from peerhub.core.monitor_rules import SPIKE_RULE_TEXT

            lesson["fix"] = lesson["fix"].format(
                pool_states=POOL_STATE_LEGEND,
                reset_pending=RESET_PENDING_NOTE,
                spike_rule=SPIKE_RULE_TEXT,
            )
        elif lesson["id"] == "orchestrator-check":
            from peerhub.config_data.orchestrator_settings import render_orchestrator_settings

            lesson["fix"] = lesson["fix"].format(settings=render_orchestrator_settings())
    return sorted(lessons, key=lambda lesson: lesson["id"])


def version_key(version: str) -> tuple[int, ...]:
    """Numeric release key such as (0, 28, 4); ValueError for anything else."""
    if not re.fullmatch(r"\d+(\.\d+){0,3}", version.strip()):
        raise ValueError(f"not a release version: {version!r}")
    return tuple(int(part) for part in version.strip().split("."))


def lesson_index(since: str | None = None) -> list[dict[str, str]]:
    """`peerhub explain lessons [--since VERSION]`: one {id, title[, updated]} per lesson, in ID order; with `since`,
    only the lessons changed in a later release (#518)."""
    floor = version_key(since) if since is not None else None
    return [{"id": lesson["id"], "title": lesson["title"],
             **({"updated": lesson["updated"]} if floor is not None and "updated" in lesson else {})}
            for lesson in load_lessons()
            if floor is None or ("updated" in lesson and (
                lesson["updated"] == "unreleased" or version_key(lesson["updated"]) > floor))]


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold()))


def lesson_by_id(query: str) -> list[Lesson]:
    """Match an exact lesson ID or alias, case-insensitively."""
    wanted = query.strip().casefold()
    return [lesson for lesson in load_lessons()
            if wanted == lesson["id"].casefold()
            or wanted in (alias.casefold() for alias in lesson.get("aliases", ()))]


def lookup_lessons(query: str) -> list[Lesson]:
    """Require every query token in the title/keywords; recipes first, then stable ID order."""
    short_code = query.split(":", 1)[0].upper()
    if short_code in {"PROBE", "DRIFT"} and ":" in query:
        query = short_code
    tokens = _tokens(query)
    if not tokens:
        return []
    matches = [lesson for lesson in load_lessons()
               if tokens <= _tokens(" ".join([lesson["title"], *lesson["keywords"]]))]
    return sorted(matches, key=lambda lesson: not lesson["id"].endswith("-recipe"))  # stable: ID order within groups


def _fill(text: str, label: str, continuation: str) -> str:
    return textwrap.fill(text, width=100, initial_indent=label, subsequent_indent=continuation,
                         break_long_words=False, break_on_hyphens=False)


def render_lesson(lesson: Lesson) -> str:
    fix_lines: list[str] = []
    # Preserve authored paragraphs and align each wrapped bullet under its text.
    fix = lesson["fix"].replace("–", "-") if lesson["id"] == "orchestrator-check" else lesson["fix"]
    for index, line in enumerate(fix.split("\n")):
        label = "  Fix: " if index == 0 else "       "
        bullet_indent = "  " if line.startswith("- ") else " " * (len(line) - len(line.lstrip()))
        fix_lines.append(_fill(line, label, "       " + bullet_indent) if line.strip() else "")
    # Symptom and Issue wrap within 100 columns with their text aligned after the label.
    return "\n".join([
        f"{lesson['id']}: {lesson['title']}",
        _fill(lesson["symptom"], "  Symptom: ", " " * 11),
        *fix_lines,
        _fill(lesson["issue"], "  Issue: ", " " * 9),
    ])


def render_lessons_reference() -> str:
    """Generate docs/lessons.md from the same catalog used by explain."""
    lines = [
        "# PeerHub Lessons",
        "",
        "Generated from `peerhub/config_data/lessons.toml`; edit that file, then regenerate with:",
        "",
        "```powershell",
        'python -c "from pathlib import Path; from peerhub.cli.lessons import render_lessons_reference; Path(\'docs/lessons.md\').write_text(render_lessons_reference(), encoding=\'utf-8\', newline=\'\\n\')"',
        "```",
        "",
        'When you add or change a lesson, set `updated = "unreleased"`. Release preparation replaces it with the version.',
        "",
        "Use `peerhub explain <free words>` for offline, case-insensitive AND-token lookup over titles and keywords.",
        "Guidance codes and result labels take priority, followed by exact profile IDs (`peerhub explain <profile>`), the index (bare `peerhub explain`, `lessons` or `list`), exact lesson IDs and aliases, and keyword lookup. Each alias opens its lesson in full. Keyword matches list recipes first, then sort by ID. A single match prints in full. Open one of several matches with `peerhub explain <id>`.",
    ]
    doc_path = re.compile(r"(?<![\w/])(?:docs/[\w./-]+|README|CONTRIBUTING)\.md(?:#[\w-]+)?")
    for lesson in load_lessons():
        fix = doc_path.sub(lambda m: f"[{m[0]}]({m[0][5:] if m[0].startswith('docs/') else '../' + m[0]})", lesson["fix"])
        fix = fix.replace("\n", "\n  ")
        lines.extend([
            "", f"## {lesson['title']} (`{lesson['id']}`)", "",
        ])
        if aliases := lesson.get("aliases"):
            lines.append("- Aliases: " + ", ".join(f"`{alias}`" for alias in aliases))
        if updated := lesson.get("updated"):
            lines.append(f"- Updated: {updated}")
        lines.extend([
            f"- Keywords: {', '.join(lesson['keywords'])}",
            f"- Symptom: {lesson['symptom']}",
            f"- Fix: {fix}",
            f"- Issue: {lesson['issue']}",
        ])
    return "\n".join(lines) + "\n"
