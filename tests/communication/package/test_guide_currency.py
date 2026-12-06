"""Guide currency (0.29.2): every command `peerhub guide` shows must parse with the current CLI."""
from __future__ import annotations

import contextlib
import io
import re
import shlex

import pytest

from peerhub.cli.app import build_parser, main
from peerhub.cli.guide import render_guide

PLACEHOLDERS = {"<topic>": "setup", "<code>": "setup", "n": "2"}


def guide_commands(text: str) -> list[list[str]]:
    """Each backticked `peerhub ...` command in the guide, placeholders mapped to valid dummies."""
    return [[PLACEHOLDERS.get(word, word) for word in shlex.split(command)[1:]]
            for command in re.findall(r"`(peerhub [^`]+)`", text)]


def test_every_guide_command_parses_with_the_current_cli() -> None:
    commands = guide_commands(render_guide())
    consult = next(command for command in commands if command[:2] == ["batch", "run"])
    assert consult.count("--to") == 2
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


def test_root_help_and_guide_use_neutral_examples(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(["--help"])
    assert error.value.code == 0
    epilogue = " ".join(capsys.readouterr().out.split()).split("Advanced: stream, record, offset.", 1)[1]
    assert "peerhub --db DB ask <peer>" in epilogue and "--profile <profile>" in epilogue
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    assert "--to <peer1>:<profile1> --to <peer2>:<profile2>" in guide
    for output in (epilogue, guide):
        assert not re.search(r"\b[\w-]+\.[\w-]+\b", output), output
        values = re.findall(r"(?:\bpeerhub (?:--db \S+ )?ask\s+|--(?:peer|peers|profile|to)[=\s]+)([^\s`]+)", output)
        assert all(re.fullmatch(r"<\w+>(?::<\w+>)?", value) for value in values), values


def test_marking_rule_agrees_in_the_guide_lessons_and_playbook() -> None:
    from pathlib import Path

    from peerhub.cli.lessons import lesson_by_id

    text = render_guide()
    root = Path(__file__).resolve().parents[3]
    lesson_fixes = [lesson_by_id(topic)[0]["fix"] for topic in ("ask-metrics", "collaboration")]
    for source in (text, *lesson_fixes, (root / "docs/collaboration.md").read_text(encoding="utf-8"),
                   (root / "docs/feedback-loop.md").read_text(encoding="utf-8")):
        assert "Mark a reply when you discard it as unusable. An unused but sound reply is not marked." in source
        assert "upper bound on usefulness" in source and "cannot establish correctness" in source
    assert "OK%" in text
    assert "unanimity" not in text and "3 independent peers" not in text


def test_downstream_lessons_show_after_the_last_release(capsys) -> None:
    assert main(["explain", "lessons", "--since", "0.29.1"]) == 0
    shown = capsys.readouterr().out
    for lesson in ("ag-recipe", "independent-peer-votes", "cc-allow-rules", "store-and-upgrade"):
        assert f"{lesson}:" in shown
    assert main(["explain", "ag-recipe"]) == 0
    assert "run NO shell command" in capsys.readouterr().out
