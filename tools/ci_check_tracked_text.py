"""Check Git's index and checkout for non-LF tracked text in CI."""
from __future__ import annotations

import os
import subprocess


def non_lf_paths(entries: bytes) -> list[str]:
    paths: list[str] = []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        info, path = entry.split(b"\t", 1)
        index, worktree, attrs = info.split(maxsplit=2)
        if attrs.strip() == b"attr/-text":
            continue
        if index in (b"i/crlf", b"i/mixed") or worktree in (b"w/crlf", b"w/mixed"):
            paths.append(os.fsdecode(path))
    return paths


def main() -> int:
    entries = subprocess.check_output(["git", "ls-files", "--eol", "-z"])
    paths = non_lf_paths(entries)
    for path in paths:
        print(f"Tracked text must use LF: {path}")
    return int(bool(paths))


if __name__ == "__main__":
    raise SystemExit(main())
