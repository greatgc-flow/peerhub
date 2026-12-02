"""One-command consultation (#523): `batch run --prompt-file F --to PEER[:PROFILE]...`."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.extensions import batch


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    monkeypatch.chdir(tmp_path)
    prompt = tmp_path / "review.md"
    prompt.write_text("READ-ONLY. Review this.\n", encoding="utf-8")
    return tmp_path / "store" / "core.db", prompt


def test_prompt_file_and_targets_build_read_only_fresh_tasks(setup: tuple[Path, Path], capsys) -> None:
    db, prompt = setup
    argv = ["--db", str(db), "batch", "run", "--prompt-file", str(prompt), "--to", "cx:cx.astra", "--to", "ag:ag.deepthink",
            "--class", "review", "--timeout-seconds", "1800", "--batch-id", "b1", "--max-parallel", "2", "--dry-run", "--json"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    rows = report["tasks"]
    assert [(row["task_id"], row["peer"], row["profile"], row["writable"]) for row in rows] == [
        ("cx.astra", "cx", "cx.astra", False), ("ag.deepthink", "ag", "ag.deepthink", False)]
    root = (db.parent / "work" / "batch" / "b1").resolve()
    for row in rows:  # one private empty directory per task, under the store
        workspace = Path(row["workspace"])
        assert workspace.parent == root and workspace.name == row["task_id"]
        assert workspace.is_dir() and not any(workspace.iterdir())

    tasks = batch.targets_manifest(prompt, ["cx", "ag:ag.standard"], batch_id="b2", store_dir=db.parent,
                                   task_class="vote", timeout_s=900.0)
    assert [(t.task_id, t.peer, t.profile, t.writable, t.task_class, t.timeout_s) for t in tasks] == [
        ("cx", "cx", None, False, "vote", 900.0), ("ag.standard", "ag", "ag.standard", False, "vote", 900.0)]
    assert tasks[0].prompt == "READ-ONLY. Review this.\n"


@pytest.mark.parametrize("extra, message", [
    (["manifest.json", "--to", "cx"], "either a manifest or --prompt-file with --to"),
    (["--to", "cx"], "either a manifest or --prompt-file with --to"),
    (["--prompt-file", "review.md"], "either a manifest or --prompt-file with --to"),
    (["--prompt-file", "review.md", "--to", "cx", "--to", "cx"], "duplicate task_id 'cx'"),
    (["--prompt-file", "review.md", "--to", "cx:"], "--to needs PEER or PEER:PROFILE"),
    (["--prompt-file", "review.md", "--to", "cx", "--batch-id", ".."], "outside"),
])
def test_consultation_form_refuses_bad_combinations(setup: tuple[Path, Path], capsys, extra: list[str], message: str) -> None:
    db, _ = setup
    argv = ["--db", str(db), "batch", "run", *extra, "--max-parallel", "1", "--dry-run"]
    if "--batch-id" not in extra:
        argv += ["--batch-id", "b1"]
    assert main(argv) != 0
    assert message in capsys.readouterr().err
    assert not (db.parent / "work").exists() and not (db.parent.parent / "batch").exists()  # nothing was created


def test_manifest_only_options_are_refused_with_a_manifest(setup: tuple[Path, Path], capsys) -> None:
    db, _ = setup
    Path("m.json").write_text(json.dumps({"tasks": [{"task_id": "t", "peer": "cx", "prompt": "p"}]}), encoding="utf-8")
    assert main(["--db", str(db), "batch", "run", "m.json", "--class", "vote", "--batch-id", "b1", "--max-parallel", "1",
                 "--dry-run"]) != 0
    assert "--class and --timeout-seconds belong to the --to form" in capsys.readouterr().err


def test_a_non_empty_task_folder_is_refused(setup: tuple[Path, Path]) -> None:
    db, prompt = setup
    folder = db.parent / "work" / "batch" / "b1" / "cx"
    folder.mkdir(parents=True)
    (folder / "left.txt").write_text("x", encoding="utf-8")
    with pytest.raises(batch.ManifestError, match="not empty"):
        batch.targets_manifest(prompt, ["cx"], batch_id="b1", store_dir=db.parent)
