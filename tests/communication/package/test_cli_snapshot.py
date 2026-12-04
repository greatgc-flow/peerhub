from pathlib import Path

from tools import cli_snapshot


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


def test_check_matches_committed_snapshot(capsys):
    assert cli_snapshot.main(["--check"]) == 0
    assert capsys.readouterr().out == ""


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
