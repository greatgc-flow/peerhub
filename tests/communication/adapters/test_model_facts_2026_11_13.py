"""Hydrogen keeps the 2026-11-13 benchmark evidence and unverified pool mappings."""
import tomllib
from importlib import resources

from peerhub.extensions.adapters.profiles import inspect_model_pools, known_model_pools

HYDROGEN = [f"gemini-4-hydrogen-{effort}" for effort in ("low", "medium", "high", "xhigh")]


def _packaged():
    return tomllib.loads(resources.files("peerhub.config_data").joinpath("model-defaults.toml").read_text(encoding="utf-8"))


def test_unverified_pools_are_never_reported_as_verified(tmp_path):
    for model, entry in known_model_pools(tmp_path).items():
        if entry.get("pools_source") == "unverified":
            assert inspect_model_pools(model, tmp_path)["verified"] is False, model


def test_hydrogen_registry_preserves_evidence_and_current_profiles():
    packaged = _packaged()
    known = packaged["exact_model_pools"]
    for model in HYDROGEN:
        assert known[model]["pools_source"] == "unverified", model
        assert "18/115" in known[model]["note"] and "100/100" in known[model]["note"]
        assert ("inferred from the -high run" in known[model]["note"]) == (model != "gemini-4-hydrogen-high"), model
    assert {name: entry["model"] for name, entry in packaged["profiles"].items()
            if entry.get("model") in HYDROGEN} == {"ag.hydrogen": "gemini-4-hydrogen-high",
                                                "ag.effort": "gemini-4-hydrogen-medium",
                                                "ag.standard": "gemini-4-hydrogen-low"}
