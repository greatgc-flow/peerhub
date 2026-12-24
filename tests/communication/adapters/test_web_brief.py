"""#759 I759-1: a --web ask names search, page open and download as separate facts without widening the grant."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import SPECS, ag
from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
from peerhub.extensions.adapters.common import MAX_PROMPT_BYTES
from peerhub.extensions.runtime_contract import PrespawnError

# The cc and cx line as it was before #1347, copied here so that a change of the shared renderer shows.
WEB_NOTE = ("WEB: this ask grants the CLI's web search and page-reading tools only. Shell network commands "
            "(curl, Invoke-WebRequest, pip or git downloads) are not granted. Report web search, page open and "
            "file download separately as used, denied or not tried. If a page or file is blocked, continue from "
            "the publisher page, abstract or search result, and name each source you did not read in full.\n\n")


def _delivered_prompt(monkeypatch, kind, *, web, body="research"):
    target = CliRuntimeTarget(kind, Path.cwd(), web=web)
    seen = []

    def capture(model, effort, prompt, writable, session, **_options):
        seen.append(prompt)
        raise PrespawnError("captured transport prompt")

    monkeypatch.setattr(target, "_base", lambda: ["unused"])
    if kind == "ag":  # no agy here: an argv transport carries the prompt to its turn builder
        decision = SimpleNamespace(transport="argv", source="test", version="1.6.3", error=None)
        monkeypatch.setattr(target, "_ag_transport_decision", lambda: decision)
        monkeypatch.setattr(target, "validate_execution_policy", lambda: None)  # no saved probe PASS
        monkeypatch.setattr(ag, "require_read_only_stream", lambda *_args: None)
        monkeypatch.setattr(ag.AgSpec, "turn_argv", capture)
    else:
        monkeypatch.setattr(type(SPECS[kind]), "argv", lambda self, *args, **options: capture(*args, **options))
    record = SimpleNamespace(body=body, stream_id="web", metadata={"web": web})
    with pytest.raises(PrespawnError, match="captured transport prompt"):
        list(target.deliver("session", record, []))
    return seen[0]


def _tools(kind):
    """#676: cc and cx prompts carry the TOOLS line ahead of the body (read-only by default)."""
    return f"TOOLS: {SPECS[kind].brief_tools_for(writable=False)}\n\n"


@pytest.mark.parametrize("kind", ["cx", "cc"])
def test_web_ask_states_separate_capabilities_and_fallback(monkeypatch, kind):
    prompt = _delivered_prompt(monkeypatch, kind, web=True)
    assert prompt == WEB_NOTE + _tools(kind) + "research"
    for fact in ("web search", "page open", "file download", "not granted", "publisher page", "did not read"):
        assert fact in WEB_NOTE


@pytest.mark.parametrize("kind", ["cx", "cc"])
def test_ask_without_web_carries_no_web_note(monkeypatch, kind):
    assert _delivered_prompt(monkeypatch, kind, web=False) == _tools(kind) + "research"


def test_ag_web_ask_is_told_it_can_search_but_not_open_a_page(monkeypatch):
    """#1347: agy marks its page reader deprecated with no effect, so ag's one note must not promise page reading."""
    prompt = _delivered_prompt(monkeypatch, "ag", web=True)
    note = prompt[:prompt.index("TOOLS: ")]
    assert note.startswith("WEB: this ask grants the CLI's web search tool only. ")
    for fact in ("no page reader", "page open as not tried", "search results", "not granted", "did not read"):
        assert fact in note
    for claim in ("page-reading", "publisher page", "read_url_content"):
        assert claim not in note


def test_ag_ask_without_web_carries_no_web_note(monkeypatch):
    assert _delivered_prompt(monkeypatch, "ag", web=False).startswith("TOOLS: ")


def test_web_note_counts_toward_the_transport_limit(monkeypatch):
    fits = "x" * (MAX_PROMPT_BYTES - len((WEB_NOTE + _tools("cx")).encode("utf-8")))
    assert _delivered_prompt(monkeypatch, "cx", web=True, body=fits) == WEB_NOTE + _tools("cx") + fits
    target = CliRuntimeTarget("cx", Path.cwd(), web=True)
    monkeypatch.setattr(target, "_base", lambda: ["unused"])
    record = SimpleNamespace(body=fits + "x", stream_id="web", metadata={"web": True})
    with pytest.raises(PrespawnError, match="exceeding the cx inline limit"):
        list(target.deliver("session", record, []))
