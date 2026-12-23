"""Guide currency (0.29.2): every command `peerhub guide` shows must parse with the current CLI.

The same check, with links and `explain` targets, covers lessons, profile cards and recovery texts (#1286), so
their sentences can be reworded without a test edit."""
from __future__ import annotations

import contextlib
import io
import re
import shlex
import tomllib
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import pytest

from peerhub.cli.app import build_parser, main
from peerhub.cli.guide import render_guide
from peerhub.cli.lessons import DOC_PATH, lesson_by_id, load_lessons
from peerhub.cli.recovery import REGISTRY, RESULT_STATUS_REGISTRY
from peerhub.cli.recovery_render import get_guidance
from tools.check_doc_links import anchors

REPO = Path(__file__).resolve().parents[3]
PLACEHOLDERS = {"<topic>": "setup", "<code>": "setup", "n": "2"}
PROFILES = tomllib.loads((REPO / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))["profiles"]


def guide_commands(text: str) -> list[list[str]]:
    """Each backticked `peerhub ...` command in the text, placeholders mapped to valid dummies."""
    return [[PLACEHOLDERS.get(word, word) for word in shlex.split(
                re.sub(r"<[^<>]*>", lambda match: match[0].replace(" ", ""), command))[1:]]
            for command in re.findall(r"`(peerhub [^`]+)`", text)]


current_parser = cache(build_parser)  # one parser for all texts


def command_faults(text: str) -> list[str]:
    faults: list[str] = []
    for command in guide_commands(text):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            try:
                current_parser().parse_args(command)
            except SystemExit as exc:
                if exc.code != 0:  # --help and --version end with 0
                    faults.append(f"command does not parse: peerhub {' '.join(command)}: {err.getvalue()}")
    return faults


def link_faults(text: str) -> list[str]:
    faults: list[str] = []
    for link in DOC_PATH.findall(text):
        name, _, anchor = link.partition("#")
        path = REPO / name
        if not path.is_file():
            faults.append(f"missing file: {link}")
        elif anchor and anchor not in anchors(path):
            faults.append(f"missing anchor: {link}")
    return faults


def explain_targets(text: str) -> list[str]:
    """Each X of `peerhub explain X`, in or outside a code span. Placeholders and options name no topic."""
    words = [word.rstrip(".,;:)") for word in re.findall(r"peerhub explain ([^\s`]+)", text)]
    return [word for word in words if word and not word.startswith(("<", "-")) and not word.isupper()]


def target_faults(text: str) -> list[str]:
    return [f"unknown explain target: {target}" for target in explain_targets(text)
            if not (target in ("lessons", "list") or target in PROFILES or get_guidance(target) or lesson_by_id(target))]


def text_faults(text: str) -> list[str]:
    return [*command_faults(text), *link_faults(text), *target_faults(text)]


def strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "argv":  # one command, so an `explain` target stands behind its command
                yield " ".join(item)
            else:
                yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def shipped_texts() -> dict[str, str]:
    """Every checked text by name; each string keeps its own line."""
    texts = {f"lesson {lesson['id']}": "\n".join(strings(dict(lesson))) for lesson in load_lessons()}
    texts.update({f"card {pid}": "\n".join(strings([card.get("use_for", ""), card.get("avoid_for", ""),
                                                   card.get("traits", [])]))
                  for pid, card in PROFILES.items()})
    texts.update({f"recovery {code}": "\n".join(strings(entry.to_dict())) for code, entry in REGISTRY.items()})
    texts.update({f"result {status}": "\n".join(strings(entry.to_dict()))
                  for status, entry in RESULT_STATUS_REGISTRY.items()})
    texts["guide"] = render_guide()
    return texts


def test_every_shipped_command_link_and_explain_target_resolves() -> None:
    texts = shipped_texts()
    assert not {name: faults for name, text in texts.items() if (faults := text_faults(text))}
    joined = "\n".join(texts.values())
    assert guide_commands(joined) and DOC_PATH.findall(joined) and explain_targets(joined)  # the check saw each kind


@pytest.mark.parametrize(("planted", "fault"), [
    ("Run `peerhub diagg --plan` first.", "invalid choice: 'diagg'"),
    ("Run `peerhub diag --plna` first.", "unrecognized arguments: --plna"),
    ('Run `peerhub ask cx "p" --class nope` first.', "invalid choice: 'nope'"),
    ("Run `peerhub explain lessons --since` first.", "expected one argument"),
    ("See docs/no-such-page.md for details.", "missing file: docs/no-such-page.md"),
    ("See docs/commands.md#no-such-anchor.", "missing anchor: docs/commands.md#no-such-anchor"),
    ("Then see peerhub explain no-such-topic.", "unknown explain target: no-such-topic"),
])
def test_a_planted_fault_is_refused(planted: str, fault: str) -> None:
    (found,) = text_faults(planted)
    assert fault in found


def test_a_recover_step_that_names_no_topic_is_refused() -> None:
    entry = {"recover": [{"argv": ["peerhub", "explain", "no-such-topic"], "purpose": "Read it"}]}
    assert text_faults("\n".join(strings(entry))) == ["unknown explain target: no-such-topic"]


@pytest.mark.parametrize("text", [
    "Said another way: check `peerhub diag --plan`, then read docs/commands.md#ask and peerhub explain setup.",
    "Include `peerhub --version` and `peerhub diag --help`.",
    "After upgrading, run `peerhub explain lessons --since <old version>`.",
    "See peerhub explain CODE, peerhub explain <id> and (peerhub explain cx.effort).",
])
def test_rewording_and_placeholders_pass(text: str) -> None:
    assert text_faults(text) == []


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
