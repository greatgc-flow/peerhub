"""The user-level registry of Claude folders seen by PeerHub runs (#1056)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from peerhub.extensions import lead_registry as lr
from peerhub.extensions.lead_registry import record as real_record  # bound before the autouse fixture patches it

NOW = 1_800_000_000.0


def claude(root: Path, name: str, sessions: bool = True) -> Path:
    folder = root / name
    (folder / "sessions").mkdir(parents=True) if sessions else folder.mkdir(parents=True)
    return folder


def env_for(tmp_path: Path, folder: Path) -> dict[str, str]:
    return {"PEERHUB_CONFIG_HOME": str(tmp_path / "cfg"), "CLAUDE_CONFIG_DIR": str(folder)}


def stored(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / "cfg" / lr.REGISTRY_NAME).read_text(encoding="utf-8"))


def test_a_run_records_only_its_folder_path_and_time_atomically(tmp_path: Path):
    folder = claude(tmp_path, "a")
    assert real_record(env_for(tmp_path, folder), now=NOW) is True
    assert stored(tmp_path) == {"version": 1, "folders": [{"path": str(folder), "seen": NOW}]}
    assert sorted(p.name for p in (tmp_path / "cfg").iterdir()) == [lr.REGISTRY_NAME]  # no staged file left
    assert lr.read(env_for(tmp_path, folder)) == [str(folder)]


def test_a_folder_without_sessions_is_not_recorded(tmp_path: Path):
    assert real_record(env_for(tmp_path, claude(tmp_path, "bare", sessions=False)), now=NOW) is False
    assert real_record(env_for(tmp_path, tmp_path / "absent"), now=NOW) is False
    assert not (tmp_path / "cfg").exists()


def test_a_recent_folder_is_not_rewritten_and_a_stale_one_is_refreshed_without_duplicates(tmp_path: Path):
    folder = claude(tmp_path, "a")
    env = env_for(tmp_path, folder)
    assert real_record(env, now=NOW) is True
    assert real_record(env, now=NOW + 60) is False
    upper = {**env, "CLAUDE_CONFIG_DIR": str(folder).upper() if os.name == "nt" else str(folder)}
    assert real_record(upper, now=NOW + lr.REFRESH_S + 1) is True
    folders = stored(tmp_path)["folders"]
    assert isinstance(folders, list) and len(folders) == 1 and folders[0]["seen"] == NOW + lr.REFRESH_S + 1


def test_folders_that_vanish_or_lose_sessions_are_pruned_on_read_and_write(tmp_path: Path):
    a, b, c = claude(tmp_path, "a"), claude(tmp_path, "b"), claude(tmp_path, "c")
    for offset, folder in enumerate((a, b, c)):
        real_record(env_for(tmp_path, folder), now=NOW + offset)
    assert lr.read(env_for(tmp_path, a)) == [str(c), str(b), str(a)]  # newest first
    (b / "sessions").rmdir()
    (c / "sessions").rmdir()
    c.rmdir()
    assert lr.read(env_for(tmp_path, a)) == [str(a)]
    d = claude(tmp_path, "d")
    real_record(env_for(tmp_path, d), now=NOW + 10)
    assert [item["path"] for item in stored(tmp_path)["folders"]] == [str(d), str(a)]  # type: ignore[index]


def test_the_registry_keeps_the_newest_cap_folders(tmp_path: Path):
    folders = [claude(tmp_path, f"f{i:02}") for i in range(lr.REGISTRY_CAP + 3)]
    for offset, folder in enumerate(folders):
        real_record(env_for(tmp_path, folder), now=NOW + offset)
    kept = lr.read(env_for(tmp_path, folders[0]))
    assert len(kept) == lr.REGISTRY_CAP and kept[0] == str(folders[-1]) and str(folders[2]) not in kept


def test_a_damaged_or_hostile_registry_is_an_empty_one_and_is_replaced(tmp_path: Path):
    folder = claude(tmp_path, "a")
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    for content in ("{not json", json.dumps({"folders": [{"path": "relative", "seen": NOW}, {"path": str(folder)},
                                                          {"path": str(folder), "seen": True}, "x"]})):
        target.write_text(content, encoding="utf-8")
        assert lr.read(env_for(tmp_path, folder)) == []
    target.write_bytes(b" " * (lr.REGISTRY_MAX_BYTES + 1))
    assert lr.read(env_for(tmp_path, folder)) == []
    assert real_record(env_for(tmp_path, folder), now=NOW) is True
    assert lr.read(env_for(tmp_path, folder)) == [str(folder)]


def test_a_write_failure_never_raises(tmp_path: Path):
    folder = claude(tmp_path, "a")
    blocker = tmp_path / "cfg"
    blocker.write_text("a file where the config folder should be", encoding="utf-8")
    assert real_record(env_for(tmp_path, folder), now=NOW) is False
