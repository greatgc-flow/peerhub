"""Pin scratch selection, isolation and cleanup, and qualify an explicit grant."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from peerhub.extensions.adapters.cli_runtime import PEER_ENV
from peerhub.extensions.adapters.registry import CC_SPEC, CX_SPEC
from tests import conftest as test_fixtures

_CHECKOUT = Path(__file__).resolve().parents[3]
_SCRATCH_ENV = "PEERHUB_TEST_SCRATCH"


def _assert_no_scratch_allocations(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> Path | None:
    with monkeypatch.context() as patch:
        mkdir = Mock()
        patch.setattr(os, "mkdir", mkdir)
        scratch = request.getfixturevalue("_scratch_parent")
        mkdir.assert_not_called()
    return scratch


def _assert_standard_factory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _assert_no_scratch_allocations(request, monkeypatch) is None
    path: Path = request.getfixturevalue("tmp_path")
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    assert path.is_dir() and path.parent == factory.getbasetemp()


def test_root_inside_repo_refused(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(_CHECKOUT / "tests"))
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_in_repo")
    assert _assert_no_scratch_allocations(request, monkeypatch) is None


@pytest.mark.parametrize(
    ("mode", "attributes"),
    [(stat.S_IFLNK, 0), (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT)],
    ids=["symlink", "junction"],
)
def test_reparse_parent_refused(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, mode: int, attributes: int,
) -> None:
    parent = _CHECKOUT / "tests" / "synthetic-reparse"
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(parent / "descendant"))
    lstat = Path.lstat

    def inspect_component(path: Path, *args, **kwargs):
        if path == parent:
            return SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", inspect_component)
        assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_reparse")
        assert _assert_no_scratch_allocations(request, monkeypatch) is None


def test_unset_env_uses_standard_factory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.delenv(_SCRATCH_ENV, raising=False)
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_unset")
    _assert_standard_factory(request, monkeypatch)


def test_stale_scratch_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(_CHECKOUT.parent / f"missing-{uuid4().hex}"))
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_missing")
    _assert_standard_factory(request, monkeypatch)


def test_other_peer_uses_standard_factory(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PEER_ENV, CC_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(_CHECKOUT.parent))
    assert test_fixtures._test_scratch_parent(os.environ) == (None, "scratch_inapplicable")
    _assert_standard_factory(request, monkeypatch)


@pytest.mark.native_tmp_path
def test_native_tmp_path_keeps_standard_factory(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(test_fixtures, "_test_scratch_parent", Mock(return_value=(_CHECKOUT.parent, None)))
    _assert_standard_factory(request, monkeypatch)


def test_worker_paths_disjoint(monkeypatch: pytest.MonkeyPatch) -> None:
    parent = _CHECKOUT.parent
    children: dict[Path, bytes] = {}
    cleanups: list[Callable[[], None]] = []

    def mkdir(child: Path) -> None:
        assert child.parent == parent
        assert child not in children
        children[child] = b""

    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(test_fixtures, "_remove_scratch_child", children.pop)
    first_worker = Mock(spec=pytest.FixtureRequest, addfinalizer=cleanups.append)
    second_worker = Mock(spec=pytest.FixtureRequest, addfinalizer=cleanups.append)
    first = test_fixtures._make_scratch_child(parent, first_worker)
    second = test_fixtures._make_scratch_child(parent, second_worker)
    children[first], children[second] = b"first", b"second"
    cleanups[0]()
    assert children == {second: b"second"}
    cleanups[1]()
    assert children == {}


def test_isolation_paths_are_siblings(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
) -> None:
    parent = tmp_path_factory.mktemp("scratch-parent")
    monkeypatch.setenv(PEER_ENV, CX_SPEC.kind)
    monkeypatch.setenv(_SCRATCH_ENV, str(parent))
    scratch: Path = request.getfixturevalue("tmp_path")
    probes = test_fixtures._make_fixture_temp_dir(request, "provider-probes")
    leads = test_fixtures._make_fixture_temp_dir(request, "lead-dirs")
    home = test_fixtures._make_scratch_child(parent, request, "config-home", create=False)
    assert {path.parent for path in (scratch, probes, leads, home)} == {parent}
    assert len({scratch, probes, leads, home}) == 4
    assert list(scratch.iterdir()) == []
    assert not home.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="exercises Windows junctions and read-only attributes")
def test_cleanup_preserves_junction_target_and_removes_readonly_file(tmp_path: Path) -> None:
    import _winapi

    child = tmp_path / "scratch"
    child.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"outside")
    junction = child / "junction"
    _winapi.CreateJunction(str(outside), str(junction))  # pyright: ignore[reportUnknownMemberType]
    readonly = child / "readonly"
    readonly.write_bytes(b"scratch")
    readonly.chmod(stat.S_IREAD)
    try:
        test_fixtures._remove_scratch_child(child)
        assert not child.exists()
        assert sentinel.read_bytes() == b"outside"
    finally:
        if readonly.exists():
            readonly.chmod(stat.S_IREAD | stat.S_IWRITE)
        if junction.is_junction():
            junction.rmdir()


@pytest.mark.skipif(
    not os.environ.get(_SCRATCH_ENV) or os.environ.get(PEER_ENV) != CX_SPEC.kind,
    reason="requires an explicitly granted external scratch parent on the writable lane",
)
def test_fixture_uses_scratch_child(tmp_path: Path) -> None:
    parent = Path(os.environ[_SCRATCH_ENV]).resolve(strict=True)
    assert tmp_path.parent == parent
    home = Path(os.environ["PEERHUB_CONFIG_HOME"])
    assert home.parent == parent and home != tmp_path and not home.exists()
    assert list(tmp_path.iterdir()) == []
    nonce = os.urandom(32)
    path = tmp_path / "nonce"
    with path.open("xb") as stream:
        stream.write(nonce)
    result = subprocess.run(
        [sys.executable, "-c", "from pathlib import Path; import sys; "
         "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())", str(path)],
        capture_output=True, check=True, timeout=15,
    )
    assert result.stdout == nonce
