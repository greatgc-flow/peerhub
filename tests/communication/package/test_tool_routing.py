import builtins
import io
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.cc import CcSpec
from peerhub.extensions.adapters.common import assemble_brief, render_prompt
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.adapters.profiles import packaged_profile_layer


ROLE = "Reviewer\nGrant: workspace reads and the named test"
TASK = "Review the diff and report unavailable checks."
AG_READ_COMMANDS = (
    "rg, git status, git log, git ls-files, git diff --no-ext-diff --no-textconv, "
    "git show --no-ext-diff --no-textconv, gh --version, python -I -B -m pytest"
)
# R-ag-gh-sandbox-gap: gh read is in the rules but fails under agy's sandbox, so the brief tells the peer to skip it.
AG_GH_GAP = ("Do not run gh issue view, gh issue list, gh pr view, gh pr list, gh pr diff, gh pr checks, gh run view, "
             "gh run list: with --sandbox, agy denies gh its config file and they fail. "
             "Report the GitHub data as unavailable.")
AG_RULES = (
    "Use the file reader for workspace reads. Run one plain command per shell call. "
    "No pipes, chaining, redirection, cd, cat, or ls. "
    "Search with rg and the path . only. Use -g GLOB to narrow the search. "
    "Use only common search flags. Git paths are relative (no drive, leading slash or ..). "
    "A denied command can end the turn. Approval is unavailable. If the conversation continues, "
    "skip the denied action and report what you completed."
)
CX_TOOLS = (
    "TOOLS: Read workspace files and run the read/test commands authorized for this ask. "
    "Use git status and the named python -m pytest node within the workspace. "
    "Run python -m pyright only when granted. "
    "On Windows, pipe no native-command output in PowerShell; run the command alone, via cmd /c, or redirect it to a file. "
    "On Windows, Git Bash may fail to start inside this ask (Win32 error 5); then use PowerShell. "
    "Use web tools when the ask grants them. Report any unavailable operation. "
    "No approval is possible: when an operation is denied, continue with other tools and report what was denied."
)


@pytest.mark.parametrize("spec", [CxSpec(), AgSpec(), CcSpec()])
def test_writable_brief_requires_lf(spec: CxSpec | AgSpec | CcSpec) -> None:
    rule = "Write LF line endings only. Include this rule in every writable subagent prompt."
    tools = spec.brief_tools_for(writable=True)
    brief = assemble_brief(ROLE, TASK, tools, writable=True)
    assert brief.endswith(f"\n\n{rule}\n\n{TASK}")
    assert render_prompt(SimpleNamespace(body=brief), [], tools=tools) == brief
    assert rule not in assemble_brief(ROLE, TASK, spec.brief_tools_for(writable=False))


@pytest.mark.parametrize(("writable", "mode", "commands"), [
    (False, "read-only", AG_READ_COMMANDS),
    (True, "writable", "python -I -B -m pyright, " + AG_READ_COMMANDS),
])
def test_ag_brief_literal(writable, mode, commands):
    tools = AgSpec().brief_tools_for(writable=writable)
    line = f"TOOLS: Shell commands granted for this {mode} ask: {commands}. {AG_RULES}"
    if not writable:
        line += (" Read-only asks get no scratch grant. Read-only pytest takes only -q, -v, -x, -s, -k WORD, -m WORD, "
                 "-p no:NAME, --maxfail=N, --tb=STYLE, --version, --collect-only and relative test paths.")
    line += ("\nWrite git diff --no-ext-diff --no-textconv ARGS and git show --no-ext-diff --no-textconv ARGS, guard first. "
             "git log takes one --format=NAME or --format=%X (such as %H) and --date=NAME. "
             "No * or ? in git arguments, no git -C. End every rg with the path . and give no other path: "
             "rg -n PATTERN -g \"DIR/**\" . searches a subtree, one pattern (join alternatives with |). "
             f"List files with rg --files -g GLOB .\n{AG_GH_GAP}")
    brief = assemble_brief(ROLE, TASK, tools)
    assert brief == f"{ROLE}\n\n{line}\n\n{TASK}"
    assert render_prompt(SimpleNamespace(body=brief), [], tools=tools) == brief
    assert render_prompt(SimpleNamespace(body=TASK), [], tools=tools) == f"{line}\n\n{TASK}"


def test_ag_card_has_no_toolless_override():
    profiles = packaged_profile_layer()["profiles"]
    agents = (Path(__file__).resolve().parents[3] / "AGENTS.md").read_text(encoding="utf-8")
    lane_rule = next(line for line in agents.splitlines() if line.startswith("- ag: "))
    prohibitions = (
        "no tools", "no shell command", "material inlined", "material is inlined", "tool use",
        "tool-heavy work", "tasks requiring shell commands", "no shell fallbacks",
    )
    ag_brief = assemble_brief(ROLE, TASK, AgSpec().brief_tools_for(writable=False))
    for name in ("ag.standard", "ag.effort", "ag.deepthink", "ag.neon", "ag.sonnet", "ag.opus"):
        card = profiles[name]
        fields = (ag_brief, lane_rule, card["use_for"], card["avoid_for"])
        instruction = " ".join(" ".join(fields).casefold().split())
        assert [phrase for phrase in prohibitions if phrase in instruction] == [], name
        assert "shell commands" not in " ".join(card["avoid_for"].casefold().split()), name


@pytest.mark.parametrize("writable", [False, True])
def test_cx_brief_literal(writable: bool) -> None:
    tools = CxSpec().brief_tools_for(writable=writable)
    assert assemble_brief(ROLE, TASK, tools).split("\n\n")[1] == CX_TOOLS


@pytest.mark.parametrize("writable", [False, True])
def test_cx_git_bash_guidance_is_cx_only(writable: bool) -> None:
    sentence = "On Windows, Git Bash may fail to start inside this ask (Win32 error 5); then use PowerShell."
    cx_line = assemble_brief(ROLE, TASK, CxSpec().brief_tools_for(writable=writable)).split("\n\n")[1]
    assert sentence in cx_line
    for spec in (CcSpec(), AgSpec()):
        other_line = assemble_brief(ROLE, TASK, spec.brief_tools_for(writable=writable)).split("\n\n")[1]
        assert sentence not in other_line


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
    with patch.object(builtins, "open") as builtin_open, patch.object(io, "open") as io_open, patch.object(os, "open") as os_open:
        tools = AgSpec().brief_tools_for(writable=False)
        brief = assemble_brief(ROLE, TASK, tools)
    for file_open in (builtin_open, io_open, os_open):
        file_open.assert_not_called()
    assert brief.count(f"TOOLS: {tools}") == 1
