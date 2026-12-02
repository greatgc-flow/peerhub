"""Render the packaged binding and live-check tables from defaults and probe evidence."""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from peerhub.extensions.adapters.profiles import list_profiles_from_layers, model_pools_from_layers, profile_pool_mapping
from peerhub.extensions.adapters.registry import SPECS
from tools.profile_evidence import EVIDENCE, PROBE_VERSION, ROOT, atomic_write, digest, read_evidence


def _sealed_rows(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("invalid profile evidence rows")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in cast(list[dict[str, Any]], raw):
        identifier = row["digest"]
        if identifier in seen or digest({key: value for key, value in row.items() if key != "digest"}) != identifier:
            raise ValueError("duplicate or edited profile evidence")
        seen.add(identifier)
        rows.append(row)
    return rows


def _attempt_time(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("probe time needs an offset")
    return timestamp.astimezone(timezone.utc)


def _archived_matches(row: dict[str, Any], profile: dict[str, Any], binding: dict[str, Any], checked: str) -> bool:
    return (row["profile"] == profile["profile"] and row["requested"] == binding and row["checked"] == checked
            and row.get("alias_of") == profile["fields"]["alias_of"]["value"])


def current_evidence(defaults: dict[str, Any], evidence: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Find exact dated evidence for clean packaged resolution, including alias context."""
    archive = _sealed_rows(evidence["archive"])
    attempts = _sealed_rows(evidence["attempts"])
    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for profile in list_profiles_from_layers([("packaged", defaults)], include_meta=True, include_pool_source=True):
        name = profile["profile"]
        raw = defaults["profiles"][name]
        fields = profile["fields"]
        binding = {key: fields[key]["value"] for key in ("model", "effort")}
        checked = raw["checked"]
        peer = name.partition(".")[0]
        version = defaults["observed_versions"].get(peer)
        alias = fields["alias_of"]["value"]
        card: dict[str, Any] = profile["card"] or {}
        references: list[str] = card["evidence"]["value"] if "evidence" in card else []
        historical = [row for row in archive if _archived_matches(row, profile, binding, checked)
                      and f"docs/model-profiles/{row['source']}" in references]
        fresh: list[tuple[datetime, dict[str, Any]]] = []
        for row in attempts:
            if row.get("profile") != name or "plan_revision" in row:
                continue
            if (row.get("probe_version") != PROBE_VERSION or row["requested"] != binding
                    or row.get("alias_of") != alias or row["cli"]["version"] != version or not row["cli"]["identity"]):
                continue
            started = _attempt_time(row["started_at"])
            finished = _attempt_time(row["finished_at"])
            if finished < started:
                raise ValueError(f"{name} probe finished before it started")
            if started.date().isoformat() == checked:
                fresh.append((finished, row))
        if "docs/model-profiles/README.md" in references:
            if not fresh:
                raise ValueError(f"{name} has no current probe for its checked date, binding and CLI version")
            _, row = max(fresh, key=lambda item: (item[0], item[1]["digest"]))
        elif len(historical) == 1:
            row = historical[0]
        else:
            raise ValueError(f"{name} has no matching dated probe for {binding['model']}/{binding['effort'] or 'default'}")
        if row["outcome"] in ("pass", "pending-quota") and row["observed"]["model"] != binding["model"]:
            raise ValueError(f"{name} probe did not observe the requested model")
        if row["outcome"] == "pass" and peer == "cx" and binding["effort"] is not None and row["observed"]["effort"] != binding["effort"]:
            raise ValueError(f"{name} probe did not observe the requested effort")
        if row["outcome"] not in ("pass", "pending-quota", "pending"):
            raise ValueError(f"{name} latest matching probe is {row['outcome']}")
        selected.append((profile, row))
    return selected


_STATUS = {"pass": "PONG", "pending-quota": "PONG pending", "pending": "PONG pending"}


def _effort(peer: str, model: str, effort: str | None) -> str:
    spec = SPECS.get(peer)
    return (spec.profile_effort(model, effort) if spec else effort) or "default"


def _table(columns: tuple[str, ...], records: list[tuple[str, ...]]) -> str:
    return "\n".join("| " + " | ".join(cell.replace("|", r"\|").replace("\n", " ") for cell in row) + " |"
                     for row in (columns, ("---",) * len(columns), *records))


def _blocks(defaults: dict[str, Any], evidence: dict[str, Any]) -> dict[str, dict[str, str]]:
    registry = model_pools_from_layers([("packaged", defaults)])
    bindings: list[tuple[str, ...]] = []
    checks: list[tuple[str, ...]] = []
    current = current_evidence(defaults, evidence)
    for profile, row in current:
        name = profile["profile"]
        peer = name.partition(".")[0]
        raw = defaults["profiles"][name]
        fields: dict[str, Any] = profile["fields"]
        card: dict[str, Any] = profile["card"] or {}
        model = fields["model"]["value"]
        pools, pools_verified = profile_pool_mapping(fields, registry)
        eff = _effort(peer, model, fields["effort"]["value"])
        pool = (", ".join(pools) + ("" if pools_verified else " (unverified)")) if pools else "-"
        bindings.append((name, model, eff, pool, fields["alias_of"]["value"] or "-",
                         card["fallback"]["value"] if "fallback" in card else "-", "Yes" if raw.get("top_tier") else "-"))
        obs = row["observed"]
        observed = obs["model"] or "-"
        if obs["effort"]:
            observed += "/" + obs["effort"]
        source = row.get("source")
        evidence_cell = f"[{row['digest'][:12]}]({source}#packaged-binding-evidence)" if source else row["digest"][:12]
        checks.append((name, raw["checked"], row.get("cli_version") or row.get("cli", {}).get("version") or "-",
                       observed, _STATUS[row["outcome"]], row["provider_cause"] or "-", evidence_cell))
    result = {"README.md": {
        "bindings": f"Defaults revision `{defaults['defaults_revision']}`.\n\n" +
        _table(("Profile", "Model", "Effort", "Pools", "Alias of", "Fallback", "Top tier"), bindings),
        "live-check": _table(("Profile", "Checked", "CLI version", "Observed", "Probe", "Cause", "Evidence"), checks),
    }}
    historical: dict[str, list[tuple[str, ...]]] = {}
    for row in evidence["archive"]:
        source = row["source"]
        if not re.fullmatch(r"live-check-\d{4}-\d\d-\d\d\.md", source):
            raise ValueError("invalid archived profile evidence source")
        name = row["profile"]
        model, effort = row["requested"]["model"], row["requested"]["effort"]
        historical.setdefault(source, []).append((name, model, _effort(name.partition(".")[0], model, effort),
                                                  row["checked"], _STATUS[row["outcome"]]))
    for source, records in historical.items():
        result[source] = {"archived-live-check": _table(("Profile", "Model", "Effort", "Checked", "Probe"), records)}
    return result


def _replace_block(text: str, name: str, body: str) -> str:
    start, end = f"<!-- BEGIN GENERATED {name} -->", f"<!-- END GENERATED {name} -->"
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError(f"missing or duplicate generated markers for {name}")
    head, _, tail = text.partition(start)
    _, closing, rest = tail.partition(end)
    if not closing:
        raise ValueError(f"misordered generated markers for {name}")
    return f"{head}{start}\n\n{body}\n\n{end}{rest}"


def render(root: Path, *, check: bool) -> list[Path]:
    defaults = tomllib.loads((root / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))
    directory = root / "docs/model-profiles"
    blocks = _blocks(defaults, read_evidence(directory / EVIDENCE.name))
    changed: list[Path] = []
    for name, generated in blocks.items():
        path = directory / name
        # Compare content, not line endings: a Windows checkout with core.autocrlf=true stores CRLF.
        current = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        text = current
        for section, body in generated.items():
            text = _replace_block(text, section, body)
        updated = text.encode("utf-8")
        if text != current:
            changed.append(path)
            if not check:
                atomic_write(path, updated)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if a generated block does not match its inputs")
    args = parser.parse_args(argv)
    try:
        changed = render(ROOT, check=args.check)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(f"render_model_profiles: {exc}", file=sys.stderr)
        return 1
    if args.check and changed:
        print("Stale generated profile views: " + ", ".join(path.name for path in changed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
