"""The user-level registry of Claude folders seen by PeerHub runs (#1056)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from peerhub.extensions import lead_registry as lr
from peerhub.extensions.lead_registry import record as real_record  # bound before the autouse fixture patches it
from peerhub.extensions.lead_sessions import lead_dirs as real_lead_dirs  # likewise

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
    info = os.lstat(folder)
    assert stored(tmp_path) == {"version": 1, "folders": [{"path": str(folder), "seen": NOW, "dev": info.st_dev,
                                                           "ino": info.st_ino}]}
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


def test_network_device_and_dotted_paths_are_never_probed(tmp_path: Path, monkeypatch):
    folder = claude(tmp_path, "a")
    hostile = ["\\\\host\\share\\claude", "//host/share/claude", "\\\\?\\C:\\claude", "\\\\.\\C:\\claude",
               str(folder / ".." / "a"), str(folder) + "\0x"]
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"folders": [{"path": p, "seen": NOW} for p in hostile]}), encoding="utf-8")
    probed: list[str] = []
    real_lstat = os.lstat
    monkeypatch.setattr(lr.os, "lstat", lambda p, *a, **k: probed.append(str(p)) or real_lstat(p, *a, **k))
    assert lr.read(env_for(tmp_path, folder)) == []
    assert probed == [str(target)]  # only the registry file itself
    assert real_record({**env_for(tmp_path, folder), "CLAUDE_CONFIG_DIR": "\\\\host\\share\\claude"}, now=NOW) is False


def test_overflowing_infinite_or_deeply_nested_entries_are_an_empty_registry(tmp_path: Path):
    folder = claude(tmp_path, "a")
    sibling = claude(tmp_path, "sibling")
    info = os.lstat(folder)
    sib_info = os.lstat(sibling)
    sib_entry = json.dumps({"path": str(sibling), "seen": NOW, "dev": sib_info.st_dev, "ino": sib_info.st_ino})
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    for bad_seen in ("1" + "0" * 400, "Infinity"):
        content = '{"folders": [{"path": %s, "seen": %s, "dev": %d, "ino": %d}, %s]}' % (
            json.dumps(str(folder)), bad_seen, info.st_dev, info.st_ino, sib_entry)
        assert len(content) <= lr.REGISTRY_MAX_BYTES
        target.write_text(content, encoding="utf-8")
        assert lr.read(env_for(tmp_path, folder)) == [str(sibling)]
    nested = "[" * 30_000 + "]" * 30_000  # under the size cap, so the decoder itself meets the depth
    assert len(nested) <= lr.REGISTRY_MAX_BYTES
    target.write_text(nested, encoding="utf-8")
    assert lr.read(env_for(tmp_path, folder)) == []


def test_a_decoder_depth_failure_leaves_the_environment_leads(tmp_path: Path, monkeypatch):
    folder = claude(tmp_path, "a")
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    target.write_text("[" * 30_000 + "]" * 30_000, encoding="utf-8")
    decoded: list[int] = []
    real_loads = lr.json.loads
    monkeypatch.setattr(lr.json, "loads", lambda raw: decoded.append(len(raw)) or real_loads(raw))
    env = env_for(tmp_path, folder)
    assert lr.read(env) == [] and decoded == [60_000]
    assert real_lead_dirs(env, lr.read(env)) == [str(folder)]  # the environment folder is still read


def test_the_staging_write_never_opens_a_planted_name(tmp_path: Path):
    folder = claude(tmp_path, "a")
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    planted = cfg / f"{lr.REGISTRY_NAME}.{os.getpid()}.tmp"  # the old predictable name, aliased to the sentinel
    os.link(sentinel, planted)
    assert real_record(env_for(tmp_path, folder), now=NOW) is True
    assert sentinel.read_text(encoding="utf-8") == "keep" and planted.exists()
    assert sorted(p.name for p in cfg.iterdir()) == sorted([lr.REGISTRY_NAME, planted.name])


def test_a_group_or_world_writable_registry_is_ignored(tmp_path: Path, monkeypatch):
    # The POSIX rule, run on every platform by giving `os` a getuid: owner must match, no group or world write bit.
    def info(uid: int, mode: int) -> os.stat_result:
        return os.stat_result((stat.S_IFREG | mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))
    monkeypatch.setattr(lr.os, "getuid", lambda: 4242, raising=False)
    assert lr._private(info(4242, 0o600)) and lr._private(info(4242, 0o644))
    assert not lr._private(info(4242, 0o620)) and not lr._private(info(4242, 0o602)) and not lr._private(info(7, 0o600))
    folder = claude(tmp_path, "a")
    assert real_record(env_for(tmp_path, folder), now=NOW) is True
    monkeypatch.setattr(lr.os, "getuid", lambda: 2**31 - 7, raising=False)  # the file is owned by someone else
    assert lr.read(env_for(tmp_path, folder)) == []


@pytest.mark.parametrize(("argv", "rc", "registers"), [
    (["ask", "cx", "hello"], 0, True),
    (["ask", "cx", "hello"], 1, False),
    (["ask", "cx", "hello", "--dry-run"], 0, False),
    (["batch", "--help"], None, False),
    (["run", "inbox"], 0, False),
    (["monitor", "--snapshot"], 0, False),
    (["diag", "health"], 0, False),
    (["review", "summary", "x.txt"], 0, False),
])
def test_only_a_completed_ask_registers_the_folder(argv: list[str], rc: int | None, registers: bool, monkeypatch):
    from peerhub.cli import app
    calls: list[object] = []
    monkeypatch.setattr(lr, "record", lambda env, **kw: calls.append(env) or True)
    monkeypatch.setattr(app, "_report_command_missing_store", lambda args: False)
    monkeypatch.setattr(app, "_dispatch_command", lambda args, parser: rc)
    if rc is None:
        with pytest.raises(SystemExit):
            app.main(argv)
    else:
        assert app.main(argv) == rc
    assert bool(calls) is registers


def _link(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_folder_behind_a_link_is_stored_by_its_real_path_and_a_retargeted_spelling_is_never_read(tmp_path: Path):
    private, other = claude(tmp_path, "private"), claude(tmp_path, "other")
    shared = tmp_path / "shared"
    shared.mkdir()
    _link(shared / "claude", private)
    assert real_record(env_for(tmp_path, shared / "claude"), now=NOW) is True
    assert [item["path"] for item in stored(tmp_path)["folders"]] == [os.path.realpath(private)]  # type: ignore[index]
    (shared / "claude").rmdir() if os.name == "nt" else (shared / "claude").unlink()
    _link(shared / "claude", other)  # another principal retargets the shared link
    assert lr.read(env_for(tmp_path, other)) == [os.path.realpath(private)]  # the untouched registry is unaffected
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    info = os.stat(other)
    target.write_text(json.dumps({"folders": [{"path": str(shared / "claude"), "seen": NOW, "dev": info.st_dev,
                                                "ino": info.st_ino}]}), encoding="utf-8")
    assert lr.read(env_for(tmp_path, private)) == []  # a linked spelling is never admitted


def test_a_network_drive_is_never_probed(tmp_path: Path, monkeypatch):
    folder = claude(tmp_path, "a")
    monkeypatch.setattr(lr, "_remote_drive", lambda path: True)
    probed: list[str] = []
    monkeypatch.setattr(lr.os, "lstat", lambda p, *a, **k: probed.append(str(p)) or os.stat(p))
    assert lr.has_sessions(str(folder)) is False and probed == []
    assert real_record(env_for(tmp_path, folder), now=NOW) is False and probed == []


def test_a_different_folder_at_the_registered_path_is_dropped(tmp_path: Path):
    parent = tmp_path / "shared-parent"
    parent.mkdir()
    folder = claude(parent, "claude")
    assert real_record(env_for(tmp_path, folder), now=NOW) is True
    assert lr.read(env_for(tmp_path, folder)) == [str(folder)]
    folder.rename(parent / "moved")  # another principal renames the folder and installs a real one at the old path
    claude(parent, "claude")
    assert lr.read(env_for(tmp_path, parent / "moved")) == []


def test_an_entry_without_the_folder_identity_is_not_read(tmp_path: Path):
    folder = claude(tmp_path, "a")
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"folders": [{"path": str(folder), "seen": NOW}]}), encoding="utf-8")
    assert lr.read(env_for(tmp_path, folder)) == []
    assert real_record(env_for(tmp_path, folder), now=NOW) is True and lr.read(env_for(tmp_path, folder)) == [str(folder)]


def test_a_junction_above_the_folder_stops_before_lstat_below_it_and_realpath(tmp_path: Path, monkeypatch):
    real_parent = tmp_path / "real_parent"
    folder = claude(real_parent, "claude")
    shared = tmp_path / "shared"
    shared.mkdir()
    _link(shared / "sub", real_parent)
    aliased = shared / "sub" / "claude"
    info = os.lstat(folder)
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"folders": [{"path": str(aliased), "seen": NOW, "dev": info.st_dev,
                                                "ino": info.st_ino}]}), encoding="utf-8")
    probed: list[str] = []
    real_lstat = os.lstat
    real_calls: list[str] = []
    real_realpath = os.path.realpath
    monkeypatch.setattr(lr.os, "lstat", lambda p, *a, **k: probed.append(str(p)) or real_lstat(p, *a, **k))
    monkeypatch.setattr(lr.os.path, "realpath", lambda p: real_calls.append(str(p)) or real_realpath(p))
    assert lr.read(env_for(tmp_path, folder)) == []
    assert not any(os.path.normcase(str(aliased)) in os.path.normcase(p) for p in probed)
    assert real_calls == []


def test_a_link_above_the_folder_stops_before_lstat_below_it_and_realpath_mocked(tmp_path: Path, monkeypatch):
    parent = tmp_path / "parent"
    folder = claude(parent, "claude")
    probed: list[str] = []
    real_lstat = os.lstat
    real_calls: list[str] = []
    real_realpath = os.path.realpath
    monkeypatch.setattr(lr.os, "lstat", lambda p, *a, **k: probed.append(str(p)) or real_lstat(p, *a, **k))
    monkeypatch.setattr(lr, "_is_link", lambda p, info: os.path.normcase(p) == os.path.normcase(str(parent)))
    monkeypatch.setattr(lr.os.path, "realpath", lambda p: real_calls.append(str(p)) or real_realpath(p))
    assert lr.identity(str(folder)) is None
    assert not any(os.path.normcase(str(folder)) in os.path.normcase(p) for p in probed)
    assert real_calls == []


def test_overlapping_registrations_keep_both_entries(tmp_path: Path, monkeypatch):
    a, b = claude(tmp_path, "a"), claude(tmp_path, "b")
    env_a, env_b = env_for(tmp_path, a), env_for(tmp_path, b)
    real_dump = lr.json.dump
    triggered = False

    def overlapping_dump(obj, fp, **kw):
        nonlocal triggered
        if not triggered:
            triggered = True
            assert real_record(env_b, now=NOW + 1) is True
        return real_dump(obj, fp, **kw)

    monkeypatch.setattr(lr.json, "dump", overlapping_dump)
    assert real_record(env_a, now=NOW) is True
    assert set(lr.read(env_a)) == {str(a), str(b)}


def test_read_and_prune_bound_lstat_probes_at_the_cap(tmp_path: Path, monkeypatch):
    folders = [claude(tmp_path, f"f{i:02}") for i in range(lr.REGISTRY_CAP + 5)]
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    entries = []
    for offset, folder in enumerate(folders):
        info = os.lstat(folder)
        entries.append({"path": str(folder), "seen": NOW + offset, "dev": info.st_dev, "ino": info.st_ino})
    target.write_text(json.dumps({"folders": entries}), encoding="utf-8")

    probed_folders: list[str] = []
    real_identity = lr.identity
    monkeypatch.setattr(lr, "identity", lambda p: probed_folders.append(p) or real_identity(p))
    kept = lr.read(env_for(tmp_path, folders[0]))
    assert len(kept) == lr.REGISTRY_CAP
    assert len(probed_folders) == lr.REGISTRY_CAP


def test_zero_inode_is_rejected(tmp_path: Path, monkeypatch):
    folder = claude(tmp_path, "a")
    target = tmp_path / "cfg" / lr.REGISTRY_NAME
    target.parent.mkdir(parents=True)
    info = os.lstat(folder)
    target.write_text(json.dumps({"folders": [{"path": str(folder), "seen": NOW, "dev": info.st_dev, "ino": 0}]}),
                      encoding="utf-8")
    assert lr.read(env_for(tmp_path, folder)) == []

    real_lstat = os.lstat

    def zero_ino_lstat(p, *a, **k):
        res = real_lstat(p, *a, **k)
        if os.path.normcase(str(p)) == os.path.normcase(str(folder)):
            return os.stat_result((res.st_mode, 0, res.st_dev, res.st_nlink, res.st_uid, res.st_gid,
                                   res.st_size, res.st_atime, res.st_mtime, res.st_ctime))
        return res

    monkeypatch.setattr(lr.os, "lstat", zero_ino_lstat)
    assert lr.identity(str(folder)) is None
    assert real_record(env_for(tmp_path, folder), now=NOW) is False
