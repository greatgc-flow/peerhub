import builtins
import io
import os
from pathlib import Path
from unittest.mock import patch

from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.common import assemble_brief
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.profiles import packaged_profile_layer


ROLE = "Reviewer\nGrant: workspace reads and the named test"
TASK = "Review the diff and report unavailable checks."
AG_TOOLS = (
    "TOOLS: In plan mode, use the file reader for workspace reads. Read-only asks get no command or scratch grant. "
    "Writable asks allow python -m pytest, python -m pyright, rg, grep, findstr and the Git display "
    "commands status, diff, log, show and ls-files with limited arguments. User deny rules still apply. "
    "gh is unavailable in normal asks."
)
CX_TOOLS = (
    "TOOLS: Read workspace files and run the read/test commands authorized for this ask. "
    "Use git status and the named python -m pytest node within the workspace. "
    "Run python -m pyright only when granted. "
    "Use web tools when the ask grants them. Report any unavailable operation."
)


def test_ag_brief_literal():
    brief = assemble_brief(ROLE, TASK, AgSpec.brief_tools)
    assert brief.split("\n\n")[1] == AG_TOOLS


def test_ag_card_has_no_toolless_override():
    profiles = packaged_profile_layer()["profiles"]
    agents = (Path(__file__).resolve().parents[3] / "AGENTS.md").read_text(encoding="utf-8")
    lane_rule = next(line for line in agents.splitlines() if line.startswith("- ag: "))
    prohibitions = (
        "no tools", "no shell command", "material inlined", "material is inlined", "tool use",
        "tool-heavy work", "tasks requiring shell commands", "no shell fallbacks",
    )
    ag_brief = assemble_brief(ROLE, TASK, AgSpec.brief_tools)
    for name in ("ag.standard", "ag.effort", "ag.deepthink", "ag.neon", "ag.sonnet", "ag.opus", "ag.hydrogen"):
        card = profiles[name]
        fields = (ag_brief, lane_rule, card["use_for"], card["avoid_for"])
        instruction = " ".join(" ".join(fields).casefold().split())
        assert [phrase for phrase in prohibitions if phrase in instruction] == [], name
        assert "shell commands" not in " ".join(card["avoid_for"].casefold().split()), name


def test_cx_brief_literal():
    assert assemble_brief(ROLE, TASK, CxSpec.brief_tools).split("\n\n")[1] == CX_TOOLS


def test_cx_card_has_no_toolless_override():
    card = packaged_profile_layer()["profiles"]["cx.effort"]
    agents = (Path(__file__).resolve().parents[3] / "AGENTS.md").read_text(encoding="utf-8")
    lane_rule = next(line for line in agents.splitlines() if line.startswith("- cx: "))
    prohibitions = (
        "no tools", "no shell command", "material inlined", "material is inlined", "tool use",
        "tool-heavy work", "tasks requiring shell commands", "no shell fallbacks",
    )
    fields = (assemble_brief(ROLE, TASK, CxSpec.brief_tools), lane_rule, card["use_for"], card["avoid_for"])
    instruction = " ".join(" ".join(fields).casefold().split())
    assert [phrase for phrase in prohibitions if phrase in instruction] == []
    assert "shell commands" not in " ".join(card["avoid_for"].casefold().split())


def test_ag_brief_reads_no_files():
    tools = AgSpec.brief_tools
    with patch.object(builtins, "open") as builtin_open, patch.object(io, "open") as io_open, patch.object(os, "open") as os_open:
        brief = assemble_brief(ROLE, TASK, tools)
    for file_open in (builtin_open, io_open, os_open):
        file_open.assert_not_called()
    assert brief.count(AG_TOOLS) == 1
