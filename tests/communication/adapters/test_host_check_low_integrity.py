"""#1213: Low-integrity launches inside the contained job, and the private Low-labelled scratch they write into."""
from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

import pytest

from peerhub.extensions.adapters import low_integrity
from peerhub.extensions.adapters.process import BoundedProcess, SpawnFailure

windows = pytest.mark.skipif(sys.platform != "win32", reason="Low integrity and Job Objects are Windows features")


def _environment(scratch: Path) -> dict[str, str]:
    env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT") if name in os.environ}
    (scratch / "tmp").mkdir()
    env["TEMP"] = env["TMP"] = str(scratch / "tmp")
    env.update(PYTHONSAFEPATH="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def _run_low(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[BoundedProcess, object]:
    process = BoundedProcess(argv, stdin=None, cwd=str(cwd), env=env, timeout_s=300, max_bytes=65_536)
    process.start(suspended=True, contain_tree=True, low_integrity=True)
    try:
        process.release_launch()
        return process, process.wait()
    except BaseException:
        process.abort()
        raise


def test_low_integrity_needs_containment_and_an_absolute_program() -> None:
    with pytest.raises(SpawnFailure):
        BoundedProcess([sys.executable, "-c", "pass"], stdin=None, cwd=".", env={}).start(
            suspended=True, low_integrity=True)
    if sys.platform == "win32":
        with pytest.raises(SpawnFailure, match="absolute program"):
            BoundedProcess(["python.exe", "-c", "pass"], stdin=None, cwd=".", env={}).start(
                suspended=True, contain_tree=True, low_integrity=True)


@windows
def test_private_low_scratch_is_created_with_its_descriptor_and_removed_without_following_links(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    low_integrity.create_private_dir(scratch, low=True)
    assert low_integrity.is_private_low_dir(scratch), (low_integrity.descriptor_sddl(scratch),
                                                       low_integrity.canonical_sddl(low_integrity.private_descriptor_sddl(
                                                           low_integrity.current_user_sid(), low=True)))
    assert low_integrity.untrusted_writers(scratch) == []
    # A SID with an alias renders as the alias (the CI runner's built-in Administrator is `LA`); compare canonically.
    assert low_integrity.canonical_sddl("D:P(A;OICI;FA;;;S-1-5-32-544)") == "D:P(A;OICI;FA;;;BA)"
    assert not low_integrity.is_private_low_dir(tmp_path)  # an ordinary folder is not private
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    import _winapi
    _winapi.CreateJunction(str(outside), str(scratch / "link"))
    (scratch / "file.txt").write_text("x", encoding="utf-8")
    assert low_integrity.has_link_component(scratch / "link" / "keep.txt")
    assert low_integrity.remove_tree(scratch)
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"


@windows
def test_a_low_integrity_child_runs_in_the_job_and_cannot_write_medium_files(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    low_integrity.create_private_dir(scratch, low=True)
    medium = tmp_path / "medium"
    medium.mkdir()
    probe = textwrap.dedent("""
        import os, sys, winreg
        open(os.path.join(os.environ["TEMP"], "low.txt"), "w").write("ok")
        try:
            open(os.path.join(sys.argv[1], "medium.txt"), "w").write("escaped")
            print("medium: allowed")
        except PermissionError:
            print("medium: denied")
        try:  # creates the key when a fresh profile has none, so a missing key is not mistaken for a denial
            winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\\Microsoft\\Windows\\CurrentVersion\\Run", 0,
                               winreg.KEY_SET_VALUE).Close()
            print("run key: allowed")
        except PermissionError:
            print("run key: denied")
    """)
    try:
        process, result = _run_low([sys.executable, "-I", "-c", probe, str(medium)], tmp_path, _environment(scratch))
        out = result.stdout.decode("utf-8", "replace")
        assert process.integrity == "low"
        assert result.returncode == 0, result.stderr
        assert result.tree_exited
        assert "medium: denied" in out and "run key: denied" in out
        assert not (medium / "medium.txt").exists()
        assert (scratch / "tmp" / "low.txt").read_text(encoding="utf-8") == "ok"
    finally:
        assert low_integrity.remove_tree(scratch)


@windows
def test_pytest_passes_at_low_integrity_with_temp_in_the_low_scratch(tmp_path: Path) -> None:
    pytest.importorskip("pytest")
    scratch_parent = tmp_path / "runs"
    scratch_parent.mkdir()
    scratch = scratch_parent / "check"
    low_integrity.create_private_dir(scratch, low=True)
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_tiny.py").write_text(textwrap.dedent("""
        def test_tmp_path_is_writable(tmp_path):
            (tmp_path / "x.txt").write_text("x")
            assert (tmp_path / "x.txt").read_text() == "x"
    """), encoding="utf-8")
    try:
        process, result = _run_low([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                    f"--confcutdir={project}", "test_tiny.py"], project, _environment(scratch))
        assert process.integrity == "low"
        assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", "replace")[-2000:]
        assert b"1 passed" in result.stdout
        assert result.tree_exited
        assert not (project / ".pytest_cache").exists()
    finally:
        assert low_integrity.remove_tree(scratch)
