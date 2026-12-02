"""A styled model catalog (any terminal control sequence) is read as plain slugs; one shared sanitiser removes the controls."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from peerhub.core.text import strip_terminal_controls
from peerhub.extensions import profile_stats
from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.sanitize import Sanitizer

CONTROLS = [
    ("plain", "plain"),
    ("\x1b[32mred\x1b[0m", "red"),
    ("\x9b32mred\x9b0m", "red"),  # the single-character C1 CSI
    ("\x1b[2Kred", "red"),
    ("\x9b2Kred", "red"),
    ("\x1b]0;title\x07red", "red"),
    ("\x9d0;title\x9cred", "red"),
    ("\x1b]8;;https://example.invalid\x1b\\red\x1b]8;;\x1b\\", "red"),
    ("\x1bPdata\x1b\\red", "red"),
    ("\x1b]0;never ends\nred", "\nred"),  # an unterminated OSC or DCS string stops at its line end
    ("\x1bPnever ends\r\nred", "\r\nred"),
    ("\x9d0;never ends\nred\x07", "\nred"),
    ("red\x1b]0;never ends", "red"),  # ... or at the end of the text
    ("\x1b]0;one\x07\x1b]0;two\nred", "\nred"),
    ("r\x00e\x08d\x7f\x85", "red"),
    ("a\tb\nc", "a\tb\nc"),  # tab, LF and CR stay for the caller to fold
]


@pytest.mark.parametrize("dirty,clean", CONTROLS)
def test_one_sanitiser_strips_every_control_sequence(dirty, clean):
    assert strip_terminal_controls(dirty) == clean


def test_adapter_stderr_excerpt_cannot_carry_a_terminal_control():
    raw = "configuration unreadable\x1b[2K\x9b2K\x1b]0;x\x07".encode()  # UTF-8, so U+009B is the C1 CSI
    excerpt = common.provider_excerpt(raw, Sanitizer())
    assert excerpt == "configuration unreadable"


@pytest.mark.parametrize("prompt", ["alpha\x1b[31mbeta", "alphabeta"])
def test_the_excerpt_never_shows_a_registered_prompt_split_by_a_control_sequence(prompt):
    san = Sanitizer().with_prompt(prompt)
    excerpt = common.provider_excerpt("boom: alpha\x1b[31mbeta".encode(), san)
    assert "alpha" not in excerpt and "beta" not in excerpt and "[REDACTED]" in excerpt
    long = common.provider_excerpt(("alpha\x1b[31mbeta " * 100).encode(), san, 50)
    assert "alpha" not in long and "beta" not in long  # truncation comes last


def _catalog(monkeypatch, stdout: str, provider: str) -> set[str] | None:
    monkeypatch.setattr(profile_stats, "real_command", lambda provider_, sys_dir: ["catalog"])
    monkeypatch.setattr(profile_stats, "resolve_sys_dir", lambda: Path("."))
    monkeypatch.setattr(profile_stats.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout, ""))
    return profile_stats.installed_models(provider, Path("."))


def test_an_ag_catalog_with_a_c1_styled_slug_keeps_every_model(monkeypatch):
    stdout = "plain-model\tPlain\n\x9b32mpinned-model\x9b0m\tPinned\n\x1b[1mother-model\x1b[0m\tOther\n"
    assert _catalog(monkeypatch, stdout, "ag") == {"plain-model", "pinned-model", "other-model"}


def test_a_cx_catalog_with_a_c1_styled_slug_keeps_every_model(monkeypatch):
    stdout = '\x9b0m{"models": [{"slug": "plain-model"}, {"slug": "\\u009b32mpinned-model"}]}'
    assert _catalog(monkeypatch, stdout, "cx") == {"plain-model", "pinned-model"}
