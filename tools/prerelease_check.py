"""Write the read-only pre-release review report (docs/release-workflow.md#pre-release-review-checklist).

Provider CLIs are read only through `tools.cli_surface status` and `check` (`--help` and `--version` scans) and
uncached version probes: no model prompt runs and no quota is spent.
"""
from __future__ import annotations

import argparse
import difflib
import io
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tools.provider_probe import run_provider_version, timeout_detail
from tools.release_notes import release_notes

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = "tests/golden/cli"
CLI_SOURCES = ("peerhub/cli", "peerhub/config_data", "docs/adapters", "docs/batch.md")
DIFF_LINES = 120

# id, review item, sign-off. A box is ticked by the lead as `- [x]`.
JUDGMENT_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("a-capability-guidance",
     "(a) diag, diag --plan, diag readiness, profile cards, lane briefs/TOOLS lines, docs/adapters/*.md and "
     "docs/batch.md \"Choosing profiles\" guide users to web, writable, effort levels, top tier, structured "
     "output, subagents, long context and the newest models for each peer",
     "lead"),
    ("b-provider-changelogs",
     "(b) upstream changelogs for cc, cx and ag since the last cut are read; changed, removed or deprecated "
     "flags and defaults the adapters use and new models are listed with an action or \"none\"",
     "lead"),
    ("b-cli-surface",
     "(b) every `tools.cli_surface check` change in section 2 is handled: each USED-BY impact is fixed or filed, "
     "and the baseline is refreshed with `python -m tools.cli_surface update` in the same PR",
     "lead"),
    ("c-cli-surface",
     "(c) every changed PeerHub help, usage, explain and guide output in section 3 matches a changelog entry "
     "or pending fragment in section 4, and nothing unusual remains unfiled",
     "lead"),
    ("safety-peer-review",
     "an (a) or (b) finding that changes safety has one independent peer review recorded, or there is no such "
     "finding",
     "lead + one independent peer"),
)


@dataclass(frozen=True)
class SurfaceRun:
    """One `python -m tools.cli_surface COMMAND` result: exit 0 unchanged, 1 changes, 2 scan error."""
    command: str
    exit: int | None  # None when not run (offline)
    lines: tuple[str, ...]

    @property
    def used_by(self) -> list[str]:
        if "USED-BY" not in self.lines:
            return []
        return [line for line in self.lines[self.lines.index("USED-BY") + 1:] if not line.startswith("(no matching")]

    @property
    def changes(self) -> list[str]:
        return list(self.lines[:self.lines.index("USED-BY")] if "USED-BY" in self.lines else self.lines)

    @property
    def result(self) -> str:
        return {None: "not run (--offline)", 0: "unchanged", 1: "changed"}.get(self.exit, f"scan error (exit {self.exit})")


def run_cli_surface(command: str) -> SurfaceRun:
    """Run the existing help-only scanner in process and keep its printed lines."""
    from tools import cli_surface

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_surface.main([command])
    return SurfaceRun(command, code, tuple(line for line in (out.getvalue() + err.getvalue()).splitlines() if line.strip()))


def unified(previous: str, current: str, old: str, new: str) -> str:
    lines = list(difflib.unified_diff(previous.splitlines(keepends=True), current.splitlines(keepends=True), old, new))
    if len(lines) > DIFF_LINES:
        lines = [*lines[:DIFF_LINES], f"... {len(lines) - DIFF_LINES} more diff lines\n"]
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def _provider_version(peer: str) -> tuple[str | None, str | None]:
    from peerhub.extensions.adapters.common import PROBE_TIMEOUT_FLAGS, launch_environment
    from peerhub.extensions.adapters.registry import SPECS
    from peerhub.extensions.quota_probes import real_command

    try:
        command = real_command(peer)
        if command is None:
            return None, "CLI not found"
        spec = SPECS[peer]
        result = run_provider_version([*command, *spec.launch_prefix(ROOT)],
                                      env=launch_environment(spec, os.environ), cwd=str(ROOT))
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        return None, type(exc).__name__
    failure = result.failure
    if failure is not None:
        return None, timeout_detail(failure) if failure in PROBE_TIMEOUT_FLAGS else failure
    return result.version, None if result.version is not None else "no version reported"


def provider_versions(offline: bool) -> list[tuple[str, str | None, str, str]]:
    """Return the installed and packaged observed versions with their comparison."""
    from peerhub.extensions.adapters.profiles import packaged_defaults_meta

    rows = []
    for peer, expected in packaged_defaults_meta()["observed_versions"].items():
        installed, failure = (None, "offline") if offline else _provider_version(peer)
        result = failure or ("match" if installed == expected else "drift")
        rows.append((peer, installed, str(expected), result))
    return rows


