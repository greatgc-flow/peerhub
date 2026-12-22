"""One source for model profiles: the packaged toml holds profiles and pools; model-profiles.json holds the refresh recipe.

The recipe and packaged configuration must agree on sources, provenance and pool mappings.
"""
import json
import re
import tomllib
from pathlib import Path

import pytest

from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS, CLI_PEER_ALIASES

REPO = Path(__file__).resolve().parents[3]
DIR = REPO / "docs" / "model-profiles"
MANIFEST = json.loads((DIR / "model-profiles.json").read_text(encoding="utf-8"))
TOML = tomllib.loads((REPO / "peerhub" / "config_data" / "model-defaults.toml").read_text(encoding="utf-8"))
PEERS = tuple(sorted(CLI_PEER_ALIASES))  # Only CLI peers have a refresh recipe and observed version.
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def packaged_profiles(peers: tuple[str, ...] = PEERS) -> dict:
    """The packaged profiles of the CLI peers by default."""
    return {k: v for k, v in TOML["profiles"].items() if k.split(".", 1)[0] in peers}


def test_manifest_is_valid_against_its_json_schema():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(MANIFEST, json.loads((DIR / "model-profiles.schema.json").read_text(encoding="utf-8")))


def test_manifest_keeps_only_the_recipe():
    assert set(MANIFEST) == {"$schema", "schema_version", "sources", "tier_rules", "update_targets", "instructions"}
    assert set(MANIFEST["sources"]) == set(PEERS)


def test_toml_metadata_is_well_formed():
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", TOML["defaults_revision"])
    assert DATE.match(TOML["observed_at"])
    assert set(TOML["observed_versions"]) == set(PEERS)


def test_owner_decision_resolves_the_exact_cli_bindings(monkeypatch):
    from peerhub.extensions.adapters.profiles import list_profiles, resolve_model_pools
    from peerhub.extensions.adapters.registry import SPECS

    workspace = REPO / "docs"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(workspace))
    expected = {
        "ag.standard": ("gemini-4-hydrogen-low", None),
        "ag.effort": ("gemini-helium-medium", None),
        "ag.deepthink": ("gemini-4-neon-medium", None),
        "ag.neon": ("gemini-4-neon-high", None),
        "ag.hydrogen": ("gemini-4-hydrogen-high", None),
        "ag.helium": ("gemini-helium-high", None),
        "ag.sonnet": ("claude-sonnet-5-5-medium", None),
        "ag.opus": ("claude-opus-5-5-medium", None),
        "cc.standard": ("claude-haiku-5-5", "medium"),
        "cc.effort": ("claude-sonnet-5-6", "medium"),
        "cc.deepthink": ("claude-sonnet-5-6", "high"),
        "cc.fable": ("claude-fable-5-2", "medium"),
        "cx.standard": ("gpt-6-luna", "medium"),
        "cx.effort": ("gpt-6.2-sol", "medium"),
        "cx.deepthink": ("gpt-6.2-sol", "high"),
        "cx.astra": ("gpt-6.3-astra", "medium"),
    }
    profiles = {row["profile"]: row for row in list_profiles(workspace, include_meta=True)
                if row["profile"].partition(".")[0] in PEERS}
    assert {name: (row["fields"]["model"]["value"], row["fields"]["effort"]["value"])
            for name, row in profiles.items()} == expected
    # Measured in the 2026-12-22 matrix (docs/benchmarks/profile-matrix-2026-12-22.md).
    measured = {"cc.standard", "cc.effort", "cc.deepthink", "cx.standard", "cx.effort", "cx.deepthink", "cx.astra"}
    assert all(profiles[name]["card"]["effort_evidence"]["value"].startswith("measured 2026-12-22") for name in measured)
    assert all(row["card"]["effort_evidence"]["value"].startswith("owner decision 2026-12-02 (qualitative): ")
               for name, row in profiles.items() if name not in {"ag.effort", "ag.helium", *measured})
    # The Helium bindings (agy 1.6.1) rest on the 2026-12-19 paired rounds, not a 2026-12-02 owner effort decision.
    assert all(profiles[name]["card"]["effort_evidence"]["value"].startswith("measured 2026-12-19 ")
               for name in ("ag.effort", "ag.helium"))
    assert "ag.neon" not in TOML["retired_profiles"]
    assert resolve_model_pools("gemini-4-hydrogen-low", workspace) == ["G-5H", "G-7D"]
    assert resolve_model_pools("claude-opus-5-5-medium", workspace) == ["3P-5H", "3P-7D"]
    model, effort = expected["cc.standard"]
    argv = SPECS["cc"].argv(model, effort, "Question")
    assert argv[argv.index("--model") + 1] == model
    assert argv[argv.index("--effort") + 1] == "medium"


