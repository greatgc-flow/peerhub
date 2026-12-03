"""Plan, verify, apply or roll back a profile overlay in a checkout."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tomllib
from contextlib import ExitStack
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import AbstractSet, Any, cast

from peerhub.extensions.adapters.common import executable_fingerprint, probe_cache_lock
from peerhub.extensions.adapters.profiles import (
    BINDING_KEYS, CARD_KEYS, META_KEYS, WORKSPACE_PROFILE_CONFIG, list_profiles_from_layers,
    model_pools_from_layers, packaged_profile_layer, profile_binding_digest, profile_config_paths,
    profile_pool_mapping, validate_profile_layer,
)
from peerhub.extensions.profile_stats import check_profiles
from peerhub.extensions.quota_probes import real_command, resolve_sys_dir
from tools.model_ping import CLI_PEERS, probe
from tools.profile_evidence import EVIDENCE, PROBE_VERSION, atomic_write, digest, json_bytes, read_evidence, read_json, record_attempt

RECEIPTS = "profile_refresh"
EDITABLE = {*BINDING_KEYS, *CARD_KEYS, *META_KEYS, "pools", "pools_source"}


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace(chr(127), r"\u007f")


def _toml_value(value: object) -> str:
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml_value, cast(list[object], value))) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_quote(k)} = {_toml_value(v)}"
                                for k, v in cast(dict[str, object], value).items()) + " }"
    raise ValueError("unsupported TOML value")


def _toml_bytes(layer: dict[str, Any]) -> bytes:
    # Render top-level tables on their own lines, preserving all parsed TOML values.
    lines = [f"{_quote(key)} = {_toml_value(value)}" for key, value in layer.items() if not isinstance(value, dict)]
    for section, values in layer.items():
        if isinstance(values, dict):
            lines += ["", f"[{_quote(section)}]"]
            lines += [f"{_quote(key)} = {_toml_value(value)}" for key, value in cast(dict[str, object], values).items()]
    return ("\n".join(lines).lstrip("\n") + "\n").encode("utf-8")


def _snapshot(path: Path) -> tuple[str | None, dict[str, Any]]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    return hashlib.sha256(raw).hexdigest(), validate_profile_layer(tomllib.loads(raw.decode("utf-8")), path.name)


def _context(workspace: Path) -> tuple[dict[str, Path], dict[str, str | None], dict[str, dict[str, Any]]]:
    paths = {name: path.resolve() for name, path in profile_config_paths(workspace)}
    if len(set(paths.values())) != len(paths):
        raise ValueError("global and workspace overlays must be distinct")
    layers = {"packaged": packaged_profile_layer()}
    revisions: dict[str, str | None] = {"packaged": hashlib.sha256(_toml_bytes(layers["packaged"])).hexdigest()}
    for scope, path in paths.items():
        revisions[scope], layers[scope] = _snapshot(path)
    return paths, revisions, layers


def _effective(layers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    stack = list(layers.items())
    registry = model_pools_from_layers(stack)
    rows = list_profiles_from_layers(stack, include_pool_source=True, include_meta=True)
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        fields = row["fields"]
        pools, verified = profile_pool_mapping(fields, registry)
        result[row["profile"]] = {**row, "effective_pools": pools, "pools_verified": verified,
                                  "binding_digest": profile_binding_digest(row, registry)}
    return result


def _proposal(path: Path) -> dict[str, dict[str, Any]]:
    proposal = tomllib.loads(path.read_text(encoding="utf-8"))
    if set(proposal) - {"profiles", "remove"} or not all(isinstance(v, dict) for v in proposal.values()):
        raise ValueError("proposal accepts [profiles] assignments and [remove] field lists")
    entries = cast(dict[str, object], proposal.get("profiles", {}))
    if not all(isinstance(fields, dict) for fields in entries.values()):
        raise ValueError("each [profiles] entry must be a table")
    edits = cast(dict[str, dict[str, Any]], entries)
    for name, keys in proposal.get("remove", {}).items():
        fields = edits.setdefault(name, {})
        if not isinstance(keys, list):
            raise ValueError("each [remove] entry must be a list of fields")
        for key in cast(list[object], keys):
            if not isinstance(key, str) or key in fields:
                raise ValueError("each removed field must occur once and have no assigned value")
            fields[key] = None
    if not edits:
        raise ValueError("choose at least one CLI profile")
    for name, fields in edits.items():
        if (not re.fullmatch(r"(?:ag|cc|cx)\.[a-zA-Z0-9_.-]+", name)
                or set(fields) - EDITABLE):
            raise ValueError(f"invalid CLI profile or refresh fields for {name}")
    return edits


def _owned_fields(layer: dict[str, Any], edits: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    profiles = layer.get("profiles", {})
    return {name: {key: profiles.get(name, {}).get(key) for key in fields} for name, fields in edits.items()}


def _patch(layer: dict[str, Any], fields: dict[str, dict[str, Any]], *,
           remove_tables: AbstractSet[str] = frozenset()) -> dict[str, Any]:
    updated = copy.deepcopy(layer)
    profiles = updated.setdefault("profiles", {})
    for name, values in fields.items():
        entry = profiles.setdefault(name, {})
        for key, value in values.items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value
        if not entry and name in remove_tables:
            del profiles[name]
    if not profiles and "profiles" not in layer:
        updated.pop("profiles")
    return updated


def _stage(layer: dict[str, Any], edits: dict[str, dict[str, Any]], created: list[str]) -> dict[str, Any]:
    return _patch(layer, edits, remove_tables=set(edits) - set(layer.get("profiles", {})) - set(created))


def _compute(workspace: Path, scope: str, edits: dict[str, dict[str, Any]]) -> dict[str, Any]:
    paths, revisions, layers = _context(workspace)
    before = _effective(layers)
    layer = layers[scope]
    previous = _owned_fields(layer, edits)
    # A repeat assignment can intentionally verify a binding after a CLI upgrade.
    created = sorted(name for name, fields in edits.items()
                     if name not in layer.get("profiles", {}) and any(value is not None for value in fields.values()))
    staged = _stage(layer, edits, created)
    after = _effective({**layers, scope: staged})
    affected = sorted(set(edits) | {name for name, row in after.items() if before.get(name) != row})
    if any(name not in after for name in affected):
        raise ValueError("verification requires an effective CLI profile for every proposed entry")
    shadowed: dict[str, list[str]] = {}
    if scope == "global":
        for name, fields in edits.items():
            row = after[name]
            card: dict[str, Any] = row["card"] or {}
            provenance: dict[str, Any] = {**row["fields"], **card, "reasoning_effort": row["fields"]["effort"],
                                          "effort_override": row["fields"]["effort"]}
            keys = [key for key in fields if provenance.get(key, {}).get("source") == "workspace"]
            if keys:
                shadowed[name] = keys
    raw_receipts: object = layer.get(RECEIPTS, {})
    if not isinstance(raw_receipts, dict):
        raise ValueError(f"{RECEIPTS} must be a table")
    receipts = cast(dict[str, Any], raw_receipts)
    return {"workspace": str(workspace), "scope": scope, "paths": {name: str(path) for name, path in paths.items()},
            "base": revisions, "edits": edits, "previous": previous, "created_tables": created,
            "had_profiles": "profiles" in layer, "had_receipts": RECEIPTS in layer,
            "previous_receipts": {name: receipts.get(name) for name in affected},
            "shadowed": shadowed, "effective": {name: {"before": before.get(name), "after": after[name]} for name in affected}}


def _check_plan(plan: dict[str, Any]) -> None:
    if plan.get("schema_version") != 1 or digest(plan.get("approval")) != plan.get("revision"):
        raise ValueError("plan revision is invalid")
    approval = plan["approval"]
    current = _compute(Path(approval["workspace"]), approval["scope"], approval["edits"])
    if digest(current) != digest({key: value for key, value in approval.items() if key != "created_at"}):
        raise ValueError("overlay or effective bindings changed since plan")


def _prunable(workspace: Path, scope: str, plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Offer to drop still-owned values that have reached packaged defaults."""
    approval = plan["approval"]
    _current_path(approval)
    _, _, layers = _context(workspace)
    layer = layers[scope]
    receipts: dict[str, Any] = layer.get(RECEIPTS, {})
    packaged: dict[str, Any] = layers["packaged"]["profiles"]
    current = _owned_fields(layer, approval["edits"])
    edits: dict[str, dict[str, Any]] = {}
    for name, fields in approval["edits"].items():
        if name not in receipts or receipts[name] != plan.get("verified", {}).get(name):
            continue
        for key, applied in fields.items():
            default = packaged.get(name, {}).get(key)
            if applied is not None and digest(applied) == digest(default) == digest(current[name][key]):
                edits.setdefault(name, {})[key] = None
    if not edits:
        raise ValueError("no still-owned overlay fields match packaged defaults")

    def values(stack: dict[str, dict[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name, row in _effective(stack).items():
            fields: dict[str, Any] = row["fields"]
            card: dict[str, Any] = row["card"] or {}
            result[name] = ({key: cell["value"] for key, cell in fields.items()},
                            {key: cell["value"] for key, cell in card.items()},
                            row["effective_pools"], row["pools_verified"])
        return result

    staged = {**layers, scope: _patch(layer, edits)}
    if values(staged) != values(layers):
        raise ValueError("pruning these fields would change effective bindings, pools or cards")
    return edits


def _bindings(plan: dict[str, Any]) -> dict[str, tuple[str, str, str | None]]:
    bindings: dict[str, tuple[str, str, str | None]] = {}
    for name, item in plan["approval"]["effective"].items():
        row = item["after"]
        peer = name.partition(".")[0]
        fields = row["fields"]
        model = fields["model"]["value"]
        if peer not in CLI_PEERS or not model or fields["selection_mode"]["value"] != "pinned":
            raise ValueError(f"{name} needs a pinned CLI binding for verification")
        bindings[name] = (peer, model, fields["effort"]["value"])
    return bindings


def _receipt(plan: dict[str, Any], name: str, attempt: dict[str, Any], identifier: str) -> dict[str, str]:
    cli = attempt["cli"]
    return {"revision": plan["revision"], "binding": plan["approval"]["effective"][name]["after"]["binding_digest"],
            "attempt": identifier, "identity": cli["identity"], "version": cli["version"]}


def _verify(plan: dict[str, Any], evidence: Path) -> dict[str, dict[str, str]]:
    _check_plan(plan)
    approval = plan["approval"]
    if approval["shadowed"]:
        raise ValueError(f"workspace {approval['paths']['workspace']} shadows a proposed global field")
    bindings = _bindings(plan)
    workspace = Path(approval["workspace"])
    _, _, layers = _context(workspace)
    scope = approval["scope"]
    layers[scope] = _stage(layers[scope], approval["edits"], approval["created_tables"])
    staged = list(_effective(layers).values())
    checks = check_profiles(staged, [], workspace, peers={p for p, _, _ in bindings.values()}, check_local=False)
    problems = {key: checks[key] for key in ("catalog_failures", "version_failures") if checks[key]}
    for key in ("missing_models", "unsupported_efforts", "unknown_efforts", "invalid_fallbacks", "fallback_warnings"):
        findings = checks[key]
        matched = sorted(set(findings) & bindings.keys())
        if matched:
            problems[key] = {name: findings[name] for name in matched} if isinstance(findings, dict) else matched
    if problems:
        raise ValueError(f"staged profile check {checks['status']}: {json.dumps(problems, sort_keys=True)}")
    results: dict[tuple[str, str, str | None], tuple[dict[str, Any], str]] = {}
    failures: list[str] = []
    for binding in dict.fromkeys(bindings.values()):
        peer, model, effort = binding
        attempt = {**probe(peer, None, model, effort, workspace=workspace), "plan_revision": plan["revision"]}
        results[binding] = (attempt, record_attempt(evidence, attempt))
        if attempt["outcome"] != "pass" or attempt["cli"]["version"] != checks["installed_versions"][peer]:
            failures.append(f"{peer}/{model}/{effort or '-'} {attempt['outcome']} ({attempt['provider_cause'] or 'verify CLI version'})")
    if failures:
        raise ValueError("probe did not verify: " + "; ".join(failures))
    _check_plan(plan)
    return {name: _receipt(plan, name, *results[binding]) for name, binding in bindings.items()}


def _verified_receipts(plan: dict[str, Any], evidence: Path) -> dict[str, dict[str, str]]:
    bindings = _bindings(plan)
    if set(plan.get("verified", {})) != bindings.keys():
        raise ValueError("run verify for this plan before apply")
    approval = plan["approval"]
    attempts = {row["digest"]: row for row in read_evidence(evidence)["attempts"]}
    identities: dict[str, str | None] = {}
    receipts: dict[str, dict[str, str]] = {}
    for name, (peer, model, effort) in bindings.items():
        identifier = plan["verified"][name]["attempt"]
        recorded = attempts.get(identifier, {})
        attempt = {key: value for key, value in recorded.items() if key != "digest"}
        if (digest(attempt) != identifier or attempt.get("plan_revision") != plan["revision"]
                or attempt.get("probe_version") != PROBE_VERSION or attempt.get("outcome") != "pass"
                or attempt.get("peer") != peer or attempt.get("requested") != {"model": model, "effort": effort}
                or attempt.get("observed", {}).get("model") != model
                or (peer == "cx" and effort is not None and attempt["observed"].get("effort") != effort)
                or attempt.get("started_at", "") < approval["created_at"]):
            raise ValueError(f"missing fresh matching probe for {name}")
        cli = attempt["cli"]
        if peer not in identities:
            command = real_command(peer, resolve_sys_dir())
            identities[peer] = executable_fingerprint(command, os.environ) if command else None
        if not cli["identity"] or cli["identity"] != identities[peer] or not cli["version"]:
            raise ValueError(f"CLI executable changed or could not be identified for {name}")
        receipts[name] = _receipt(plan, name, attempt, identifier)
        if plan["verified"][name] != receipts[name]:
            raise ValueError(f"verification receipt was edited for {name}")
    return receipts


def _current_path(approval: dict[str, Any]) -> Path:
    paths = {name: str(path.resolve()) for name, path in profile_config_paths(Path(approval["workspace"]))}
    if paths != approval["paths"]:
        raise ValueError("overlay paths changed since plan")
    return Path(paths[approval["scope"]])


def _apply(plan: dict[str, Any], evidence: Path) -> None:
    approval = plan["approval"]
    path = _current_path(approval)
    _check_plan(plan)
    receipts = _verified_receipts(plan, evidence)
    layer = _snapshot(path)[1]
    updated = _stage(layer, approval["edits"], approval["created_tables"])
    updated.setdefault(RECEIPTS, {}).update(receipts)
    raw = _toml_bytes(updated)
    atomic_write(path, raw, before_replace=lambda: _check_plan(plan))
    # Compare live readback through the same layer resolver used in planning.
    _, _, layers = _context(Path(approval["workspace"]))
    effective = _effective(layers)
    if any(effective.get(name) != row["after"] for name, row in approval["effective"].items()):
        raise ValueError("effective readback differs from plan; use rollback and inspect the overlay")


def _rollback(plan: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    approval = plan["approval"]
    workspace = Path(approval["workspace"])
    scope = approval["scope"]
    path = _current_path(approval)
    _, revisions, layers = _context(workspace)
    layer = layers[scope]
    receipts = layer.get(RECEIPTS, {})
    affected = approval["effective"]
    verified = plan.get("verified")
    owned = {
        name for name in affected
        if isinstance(receipts, dict) and isinstance(verified, dict) and isinstance(receipt := receipts.get(name), dict)
        and receipt == verified.get(name) and receipt.get("revision") == plan["revision"]
    }
    if dry_run and not owned and revisions == approval["base"]:
        _check_plan(plan)
        return {name: {"before": row["after"], "after": row["before"]} for name, row in affected.items()}
    if owned != affected.keys() or digest(_owned_fields(layer, approval["edits"])) != digest(approval["edits"]):
        raise ValueError("rollback conflict: a planned field or verification was edited")
    restored = _patch(layer, approval["previous"], remove_tables=set(approval["created_tables"]))
    for name, previous in approval["previous_receipts"].items():
        if previous is None:
            del restored[RECEIPTS][name]
        else:
            restored[RECEIPTS][name] = previous
    for key, existed in (("profiles", approval["had_profiles"]), (RECEIPTS, approval["had_receipts"])):
        if not existed and not restored.get(key):
            restored.pop(key, None)
    current = _effective(layers)
    result = _effective({**layers, scope: restored})
    changes = {name: {"before": current.get(name), "after": result.get(name)}
               for name in sorted(current.keys() | result.keys()) if current.get(name) != result.get(name)}
    if not dry_run:
        def unchanged() -> None:
            if _context(workspace)[1] != revisions:
                raise ValueError("overlay changed during rollback")

        if revisions[scope] is not None and approval["base"][scope] is None and not restored:
            unchanged()
            path.unlink()
        else:
            atomic_write(path, _toml_bytes(restored), before_replace=unchanged)
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    planning = commands.add_parser("plan", help="preview the effective binding diff without CLI probes")
    planning.add_argument("proposal", type=Path)
    planning.add_argument("plan", type=Path)
    planning.add_argument("--scope", choices=("workspace", "global"))
    planning.add_argument("--workspace", type=Path)
    planning.add_argument("--prune", action="store_true", help="use an applied plan as the proposal for pruning")
    for action in ("verify", "apply", "rollback"):
        command = commands.add_parser(action)
        command.add_argument("plan", type=Path)
        if action in ("verify", "apply"):
            command.add_argument("--evidence", type=Path, default=EVIDENCE)
        if action in ("apply", "rollback"):
            command.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "plan":
            if args.prune:
                previous = read_json(args.proposal)
                if (previous.get("schema_version") != 1 or digest(previous.get("approval")) != previous.get("revision")
                        or args.workspace or args.scope):
                    raise ValueError("pruning needs an applied plan and uses its workspace and scope")
                workspace = Path(previous["approval"]["workspace"]).resolve(strict=True)
                scope = previous["approval"]["scope"]
                edits = _prunable(workspace, scope, previous)
            else:
                workspace = (args.workspace or Path.cwd()).resolve(strict=True)
                scope = args.scope or "workspace"
                edits = _proposal(args.proposal)
            if not workspace.is_dir():
                raise ValueError("workspace must be a directory")
            plan_path = args.plan.resolve()
            approval = _compute(workspace, scope, edits)
            paths = {name: Path(path) for name, path in approval["paths"].items()}
            overlay = paths["workspace"]
            if scope == "workspace" and overlay != (workspace / WORKSPACE_PROFILE_CONFIG).resolve():
                raise ValueError(f"workspace inherits {overlay}; select its directory with --workspace to edit it")
            excluded = {args.proposal.resolve(), EVIDENCE.resolve(), *paths.values()}
            if plan_path in excluded or plan_path.exists():
                raise ValueError("use a new plan file outside the input files")
            approval["created_at"] = datetime.now(timezone.utc).isoformat()
            plan = {"schema_version": 1, "revision": digest(approval), "approval": approval}
            atomic_write(plan_path, json_bytes(plan))
            sys.stdout.write(json_bytes(plan).decode("ascii"))
            return 0
        plan = read_json(args.plan)
        if plan.get("schema_version") != 1 or digest(plan.get("approval")) != plan.get("revision"):
            raise ValueError("plan revision is invalid")
        approval = plan["approval"]
        path = _current_path(approval)
        if args.action in ("verify", "apply"):
            protected = {args.plan.resolve(), *(Path(p) for p in approval["paths"].values())}
            if args.evidence.resolve() in protected:
                raise ValueError("evidence must use a separate file")
        if args.action == "verify":
            verified = _verify(plan, args.evidence)
            atomic_write(args.plan, json_bytes({**plan, "verified": verified}))
            print(f"Verified {plan['revision']}")
            return 0
        if args.dry_run:
            if args.action == "apply":
                _check_plan(plan)
                preview = {"effective": approval["effective"], "shadowed": approval["shadowed"]}
            else:
                preview = {"effective": _rollback(plan, dry_run=True)}
            sys.stdout.write(json_bytes(preview).decode("ascii"))
            return 0
        with ExitStack() as locks:
            # Serialize cooperating writes to existing layers. A missing other layer is still checked before replace.
            for target in sorted(Path(p) for p in approval["paths"].values()):
                if target != path and not target.parent.exists():
                    continue
                lock = target.with_name(target.name + ".refresh")
                if locks.enter_context(probe_cache_lock(lock, 0)) != "acquired":
                    raise ValueError("another overlay write is in progress or the lock is unavailable")
            if args.action == "apply":
                _apply(plan, args.evidence)
            else:
                _rollback(plan, dry_run=False)
        print(f"{args.action} complete {plan['revision']}")
        return 0
    except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"profile_refresh: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
