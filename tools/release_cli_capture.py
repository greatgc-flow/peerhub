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
SEED = {"peer_id": "fixture", "display_name": "Fixture"}
SENSITIVE = re.compile(r"(?i)\b(?:token|password|secret|api[_-]?key)\s*=\s*[^\s]+"
                       r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}\b")
CLOCK = 1796256000.0
COLUMNS = "100"
CAPTURE = """
import argparse
import contextlib
import io
import json
import os
import psutil
import re
import sys
from datetime import datetime, timezone
from functools import partial
from types import SimpleNamespace

psutil.virtual_memory = lambda: SimpleNamespace(available=16 * 2**30)
psutil.cpu_percent = lambda *args, **kwargs: 12.0
psutil.cpu_count = os.cpu_count = lambda *args, **kwargs: 8

from peerhub.cli import monitor_view, view
from peerhub.cli.app import build_parser, main
from peerhub.cli.lessons import load_lessons
from peerhub.core.models import Peer
from peerhub.core.store import CoreStore
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimStore
from peerhub.extensions.observation import ObservationStore

view.render_plan = partial(view.render_plan, tz=timezone.utc)
variants, seed, paths_to_hide = json.loads(sys.argv[1])
path_rules = [(re.compile(pattern, flags), label) for pattern, flags, label in paths_to_hide]
db = '.peerhub/core.db'

def normalize_paths(text):
    for pattern, label in path_rules:
        text = pattern.sub(lambda match: label + re.sub(r'[\\\\/]+', '/', match['suffix']), text)
    return text

render_grouped_frame = monitor_view.render_grouped_frame

def render_fixture_frame(payload, **options):
    # Render the portable path before wrapping it to the capture's fixed width.
    store = dict(payload['store_selection'])
    store['path'] = normalize_paths(store['path'])
    nearest = payload.get('_nearest_store_path')
    return render_grouped_frame(
        {**payload, 'store_selection': store, '_nearest_store_path': normalize_paths(nearest) if nearest else None},
        **options,
    )

monitor_view.render_grouped_frame = render_fixture_frame

class CaptureStream(io.StringIO):
    encoding = 'utf-8'

def invoke(name, argv):
    stdout, stderr = CaptureStream(), CaptureStream()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            status = main(argv)
        except SystemExit as exc:
            status = exc.code
    if status or stderr.getvalue():
        raise ValueError(f'CLI capture failed for {name} (exit {status})')
    return normalize_paths(stdout.getvalue())

def paths(parser, prefix=()):
    yield prefix
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from paths(child, (*prefix, name))

store = CoreStore(db)
store.register_peer(Peer(**seed, created_at=datetime.fromtimestamp(time.time(), timezone.utc).isoformat()))
ObservationStore(db)
Bridge(store, ClaimStore(db, generation='capture-fixture'))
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
                                                 "clock": CLOCK, "capture": CAPTURE, "fixture_version": 2})).hexdigest()


def capture_digest(outputs: dict[str, str]) -> str:
    if missing := (VARIANTS.keys() | {"help"}) - outputs.keys():
        raise ValueError(f"missing CLI capture variant: {', '.join(sorted(missing))}")
    for name, output in outputs.items():
        if not isinstance(output, str) or not output.strip():
            raise ValueError(f"empty CLI capture output for {name}")
        if "Traceback (most recent call last)" in output or SENSITIVE.search(output):
            raise ValueError(f"unsafe or failed CLI output for {name}")
    return hashlib.sha256(canonical_json(outputs)).hexdigest()


def _path_pattern(*roots: Path) -> re.Pattern[str]:
    spellings = {spelling for root in roots for spelling in (str(root), root.as_posix(), root.as_uri())}
    spellings.update(json.dumps(path, ensure_ascii=ascii_only)[1:-1]
                     for path in tuple(spellings) for ascii_only in (True, False))
    prefix = "|".join(re.escape(path) for path in sorted(spellings, key=lambda path: (-len(path), path)))
    # Fixture paths use simple relative names. Preserve their names and use one separator
    # whether the CLI emitted a native path, a JSON string or a file URI.
    return re.compile(rf"(?:{prefix})(?P<suffix>(?:(?:/|\\{{1,2}})[\w.-]+)*)(?![\w.-])",
                      re.IGNORECASE if os.name == "nt" else 0)


def capture_checkout(root: Path) -> dict[str, str]:
    checkout = root.resolve()
    with TemporaryDirectory(prefix="peerhub-capture-") as temporary:
        fixture = Path(temporary).resolve()
        workspace = fixture / "workspace"
        home = fixture / "home"
        config = workspace / ".peerhub" / "config"
        config.mkdir(parents=True)
        # The nearest config and default store both live in the fixture. Discovery
        # therefore stops here even if the temporary directory has configured ancestors.
        (config / "models.toml").write_bytes(b"")
        global_config = home / ".peerhub" / "config"
        global_config.mkdir(parents=True)
        # Inherit only the variables needed to launch Python on Windows.
        env = {key: val for key, val in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}}
        env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
                   XDG_CONFIG_HOME=str(home), XDG_DATA_HOME=str(home), TEMP=str(fixture), TMP=str(fixture),
                   TMPDIR=str(fixture), PEERHUB_CONFIG_HOME=str(global_config), PATH=str(fixture / "bin"),
                   COLUMNS=COLUMNS, NO_COLOR="1", PEERHUB_MONITOR_PROBE="off", PYTHONHASHSEED="0", LC_ALL="C", TZ="UTC0")
        prefix = (f"import sys, time; sys.path.insert(0, {str(checkout)!r}); "
                  f"time.time = lambda: {CLOCK!r};\n")
        fixture_pattern = _path_pattern(fixture, Path(temporary))
        checkout_pattern = _path_pattern(checkout, root.absolute())
        paths_to_hide = [(fixture_pattern.pattern, fixture_pattern.flags, "<fixture>"),
                         (checkout_pattern.pattern, checkout_pattern.flags, "<checkout>")]
        inputs = json.dumps((VARIANTS, SEED, paths_to_hide))
        try:
            result = subprocess.run(
                [sys.executable, "-s", "-P", "-X", "utf8", "-c", prefix + CAPTURE, inputs],
                cwd=workspace, env=env, capture_output=True, encoding="utf-8",
                stdin=subprocess.DEVNULL, timeout=30, check=False,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("CLI capture timed out") from None
        if result.returncode or result.stderr:
            # Surface only the fixed diagnostic, never the command's stdout or traceback.
            detail = re.search(r"(?m)^ValueError: (CLI capture failed for [\w -]+ \(exit \d+\))$", result.stderr)
            raise ValueError(detail[1] if detail else f"CLI capture failed (exit {result.returncode})")
        outputs: dict[str, str] = json.loads(result.stdout)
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

