"""Check historical release tags and pending changelog fragments."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

FRAGMENT_DIR = "changelog.d"


def is_fragment_path(path: str) -> bool:
    directory, _, name = path.rpartition("/")
    return directory == FRAGMENT_DIR and len(name) > len(".md") and name.endswith(".md")


def fragment_bullets(path: str, text: str) -> str:
    lines = text.splitlines()
    if not lines or any(not line.startswith("- ") or not line[2:].strip() for line in lines):
        raise ValueError(f"{path} must contain only non-empty '- ' bullet lines")
    return "\n".join(lines)


def lint_pending_changelog(root: Path) -> None:
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## \[([^\]]+)\]", changelog, re.MULTILINE)
    if (versions[:1] != ["Unreleased"] or versions.count("Unreleased") != 1
            or not re.search(r"^## \[Unreleased\]\n\s*(?=^## \[|\Z)", changelog, re.MULTILINE)):
        raise ValueError(f"CHANGELOG.md needs one empty ## [Unreleased] heading. Add entries under {FRAGMENT_DIR}/")
    try:
        entries = sorted((root / FRAGMENT_DIR).iterdir())
    except FileNotFoundError:
        return
    for path in entries:
        relative = path.relative_to(root).as_posix()
        if not is_fragment_path(relative) or path.is_symlink() or not path.is_file():
            raise ValueError(f"{relative} must be a file named {FRAGMENT_DIR}/<short-slug>.md")
        fragment_bullets(relative, path.read_text(encoding="utf-8"))


def get_git_tags(repo_root: Path) -> set[str]:
    try:
        proc = subprocess.run(
            ["git", "tag"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        return {t.strip() for t in proc.stdout.splitlines() if t.strip()}
    except Exception as exc:
        raise RuntimeError(f"Failed to read git tags: {exc}") from exc


def get_changelog_versions(changelog_path: Path) -> list[str]:
    text = changelog_path.read_text(encoding="utf-8")
    # Headings tagged "(superseded ...)" were never published; they need no tag.
    return re.findall(r"^## \[([^\]]+)\](?!.*\(superseded)", text, re.MULTILINE)


def lint_changelog_tags(repo_root: Path | None = None) -> list[str]:
    root = repo_root or Path(__file__).resolve().parents[1]
    changelog = root / "CHANGELOG.md"
    versions = get_changelog_versions(changelog)
    tags = get_git_tags(root)
    source = (root / "peerhub" / "_version.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*[\"\']([^\"\']+)[\"\']', source, re.MULTILINE)
    if match is None:
        raise ValueError("Cannot read current source version from peerhub/_version.py")
    current_version = match.group(1)

    missing: list[str] = []
    for ver in versions:
        if ver == "Unreleased" or ver == current_version:
            continue
        if f"v{ver}" not in tags and ver not in tags:
            missing.append(ver)
    return missing


def main() -> int:
    try:
        lint_pending_changelog(Path(__file__).resolve().parents[1])
        missing = lint_changelog_tags()
        if missing:
            print(f"ERROR: CHANGELOG.md versions missing git tags: {', '.join(missing)}", file=sys.stderr)
            return 1
        print("OK: changelog fragments are valid and historical releases match git tags.")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
