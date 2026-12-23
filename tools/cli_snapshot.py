"""Update or check the offline PeerHub CLI golden snapshots."""
from __future__ import annotations

import argparse
import difflib
import io
import json
import os
import re
from collections.abc import Iterable
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import gettempdir
from unittest.mock import patch

from tools.command_inventory import ROOT, derive, help_paths

SNAPSHOT = ROOT / "tests" / "golden" / "cli"


def path_pattern(*roots: Path, serialized: bool = False) -> re.Pattern[str]:
    spellings = {spelling for root in roots for spelling in (str(root), root.as_posix())}
    separator = r"[/\\]"
    if serialized:
        spellings.update(root.as_uri() for root in roots)
        spellings.update(json.dumps(path, ensure_ascii=ascii_only)[1:-1]
                         for path in tuple(spellings) for ascii_only in (True, False))
        separator = r"(?:/|\\{1,2})"
    prefix = "|".join(re.escape(path) for path in sorted(spellings, key=lambda path: (-len(path), path)))
    return re.compile(rf"(?:{prefix})(?P<suffix>(?:{separator}[\w.-]+)*)(?![\w.-])",
                      re.IGNORECASE if os.name == "nt" else 0)


def normalize_paths(output: str, rules: Iterable[tuple[re.Pattern[str], str]]) -> str:
    for pattern, label in rules:
        output = pattern.sub(lambda match: label + re.sub(r"[\\/]+", "/", match["suffix"]), output)
    return output


def normalize(output: str, paths: dict[Path, str]) -> str:
    roots = sorted(paths, key=lambda root: -len(str(root)))
    output = normalize_paths(output, ((path_pattern(root), paths[root]) for root in roots))
    output = re.sub(r"\x1b\[[0-9;]*m", "", output)
    output = re.sub(r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?\b",
                    "<DATE>", output)
    output = re.sub(r"\bv?\d+\.\d+\.\d+(?:[a-z]+\d+)?\b", "<VERSION>", output)
    output = re.sub(r"(\b(?:elapsed|duration|took)[ :=]+)\d+(?:\.\d+)?\s*(?:ms|s)\b",
                    r"\1<TIME>", output, flags=re.IGNORECASE)
    return "\n".join(line.rstrip() for line in output.splitlines()).rstrip() + "\n"


def capture() -> dict[str, str]:
    from peerhub.cli.app import build_parser
    from peerhub.cli.explain_cmd import run_explain
    from peerhub.cli.guide import run_guide
    from peerhub.cli.lessons import load_lessons
    from peerhub.cli.recovery import REGISTRY
    from peerhub.cli.recovery_render import RESULT_GUIDANCE_CODES
    from peerhub.extensions.adapters import profiles

    outputs: dict[str, str] = {}
    paths = {Path.home(): "<HOME>", Path(gettempdir()): "<TEMP>", ROOT: "<ROOT>"}
    # Profile cards use the packaged layer so local overlays cannot enter the snapshot.
    with (patch.dict(os.environ, {"COLUMNS": "100", "PYTHON_COLORS": "0"}),
          patch.object(profiles, "profile_config_paths", return_value=[])):
        parser = build_parser()
        inventory = derive(parser)
        for path in help_paths(parser):
            with redirect_stdout(io.StringIO()) as output:
                try:
                    parser.parse_args([*path, "--help"])
                except SystemExit as exc:
                    if exc.code != 0:
                        raise RuntimeError(f"could not capture help for peerhub {' '.join(path)}") from exc
                else:
                    raise RuntimeError(f"help did not exit for peerhub {' '.join(path)}")
            name = "-".join(path) or "peerhub"
            outputs[f"help/{name}.txt"] = normalize(output.getvalue(), paths)
        aliases = {alias: lesson["id"] for lesson in load_lessons() for alias in lesson.get("aliases", ())}
        topics = {
            *inventory["explain_topics"], *REGISTRY, *RESULT_GUIDANCE_CODES, "lessons", "list", *aliases,
            *(profile["profile"] for profile in profiles.list_profiles(ROOT)),
        }

        def explain(topic: str, *flags: str) -> str:
            with redirect_stdout(io.StringIO()) as output:
                if run_explain(parser.parse_args(["explain", *topic.split(), *flags])) != 0:
                    raise RuntimeError(f"could not capture peerhub explain {topic}")
            return output.getvalue()

        for topic in sorted(topics):
            text = explain(topic)
            if lesson_id := aliases.get(topic):
                # One line per alias: the lesson's own golden holds the text, so the sameness is checked here.
                if text != explain(lesson_id) or explain(topic, "--json") != explain(lesson_id, "--json"):
                    raise RuntimeError(f"peerhub explain {topic} differs from explain {lesson_id}")
                text = f"same output as explain {lesson_id}\n"
            outputs[f"explain/{topic.replace(' ', '-')}.txt"] = normalize(text, paths)
        with redirect_stdout(io.StringIO()) as output:
            if run_guide(parser.parse_args(["guide"])) != 0:
                raise RuntimeError("could not capture peerhub guide")
        outputs["guide.txt"] = normalize(output.getvalue(), paths)
    return outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--update", action="store_true", help="refresh the golden snapshots")
    mode.add_argument("--check", action="store_true", help="diff against the golden snapshots")
    args = parser.parse_args(argv)

    outputs = capture()
    existing = {path.relative_to(SNAPSHOT).as_posix(): path.read_text(encoding="utf-8")
                for path in SNAPSHOT.rglob("*.txt")}
    changed = False
    for name in sorted(outputs.keys() | existing.keys()):
        previous = existing.get(name)
        current = outputs.get(name)
        if previous == current:
            continue
        changed = True
        if args.update:
            path = SNAPSHOT / name
            if current is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(current, encoding="utf-8", newline="\n")
        else:
            diff = difflib.unified_diff(
                (previous or "").splitlines(keepends=True), (current or "").splitlines(keepends=True),
                f"a/{name}" if previous is not None else "/dev/null",
                f"b/{name}" if current is not None else "/dev/null",
            )
            print("".join(diff), end="")
    return int(changed and args.check)


if __name__ == "__main__":
    raise SystemExit(main())
