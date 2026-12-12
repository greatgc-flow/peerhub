"""#759 I759-1: a --web ask names search, page open and download as separate facts without widening the grant."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import SPECS
from peerhub.extensions.adapters.cli_runtime import WEB_NOTE, CliRuntimeTarget
from peerhub.extensions.adapters.common import MAX_PROMPT_BYTES
from peerhub.extensions.runtime_contract import PrespawnError


def _delivered_prompt(monkeypatch, kind, *, web, body="research"):
    target = CliRuntimeTarget(kind, Path.cwd(), web=web)
    seen = []

    def capture(self, model, effort, prompt, writable, session, **_options):
        seen.append(prompt)
        raise PrespawnError("captured transport prompt")

    monkeypatch.setattr(target, "_base", lambda: ["unused"])
    monkeypatch.setattr(type(SPECS[kind]), "argv", capture)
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


def test_web_note_counts_toward_the_transport_limit(monkeypatch):
    fits = "x" * (MAX_PROMPT_BYTES - len((WEB_NOTE + _tools("cx")).encode("utf-8")))
    assert _delivered_prompt(monkeypatch, "cx", web=True, body=fits) == WEB_NOTE + _tools("cx") + fits
    target = CliRuntimeTarget("cx", Path.cwd(), web=True)
    monkeypatch.setattr(target, "_base", lambda: ["unused"])
    record = SimpleNamespace(body=fits + "x", stream_id="web", metadata={"web": True})
    with pytest.raises(PrespawnError, match="exceeding the cx inline limit"):
        list(target.deliver("session", record, []))
