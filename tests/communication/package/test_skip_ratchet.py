"""Keep the test skip and expected-failure inventory from growing silently."""
from pathlib import Path
import re


MARKER = re.compile(r"pytest\.mark\.(?:skip|skipif|xfail|flaky)\b")
CEILING = 29


def test_skip_marker_count_does_not_exceed_pinned_ceiling():
    root = Path(__file__).resolve().parents[3]
    count = sum(len(MARKER.findall(path.read_text(encoding="utf-8")))
                for path in (root / "tests").rglob("*.py"))
    assert count <= CEILING, f"skip marker count {count} exceeds pinned ceiling {CEILING}"
