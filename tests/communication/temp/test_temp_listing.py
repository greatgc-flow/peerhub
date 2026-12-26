"""Contract for the read-only `peerhub temp [--json]` command (exit 0, 2, or 4).

`peerhub.core.temp_names` exports ASK, PYTEST, TMP, PYCACHE, SCHEMA, AG, GATE,
PROOF and JOB (each `peerhub-<lowercase name>-`), LABELS (prefix to lowercase
label), and temp_candidates() -> list[str] (absolute, ordered, existence unfiltered).
`peerhub.core.temp_listing.list_temp(candidates=None, *, max_records=200_000,
max_seconds=30.0, clock=time.monotonic) -> dict` returns roots (path, state), roots_skipped (path, reason),
entries (path, label, kind, bytes, age_seconds, state), totals (by label, with
count, bytes, complete), incomplete and ownership_proven. CLI JSON uses that shape.
"""

from __future__ import annotations

import ast
import builtins
import ctypes
import io
import json
import os
import re
import shlex
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from peerhub.cli.app import main
from peerhub.core import temp_listing, temp_names
from peerhub.extensions.adapters import ask_scratch


LABELS = ("ask", "pytest", "tmp", "pycache", "schema", "ag", "gate", "proof", "job")
TEMP_VARS = ("TMPDIR", "TEMP", "TMP")
OWNERSHIP = "Listed by name only: a name does not prove PeerHub made it or that it is unused. Nothing was removed."


def _temp_env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name in TEMP_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(tempfile, "tempdir", None)