def test_every_profile_id_names_a_peer_and_has_required_fields():
    for pid, p in TOML["profiles"].items():
        kind, _, name = pid.partition(".")
        assert kind in BUILTIN_PEER_KINDS and re.fullmatch(r"[a-z0-9-]+", name), pid
        if "alias_of" in p:  # 0.25.0 D11: an alias takes its binding from the target profile
            target = p["alias_of"]
            assert target in TOML["profiles"] and target != pid and "alias_of" not in TOML["profiles"][target], pid
            assert target.split(".", 1)[0] == pid.split(".", 1)[0] and not {"model", "selection_mode"} & set(p), pid
            assert p["effort_override"], pid
        else:
            assert p["selection_mode"] == "pinned" and p["model"], pid
        assert DATE.match(p["checked"]), pid
        assert p["source"], pid
    for pid, p in packaged_profiles().items():
        assert p["pools_source"], pid


def test_pool_ids_exist_in_probe_constants():
    from peerhub.extensions.quota_probes import AGY_QUOTA_FAMILIES
    from peerhub.extensions.quota_probes.claude import _CLAUDE_USAGE_SECTIONS
    from peerhub.extensions.quota_probes.codex import CODEX_QUOTA_POOLS

    known = {"ag": {v for _, v in AGY_QUOTA_FAMILIES},
             "cc": {v[0] for v in _CLAUDE_USAGE_SECTIONS.values()}, "cx": set(CODEX_QUOTA_POOLS)}
    entries = {**TOML["profiles"], **TOML.get("exact_model_pools", {})}
    for name, p in entries.items():
        pools = p.get("pools")
        if name in TOML["profiles"]:
            peer_pools = known.get(name.partition(".")[0], set())
            if not peer_pools:
                assert not pools, f"{name} has pools without a quota probe"
                continue
        else:
            peer_pools = set().union(*known.values())
        assert isinstance(pools, list) and pools, f"{name} missing pools"
        assert set(pools) <= peer_pools, f"{name} pools {pools} not in the peer's pool registry"
        evidence = p["pools_source"]
        assert evidence == "unverified" or evidence.startswith(("agy /usage", "claude /usage", "codex account/rateLimits/read")), name


def test_every_profile_model_is_registered_or_peer_scoped():
    registry = TOML.get("exact_model_pools", {})
    for pid, p in packaged_profiles().items():
        if pid.startswith("ag."):
            assert p["model"] in registry, f"{pid} model {p['model']!r} missing from exact_model_pools"
            assert p["pools"] == registry[p["model"]]["pools"], pid


def test_neon_profiles_and_exact_models_share_the_gemini_quota():
    profiles = packaged_profiles()
    registry = TOML["exact_model_pools"]
    neon = profiles["ag.neon"]
    neon_family = neon["model"].rsplit("-", 1)[0]
    assert all(pool.startswith("G-") for pool in neon["pools"])
    for profile in (entry for name, entry in profiles.items() if name.startswith("ag.")):
        if profile["model"].startswith(f"{neon_family}-"):
            assert profile["pools"] == neon["pools"]
    for model, entry in registry.items():
        if model.startswith(f"{neon_family}-"):
            assert entry["pools"] == neon["pools"], model


def test_retired_direct_argon_does_not_resolve_or_hide_orchestrator(tmp_path, monkeypatch):
    from peerhub.extensions.adapters.profiles import resolve_profile

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "empty"))
    with pytest.raises(ValueError, match="unknown model profile"):
        resolve_profile("ag", "argon", tmp_path)
    registry = TOML["exact_model_pools"]
    assert not any(model.startswith("gemini-4-argon-") for model in registry)
    assert "gemini-pro-orchestrator-argon" in registry


