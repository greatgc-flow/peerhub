import argparse
import json
from pathlib import Path

import pytest

from tools import cli_snapshot, command_inventory


def test_normalize_removes_volatile_fields():
    output = (
        "\x1b[31mUsage:\x1b[0m /fixture/work/peerhub  \r\n"
        "Store: /fixture/work/.peerhub/core.db\r\n"
        "Built 2026-12-03T12:34:56.123+00:00 with v0.30.5rc1, elapsed: 15.2 ms\r\n"
        "Exit code 7, timeout 20s\r\n"
    )
    assert cli_snapshot.normalize(output, {Path("/fixture/work"): "<ROOT>"}) == (
        "Usage: <ROOT>/peerhub\n"
        "Store: <ROOT>/.peerhub/core.db\n"
        "Built <DATE> with <VERSION>, elapsed: <TIME>\n"
        "Exit code 7, timeout 20s\n"
    )


def test_normalize_paths_keeps_release_path_spellings_distinct_from_snapshot():
    root = Path.cwd() / "workspace é"
    child = root / "state" / "core.db"
    output = "\n".join((str(child), child.as_uri(), json.dumps(str(child))))
    release_rule = cli_snapshot.path_pattern(root, serialized=True)
    label = "<ROOT>/state/core.db"
    assert cli_snapshot.normalize_paths(output, [(release_rule, "<ROOT>")]) == (
        f'{label}\n{label}\n"{label}"'
    )
    assert cli_snapshot.normalize(child.as_uri(), {root: "<ROOT>"}) == child.as_uri() + "\n"


def test_help_paths_include_nested_group_and_leaf_aliases():
    parser = argparse.ArgumentParser()
    group = parser.add_subparsers().add_parser("group", aliases=["g"])
    group.add_subparsers().add_parser("leaf", aliases=["l"])

    assert list(command_inventory.help_paths(parser)) == [
        (), ("group",), ("group", "leaf"), ("group", "l"), ("g",), ("g", "leaf"), ("g", "l"),
    ]


def test_check_matches_committed_snapshot(capsys):
    assert cli_snapshot.main(["--check"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(("command", "required"), [
    ("account", "{bind,list,show}"),
    ("batch", "{run}"),
    ("run", "{submit,inbox,await,ack,work}"),
    ("followup", "{enqueue,list,show,revise,cancel,import}"),
    ("profile", "{list,show,stats,check}"),
    ("session", "{list,show}"),
    ("observation", "{refresh}"),
    ("outcome", "ask_id, {accepted,rejected,retried}"),
])
def test_missing_command_names_accepted_values(command, required, capsys):
    from peerhub.cli.app import main

    with pytest.raises(SystemExit) as exc:
        main([command])
    assert exc.value.code == 2
    assert f"the following arguments are required: {required}" in capsys.readouterr().err


def test_help_rows_from_issue_877_stay_fixed():
    outputs = cli_snapshot.capture()
    for name in ("help/diag-quota.txt", "help/diag-running.txt"):
        assert "6 unsupported store schema version." in " ".join(outputs[name].split()), name
    lines = outputs["help/monitor-inspect-efficiency.txt"].splitlines()
    assert any("`peerhub monitor --expand`" in line for line in lines)
    assert all(line.count("`") % 2 == 0 for line in lines)


@pytest.mark.parametrize("json_output", [False, True])
def test_alias_that_differs_from_its_lesson_fails_capture(monkeypatch, json_output):
    """D8: an alias golden is one line, so capture itself compares the alias with its lesson."""
    from peerhub.cli import explain_cmd

    real = explain_cmd.run_explain

    def differs(args):
        status = real(args)
        if args.code == ["onboarding"] and args.json is json_output:
            print("planted difference")
        return status

    monkeypatch.setattr(explain_cmd, "run_explain", differs)
    with pytest.raises(RuntimeError, match="peerhub explain onboarding differs from explain setup"):
        cli_snapshot.capture()


def test_capture_holds_the_guide_and_one_line_per_alias():
    from peerhub.cli.guide import render_guide

    outputs = cli_snapshot.capture()
    assert outputs["guide.txt"] == cli_snapshot.normalize(render_guide(), {})
    assert outputs["explain/onboarding.txt"] == "same output as explain setup\n"
    assert outputs["explain/setup.txt"].startswith("setup:")


def test_check_prints_only_changed_outputs(monkeypatch, capsys):
    outputs = cli_snapshot.capture()
    outputs["help/peerhub.txt"] = "Changed root help\n"
    outputs["help/new-command.txt"] = "Added help\n"
    del outputs["explain/lessons.txt"]
    monkeypatch.setattr(cli_snapshot, "capture", lambda: outputs)

    assert cli_snapshot.main(["--check"]) == 1
    diff = capsys.readouterr().out
    assert "--- a/help/peerhub.txt\n+++ b/help/peerhub.txt\n" in diff
    assert "+Changed root help\n" in diff
    assert "--- /dev/null\n+++ b/help/new-command.txt\n" in diff
    assert "--- a/explain/lessons.txt\n+++ /dev/null\n" in diff
    assert sum(line.startswith("--- ") for line in diff.splitlines()) == 3
