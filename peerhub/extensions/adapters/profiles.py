"""Read-only declarative model/profile selection, not provider availability evidence.

Explicit profiles use workspace > global > packaged per-key configuration.
No profile is selected implicitly, and no wildcard invents a named profile.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import tomllib
from datetime import date
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from peerhub._model_config import (
    PACKAGED_MODEL_CONFIG,
    WORKSPACE_PROFILE_CONFIG as WORKSPACE_PROFILE_CONFIG,
    config_home as config_home,
    profile_config_paths as profile_config_paths,
    validate_timeout_table,
)
from peerhub.core.peer_kinds import API_PEER_KINDS, BUILTIN_PEER_KINDS, MODEL_SLUG_EFFORTS, QUOTA_CAPABLE_PEERS
from peerhub.core.scalars import finite_number, is_finite_number
from peerhub.extensions.runtime_contract import unique_json_object


DISPATCH_KEY = "dispatch.exclude_peers"


class DispatchConfigError(ValueError):
    """An owner configuration could not supply a valid dispatch policy."""

    code = "profile_config_error"
    exit_code = 1


class CostConfigError(DispatchConfigError):
    """Published rates or benchmark measurements could not be read."""


def _load_layer(path: Path | Traversable) -> dict[str, Any]:
    with path.open("rb") as handle:
        layer = tomllib.load(handle)
    return validate_profile_layer(layer, str(path))


def validate_profile_layer(layer: dict[str, Any], source: str) -> dict[str, Any]:
    """Validate the common envelope for a loaded or staged layer."""
    version = layer.get("schema_version", 1)
    if type(version) is not int or version != 1:
        raise ValueError("model profile config schema_version must be 1")
    if not isinstance(layer.get("profiles", {}), dict):
        raise ValueError("model profile config [profiles] must be a table")
    dispatch = layer.get("dispatch", {})
    if not isinstance(dispatch, dict):
        raise DispatchConfigError(f"{source}: {DISPATCH_KEY} requires [dispatch] to be a table")
    excluded: object = cast(dict[str, Any], dispatch).get("exclude_peers", [])
    if not isinstance(excluded, list):
        raise DispatchConfigError(f"{source}: {DISPATCH_KEY} must be an array of built-in peer kinds")
    for kind in cast(list[object], excluded):
        if kind not in BUILTIN_PEER_KINDS:
            raise DispatchConfigError(f"{source}: {DISPATCH_KEY} contains invalid kind {kind!r}; "
                                      f"expected one of {', '.join(BUILTIN_PEER_KINDS)}")
    try:
        validate_timeout_table(layer.get("ask_timeouts", {}))
    except ValueError as exc:
        raise DispatchConfigError(f"{source}: {exc}") from exc
    return layer


def dispatch_exclusions(workspace: str | Path | None = None) -> dict[str, list[Path]]:
    """Every owner file excluding each kind, including the invoking workspace when -w differs."""
    sources: dict[str, list[Path]] = {}
    paths = [path.absolute() for _, path in (*profile_config_paths(Path.cwd()), *profile_config_paths(workspace))]
    for path in dict.fromkeys(paths):
        try:
            layer = _load_layer(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except DispatchConfigError:
            raise
        except (ValueError, OSError) as exc:
            raise DispatchConfigError(f"{path}: cannot read {DISPATCH_KEY}: {exc}") from exc
        for kind in dict.fromkeys(cast(list[str], layer.get("dispatch", {}).get("exclude_peers", []))):
            sources.setdefault(kind, []).append(path)
    return sources


def packaged_profile_layer() -> dict[str, Any]:
    packaged = resources.files("peerhub.config_data").joinpath(PACKAGED_MODEL_CONFIG)
    return _load_layer(packaged)


def _load_layers(workspace: str | Path | None) -> list[tuple[str, dict[str, Any]]]:
    layers = [("packaged", packaged_profile_layer())]
    for name, path in profile_config_paths(workspace):
        if path.exists():
            layers.append((name, _load_layer(path)))
    return layers


def launch_option_states(kind: str, workspace: str | Path | None) -> dict[str, str]:
    """Packaged names and effective workspace > global > packaged states."""
    try:
        layers = _load_layers(workspace)
        states: dict[str, str] = {}
        for source, layer in layers:
            table: object = layer.get("launch_options", {})
            if not isinstance(table, dict):
                raise ValueError(f"{source} [launch_options] must be a table")
            entry = cast(dict[str, object], table).get(kind, {})
            if not isinstance(entry, dict):
                raise ValueError(f"{source} [launch_options.{kind}] must be a table")
            for name, state in cast(dict[str, object], entry).items():
                if source != "packaged" and name not in states:
                    raise ValueError(f"{source} launch_options.{kind}.{name} is unknown")
                if not isinstance(state, str) or state not in ("on", "off", "probe"):
                    raise ValueError(f"{source} launch_options.{kind}.{name} must be on, off or probe")
                states[name] = state
        return states
    except (ValueError, OSError) as exc:
        raise DispatchConfigError(f"cannot read launch options: {exc}") from exc


def launch_probe_path() -> Path:
    return config_home() / "launch-option-probes.json"


class LaunchProbeFileError(ValueError):
    def __init__(self, path: Path, problem: Literal["unreadable", "invalid"]) -> None:
        self.path = path
        action = ("Retry or repair access." if problem == "unreadable"
                  else "Move it aside to start over. This loses its breach history and cached proof.")
        super().__init__(f"Launch probe file {path} is {problem}. {action}")


class UnavailableLaunchProbeResults(dict[str, object]):
    """No usable evidence, with the read failure available to gates and writers."""

    def __init__(self, error: LaunchProbeFileError) -> None:
        super().__init__()
        self.error = error


def _invalid_probe_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value}")


def read_launch_probe_results() -> dict[str, object]:
    """Read the cache, distinguishing absence from a file that must be preserved."""
    path = launch_probe_path()
    try:
        with path.open(encoding="utf-8") as handle:
            value: object = json.load(handle, object_pairs_hook=unique_json_object, parse_constant=_invalid_probe_constant)
    except FileNotFoundError:
        # A dangling link is still an existing cache entry and must be preserved.
        try:
            path.lstat()
        except FileNotFoundError:
            return {}
        except OSError:
            pass
        return UnavailableLaunchProbeResults(LaunchProbeFileError(path, "unreadable"))
    except OSError as error:
        failure = LaunchProbeFileError(path, "unreadable")
        failure.__cause__ = error
        return UnavailableLaunchProbeResults(failure)
    except (ValueError, RecursionError):
        return UnavailableLaunchProbeResults(LaunchProbeFileError(path, "invalid"))
    if not isinstance(value, dict):
        return UnavailableLaunchProbeResults(LaunchProbeFileError(path, "invalid"))
    return cast(dict[str, object], value)


def enabled_launch_options(kind: str, workspace: str | Path | None) -> frozenset[str]:
    states = launch_option_states(kind, workspace)
    results = read_launch_probe_results().get(kind)
    peer_results = cast(dict[str, object], results) if isinstance(results, dict) else {}
    enabled = {name for name, state in states.items() if state == "on"}
    for name, state in states.items():
        result = peer_results.get(name)
        if state == "probe" and isinstance(result, dict):
            row = cast(dict[str, object], result)
            evidence = row.get("evidence")
            if row.get("status") == "PASS" and isinstance(evidence, str) and evidence.strip():
                enabled.add(name)
    return frozenset(enabled)


DEFAULT_STREAM_BUDGET = 12  # resumed turns


def stream_budget(workspace: str | Path) -> int:
    """The resumed-turn budget of a session.

    `prompt_tokens` is ignored since #502: an agentic CLI's per-ask prompt total sums every model call of the turn,
    so it never measured the context size, and it warned on most resumed cx asks.
    """
    turns = DEFAULT_STREAM_BUDGET
    for _, layer in _load_layers(workspace):
        section: object = layer.get("stream_budget", {})
        if not isinstance(section, dict):
            raise ValueError("[stream_budget] must be a table")
        settings = cast(dict[str, object], section)
        if "resumed_turns" in settings:
            value = settings["resumed_turns"]
            if type(value) is not int or value <= 0:
                raise ValueError("stream_budget.resumed_turns must be a positive integer")
            turns = value
    return turns


BINDING_KEYS = ("selection_mode", "model", "reasoning_effort")
CARD_KEYS = ("use_for", "avoid_for", "traits", "evidence", "card_checked", "effort_evidence", "fallback")
RATE_NUMBERS = ("input", "cached", "output")
RATE_KEYS = (*RATE_NUMBERS, "unit", "source", "checked")
CACHE_KEYS = ("ttl_seconds", "write", "after_ttl", "source", "checked")
BENCH_KEYS = ("checked", "model", "effort", "task", "score", "seconds", "cost", "evidence")
# 0.25.0 plan D11/A9: optional per-profile fields. They are never inherited from an alias target.
META_KEYS = ("alias_of", "effort_override", "suggest", "measurement", "top_tier")
META_DEFAULTS: dict[str, Any] = {"alias_of": None, "effort_override": None, "suggest": True, "measurement": "measured",
                                 "top_tier": False}
MEASUREMENTS = ("measured", "unmeasured")
_PROFILE_ID = re.compile(rf"(?:{'|'.join(map(re.escape, BUILTIN_PEER_KINDS))})\.[A-Za-z0-9_.-]+")
_NOTICED: set[tuple[str, str, str | None]] = set()


def _nonnegative(value: object) -> bool:
    return is_finite_number(value, overflow_is_missing=True) and value >= 0


def _checked(value: object, field: str) -> str:
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    raise CostConfigError(f"{field} must be a date in YYYY-MM-DD format")


def _cost_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _rate_source(value: object) -> bool:
    if not _cost_text(value):
        return False
    url = cast(str, value)
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ("https", "http") and bool(parsed.hostname) and not any(char.isspace() for char in url)
    except ValueError:
        return False


def _check_provenance(entry: dict[str, Any], field: str) -> None:
    if "source" in entry:
        value = entry["source"]
        urls = cast(list[object], value) if isinstance(value, list) else [value]
        if not urls or not all(_rate_source(url) for url in urls):
            raise CostConfigError(f"{field}.source must contain pricing URLs")
    if "checked" in entry:
        entry["checked"] = _checked(entry["checked"], f"{field}.checked")


def cache_facts(layers: list[tuple[str, dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    """Prompt-cache lifetime and write price per runtime kind (#1295); the read price is in [model_rates]."""
    facts: dict[str, dict[str, Any]] = {}
    for layer_name, layer in layers:
        section = layer.get("cache", {})
        if not isinstance(section, dict):
            raise CostConfigError(f"{layer_name} [cache] must be a table")
        for kind, raw in cast(dict[str, object], section).items():
            field = f"{layer_name} cache.{kind}"
            if not isinstance(raw, dict):
                raise CostConfigError(f"{field} must be a table")
            entry = dict(cast(dict[str, Any], raw))
            if entry.keys() - set(CACHE_KEYS):
                raise CostConfigError(f"{field} has unknown cache keys")
            if "ttl_seconds" in entry and (type(entry["ttl_seconds"]) is not int or entry["ttl_seconds"] <= 0):
                raise CostConfigError(f"{field}.ttl_seconds must be a positive integer")
            if "write" in entry and not _nonnegative(entry["write"]):
                raise CostConfigError(f"{field}.write must be a finite nonnegative number")
            if "after_ttl" in entry and entry["after_ttl"] not in ("cold", "unknown"):
                raise CostConfigError(f"{field}.after_ttl must be cold or unknown")
            _check_provenance(entry, field)
            facts.setdefault(kind, {}).update(entry)
    for kind, fact in facts.items():
        if missing := set(CACHE_KEYS) - fact.keys():
            raise CostConfigError(f"cache.{kind} missing {', '.join(sorted(missing))}")
    return facts


def _model_rates(layers: list[tuple[str, dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    rates: dict[str, dict[str, Any]] = {}
    for layer_name, layer in layers:
        section = layer.get("model_rates", {})
        if not isinstance(section, dict):
            raise CostConfigError(f"{layer_name} [model_rates] must be a table")
        for model, raw in cast(dict[str, object], section).items():
            field = f"{layer_name} model_rates.{model}"
            if not _cost_text(model) or not isinstance(raw, dict):
                raise CostConfigError(f"{field} must be a named rate table")
            entry = dict(cast(dict[str, Any], raw))
            if entry.keys() - set(RATE_KEYS):
                raise CostConfigError(f"{field} has unknown rate keys")
            for key in RATE_NUMBERS:
                if key in entry and not _nonnegative(entry[key]):
                    raise CostConfigError(f"{field}.{key} must be a finite nonnegative number")
            if "unit" in entry and entry["unit"] not in ("credits", "usd"):
                raise CostConfigError(f"{field}.unit must be credits or usd")
            _check_provenance(entry, field)
            merged = rates.setdefault(model, {})
            if "unit" in entry and "unit" in merged and entry["unit"] != merged["unit"]:
                merged.clear()  # A different unit requires its own prices and provenance.
            merged.update(entry)
    for model, rate in rates.items():
        if missing := set(RATE_KEYS) - rate.keys():
            raise CostConfigError(f"model_rates.{model} missing {', '.join(sorted(missing))}")
    return rates


def _score_pct(value: object) -> float:
    total = 100.0
    points: float | None
    if isinstance(value, str):
        score, sep, maximum = value.strip().partition("/")
        points = float(score if sep else score.removesuffix("%"))
        if sep:
            total = float(maximum)
    else:
        points = finite_number(value, overflow_is_missing=True)
    if points is None or not is_finite_number(total) or not 0 <= points <= total or total == 0:
        raise ValueError("score outside its scale")
    if total == 100:
        return points
    scaled = points * 100
    return scaled / total if is_finite_number(scaled) else (points / total) * 100


def _bench(value: object, model: str | None, effort: str | None) -> dict[str, Any] | None:
    bench = dict(cast(dict[str, Any], value)) if isinstance(value, dict) else {}
    if bench.keys() != set(BENCH_KEYS):
        raise ValueError("profile bench requires " + ", ".join(BENCH_KEYS))
    bench["checked"] = _checked(bench["checked"], "profile bench.checked")
    for key in ("seconds", "cost"):
        if not _nonnegative(bench[key]):
            raise ValueError(f"profile bench.{key} must be a finite nonnegative number")
    for key in ("task", "evidence"):
        if not _cost_text(bench[key]):
            raise ValueError(f"profile bench.{key} must be nonempty text on one line")
    if not isinstance(bench["model"], str) or not _cost_text(bench["model"]) or any(c.isspace() for c in bench["model"]):
        raise ValueError("profile bench.model must be a model ID")
    if not isinstance(bench["effort"], str) or bench["effort"] not in MODEL_SLUG_EFFORTS:
        raise ValueError("profile bench.effort must name a measured effort")
    try:
        bench["score_pct"] = _score_pct(bench["score"])
    except ValueError as exc:
        raise ValueError("profile bench.score must be a 0-100 percentage or points/total") from exc
    return bench if (bench["model"], bench["effort"]) == (model, effort) else None


def _card(effective: dict[str, Any], sources: dict[str, str]) -> dict[str, Any] | None:
    """Validate format only (repo paths are not in the wheel); existence is a packaging test."""
    card = {key: effective[key] for key in CARD_KEYS if key in effective}
    if not card:
        return None
    for key in ("use_for", "avoid_for", "effort_evidence"):
        value = card.get(key)
        if value is not None and (not isinstance(value, str) or not value or len(value) > 80):
            raise ValueError(f"profile card {key} must be a nonempty string of at most 80 characters")
    fallback: object = card.get("fallback")
    if fallback is not None and (not isinstance(fallback, str) or not _PROFILE_ID.fullmatch(fallback)):
        raise ValueError("profile card fallback must be a qualified profile ID")
    traits: object = card.get("traits")
    if traits is not None and (not isinstance(traits, list) or not 1 <= len(cast("list[object]", traits)) <= 3
                               or not all(isinstance(t, str) and t and len(t) <= 40 for t in cast("list[object]", traits))):
        raise ValueError("profile card traits must be 1-3 nonempty strings of at most 40 characters")
    evidence: object = card.get("evidence")
    if (not isinstance(evidence, list) or not evidence
            or not all(isinstance(e, str) and e and not any(c.isspace() for c in e) for e in cast("list[object]", evidence))):
        raise ValueError("profile card needs evidence: a list of lesson ids, repo paths or #issue numbers")
    checked = card.get("card_checked")
    if not isinstance(checked, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", checked):
        raise ValueError("profile card needs card_checked as YYYY-MM-DD")
    return {key: {"value": value, "source": sources[key]} for key, value in card.items()}


def _select_profile(profile: str, layers: list[tuple[str, dict[str, Any]]]) -> tuple[dict[str, Any], dict[str, str]]:
    selected: dict[str, Any] = {}
    sources: dict[str, str] = {}
    found = False
    for name, layer in layers:
        profiles = cast("dict[str, Any]", layer.get("profiles", {}))
        if profile not in profiles:
            continue
        entry = profiles[profile]
        if not isinstance(entry, dict):
            raise ValueError("model profile entry must be a table")
        entry = cast("dict[str, Any]", entry)
        if found and any(key in entry and entry[key] != selected.get(key) for key in BINDING_KEYS):
            for key in CARD_KEYS:  # card evidence belongs to the binding it was checked against
                selected.pop(key, None)
                sources.pop(key, None)
        for key, value in entry.items():
            selected[key] = value
            sources[key] = name
        found = True
    if not found:
        retired = any(name == "packaged" and profile in layer.get("retired_profiles", ()) for name, layer in layers)
        note = " (retired by a release)" if retired else ""
        raise ValueError(f"unknown model profile {profile!r}{note}; run 'peerhub profile list' to see valid profiles")
    return selected, sources


def _check_meta(profile: str, entry: dict[str, Any]) -> None:
    """Validate the optional profile fields of one effective entry (format only)."""
    kind = profile.split(".", 1)[0]
    suggest: object = entry.get("suggest", True)
    if not isinstance(suggest, bool):
        raise ValueError(f"profile {profile}: suggest must be true or false")
    if not isinstance(entry.get("top_tier", False), bool):
        raise ValueError(f"profile {profile}: top_tier must be true or false")
    measurement: object = entry.get("measurement", "measured")
    if measurement not in MEASUREMENTS:
        raise ValueError(f"profile {profile}: measurement must be measured or unmeasured")
    alias: object = entry.get("alias_of")
    override: object = entry.get("effort_override")
    if override is not None and alias is None:
        raise ValueError(f"profile {profile}: effort_override needs alias_of")
    if override is not None and (not isinstance(override, str) or not override):
        raise ValueError(f"profile {profile}: effort_override must be a nonempty string")
    if alias is None:
        return
    if not isinstance(alias, str) or not _PROFILE_ID.fullmatch(alias):
        raise ValueError(f"profile {profile}: alias_of must be a qualified profile id such as {kind}.effort")
    if alias.split(".", 1)[0] != kind:
        raise ValueError(f"profile {profile}: alias_of must name a {kind} profile")
    if alias == profile:
        raise ValueError(f"profile {profile}: alias_of cannot name itself")


def _effective(profile: str, layers: list[tuple[str, dict[str, Any]]]) -> tuple[dict[str, Any], dict[str, str]]:
    """The merged entry of one profile; an alias takes the binding of its target (one level), its own keys on top."""
    selected, sources = _select_profile(profile, layers)
    _check_meta(profile, selected)
    target = selected.get("alias_of")
    if target is None:
        return selected, sources
    target_entry, target_sources = _select_profile(target, layers)
    if target_entry.get("alias_of") is not None:
        raise ValueError(f"profile {profile}: alias chains are not supported ({target} is itself an alias)")
    effective = {key: value for key, value in target_entry.items()
                 if key not in CARD_KEYS and key not in META_KEYS and key != "bench"}
    effective_sources = {key: target_sources[key] for key in effective}
    effective.update(selected)
    effective_sources.update(sources)
    # Later layers win across both tables and both keys. On a tie, keep alias precedence.
    layer_order = {name: index for index, (name, _) in enumerate(layers)}
    efforts = [(entry[key], entry_sources[key]) for entry, entry_sources, key in (
        (selected, sources, "effort_override"), (selected, sources, "reasoning_effort"),
        (target_entry, target_sources, "reasoning_effort"),
    ) if key in entry]
    if efforts:
        effective["reasoning_effort"], effective_sources["reasoning_effort"] = max(
            efforts, key=lambda effort: layer_order[effort[1]])
    return effective, effective_sources


def reset_deprecation_notices() -> None:
    """Forget which alias notices were printed (tests; a long-lived process starts over)."""
    _NOTICED.clear()


def _notice_alias(profile: str, effective: dict[str, Any]) -> None:
    """One stderr line per process and alias when a deprecated alias is resolved for an ask."""
    target, override = str(effective["alias_of"]), effective.get("reasoning_effort")
    key = (profile, target, override)
    if key in _NOTICED:
        return
    _NOTICED.add(key)
    effort = f" with effort {override}" if override else ""
    use = f"--profile {target} --effort {override}" if override else f"--profile {target}"
    print(f"peerhub: profile {profile} is deprecated: an alias of {target}{effort}; use {use}", file=sys.stderr)


def resolve_profile(kind: str, profile: str, workspace: str | Path, *, notice_alias: bool = False) -> tuple[str | None, str | None]:
    profile = qualified_profile(kind, profile)
    if not profile.startswith(kind + ".") or not profile[len(kind) + 1:]:
        raise ValueError("profile must be a fully qualified name for the target provider")
    selected, _ = _effective(profile, _load_layers(workspace))
    values = _profile_values(selected)
    if notice_alias and selected.get("alias_of") is not None:
        _notice_alias(profile, selected)
    return values


def _profile_values(selected: dict[str, Any]) -> tuple[str | None, str | None]:
    mode = selected.get("selection_mode")
    model = selected.get("model") if mode == "pinned" else None
    effort = selected.get("reasoning_effort")
    if mode not in ("pinned", "cli_default"):
        raise ValueError("model profile selection_mode must be pinned or cli_default")
    if mode == "pinned" and (not isinstance(model, str) or not model):
        raise ValueError("pinned model profile requires a nonempty model")
    if effort is not None and (not isinstance(effort, str) or not effort):
        raise ValueError("model profile reasoning_effort must be a nonempty string")
    return model, effort


def qualified_profile(kind: str, profile: str) -> str:
    """Legacy short profile IDs are qualified by the selected provider, never guessed across providers."""
    return f"{kind}.{profile}" if "." not in profile else profile


def inspect_profile(profile: str, workspace: str | Path, *, include_pool_source: bool = False,
                    include_meta: bool = False, include_cost: bool = False) -> dict[str, Any]:
    """Return effective declarative values with the winning TOML layer per field.

    include_meta adds alias_of, effort_override, suggest and measurement (source "default" when no layer sets one).
    They stay out by default: the monitor read model embeds this result and its JSON must not grow.
    """
    layers = _load_layers(workspace)
    return _inspect_profile(profile, layers, include_pool_source=include_pool_source, include_meta=include_meta,
                            model_rates=_model_rates(layers) if include_cost else None)


def _inspect_profile(profile: str, layers: list[tuple[str, dict[str, Any]]], *, include_pool_source: bool,
                     include_meta: bool = False, model_rates: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    qualified = profile
    if "." not in qualified or not all(qualified.split(".", 1)):
        raise ValueError("profile must be a fully qualified provider.profile name")
    effective, sources = _effective(qualified, layers)
    model, effort = _profile_values(effective)
    mode = effective["selection_mode"]
    result: dict[str, Any] = {
        "profile": qualified,
        "fields": {
            "selection_mode": {"value": mode, "source": sources["selection_mode"]},
            "model": {"value": model, "source": sources.get("model", sources["selection_mode"])},
            "effort": {"value": effort, "source": sources.get("reasoning_effort", sources["selection_mode"])},
            "pools": {"value": effective.get("pools"), "source": sources.get("pools", sources["selection_mode"])},
        },
    }
    if include_pool_source:
        result["fields"]["pools_source"] = {"value": effective.get("pools_source"), "source": sources.get("pools_source")}
    if include_meta:
        for key in META_KEYS:
            result["fields"][key] = {"value": effective.get(key, META_DEFAULTS[key]), "source": sources.get(key, "default")}
    card = _card(effective, sources)
    if card is not None:
        packaged = dict(layers).get("packaged", {})
        windows = packaged.get("context_windows", {}).get(qualified.partition(".")[0], {})
        window = windows.get(model)
        card["context_window"] = {"value": f"{window:,} tokens" if window is not None else "unknown",
                                  "source": "packaged"}
    result["card"] = card
    kind = qualified.partition(".")[0]
    if model_rates is not None and kind in QUOTA_CAPABLE_PEERS:
        from peerhub.extensions.adapters.registry import SPECS

        rate = None
        if model is not None:
            spec = SPECS[kind]
            effort = spec.profile_effort(model, effort)
            rate_model = model if model in model_rates else spec.profile_model_family(model)
            if rate_model in model_rates:
                rate = {"model": rate_model, **model_rates[rate_model]}
        try:
            bench = _bench(effective["bench"], model, effort) if "bench" in effective else None
        except ValueError as exc:
            raise CostConfigError(f"{qualified}: {exc}") from exc
        result.update(rate=rate, bench=bench, cost_effort=effort)
    return result


def list_profiles(workspace: str | Path, *, include_pool_source: bool = False, include_meta: bool = False,
                  include_cost: bool = False) -> list[dict[str, Any]]:
    """List the union of explicitly named profiles across the same resolver layers."""
    return list_profiles_from_layers(_load_layers(workspace), include_pool_source=include_pool_source,
                                     include_meta=include_meta, include_cost=include_cost)


def list_profiles_from_layers(layers: list[tuple[str, dict[str, Any]]], *, include_pool_source: bool = False,
                              include_meta: bool = False, include_cost: bool = False) -> list[dict[str, Any]]:
    """Resolve explicitly supplied layers with the same rules used by asks."""
    names: set[str] = set()
    for _, layer in layers:
        names.update(cast("dict[str, Any]", layer.get("profiles", {})))
    rates = _model_rates(layers) if include_cost else None
    return [_inspect_profile(name, layers, include_pool_source=include_pool_source, include_meta=include_meta, model_rates=rates)
            for name in sorted(names)]


def packaged_defaults_meta() -> dict[str, Any]:
    """Read release-maintained revision and observation metadata from packaged defaults."""
    layer = packaged_profile_layer()
    return {
        "defaults_revision": str(layer.get("defaults_revision") or ""),
        "observed_at": str(layer.get("observed_at") or ""),
        "observed_versions": dict(layer.get("observed_versions") or {}),
    }


def known_model_pools(workspace: str | Path | None = None) -> dict[str, Any]:
    """List exact model registry entries with the same layer precedence as pool resolution."""
    return model_pools_from_layers(_load_layers(workspace))


def model_pools_from_layers(layers: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    models: dict[str, Any] = {}
    for _, layer in layers:
        models.update(cast("dict[str, Any]", layer.get("exact_model_pools", {})))
    return dict(sorted(models.items()))


def profile_binding_digest(profile: dict[str, Any], registry: dict[str, Any]) -> str:
    """Bind a local verification to the effective binding and its fallback."""
    fields: dict[str, Any] = profile["fields"]
    card: dict[str, Any] = profile["card"] or {}
    effective = {key: fields[key] for key in ("selection_mode", "model", "effort", "pools", "pools_source", "alias_of")}
    binding = [profile["profile"], effective, card.get("fallback"), profile_pool_mapping(fields, registry)]
    return hashlib.sha256(json.dumps(binding, sort_keys=True).encode("ascii")).hexdigest()


def local_profile_verifications(workspace: Path) -> dict[str, list[dict[str, str]]]:
    """Verification candidates from owner overlays, in layer precedence order."""
    candidates: dict[str, list[dict[str, str]]] = {}
    for _, path in reversed(profile_config_paths(workspace)):
        if not path.exists():
            continue
        receipts: object = _load_layer(path).get("profile_refresh")
        if not isinstance(receipts, dict):
            continue
        for name, raw in cast(dict[str, object], receipts).items():
            if isinstance(raw, dict):
                receipt = cast(dict[str, object], raw)
                keys = ("revision", "binding", "identity", "version", "attempt")
                if all(isinstance(receipt.get(key), str) and receipt[key] for key in keys):
                    candidates.setdefault(name, []).append({key: cast(str, receipt[key]) for key in keys})
    return candidates


def profile_pool_mapping(fields: dict[str, Any], registry: dict[str, Any]) -> tuple[list[str], bool]:
    """Pool membership and its evidence must refer to the effective model."""
    model = fields["model"]
    exact = registry.get(model.get("value"))
    if isinstance(exact, dict):
        entry = cast(dict[str, Any], exact)
        values = entry.get("pools")
        if isinstance(values, list):
            ids = [str(pool) for pool in cast(list[object], values)]
            return ids, bool(ids and entry.get("pools_source") not in (None, "", "unverified"))
    pools = fields["pools"]
    if pools["source"] != model["source"]:
        return [], False
    provenance = fields["pools_source"]
    verified = provenance["source"] == pools["source"] and provenance["value"] not in (None, "", "unverified")
    return list(pools["value"] or []), bool(pools["value"] and verified)


def profile_route(profile: dict[str, Any], registry: dict[str, Any]) -> dict[str, Any]:
    fields = profile["fields"]
    refs, verified = profile_pool_mapping(fields, registry)
    pools = [ref.rsplit(":", 1)[-1] for ref in refs]
    kind = profile["profile"].partition(".")[0]
    mapping = "n/a" if kind in API_PEER_KINDS and not pools else "verified" if verified else "unverified"
    return {"pools": pools, "mapping": mapping, "alias_of": fields.get("alias_of", {}).get("value"),
            "tier": "top" if fields.get("top_tier", {}).get("value") is True else "standard"}


def resolve_model_pools(model: str, workspace: str | Path | None = None) -> list[str] | None:
    """Resolve pool IDs for an exact model name from workspace > global > packaged defaults."""
    entry = inspect_model_pools(model, workspace)
    return entry["pools"] if entry is not None else None


def inspect_model_pools(model: str, workspace: str | Path | None = None) -> dict[str, Any] | None:
    """Keep the exact mapping's verification evidence alongside its pool IDs."""
    for _, layer in reversed(_load_layers(workspace)):
        exact_pools: object = layer.get("exact_model_pools")
        if isinstance(exact_pools, dict) and model in exact_pools:
            entry: object = cast(dict[str, Any], exact_pools)[model]
            if isinstance(entry, dict) and "pools" in entry:
                pools: object = cast(dict[str, Any], entry)["pools"]
                if isinstance(pools, list):
                    entry = cast(dict[str, Any], entry)
                    return {"pools": [str(p) for p in cast(list[object], pools)],
                            "verified": bool(entry.get("pools_source")) and entry.get("pools_source") != "unverified"}
    return None