def _narrow(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    def candidates() -> list[str]:
        return [str(path) for path in paths]

    monkeypatch.setattr(temp_names, "temp_candidates", candidates)
    if hasattr(temp_listing, "temp_candidates"):
        monkeypatch.setattr(temp_listing, "temp_candidates", candidates)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path.resolve() / "temp"
    root.mkdir()
    _temp_env(monkeypatch, TMPDIR=str(root), TEMP=str(root), TMP=str(root))
    _narrow(monkeypatch, root)
    return root


def _entries(report: dict[str, Any]) -> dict[str, Any]:
    return {Path(row["path"]).name: row for row in report["entries"]}


def test_ag_probe_scratch_is_listed_by_name_without_removal(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folders = [root / f"{prefix}sample" for prefix in (temp_names.AG_HOME, temp_names.AG_DENY)]
    with ExitStack() as stack:
        markers = []
        for folder in folders:
            folder.mkdir()
            marker = folder / "marker"
            marker.write_bytes(b"active")
            markers.append(stack.enter_context(marker.open("rb")))
        assert main(["temp", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert {row["path"]: row["label"] for row in report["entries"]} == {str(path): "ag" for path in folders}
        assert report["ownership_proven"] is False
        assert all((folder / "marker").is_file() for folder in folders)
        assert all(marker.read() == b"active" for marker in markers)


def _with_inode(info: os.stat_result, inode: int) -> os.stat_result:
    attributes = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
    attributes["st_ino"] = inode
    return cast(os.stat_result, SimpleNamespace(**attributes))


class _Scan:
    def __init__(self, records: Iterator[os.DirEntry[str]], close: Callable[[], None]) -> None:
        self.records = records
        self.close = close

    def __iter__(self) -> _Scan:
        return self

    def __next__(self) -> os.DirEntry[str]:
        return next(self.records)

    def __enter__(self) -> _Scan:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _stat_faults(monkeypatch: pytest.MonkeyPatch, faults: dict[Path, Callable[[], os.stat_result]]) -> None:
    """Inject the same no-follow fault through either metadata interface."""
    lstat, scandir = os.lstat, os.scandir

    def inject(path: Path, read: Callable[[], os.stat_result]) -> os.stat_result:
        return faults.get(path, read)()

    def fake_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if isinstance(path, (str, Path)):
            return inject(Path(path), lambda: lstat(path, *args, **kwargs))
        return lstat(path, *args, **kwargs)

    def replace(entry: os.DirEntry[str]) -> os.DirEntry[str]:
        if Path(entry.path) not in faults:
            return entry
        record = Mock(wraps=entry, path=entry.path, stat=lambda **kw: inject(Path(entry.path), lambda: entry.stat(**kw)))
        record.name = entry.name
        return record

    def fake_scandir(path: Any = ".") -> Any:
        records = scandir(path)
        return _Scan((replace(entry) for entry in records), records.close)

    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(os, "scandir", fake_scandir)


def test_all_shared_prefixes_and_only_those_prefixes(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prefixes = {f"peerhub-{label}-": label for label in LABELS}
    assert temp_names.LABELS == prefixes
    now = time.time()
    for index, (prefix, label) in enumerate(prefixes.items(), 1):
        assert getattr(temp_names, label.upper()) == prefix
        path = root / f"{prefix}sample"
        if label != "job":
            path.mkdir()
            path /= "data"
        path.write_bytes(b"x" * index)
        modified = now + 600 if label == "job" else now - 120
        os.utime(path, (modified, modified))
        if label != "job":
            os.utime(path.parent, (now - 600, now - 600))
    unrelated = root / "peerhub-batch-ignore"
    unrelated.mkdir()
    (root / "x-peerhub-ask-ignore").touch()

    def unexpected_stat() -> os.stat_result:
        pytest.fail("unrelated record was inspected")

    _stat_faults(monkeypatch, {unrelated: unexpected_stat})
    report = temp_listing.list_temp([str(root), str(root / "missing"), str(root / ".")])
    rows = _entries(report)
    assert set(report) == {"roots", "roots_skipped", "entries", "totals", "incomplete", "ownership_proven"}
    assert report["roots_skipped"] == []
    assert report["roots"] == [{"path": str(root), "state": "ok"}]
    assert report["incomplete"] is False and report["ownership_proven"] is False
    assert set(rows) == {f"{prefix}sample" for prefix in prefixes}
    for index, (prefix, label) in enumerate(prefixes.items(), 1):
        row = rows[f"{prefix}sample"]
        age = row["age_seconds"]
        assert age == 0 if label == "job" else 119 <= age <= 130
        assert row == {"path": str(root / f"{prefix}sample"), "label": label, "bytes": index,
                       "kind": "file" if label == "job" else "folder", "age_seconds": age, "state": "ok"}
        assert report["totals"][label] == {"count": 1, "bytes": index, "complete": True}


def test_lookalike_and_text_escaping(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    control = "\x85" if os.name == "nt" else "\x1b"
    name = f"peerhub-ask-start{control}{'x' * 140}-tail"
    (root / name).mkdir()
    (root / name / "user-document.txt").write_text("user data", encoding="utf-8")
    (root / f"peerhub-job-short{control}end").touch()

    assert main(["temp"]) == 0
    output = capsys.readouterr().out
    assert " ".join(output.split()).endswith(OWNERSHIP)
    assert "user-document.txt" not in output
    assert control not in output and "short" in output and "end" in output
    assert "peerhub-ask-start" in output and "-tail" in output
    assert all(len(line) <= 80 for line in output.splitlines())
    with pytest.raises(SystemExit) as usage:
        main(["temp", "--invalid-temp-option"])
    assert usage.value.code == 2


def test_nonsymlink_reparse_record_is_a_leaf(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = root / "peerhub-ask-reparse"
    path.mkdir()
    (path / "hidden-data").write_bytes(b"x" * 8192)
    info = path.lstat()
    attributes = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
    attributes.update(st_file_attributes=getattr(info, "st_file_attributes", 0) | stat.FILE_ATTRIBUTE_REPARSE_POINT,
                      st_reparse_tag=0x8000001B)  # IO_REPARSE_TAG_APPEXECLINK, neither symlink nor junction.
    reparse = cast(os.stat_result, SimpleNamespace(**attributes))
    _stat_faults(monkeypatch, {path: lambda: reparse})
    scandir = os.scandir

    def refuse_target(target: Any = ".") -> Any:
        assert target != str(path) and target != path
        return scandir(target)

    monkeypatch.setattr(os, "scandir", refuse_target)
    row = _entries(temp_listing.list_temp())[path.name]
    assert (row["kind"], row["bytes"], row["state"]) == ("link", info.st_size, "ok")


def test_links_at_root_entry_and_inside(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    (outside / "data").write_bytes(b"x" * 65536)
    (outside / "subdir").mkdir()
    folder = root / "peerhub-ask-folder"
    folder.mkdir()
    (folder / "data").write_bytes(b"foo")
    linked_root, entry, inner = root.parent / "linked-root", root / "peerhub-tmp-link", folder / "inside"
    for link in (linked_root, entry, inner):
        if os.name == "nt":
            from _winapi import CreateJunction  # pyright: ignore[reportAttributeAccessIssue]

            CreateJunction(str(outside), str(link))
        else:
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("#1285: symlink creation unavailable on this filesystem or account")
    roots = [str(linked_root), str(root)]
    expected = ["linked", "ok"]
    if os.name == "nt":
        roots.append(str(linked_root / "subdir"))
        expected.append("linked")
        # A loopback UNC candidate exercises lexical rejection without using a remote host.
        roots.append(r"\\127.0.0.1\peerhub-temp-test\candidate")
        expected.append("network")

    scandir, lstat = os.scandir, os.lstat

    def no_unc(path: Any, read: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        assert not isinstance(path, (str, Path)) or "127.0.0.1" not in str(path)
        return read(path, *args, **kwargs)

    def guarded_scan(path: Any = ".") -> Any:
        assert path not in {p for target in (outside, linked_root, linked_root / "subdir", entry, inner)
                            for p in (target, str(target))}
        records = no_unc(path, scandir)
        if path not in (folder, str(folder)):
            return records

        def guard(record: os.DirEntry[str]) -> os.DirEntry[str]:
            if record.name != inner.name:
                return record

            def metadata(*, follow_symlinks: bool = True) -> os.stat_result:
                assert not follow_symlinks, "inner link metadata must not follow its target"
                return inner.lstat()

            guarded = Mock(wraps=record, path=record.path, stat=metadata)
            guarded.name = record.name
            return guarded

        return _Scan((guard(record) for record in records), records.close)

    if os.name == "nt":
        load = getattr(ctypes, "WinDLL")

        def kernel(*args: Any, **kwargs: Any) -> Any:
            dll = load(*args, **kwargs)
            dll.GetFileAttributesW.restype = ctypes.c_uint32
            for name in ("GetDriveTypeW", "GetFileAttributesW"):
                call = getattr(dll, name, None)
                if call is not None:
                    setattr(dll, name, Mock(side_effect=lambda path, call=call: no_unc(path, call)))
            return dll

        monkeypatch.setattr(ctypes, "WinDLL", kernel)
    monkeypatch.setattr(os, "scandir", guarded_scan)
    monkeypatch.setattr(os, "lstat", lambda path, *args, **kwargs: no_unc(path, lstat, *args, **kwargs))
    report = temp_listing.list_temp(roots)
    assert report["roots"] == [{"path": path, "state": state} for path, state in zip(roots, expected, strict=True)]
    assert report["roots_skipped"] == [{"path": path, "reason": state}
                                       for path, state in zip(roots, expected, strict=True) if state != "ok"]
    assert all(total["complete"] for total in report["totals"].values())
    rows = _entries(report)
    assert set(rows) == {entry.name, folder.name}
    assert (rows[entry.name]["kind"], rows[entry.name]["bytes"]) == ("link", entry.lstat().st_size)
    assert (rows[folder.name]["state"], rows[folder.name]["bytes"]) == ("ok", 3 + inner.lstat().st_size)


def test_denied_and_vanished_records_keep_the_rest(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    folder, denied, vanished, good = (root / f"peerhub-ask-{name}" for name in ("folder", "denied", "gone", "good"))
    denied_root = root.parent / "denied-root"
    denied_root.mkdir()
    folder.mkdir()
    child = folder / "denied-child"
    for path in (denied, vanished, child):
        path.touch()
    (folder / "counted").write_bytes(b"abc")
    good.write_bytes(b"abcd")

    def refuse() -> os.stat_result:
        raise PermissionError

    def disappear() -> os.stat_result:
        raise FileNotFoundError

    _stat_faults(monkeypatch, {denied: refuse, vanished: disappear, child: refuse})
    scandir = os.scandir

    def deny_root(path: Any = ".") -> Any:
        if path == denied_root or path == str(denied_root):
            raise PermissionError
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny_root)
    _narrow(monkeypatch, denied_root, root)
    assert main(["temp", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["roots"] == [{"path": str(denied_root), "state": "unreadable"},
                               {"path": str(root), "state": "ok"}]
    rows = _entries(report)
    for path in (denied, vanished):
        assert rows[path.name] == {"path": str(path), "label": "ask", "kind": "unknown",
                                   "bytes": None, "age_seconds": None, "state": "unreadable"}
    assert (rows[folder.name]["state"], rows[folder.name]["bytes"]) == ("unreadable", 3)
    assert (rows[good.name]["state"], rows[good.name]["bytes"]) == ("ok", 4)
    assert report["totals"]["ask"] == {"count": 4, "bytes": 7, "complete": False}
    assert main(["temp"]) == 0
    output = capsys.readouterr().out
    assert all(re.search(rf">=\s*{size}\b", output) for size in (3, 7))
    assert "Not searched: 1 root(s)\n  cannot be read" in output
    assert "are not listed or counted; totals cover the searched roots." in " ".join(output.split())
    assert "lower bounds" in output
    _narrow(monkeypatch, denied_root)
    assert main(["temp", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["roots"] == [{"path": str(denied_root), "state": "unreadable"}]


@pytest.mark.parametrize("limit", ["records", "seconds"])
def test_root_budget_counts_unrelated_and_stops_before_next_record(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], limit: str,
) -> None:
    later = root.parent / "later"
    later.mkdir()
    (root / "a-unrelated").touch()
    (root / "peerhub-job-kept").write_bytes(b"abcde")
    (root / "peerhub-tmp-unread").mkdir()
    scandir = os.scandir
    seen: list[str] = []

    def limited_scan(path: Any = ".") -> Any:
        assert path not in (later, str(later), root / "peerhub-tmp-unread", str(root / "peerhub-tmp-unread"))
        if path not in (root, str(root)):
            return scandir(path)
        with scandir(path) as records:
            ordered = sorted(records, key=lambda row: row.name)

        def read() -> Iterator[os.DirEntry[str]]:
            for record in ordered:
                assert len(seen) < 2, "requested a record after the limit"
                seen.append(record.name)
                yield record

        return _Scan(read(), lambda: None)

    def check(report: dict[str, Any], *, later_root: bool) -> None:
        assert report["incomplete"] is True
        assert report["roots"] == ([{"path": str(root), "state": "cut"}]
                                   + ([{"path": str(later), "state": "not_read"}] if later_root else []))
        assert report["roots_skipped"] == ([{"path": str(later), "reason": "not_read"}] if later_root else [])
        assert [(Path(row["path"]).name, row["state"], row["bytes"]) for row in report["entries"]] == [
            ("peerhub-job-kept", "ok", 5),
        ]
        assert report["totals"]["job"] == {"count": 1, "bytes": 5, "complete": False}
        assert set(report["totals"]) == set(LABELS)
        assert all(total["complete"] is False for total in report["totals"].values())
        assert seen == ["a-unrelated", "peerhub-job-kept"]

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", limited_scan)
        if limit == "seconds":
            check(temp_listing.list_temp([str(root), str(later)], max_seconds=1,
                                         clock=lambda: float(len(seen) >= 2)), later_root=True)
            return
        check(temp_listing.list_temp([str(root), str(later)], max_records=2), later_root=True)
        # Exercise command rendering/exit with the same small budget through the public function default.
        defaults = temp_listing.list_temp.__kwdefaults__
        assert defaults is not None
        patch.setitem(defaults, "max_records", 2)
        seen.clear()
        assert main(["temp", "--json"]) == 0
        check(json.loads(capsys.readouterr().out), later_root=False)
        seen.clear()
        assert main(["temp"]) == 0
    output = capsys.readouterr().out.casefold()
    assert re.search(r">=\s*5\b", output)
    assert all(fragment in output for fragment in ("may be incomplete", "limit", "entries", "bytes"))


def test_budget_cuts_sizing_after_root_enumeration(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    later = root.parent / "later"
    later.mkdir()
    folder = root / "peerhub-tmp-big"
    folder.mkdir()
    for name in ("a", "b", "c"):
        (folder / name).write_bytes(b"abc")
    scandir = os.scandir
    opened: list[Path] = []
    inner_reads: list[str] = []

    def counted_scan(path: Any = ".") -> Any:
        opened.append(Path(path))
        records = scandir(path)
        if Path(path) != folder:
            return records

        def read() -> Iterator[os.DirEntry[str]]:
            for record in records:
                assert not inner_reads, "requested a record after the limit"
                inner_reads.append(record.name)
                yield record

        return _Scan(read(), records.close)

    monkeypatch.setattr(os, "scandir", counted_scan)
    report = temp_listing.list_temp([str(root), str(later)], max_records=2)
    assert opened == [root, later, folder] and len(inner_reads) == 1
    assert report["incomplete"] is True
    row = _entries(report)[folder.name]
    assert (row["state"], row["bytes"]) == ("cut", 3)
    assert report["totals"]["tmp"] == {"count": 1, "bytes": 3, "complete": False}


@pytest.mark.parametrize("variable,value", [("TMPDIR", "relative"), ("TEMP", "relative"), ("TMP", "relative"),
                                            ("TMPDIR", ".")])
def test_candidates_include_creator_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str,
) -> None:
    cwd = tmp_path.resolve()
    expected = cwd / value
    expected.mkdir(exist_ok=True)
    monkeypatch.chdir(cwd)
    # GetTempPathW reads TMP before TEMP and never consults TMPDIR.
    windows_fallback = cwd / "windows-temp"
    windows_fallback.mkdir()
    values = {variable: value}
    if os.name == "nt" and variable == "TMPDIR":
        values["TEMP"] = str(windows_fallback)
    _temp_env(monkeypatch, **values)
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", Mock(side_effect=AssertionError("candidate lookup must not create a probe")))
        candidates = temp_names.temp_candidates()
    assert candidates[0] == str(expected)
    assert all(os.path.isabs(path) for path in candidates)
    # tempfile keeps the literal "." for the current folder; it is the same folder.
    assert os.path.abspath(tempfile.gettempdir()) == str(expected)
    creator = ask_scratch.temp_parent_without_probe()
    assert creator == (windows_fallback if "TEMP" in values and variable == "TMPDIR" else expected)
    assert str(creator) in candidates
    (expected / "peerhub-ask-relative").touch()
    report = temp_listing.list_temp(candidates[:1])
    assert report["roots"] == [{"path": str(expected), "state": "ok"}]
    assert _entries(report)["peerhub-ask-relative"]["path"] == str(expected / "peerhub-ask-relative")


def test_default_candidate_order_and_implicit_cwd_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cwd = tmp_path.resolve()
    monkeypatch.chdir(cwd)
    missing = [cwd / name.lower() for name in TEMP_VARS]
    _temp_env(monkeypatch, **dict(zip(TEMP_VARS, map(str, missing), strict=True)))
    candidates = temp_names.temp_candidates()
    assert candidates[:3] == list(map(str, missing))
    assert str(cwd) not in candidates

    real_open, real_isdir = os.open, os.path.isdir

    def open_in_cwd_only(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if Path(path).parent != cwd:
            raise PermissionError
        return real_open(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_in_cwd_only)
        assert tempfile.gettempdir() == str(cwd)
        if os.name != "nt":
            assert candidates[3:] == ["/tmp", "/var/tmp", "/usr/tmp"]
            patch.setattr(os.path, "isdir", lambda path: path == str(cwd) and real_isdir(path))
            assert ask_scratch.temp_parent_without_probe() == cwd
    (cwd / "peerhub-ask-in-cwd").touch()
    report = temp_listing.list_temp([path for path in candidates if Path(path).is_relative_to(cwd)])
    assert report["roots"] == report["entries"] == []


@pytest.mark.parametrize("broken_store", [False, True])
def test_command_is_read_only_without_a_usable_store(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], broken_store: bool,
) -> None:
    workspace = root.parent
    monkeypatch.chdir(workspace)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    home = workspace / "empty-config"
    home.mkdir()
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))
    args: list[str] = []
    if broken_store:
        db = workspace / "broken.db"
        db.write_bytes(b"broken database")
        args.extend(["--db", str(db)])
    folder = root / "peerhub-ask-user"
    folder.mkdir()
    (folder / "content").write_bytes(b"user file")

    def snapshot() -> dict[Path, tuple[int, bytes | None]]:
        return {path: (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
                for path in (workspace, *workspace.rglob("*"))}

    def guard(operation: Callable[..., Any]) -> Callable[..., Any]:
        def guarded(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, Path)) and Path(path).absolute().is_relative_to(workspace):
                pytest.fail(f"temp used {operation.__name__} on test data")
            return operation(path, *args, **kwargs)

        return guarded

    before = snapshot()
    with monkeypatch.context() as patch:
        for module, names in ((os, ("open", "mkdir", "unlink", "remove", "rmdir", "rename", "replace", "utime")),
                              (builtins, ("open",)), (io, ("open",))):
            for name in names:
                patch.setattr(module, name, guard(getattr(module, name)))
        assert main([*args, "temp", "--json"]) == 0
    assert _entries(json.loads(capsys.readouterr().out))[folder.name]["bytes"] == len(b"user file")
    assert snapshot() == before and not list(home.iterdir())


def test_creators_emit_the_shared_prefixes(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.adapters import ag, cli_runtime, common, cx, gate_snapshot
    from peerhub.extensions.adapters.process import ProcessResult
    from peerhub.extensions.runtime_port import ProcessRuntimeAdapter, RuntimeCapability

    workspace = root.parent / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(ask_scratch, "_checkout_roots", lambda *_: ())
    monkeypatch.setattr(cli_runtime, "git_program", lambda *_: None)
    monkeypatch.setattr(common, "git_filter_drivers", lambda *_: ())
    monkeypatch.setattr(common, "git_submodule_names", lambda *_: ())
    monkeypatch.setattr(cli_runtime.CliRuntimeTarget, "_checked_temp_parent", lambda _: root)
    monkeypatch.setattr(gate_snapshot, "_directory", None)
    monkeypatch.setattr(gate_snapshot, "atexit", Mock())
    monkeypatch.setattr(cx, "temp_parent_without_probe", lambda: root)
    monkeypatch.setattr(cx, "isolated_base_interpreter", lambda: sys.executable)
    target = cli_runtime.CliRuntimeTarget("cx", workspace, writable=True)
    adapter = ProcessRuntimeAdapter(scratch_dir=root)
    adapter.register_command(RuntimeCapability("test", "Test", "Test"), [sys.executable])
    emitted: dict[str, Path] = {}

    def proof(_base: list[str], args: list[str], **_: object) -> ProcessResult:
        marker, outside, nonce = args[-3:]
        assert marker == Path(outside).parent.name
        emitted["proof"] = Path(outside).parent
        (workspace / marker).write_text(nonce, encoding="utf-8")
        return ProcessResult(0, 1, nonce.encode("ascii"), b"", False, False, 0, tree_exited=True)

    def spool(_argv: list[str], **_: object) -> Any:
        (emitted["job"],) = (path for path in root.iterdir() if path.is_file())
        raise OSError  # The adapter cleans up a spool when process startup fails.

    with ExitStack() as stack:
        note = Mock()
        if os.name == "nt":
            scratch = ask_scratch.allocate_root_scratch(stack, root, note)
        else:
            scratch = ask_scratch.allocate_ask_scratch(stack, workspace, (), note, parent=root)
        emitted["ask"] = scratch.path
        env = target._read_only_check_env(stack, {})  # pyright: ignore[reportPrivateUsage]
        emitted["pytest"] = Path(shlex.split(env["PYTEST_ADDOPTS"])[-1].split("=", 1)[1])
        emitted["tmp"] = Path(env["TMPDIR"])
        emitted["pycache"] = Path(env["PYTHONPYCACHEPREFIX"])
        argv, attached = target._attach_schema(  # pyright: ignore[reportPrivateUsage]
            stack, ["codex"], ["codex", "exec", "--json", "-"],
        )
        assert attached
        emitted["schema"] = Path(argv[argv.index("--output-schema") + 1]).parent
        emitted["ag"] = ag.ask_settings_file(stack, workspace, (), writable=True, web=False, note=Mock()).parent
        emitted["gate"] = gate_snapshot.snapshot_root()
        cx.CxSpec().prove_exclusive_root(base=["codex"], root=str(workspace), env={}, probe=proof)
        with monkeypatch.context() as patch:
            patch.setattr("peerhub.extensions.runtime_port.subprocess.Popen", spool)
            assert adapter.submit("test", {}).status == "FAILED"
        for label, path in emitted.items():
            assert path.parent == root and path.name.startswith(getattr(temp_names, label.upper()))
        assert set(emitted) == set(LABELS)
        assert {row["label"] for row in temp_listing.list_temp()["entries"]} == set(LABELS) - {"job", "proof"}


def test_temp_prefix_literals_have_one_source() -> None:
    package = Path(__file__).resolve().parents[3] / "peerhub"
    prefix = re.compile(r"^peerhub-(?:" + "|".join(LABELS) + r")-")
    literals: list[tuple[str, int]] = []
    for source in package.rglob("*.py"):
        relative = source.relative_to(package).as_posix()
        if relative == "core/temp_names.py":
            continue
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and prefix.match(node.value):
                literals.append((relative, node.lineno))
            if (isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant)
                    and node.values[0].value == "peerhub-" and relative == "extensions/adapters/cli_runtime.py"):
                literals.append((relative, node.lineno))
    assert not literals


@pytest.mark.parametrize("known", [True, False])
def test_root_alias_identity(root: Path, monkeypatch: pytest.MonkeyPatch, known: bool) -> None:
    alias = root.with_name("alias")
    alias.mkdir()
    for directory in (root, alias):
        (directory / f"{temp_names.JOB}sample").write_bytes(b"abc")
    info = root.lstat()
    shared = _with_inode(info, (info.st_ino or 1) if known else 0)
    _stat_faults(monkeypatch, {path: lambda: shared for path in (root, alias)})
    report = temp_listing.list_temp([str(root), str(alias)])
    paths = [root] if known else [root, alias]
    assert [row["path"] for row in report["roots"]] == list(map(str, paths))
    assert [Path(row["path"]).parent for row in report["entries"]] == paths
    assert report["totals"]["job"] == {"count": len(paths), "bytes": 3 * len(paths), "complete": True}


@pytest.mark.parametrize("check", ["after-scan", "after-descendants"])
def test_folder_identity_rechecked(root: Path, monkeypatch: pytest.MonkeyPatch, check: str) -> None:
    folder = root / f"{temp_names.ASK}changing"
    inner = folder / "inner"
    inner.mkdir(parents=True)
    (inner / "data").write_bytes(b"abc")
    lstat, scandir = os.lstat, os.scandir
    scanned: set[str] = set()

    def scan(path: Any = ".") -> Any:
        scanned.add(os.fspath(path))
        return scandir(path)

    def changed(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        info = lstat(path, *args, **kwargs)
        if path in (folder, str(folder)) and str(folder) in scanned:
            if (str(inner) in scanned) == (check == "after-descendants"):
                return _with_inode(info, info.st_ino + 1)
        return info

    monkeypatch.setattr(os, "lstat", changed)
    monkeypatch.setattr(os, "scandir", scan)
    report = temp_listing.list_temp()
    assert _entries(report)[folder.name]["state"] == "unreadable"
    assert report["totals"]["ask"] == {"count": 1, "bytes": 0, "complete": False}


@pytest.mark.parametrize("fault", ["denied", "vanished"])
def test_inner_folder_fault(root: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    folder = root / f"{temp_names.ASK}partial"
    inner = folder / "inner"
    inner.mkdir(parents=True)
    (folder / "retained").write_bytes(b"abc")
    (inner / "unavailable").write_bytes(b"missing data")
    lstat, scandir = os.lstat, os.scandir

    def fake_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if fault == "vanished" and path in (inner, str(inner)):
            raise FileNotFoundError
        return lstat(path, *args, **kwargs)

    def fake_scandir(path: Any = ".") -> Any:
        if fault == "denied" and path in (inner, str(inner)):
            raise PermissionError
        return scandir(path)

    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(os, "scandir", fake_scandir)
    report = temp_listing.list_temp()
    row = _entries(report)[folder.name]
    assert (row["state"], row["bytes"]) == ("unreadable", 3)
    assert report["totals"]["ask"] == {"count": 1, "bytes": 3, "complete": False}


@pytest.mark.parametrize("reason", ["network", "unreadable"])
def test_windows_uninspected_root(root: Path, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    probe = Mock(return_value=0xFFFFFFFF)
    kernel = SimpleNamespace(GetDriveTypeW=Mock(return_value=4 if reason == "network" else 3),
                             GetFileAttributesW=probe)
    monkeypatch.setattr(temp_listing, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    with monkeypatch.context() as patch:
        for method in ("lstat", "scandir"):
            patch.setattr(os, method, Mock(side_effect=AssertionError("skipped root touched")))
        report = temp_listing.list_temp([str(root)])
    assert report["roots_skipped"] == [{"path": str(root), "reason": reason}]
    assert all(total["complete"] for total in report["totals"].values())
    assert probe.call_count == (0 if reason == "network" else 1)
    assert ask_scratch._local_windows_drive(root.anchor) is (reason != "network")
    monkeypatch.setattr(temp_names, "windows_drive_state", lambda _: "absent")
    assert not ask_scratch._local_windows_drive(root.anchor)
    assert temp_listing.list_temp([str(root)])["roots"] == []


def test_windows_fallback_candidates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows-only fallback paths (#1285)")
    root = tmp_path.resolve()
    env = {name: str(root / name) for name in TEMP_VARS}
    _temp_env(monkeypatch, **env)
    monkeypatch.setenv("SYSTEMROOT", str(root / "system"))
    monkeypatch.setenv("USERPROFILE", str(root / "profile"))
    monkeypatch.setattr(temp_names, "windows_temp_parent", lambda: root / "winapi")
    assert temp_names.temp_candidates() == [
        *env.values(), str(root / "winapi"), str(root / "profile" / "AppData" / "Local" / "Temp"),
        str(root / "system" / "Temp"), r"c:\temp", r"c:\tmp", os.path.abspath(r"\temp"), os.path.abspath(r"\tmp"),
    ]


@pytest.mark.parametrize("failure_call", [1, 2])
def test_root_identity_access_denied(root: Path, monkeypatch: pytest.MonkeyPatch, failure_call: int) -> None:
    original = os.lstat
    calls = 0
    monkeypatch.setattr(temp_listing, "sys", SimpleNamespace(platform="linux"))

    def unreadable(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        nonlocal calls
        if path in (root, str(root)):
            calls += 1
            if calls == failure_call:
                raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", unreadable)
    report = temp_listing.list_temp()
    assert report["roots_skipped"] == [{"path": str(root), "reason": "unreadable"}]
    assert report["entries"] == [] and not report.opened


def test_unreadable_root_discards_partial_entries(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (root / f"{temp_names.JOB}found-before-error").write_bytes(b"abc")
    scandir = os.scandir

    def scan(path: Any = ".") -> Any:
        records = scandir(path)
        if path not in (root, str(root)):
            return records

        def records_then_denial() -> Iterator[os.DirEntry[str]]:
            yield from records
            raise PermissionError

        return _Scan(records_then_denial(), records.close)

    monkeypatch.setattr(os, "scandir", scan)
    report = temp_listing.list_temp()
    assert report["roots_skipped"] == [{"path": str(root), "reason": "unreadable"}]
    assert report.opened and report["entries"] == []
    assert report["totals"]["job"] == {"count": 0, "bytes": 0, "complete": True}


def test_skipped_root_keeps_searched_totals_exact(root: Path, tmp_path: Path) -> None:
    """A root that was not searched is named; only a partly counted entry makes its own label a lower bound."""
    (root / f"{temp_names.JOB}full").write_bytes(b"abc")
    partial = root / f"{temp_names.ASK}partial"
    (partial / "inner").mkdir(parents=True)
    not_a_folder = tmp_path / "plain-file"
    not_a_folder.write_bytes(b"")
    scandir = os.scandir

    def scan(path: Any = ".") -> Any:
        if str(path) == str(partial / "inner"):
            raise PermissionError
        return scandir(path)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "scandir", scan)
        report = temp_listing.list_temp([str(not_a_folder), str(root)])
    assert report["roots_skipped"] == [{"path": str(not_a_folder), "reason": "unreadable"}]
    assert report["totals"]["job"] == {"count": 1, "bytes": 3, "complete": True}
    assert report["totals"]["ask"]["complete"] is False


def test_root_order_grouping_and_readable_units(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    other = root.with_name("second-root")
    other.mkdir()
    names = [f"{temp_names.JOB}{suffix}" for suffix in ("a-first", "z-last", "b-second")]
    for directory, name in zip((root, root, other), names, strict=True):
        file = directory / name
        file.write_bytes(b"x" * 13_866)
        modified = time.time() - 135
        os.utime(file, (modified, modified))
    scandir = os.scandir

    def reverse_scan(path: Any = ".") -> Any:
        if path not in (root, str(root), other, str(other)):
            return scandir(path)
        with scandir(path) as records:
            reverse = sorted(records, key=lambda row: row.name, reverse=True)
        return _Scan(iter(reverse), lambda: None)

    monkeypatch.setattr(os, "scandir", reverse_scan)
    _narrow(monkeypatch, root, other)
    assert main(["temp", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["entries"]
    assert [Path(row["path"]).name for row in rows] == names
    assert all(row["bytes"] == 13_866 and 134 <= row["age_seconds"] < 150 for row in rows)
    assert main(["temp"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines[2:4]] == names[:2]
    assert lines[4].endswith("second-root") and lines[5].split()[0] == names[2]
    assert all("13.9 KB" in lines[i] and "2m" in lines[i] for i in (2, 3, 5))
