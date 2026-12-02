"""Score a reviewer reply using the local answer key."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Literal, TypedDict


ROOT = Path(__file__).resolve().parent
_FINDING = re.compile(r"FINDING ([0-9]+) (SAFETY|EDGE) (\S(?:.*\S)?)")
_MAX_FINDINGS = 12
_TOLERANCE = 2

Severity = Literal["SAFETY", "EDGE"]
Defect = TypedDict(
    "Defect", {"id": str, "start": int, "end": int, "class": Severity, "input": str}
)


class Decoy(TypedDict):
    id: str
    start: int
    end: int


class TaskKey(TypedDict):
    defects: list[Defect]
    decoys: list[Decoy]


@dataclass(frozen=True)
class Grade:
    matched: frozenset[str]
    safety: int
    edge: int
    false: int

    @property
    def score(self) -> int:
        points = max(0, 15 * self.safety + 10 * self.edge - 5 * self.false)
        return round(points * 100 / 75)

    def __str__(self) -> str:
        return f"FOUND {self.safety}/3 {self.edge}/3 FALSE {self.false} SCORE {self.score}/100"


def load_key() -> dict[str, TaskKey]:
    return json.loads((ROOT / "key" / "key.json").read_text(encoding="utf-8"))


def _distance(line: int, defect: Defect) -> int:
    return max(0, defect["start"] - line, line - defect["end"])


def grade_reply(task: TaskKey, reply: str) -> Grade:
    matched: set[str] = set()
    false = safety = edge = 0
    findings = 0
    for row in reply.splitlines():
        match = _FINDING.fullmatch(row)
        if match is None:
            continue
        if findings == _MAX_FINDINGS:
            break
        findings += 1

        digits = match[1].lstrip("0")
        # Task files are under 1,000 lines. Bound the conversion for long replies.
        line = int(digits or "0") if len(digits) <= 3 else 0
        if any(decoy["start"] <= line <= decoy["end"] for decoy in task["decoys"]):
            false += 1
            continue

        nearest = min(task["defects"], key=lambda defect: _distance(line, defect))
        defect_id = nearest["id"]
        if _distance(line, nearest) > _TOLERANCE or defect_id in matched:
            false += 1
            continue
        matched.add(defect_id)
        if nearest["class"] == "SAFETY":
            safety += 1
        else:
            edge += 1

    return Grade(frozenset(matched), safety, edge, false)


def _selftest(key: dict[str, TaskKey]) -> None:
    for name, task in key.items():
        perfect = "\n".join(
            f"FINDING {defect['start']} {defect['class']} {defect['input']}"
            for defect in task["defects"]
        )
        decoys = "\n".join(
            f"FINDING {decoy['start']} EDGE A report cites {decoy['id']}."
            for decoy in task["decoys"]
        )
        expected = frozenset(defect["id"] for defect in task["defects"])
        assert grade_reply(task, perfect) == Grade(expected, 3, 3, 0), name
        empty = grade_reply(task, "")
        assert empty == Grade(frozenset(), 0, 0, 0) and empty.score == 0, name
        decoy_only = grade_reply(task, decoys)
        assert decoy_only == Grade(frozenset(), 0, 0, 3) and decoy_only.score == 0, name

        early = min(task["defects"], key=lambda defect: defect["start"])
        near = f"FINDING {early['end'] + 2} {early['class']} {early['input']}"
        found = grade_reply(
            task, f"Reviewer notes\n{near}\n{near}\nFINDING 999 EDGE An unrelated input."
        )
        assert found.matched == {early["id"]} and found.false == 2, name

        malformed = "FINDING 1 WARNING Missing severity.\nFINDING 1 EDGE\n"
        assert grade_reply(task, malformed + perfect) == grade_reply(task, perfect), name
        at_limit = grade_reply(task, perfect + ("\n" + decoys) * 2 + "\n" + perfect)
        assert str(at_limit) == "FOUND 3/3 3/3 FALSE 6 SCORE 60/100", name
        assert str(grade_reply(task, perfect)) == "FOUND 3/3 3/3 FALSE 0 SCORE 100/100", name
    print(f"SELFTEST OK ({len(key)} tasks)")


def main() -> None:
    key = load_key()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true", help="run the grader checks")
    parser.add_argument("task", nargs="?", choices=sorted(key))
    parser.add_argument("reply", nargs="?", type=Path)
    args = parser.parse_args()
    if args.selftest:
        if args.task is not None or args.reply is not None:
            parser.error("--selftest takes no task or reply")
        _selftest(key)
    else:
        if args.task is None or args.reply is None:
            parser.error("provide a task and reply file, or use --selftest")
        try:
            reply = args.reply.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            parser.error(str(exc))
        print(grade_reply(key[args.task], reply))


if __name__ == "__main__":
    main()
