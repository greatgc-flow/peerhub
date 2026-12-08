"""Check Git's index and checkout for CRLF in tracked text."""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path


def non_lf_paths(entries: bytes) -> tuple[list[str], list[str]]:
    index_paths: list[str] = []
    worktree_paths: list[str] = []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        info, path = entry.split(b"\t", 1)
        index, worktree, attrs = info.split(maxsplit=2)
        if attrs.strip() == b"attr/-text":
            continue
        if index in (b"i/crlf", b"i/mixed"):
            index_paths.append(os.fsdecode(path))
        if worktree in (b"w/crlf", b"w/mixed"):
            worktree_paths.append(os.fsdecode(path))
    return index_paths, worktree_paths


def quote_path(path: str) -> str:
    if os.name == "nt":
        return "'" + path.replace("'", "''") + "'"
    return shlex.quote(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fix", action="store_true", help="Convert flagged worktree files to LF")
    args = parser.parse_args(argv)
    try:
        entries = subprocess.check_output(["git", "ls-files", "--eol", "-z"], timeout=60)
        index_paths, worktree_paths = non_lf_paths(entries)
        if args.fix:
            for name in dict.fromkeys(worktree_paths):
                path = Path(name)
                if path.resolve(strict=True) != path.absolute():
                    raise ValueError(f"refusing to rewrite a redirected path: {name}")
                data = path.read_bytes()
                path.write_bytes(data.replace(b"\r\n", b"\n"))
                print(f"Converted to LF: {name}")
            worktree_paths.clear()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"Tracked text LF check failed: {exc}", file=sys.stderr)
        return 1
    for scope, paths in (("worktree", worktree_paths), ("index", index_paths)):
        for path in dict.fromkeys(paths):
            print(f"Tracked text must use LF ({scope}): {path}")
    if worktree_paths:
        print("Fix worktree: python -m tools.ci_check_tracked_text --fix")
    if index_paths:
        paths = " ".join(quote_path(path) for path in dict.fromkeys(index_paths))
        print(f"Fix index: git --literal-pathspecs add --renormalize -- {paths}")
    return int(bool(index_paths or worktree_paths))


if __name__ == "__main__":
    raise SystemExit(main())
