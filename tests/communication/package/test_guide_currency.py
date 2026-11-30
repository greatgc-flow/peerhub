"""Guide currency (0.29.2): every command `peerhub guide` shows must parse with the current CLI."""
from __future__ import annotations

import contextlib
import io
import re
import shlex

import pytest

from peerhub.cli.app import build_parser
from peerhub.cli.guide import render_guide

PLACEHOLDERS = {"<topic>": "setup", "<code>": "setup", "n": "2"}


def guide_commands(text: str) -> list[list[str]]:
    """Each backticked `peerhub ...` command in the guide, placeholders mapped to valid dummies."""
    return [[PLACEHOLDERS.get(word, word) for word in shlex.split(command)[1:]]
            for command in re.findall(r"`(peerhub [^`]+)`", text)]


def test_every_guide_command_parses_with_the_current_cli() -> None:
    commands = guide_commands(render_guide())
    consult = next(command for command in commands if command[:2] == ["batch", "run"])
    assert [consult[i + 1] for i, word in enumerate(consult) if word == "--to"] == ["cx:cx.astra", "ag:ag.argon"]
    assert len(render_guide().encode("utf-8")) <= 1600
    parser = build_parser()
    for command in commands:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                parser.parse_args(command)
            except SystemExit as exc:
                pytest.fail(f"guide command does not parse: peerhub {' '.join(command)} -> {exc.code}: {err.getvalue()[-300:]}")


def test_the_extractor_reads_backticked_commands_and_a_stale_option_fails() -> None:
    text = "Votes: `peerhub batch run --prompt-file F --to cx --batch-id ID --max-parallel 2` (fresh). Quota: `peerhub diag --plan` each turn."
    assert guide_commands(text) == [["batch", "run", "--prompt-file", "F", "--to", "cx", "--batch-id", "ID", "--max-parallel", "2"],
                                    ["diag", "--plan"]]
    with pytest.raises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
        build_parser().parse_args(["batch", "run", "--no-such-option"])


def test_guide_states_the_usable_rule_and_the_two_seat_consultation() -> None:
    text = render_guide()
    assert "OK%" in text and "mark only unusable replies" in text
    assert "unanimity" not in text and "3 independent peers" not in text


def test_downstream_lessons_show_after_the_last_release(capsys) -> None:
    from peerhub.cli.app import main

    assert main(["explain", "lessons", "--since", "0.29.1"]) == 0
    shown = capsys.readouterr().out
    for lesson in ("ag-recipe", "independent-peer-votes", "cc-allow-rules", "store-and-upgrade"):
        assert f"{lesson}:" in shown
    assert main(["explain", "ag-recipe"]) == 0
    assert "run NO shell command" in capsys.readouterr().out