def git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, check=True, timeout=60).stdout


def last_tag(root: Path, head: str) -> str:
    return git(root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", head).decode().strip()


def require_clean_checkout(root: Path) -> None:
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("pre-release report collection requires a clean checkout")


def golden_at(root: Path, tag: str) -> dict[str, str]:
    names = git(root, "ls-tree", "-r", "--name-only", tag, "--", GOLDEN).decode().split()
    if not names:
        return {}
    raw = git(root, "cat-file", "--batch", stdin="".join(f"{tag}:{name}\n" for name in names).encode())
    files: dict[str, str] = {}
    for name in names:
        header, _, raw = raw.partition(b"\n")
        size = int(header.split()[2])
        files[name.removeprefix(GOLDEN + "/")] = raw[:size].decode("utf-8")
        raw = raw[size + 1:]
    return files


def surface_diff(before: Mapping[str, str], after: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """(name, added/removed/changed, diff) for every PeerHub help or explain output that differs."""
    rows = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        status = "added" if old is None else "removed" if new is None else "changed"
        rows.append((name, status, unified(old or "", new or "", f"a/{name}", f"b/{name}")))
    return rows


def fragments(root: Path) -> list[tuple[str, str]]:
    directory = root / "changelog.d"
    if not directory.is_dir():
        return []
    return [(path.name, path.read_text(encoding="utf-8").strip()) for path in sorted(directory.glob("*.md"))]


def launch_probes() -> list[tuple[str, str, str, str]]:
    from peerhub.extensions.adapters.profiles import read_launch_probe_results

    rows = []
    for peer, options in sorted(read_launch_probe_results().items()):
        if isinstance(options, dict):
            for option, entry in sorted(options.items()):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
                if isinstance(entry, dict) and "status" in entry:
                    rows.append((f"{peer}.{option}", str(entry.get("status")), str(entry.get("checked_at")),  # pyright: ignore[reportUnknownMemberType]
                                 str(entry.get("evidence"))))  # pyright: ignore[reportUnknownMemberType]
    return rows


@dataclass
class Report:
    version: str
    since: str
    head: str
    generated: str
    versions: list[tuple[str, str | None, str, str]]
    cli_surface: list[SurfaceRun]
    surface: list[tuple[str, str, str]] | None
    sources: list[str]
    fragments: list[tuple[str, str]]
    probes: list[tuple[str, str, str, str]]
    prepared_notes: str = ""


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render(report: Report, *, receipt_sha256: str | None = None) -> str:
    out = [
        f"# PeerHub pre-release review {report.version}", "",
        f"Version: {report.version}", f"Since: {report.since}", f"Head: {report.head}",
    ]
    if receipt_sha256 is not None:
        out.append(f"Receipt SHA256: {receipt_sha256}")
    out += [
        f"Generated: {report.generated}", "",
        "Read-only report: provider CLIs ran with `--help` and `--version` only; no model prompt ran.",
        ("Tick each judgment box in section 6 as `- [x]` before `python -m tools.release_flow run --publish --checklist FILE`."
         if receipt_sha256 is not None else "Preliminary report. Generate the publication checklist with `--receipt-sha256`."),
        "", "## 1. Provider CLI versions", "",
        "| peer | installed | packaged observed | result |", "| --- | --- | --- | --- |",
        *(f"| {peer} | {installed or 'UNKNOWN'} | {expected} | {result} |" for peer, installed, expected, result in report.versions),
        "", "## 2. Provider CLI surface (`tools.cli_surface`)", "",
        "Baseline: `docs/adapters/cli-surface/{cc,cx,ag}.json`.", "",
        "| command | result |", "| --- | --- |",
        *(f"| `python -m tools.cli_surface {run.command}` | {run.result} |" for run in report.cli_surface),
    ]
    for run in report.cli_surface:
        if run.exit:
            out += ["", f"`{run.command}` output:", "", "```text", *run.changes, "```"]
    if check := next((run for run in report.cli_surface if run.command == "check" and run.exit == 1), None):
        out += ["", "USED-BY impacts (fix in the adapters, then `python -m tools.cli_surface update` in the same PR):", ""]
        out += [f"- {_cell(line)}" for line in check.used_by] or ["- none (no changed token is referenced by adapters or profiles)"]
    out += ["", f"## 3. PeerHub CLI surface since {report.since}", ""]
    if report.surface is None:
        out.append(f"No golden CLI snapshot at {report.since}; review `git diff {report.since} -- {GOLDEN}` by hand.")
    elif not report.surface:
        out.append("No help or explain output changed.")
    else:
        out += ["| output | change |", "| --- | --- |", *(f"| {name} | {status} |" for name, status, _ in report.surface)]
        for name, _, diff in report.surface:
            out += ["", f"<details><summary>{name}</summary>", "", "```diff", diff.rstrip("\n"), "```", "</details>"]
    out += ["", "Changed CLI and guidance sources: " + (", ".join(f"`{path}`" for path in report.sources) or "none")]
    out += ["", "## 4. Changelog evidence", "",
            f"### Prepared changelog for {report.version}", "", report.prepared_notes or "None.",
            "", "### Pending changelog fragments", ""]
    out += [f"- `{name}`: {_cell(text)}" for name, text in report.fragments] or ["None."]
    out += ["", "## 5. Recorded launch-option probes", ""]
    if report.probes:
        out += ["| option | status | checked | evidence |", "| --- | --- | --- | --- |",
                *(f"| {name} | {status} | {checked} | {_cell(evidence)} |" for name, status, checked, evidence in report.probes)]
    else:
        out.append("No recorded results (live probes are opt-in: `peerhub probe --live --only PEER.OPTION`).")
    out += ["", "## 6. Judgment sign-off", ""]
    out += [f"- [ ] {key}: {text} (sign-off: {who})" for key, text, who in JUDGMENT_ITEMS]
    return "\n".join(out) + "\n"


def signoff_errors(text: str, version: str, *, head: str, receipt_sha256: str) -> list[str]:
    """Validate the release binding and the lead's judgment boxes."""
    errors = []
    for label, expected in (("Version", version), ("Head", head), ("Receipt SHA256", receipt_sha256)):
        values = re.findall(rf"^{label}:(.*)$", text, re.MULTILINE)
        if not values:
            errors.append(f"report is missing {label}")
        elif len(values) != 1:
            errors.append(f"report contains duplicate {label} fields")
        elif values[0] != f" {expected}":
            errors.append(f"report {label} does not match {expected}")
    for key, _, _ in JUDGMENT_ITEMS:
        box = re.search(rf"^- \[([ xX])\] {re.escape(key)}:", text, re.MULTILINE)
        if box is None:
            errors.append(f"judgment item {key} is missing")
        elif box[1] == " ":
            errors.append(f"judgment item {key} is not ticked")
    if re.search(r"^\s*- \[ \]", text, re.MULTILINE) and not any("not ticked" in error for error in errors):
        errors.append("an unticked box remains")
    return errors


def collect(root: Path, since: str | None, version: str, *, offline: bool,
            surface_runner: Callable[[str], SurfaceRun] = run_cli_surface) -> Report:
    from tools.cli_snapshot import capture as capture_surface

    head = git(root, "rev-parse", "HEAD").decode().strip()
    require_clean_checkout(root)
    since = since or last_tag(root, head)
    before = golden_at(root, since)
    sources = git(root, "diff", "--name-only", since, head, "--", *CLI_SOURCES).decode().split()
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    try:
        prepared_notes = release_notes(changelog, version).strip()
    except ValueError:  # A preliminary report can precede version preparation.
        prepared_notes = ""
    report = Report(
        version=version, since=since, head=head,
        generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        versions=provider_versions(offline),
        cli_surface=[SurfaceRun(command, None, ()) if offline else surface_runner(command) for command in ("status", "check")],
        surface=surface_diff(before, capture_surface()) if before else None, sources=sources,
        fragments=fragments(root), probes=launch_probes(), prepared_notes=prepared_notes,
    )
    require_clean_checkout(root)
    if git(root, "rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("HEAD changed during pre-release report collection")
    return report


def main(argv: list[str] | None = None) -> int:
    from peerhub._version import __version__

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", metavar="TAG", help="previous release tag (default: latest v* tag)")
    parser.add_argument("--out", type=Path, metavar="FILE", help="write the Markdown report here (default: stdout)")
    parser.add_argument("--version", default=__version__, metavar="X.Y.Z", help="release version (default: package version)")
    parser.add_argument("--receipt-sha256", metavar="DIGEST", help="staged receipt SHA-256 printed by release_flow")
    parser.add_argument("--offline", action="store_true", help="run no provider CLI at all")
    args = parser.parse_args(argv)
    if args.receipt_sha256 is not None and re.fullmatch(r"[0-9a-f]{64}", args.receipt_sha256) is None:
        parser.error("--receipt-sha256 needs 64 lowercase hexadecimal digits")
    try:
        report = render(collect(ROOT, args.since, args.version, offline=args.offline),
                        receipt_sha256=args.receipt_sha256)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        print(f"prerelease check failed: {exc}", file=sys.stderr)
        return 2
    if args.out is None:
        sys.stdout.write(report)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8", newline="\n")
        print(f"Wrote {args.out}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
