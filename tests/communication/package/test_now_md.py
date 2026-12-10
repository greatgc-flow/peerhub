"""Pin NOW's ordered next steps against merged work."""

import re
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]


def test_now_next_does_not_name_issues_merged_since_last_release_tag():
    now = (ROOT / "NOW.md").read_text(encoding="utf-8")
    match = re.search(r"## Next \(ordered\)(.*?)(?=\n## |\Z)", now, re.S)
    assert match, "NOW.md must have a Next (ordered) section"
    next_issues = set(re.findall(r"#(\d+)", match.group(1)))
    try:
        tag = subprocess.run(
            ["git", "describe", "--tags", "--abbrev=0"],
            cwd=ROOT, check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        subjects = subprocess.run(
            ["git", "log", "--format=%s", f"{tag}..HEAD"],
            cwd=ROOT, check=True, capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("git log unavailable")
    merged = set()
    for subject in subjects.splitlines():
        merged.update(re.findall(r"\(#(\d+)\)|\bcloses\s+#(\d+)", subject, re.I))
    merged = {number for pair in merged for number in pair if number}
    assert not next_issues & merged, f"Next lists merged issues: {sorted(next_issues & merged)}"