def test_profile_source_matches_recipe_command_and_observation():
    observed_at, versions = TOML["observed_at"], TOML["observed_versions"]
    sources: dict[str, set[str]] = {}
    for pid, p in packaged_profiles().items():
        peer = pid.split(".", 1)[0]
        command = MANIFEST["sources"][peer]["command"]
        prefix = f"cli:{command}" if command else "known-id:claude --help aliases"
        match = re.fullmatch(rf"{re.escape(prefix)}@(\d+\.\d+\.\d+) (\d{{4}}-\d{{2}}-\d{{2}})", p["source"])
        assert match, f"{pid} has invalid catalog provenance {p['source']!r}"
        catalog_version, catalog_date = match.groups()
        # Recording an installed CLI version does not re-observe its model catalog.
        assert tuple(map(int, catalog_version.split("."))) <= tuple(map(int, versions[peer].split("."))), pid
        assert catalog_date <= observed_at, pid
        sources.setdefault(peer, set()).add(p["source"])
    assert all(len(peer_sources) == 1 for peer_sources in sources.values())


def test_exact_model_pools_resolve_through_the_resolver(tmp_path):
    from peerhub.extensions.adapters.profiles import resolve_model_pools

    for model, entry in TOML["exact_model_pools"].items():
        assert resolve_model_pools(model, tmp_path) == entry["pools"], model
    assert resolve_model_pools("unknown-model", tmp_path) is None


def test_packaged_profiles_have_no_stale_models():
    for name, p in packaged_profiles().items():
        model = p.get("model", "")  # an alias (0.25.0 D11) has no model of its own
        assert "gemini-3.1-pro" not in model, f"{name} contains gemini-3.1-pro"
        assert "haiku-4-5" not in model, f"{name} contains haiku-4-5"


@pytest.mark.parametrize("kind,pid", [(kind, pid) for kind in PEERS for pid in (f"{kind}.pro", "pro")])
def test_retired_pro_profiles_raise_unknown_profile_error(tmp_path, kind, pid):
    from peerhub.extensions.adapters.profiles import resolve_profile

    with pytest.raises(ValueError, match="unknown model profile"):
        resolve_profile(kind, pid, tmp_path)


def test_adapter_docs_link_to_the_manifest_without_profile_tables():
    for doc in ("ag.md", "cc.md", "cx.md", "peer-cli-reference.md"):
        path = REPO / "docs" / "adapters" / doc
        text = path.read_text(encoding="utf-8")
        links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", text)
        assert "../model-profiles/model-profiles.json" in links, doc
        assert (path.parent / "../model-profiles/model-profiles.json").resolve() == DIR / "model-profiles.json"
        assert not re.search(r"^\| (?:`(?:ag|cc|cx)\.\w+`|Peer \| `standard`)", text, re.MULTILINE), doc


def test_manifest_update_targets_exist():
    for rel in MANIFEST["update_targets"]:
        assert (REPO / rel).is_file(), rel


def test_added_profile_needs_only_a_toml_table(tmp_path, monkeypatch):
    """An opt-in profile (for example cx.terra) is one global models.toml table: no code, schema or doc change."""
    from peerhub.extensions.adapters.profiles import inspect_profile, list_profiles

    home = tmp_path / "cfg"
    home.mkdir()
    (home / "models.toml").write_text(
        'schema_version = 1\n[profiles."cx.terra"]\nselection_mode = "pinned"\nmodel = "gpt-6.1-terra"\n'
        'reasoning_effort = "low"\npools = ["X-5H", "X-7D"]\npools_source = "unverified"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))
    names = [p["profile"] for p in list_profiles(tmp_path)]
    assert "cx.terra" in names and set(packaged_profiles(BUILTIN_PEER_KINDS)) <= set(names)
    fields = inspect_profile("cx.terra", tmp_path)["fields"]
    assert fields["model"]["value"] == "gpt-6.1-terra" and fields["effort"]["value"] == "low"
