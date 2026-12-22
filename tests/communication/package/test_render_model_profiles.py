"""R-profile-derived-views: generated output and independent dated observations."""
import tomllib

import pytest

from tools import render_model_profiles as renderer
from tools.profile_evidence import EVIDENCE, PROBE_VERSION, ROOT, digest, read_evidence


def _inputs():
    defaults = tomllib.loads((ROOT / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))
    return defaults, read_evidence(EVIDENCE)


def _pin_to_archive(defaults, evidence, name):
    """Make NAME resolve through its archived dated check instead of a current probe."""
    row = next(row for row in evidence["archive"] if row["profile"] == name)
    config = defaults["profiles"][name]
    config["checked"] = row["checked"]
    source = f"docs/model-profiles/{row['source']}"
    config["evidence"] = [item for item in config["evidence"] if item != "docs/model-profiles/README.md"]
    if source not in config["evidence"]:
        config["evidence"].append(source)
    assert any(profile["profile"] == name for profile, _ in renderer.current_evidence(defaults, evidence))


def test_generated_views_reject_a_hand_edited_row(monkeypatch, capsys):
    assert renderer.main(["--check"]) == 0
    path = EVIDENCE.with_name("README.md")
    original = type(path).read_bytes
    content = original(path)
    start = b"| ag.neon |"
    assert start in content
    monkeypatch.setattr(type(path), "read_bytes",
                        lambda p: content.replace(start, b"| ag.neonn |", 1) if p == path else original(p))
    assert renderer.main(["--check"]) == 1
    assert "Stale generated profile views: README.md" in capsys.readouterr().err


def test_catalog_valid_substitution_lacks_binding_evidence():
    defaults, evidence = _inputs()
    profiles = defaults["profiles"]
    alternative = profiles["ag.effort"]["model"]
    assert alternative in defaults["exact_model_pools"] and alternative != profiles["ag.deepthink"]["model"]
    profiles["ag.deepthink"]["model"] = alternative
    with pytest.raises(ValueError, match="ag.deepthink has no current probe"):
        renderer.current_evidence(defaults, evidence)
    defaults, evidence = _inputs()
    _pin_to_archive(defaults, evidence, "ag.deepthink")
    defaults["profiles"]["ag.deepthink"]["model"] = alternative
    with pytest.raises(ValueError, match="ag.deepthink has no matching dated probe"):
        renderer.current_evidence(defaults, evidence)


def test_same_model_alias_move_needs_matching_evidence():
    defaults, evidence = _inputs()
    profiles = defaults["profiles"]
    profiles["cx.effort-alternative"] = dict(profiles["cx.effort"])
    profiles["cx.deepthink"]["alias_of"] = "cx.effort-alternative"
    assert profiles["cx.effort"]["model"] == profiles["cx.effort-alternative"]["model"]
    with pytest.raises(ValueError, match="cx.deepthink has no current probe"):
        renderer.current_evidence(defaults, evidence)
    defaults, evidence = _inputs()
    _pin_to_archive(defaults, evidence, "cx.deepthink")
    profiles = defaults["profiles"]
    profiles["cx.effort-alternative"] = dict(profiles["cx.effort"])
    profiles["cx.deepthink"]["alias_of"] = "cx.effort-alternative"
    with pytest.raises(ValueError, match="cx.deepthink has no matching dated probe"):
        renderer.current_evidence(defaults, evidence)


def test_old_matching_probe_cannot_be_replayed_for_a_new_check():
    defaults, evidence = _inputs()
    name = "cx.standard"
    config = defaults["profiles"][name]
    archived = next(row for row in evidence["archive"] if row["profile"] == name)
    config.update(model=archived["requested"]["model"], reasoning_effort=archived["requested"]["effort"], checked="2026-12-03")
    config["evidence"] += ["docs/model-profiles/README.md"]
    row = {"requested": archived["requested"], "observed": archived["observed"], "profile": name,
           "peer": "cx", "probe_version": PROBE_VERSION, "outcome": "pass", "provider_cause": None,
           "cli": {"identity": "example", "version": defaults["observed_versions"]["cx"]},
           "started_at": "2026-12-02T01:00:00+00:00", "finished_at": "2026-12-02T01:00:03+00:00"}
    evidence["attempts"] = [*evidence["attempts"], {**row, "digest": digest(row)}]
    with pytest.raises(ValueError, match="cx.standard has no current probe"):
        renderer.current_evidence(defaults, evidence)
    row.update(started_at="2026-12-03T01:00:00+00:00", finished_at="2026-12-03T01:00:03+00:00")
    sealed = {**row, "digest": digest(row)}
    evidence["attempts"].append(sealed)
    selected = {profile["profile"]: chosen for profile, chosen in renderer.current_evidence(defaults, evidence)}
    assert selected[name] == sealed


def test_generated_views_check_ignores_crlf_checkouts(monkeypatch):
    """A Windows runner checks out with core.autocrlf=true; CRLF alone is not a stale view (0.30.3 PR CI)."""
    readme = EVIDENCE.with_name("README.md")
    original = type(readme).read_bytes

    def crlf(path):
        data = original(path)
        if path.parent == readme.parent and path.suffix == ".md":
            return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        return data

    monkeypatch.setattr(type(readme), "read_bytes", crlf)
    assert renderer.main(["--check"]) == 0
