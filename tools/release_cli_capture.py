"""Capture offline public CLI output from a clean release checkout."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.release_receipt import canonical_json

VARIANTS = {
    "guide": ("guide",),
    "guide-json": ("guide", "--json"),
    "explain-lessons": ("explain", "lessons"),
    "explain-ownership": ("explain", "caller-ownership"),
    "explain-issues": ("explain", "report-issues"),
    "profile-list": ("profile", "list"),
    "profile-list-json": ("profile", "list", "--json"),
    "profile-check": ("profile", "check", "--offline"),
    "diag-plan": ("diag", "--plan"),
    "diag-plan-json": ("diag", "--plan", "--json"),
    "monitor-compact": ("monitor", "--snapshot", "--compact", "--view", "plain"),
    "monitor-expanded": ("monitor", "--snapshot", "--expand", "--view", "plain"),
    "monitor-rich": ("monitor", "--snapshot", "--compact", "--view", "rich"),
    "monitor-expanded-rich": ("monitor", "--snapshot", "--expand", "--view", "rich"),
    "monitor-json": ("monitor", "--snapshot", "--json"),
}
SEED = ("peer", "register", "--peer", "fixture", "--name", "Fixture")
SENSITIVE = re.compile(r"(?i)\b(?:token|password|secret|api[_-]?key)\s*=\s*[^\s]+"
                       r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}\b")
CLOCK = 1796256000.0
COLUMNS = "100"
CAPTURE = """
import argparse
import contextlib
import io
import json
import sys
from peerhub.cli.app import build_parser, main
from peerhub.cli.lessons import load_lessons
from peerhub.core import load_limits
from peerhub.core.store import CoreStore
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimStore
from peerhub.extensions.observation import ObservationStore

load_limits.read_resources = lambda: load_limits.ResourceSample(16 * 2**30, 12.0, 8)
variants, seed = json.loads(sys.argv[1])
db = 'fixture.db'

def invoke(name, argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            status = main(argv)
        except SystemExit as exc:
            status = exc.code
    if status or stderr.getvalue():
        raise ValueError(f'CLI capture failed for {name} (exit {status})')
    return stdout.getvalue()

def paths(parser, prefix=()):
    yield prefix
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from paths(child, (*prefix, name))

invoke('seed', ['--db', db, *seed])
ObservationStore(db)
Bridge(CoreStore(db), ClaimStore(db, generation='capture-fixture'))
outputs = {name: invoke(name, ['--db', db, *args]) for name, args in variants.items()}
for path in paths(build_parser()):
    name = ' '.join(('help', *path))
    outputs[name] = invoke(name, [*path, '--help'])
for topic in sorted(lesson['id'] for lesson in load_lessons()):
    name = f'explain {topic}'
    outputs[name] = invoke(name, ['explain', topic])
print(json.dumps(outputs))
"""
FIXTURE_DIGEST = hashlib.sha256(canonical_json({"variants": VARIANTS, "seed": SEED, "columns": COLUMNS,
                                                 "clock": CLOCK, "capture": CAPTURE})).hexdigest()


def capture_digest(outputs: dict[str, str]) -> str:
    if missing := (VARIANTS.keys() | {"help"}) - outputs.keys():
        raise ValueError(f"missing CLI capture variant: {', '.join(sorted(missing))}")
    for name, output in outputs.items():
        if not isinstance(output, str) or not output.strip():
            raise ValueError(f"empty CLI capture output for {name}")
        if "Traceback (most recent call last)" in output or SENSITIVE.search(output):
            raise ValueError(f"unsafe or failed CLI output for {name}")
    return hashlib.sha256(canonical_json(outputs)).hexdigest()


def capture_checkout(root: Path) -> dict[str, str]:
    root = root.resolve()
    with TemporaryDirectory(prefix="peerhub-capture-") as temporary:
        fixture = Path(temporary)
        # Use only OS variables needed to launch the interpreter and an isolated config home.
        env = {key: val for key, val in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}}
        env.update(HOME=temporary, USERPROFILE=temporary, APPDATA=temporary, LOCALAPPDATA=temporary,
                   XDG_CONFIG_HOME=temporary, XDG_DATA_HOME=temporary, TEMP=temporary, TMP=temporary,
                   COLUMNS=COLUMNS, NO_COLOR="1", PEERHUB_MONITOR_PROBE="off")
        prefix = (f"import sys, time; sys.path.insert(0, {str(root)!r}); "
                  f"time.time = lambda: {CLOCK!r};\n")
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", "-c", prefix + CAPTURE, json.dumps((VARIANTS, SEED))],
                cwd=fixture, env=env, capture_output=True, encoding="utf-8",
                stdin=subprocess.DEVNULL, timeout=30, check=False,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("CLI capture timed out") from None
        if result.returncode or result.stderr:
            # Surface only the fixed diagnostic, never the command's stdout or traceback.
            detail = re.search(r"(?m)^ValueError: (CLI capture failed for [\w -]+ \(exit \d+\))$", result.stderr)
            raise ValueError(detail[1] if detail else f"CLI capture failed (exit {result.returncode})")
        outputs: dict[str, str] = json.loads(result.stdout)
        for name, output in outputs.items():
            for path, replacement in ((fixture, "<fixture>"), (root, "<checkout>")):
                for spelling in {str(path), path.as_posix(), str(path).replace("\\", "\\\\")}:
                    output = output.replace(spelling, replacement)
            outputs[name] = output
    capture_digest(outputs)
    return outputs


def capture_record(root: Path, baseline: Path, *, head: str, base: str) -> dict[str, object]:
    before = capture_checkout(baseline)
    after = capture_checkout(root)
    # A removal remains visible in the comparison. Both trees must produce every fixed variant.
    return {"head": head, "baseline": base, "fixture": FIXTURE_DIGEST,
            "baseline_capture": capture_digest(before), "capture": capture_digest(after),
            "before": before, "after": after}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="clean classification-base checkout")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    def commit(root: Path) -> str:
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=root).strip():
            raise ValueError("CLI capture requires clean checkouts")
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

    root = Path.cwd()
    record = capture_record(root, args.baseline, head=commit(root), base=commit(args.baseline))
    args.out.write_bytes(canonical_json(record))


if __name__ == "__main__":
    main()

