"""Exercise real Git checkout filters, not merely this developer's LF worktree."""
import os
from pathlib import Path
import subprocess

import pytest

from tests.communication.harness.pkg_env import REPO


def checkout(tmp_path: Path, attrs: str, *, crlf: bool = False) -> list[bytes]:
    source = tmp_path / "repository"
    source.mkdir()
    paths = ["peerhub/core/schemas/offset.schema.json", "docs/m1_spec/04_SCHEMAS/offset.schema.json"]
    for name in paths:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = (REPO / name).read_bytes()
        target.write_bytes(raw.replace(b"\n", b"\r\n") if crlf else raw)
    (source / ".gitattributes").write_text(attrs, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    def git(*args: str) -> None:
        result = subprocess.run(["git", *args], cwd=source, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace")
        assert result.returncode == 0, result.stderr
    git("init", "--quiet")
    git("config", "core.autocrlf", "true")
    git("add", ".")
    exported = tmp_path / "fresh-checkout"
    git("checkout-index", "--all", "--prefix=" + exported.as_posix() + "/")
    return [(exported / name).read_bytes() for name in paths]


@pytest.mark.parametrize("crlf", [False, True])
def test_autocrlf_checkout_preserves_runtime_schema_bytes(tmp_path: Path, crlf: bool) -> None:
    attrs = (REPO / ".gitattributes").read_text(encoding="utf-8")
    runtime, frozen = checkout(tmp_path, attrs, crlf=crlf)
    expected = (REPO / "docs/m1_spec/04_SCHEMAS/offset.schema.json").read_bytes()
    assert runtime == frozen == (expected.replace(b"\n", b"\r\n") if crlf else expected)


def test_checkout_oracle_detects_missing_role_based_schema_rule(tmp_path: Path) -> None:
    attrs = (REPO / ".gitattributes").read_text(encoding="utf-8")
    attrs = attrs.replace("peerhub/core/schemas/*.json -text", "")
    runtime, frozen = checkout(tmp_path, attrs, crlf=True)
    assert b"\r\n" not in runtime and b"\r\n" in frozen
    assert runtime != frozen
