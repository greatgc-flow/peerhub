import json
import tomllib
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

import pytest

from peerhub.cli.app import main

PACKAGED = tomllib.loads(resources.files("peerhub.config_data").joinpath("model-defaults.toml").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _reset_profile_stats_state() -> Iterator[None]:
    from peerhub.extensions import profile_stats

    profile_stats.catalog_failures.clear()
    yield
    profile_stats.catalog_failures.clear()


def test_hydrogen_and_helium_high_are_retired_with_their_benchmark_evidence(capsys):
    profiles = PACKAGED["profiles"]
    retired = [f"ag.{seat}" for seat in ("hydrogen", "helium")]
    assert set(retired) <= set(PACKAGED["retired_profiles"])
    assert not {"gemini-4-hydrogen-high", "gemini-helium-high"} & {profile.get("model") for profile in profiles.values()}
    # The model ids stay usable through --model, so their pool mapping stays.
    assert PACKAGED["exact_model_pools"]["gemini-4-hydrogen-high"]["pools_source"] == "unverified"
    assert main(["profile", "show", retired[0]]) != 0
    assert retired[0] in capsys.readouterr().err
    assert profiles["ag.neon"]["top_tier"] is True and "one seat" in profiles["ag.neon"]["use_for"]
    assert all("orchestrator" not in profile.get("model", "") for profile in profiles.values())
    matrix = Path("docs/benchmarks/profile-matrix-2026-12-22.md").read_text(encoding="utf-8")
    assert all(f"| {name} |" in matrix for name in retired)
    evidence = Path("docs/model-profiles/live-check-2026-12-02.md").read_text(encoding="utf-8")
    assert all(f"`{model}`" in evidence for model in ("gemini-4-hydrogen-high", "gemini-pro-orchestrator-argon"))
    assert evidence.count("100/100") == 2 and "Each candidate ran once" in evidence


def test_live_cli_check_advances_verified_cards():
    from datetime import date
    from peerhub.core.peer_kinds import CLI_PEER_ALIASES

    assert set(PACKAGED["observed_versions"]) == set(CLI_PEER_ALIASES)
    assert date.fromisoformat(PACKAGED["defaults_revision"].partition(".")[0]) >= date.fromisoformat(PACKAGED["observed_at"])
    for name, profile in PACKAGED["profiles"].items():
        if name.startswith(("ag.", "cc.", "cx.")):
            assert profile["checked"] <= profile["card_checked"] and profile["checked"] <= PACKAGED["observed_at"], name


def test_ag_deepthink_is_deep_read_only_review_on_the_gemini_pool_and_carbon_is_retired():
    profiles = PACKAGED["profiles"]
    deepthink = profiles["ag.deepthink"]
    assert deepthink["pools"] and all(pool.startswith("G-") for pool in deepthink["pools"])
    assert PACKAGED["exact_model_pools"][deepthink["model"]]["pools"] == deepthink["pools"]
    assert "deep read-only review" in deepthink["use_for"] and not deepthink.get("top_tier")
    assert not set(PACKAGED["retired_profiles"]) & profiles.keys()
    top = [name for name, profile in profiles.items() if profile.get("top_tier")]
    assert sorted(name.partition(".")[0] for name in top) == ["ag", "cc", "cx"]
    assert all("routine work" in profiles[name]["avoid_for"] for name in top)
    neon = profiles["ag.neon"]
    assert "hard analysis, design or review" in neon["use_for"] and neon["model"] != deepthink["model"]
    assert "pairing with another Neon seat" in neon["avoid_for"]
    assert "237 asks, OK 94%, P50 1m54s" in neon["traits"]
    assert deepthink["pools"] == neon["pools"]
    assert "design review" in profiles["cc.deepthink"]["use_for"] and not profiles["cc.deepthink"].get("top_tier")
    assert "code writing" in profiles["cx.standard"]["avoid_for"]


def test_3p_profiles_record_a_ping_and_cite_the_catalog_note():
    profiles, exact = PACKAGED["profiles"], PACKAGED["exact_model_pools"]
    catalog_path = "docs/model-profiles/live-check-2026-12-02.md"
    probe_path = "docs/model-profiles/live-check-2026-12-03.md"
    pending_path = "docs/model-profiles/live-check-2026-12-06.md"
    last_pong_path = "docs/model-profiles/live-check-2026-12-13.md"
    current_path = "docs/model-profiles/live-check-2026-12-16.md"
    previous_path = "docs/model-profiles/live-check-2026-12-18.md"
    helium_path = "docs/model-profiles/live-check-2026-12-19.md"
    previous_latest_path = "docs/model-profiles/live-check-2026-12-23.md"
    latest_path = "docs/model-profiles/live-check-2026-12-25.md"
    note = Path(catalog_path).read_text(encoding="utf-8")
    probe_rows = Path(probe_path).read_text(encoding="utf-8").splitlines()
    pending_rows = Path(pending_path).read_text(encoding="utf-8").splitlines()
    last_pong_rows = Path(last_pong_path).read_text(encoding="utf-8").splitlines()
    current_rows = Path(current_path).read_text(encoding="utf-8").splitlines()
    ping_attempts = json.loads(Path("docs/model-profiles/probe-evidence.json").read_text(encoding="utf-8"))["attempts"]
    assert "## 3P catalog" in note and "100% OK" in note
    for name in ("ag.sonnet", "ag.opus"):
        card = profiles[name]
        model = card["model"]
        assert card["selection_mode"] == "pinned"
        assert card["pools"] == exact[model]["pools"] == ["3P-5H", "3P-7D"]
        assert card["pools_source"] == exact[model]["pools_source"]
        assert card["pools_source"].startswith("agy /usage")
        # The 2026-12-16 re-check on agy 1.5.32 waited on the 3P pool; the 2026-12-17 PONG (#1178) closed it, then
        # came PONG on agy 1.6.0 (2026-12-18, #1199) and 1.6.1 (2026-12-19); 2026-12-23 (1.6.3); the 2026-12-25 PONG on agy 1.6.4 is current.
        assert card["checked"] == card["card_checked"] == "2026-12-25" and "PONG 2026-12-25 (agy 1.6.4)" in card["traits"]
        assert not any("pending" in trait for trait in card["traits"])
        for version, day in (("1.5.32", "2026-12-17"), ("1.6.0", "2026-12-18"), ("1.6.1", "2026-12-19"),
                             ("1.6.3", "2026-12-23"), ("1.6.4", "2026-12-25")):
            assert any(row["profile"] == name and row["outcome"] == "pass" and row["cli"]["version"] == version
                       and row["started_at"].startswith(day)
                       and row["observed"]["model"] == row["requested"]["model"] == model for row in ping_attempts)
        assert {catalog_path, probe_path, pending_path, last_pong_path, current_path, previous_path,
                helium_path, previous_latest_path, latest_path} <= set(card["evidence"])
        assert any(row.startswith(f"| `{name}` | `agy` 1.6.0 | `{model}` | `{model}` | PONG |")
                   for row in Path(previous_path).read_text(encoding="utf-8").splitlines())
        assert any(row.startswith(f"| `{name}` | `agy` 1.6.1 | `{model}` | `{model}` | PONG |")
                   for row in Path(helium_path).read_text(encoding="utf-8").splitlines())
        assert any(row.startswith(f"| `{name}` | `agy` 1.6.3 | `{model}` | `{model}` | PONG |")
                   for row in Path(previous_latest_path).read_text(encoding="utf-8").splitlines())
        assert any(row.startswith(f"| `{name}` | `agy` 1.6.4 | `{model}` | `{model}` | PONG |")
                   for row in Path(latest_path).read_text(encoding="utf-8").splitlines())
        assert any(row.startswith(f"| `{name}` | `agy` 1.5.22 | `{model}` | `{model}` | PONG |") for row in probe_rows)
        assert any(row.startswith(f"| `{name}` | `agy` 1.5.25 | `{model}` | `{model}` | PONG pending (quota) |")
                   for row in pending_rows)
        assert any(row.startswith(f"| `{name}` | `agy` 1.5.30 | `{model}` | `{model}` | PONG |") for row in last_pong_rows)
        assert any(row.startswith(f"| `{name}` | `agy` 1.5.32 | `{model}` | `{model}` | PONG pending (quota) |")
                   for row in current_rows)
        assert f"`{model.rpartition('-')[0]}`" in note
    assert profiles["ag.sonnet"]["use_for"] == "read-only reviews and votes on the 3P pool"
    assert "same batch as a cc seat" in profiles["ag.sonnet"]["avoid_for"]
    assert "hard read-only review on the 3P pool" in profiles["ag.opus"]["use_for"]
    assert not profiles["ag.opus"].get("top_tier") and "routine work" in profiles["ag.opus"]["avoid_for"]
    assert "pairing with a cc Opus seat" in profiles["ag.opus"]["avoid_for"]


def test_codex_cards_cite_the_matrix_that_measured_their_binding():
    astra = PACKAGED["profiles"]["cx.astra"]
    deepthink = PACKAGED["profiles"]["cx.deepthink"]
    matrix = "docs/benchmarks/profile-matrix-2026-12-22.md"
    measured = Path(matrix).read_text(encoding="utf-8")
    for profile in (astra, deepthink):
        assert matrix in profile["evidence"] and profile["bench"]["evidence"] == matrix
        assert f"{profile['bench']['model']} {profile['bench']['effort']}" in measured
    assert "xhigh only after a verified miss at high" in deepthink["traits"]
    doc = Path("docs/adapters/cx.md").read_text(encoding="utf-8")
    assert all(f"`{model}`" in doc for model in ("gpt-6-astra", "gpt-6.1-sol", "gpt-6.2-sol"))


def test_carbon_adapter_doc_names_the_measured_pool_evidence():
    exact = PACKAGED["exact_model_pools"]
    for level in ("medium", "high"):
        assert "G-pool drop" in exact[f"gemini-4-carbon-{level}"]["pools_source"]
    assert exact["gemini-4-carbon-low"]["pools_source"] == "unverified"
    doc = Path("docs/adapters/ag.md").read_text(encoding="utf-8")
    assert "The Gemini pool dropped across the two Gemini 4 Carbon Medium and High benchmark" in doc
    assert "The pool mappings for Carbon Low and\nOrchestrator (Carbon) are unverified." in doc


@pytest.mark.parametrize("stdout", ["MODEL\tLABEL\n", "MODEL ID\tDISPLAY NAME\n",
                                    "slug\tDisplay name\nid\tName\n-----\t-----\n", ""])
def test_profile_check_treats_a_catalog_without_model_rows_as_unknown(monkeypatch, capsys, stdout):
    import subprocess

    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "real_command", lambda provider, _: ["agy"] if provider == "ag" else None)
    real_run = profile_stats.run_text_probe

    def run(argv, **kwargs):
        if argv == ["agy", "models"]:
            return subprocess.CompletedProcess(argv, 0, stdout)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(profile_stats, "run_text_probe", run)
    monkeypatch.setattr(profile_stats, "_installed_version", lambda *_: (None, "test unavailable"))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *a, **kw: [])
    assert main(["profile", "check", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["catalog_status"]["ag"] == "UNKNOWN"
    assert result["missing_models"] == {}
    assert main(["profile", "check"]) == 0
    text = capsys.readouterr().out
    assert "UNKNOWN" in text and "OK:" not in text
    assert "Failed and empty catalogs report `UNKNOWN`." in Path("docs/config-hierarchy.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("provider,stdout,expected", [
    ("ag", "\x1b[32m family.v2_next:fast-3 \x1b[0m\tDisplay\n bad slug\tInvalid\n-----\t-----\n",
     {"family.v2_next:fast-3"}),
    ("cx", json.dumps({"models": [{"slug": " "}, {"slug": "  gpt-6.2-sol  "}, {"slug": " \x1b[32mx:fast\x1b[0m "},
                                   {"slug": "bad slug"}, {"slug": "model"}, {"slug": "-----"}]}),
     {"gpt-6.2-sol", "x:fast"}),
    ("cx", json.dumps({"models": [{"slug": "\t  "}, {"slug": "-----"}, {"slug": "id"}]}), None),
    # Every CSI sequence is a terminal control, not part of the slug: erase-line, cursor hide and show.
    ("cx", json.dumps({"models": [{"slug": "\x1b[2Kgpt-6.2-sol\x1b[?25h"}, {"slug": "\x1b[?25lx:fast"}]}),
     {"gpt-6.2-sol", "x:fast"}),
    ("ag", "\x1b[2K\x1b[?25lfamily.v2_next:fast-3\x1b[K\tDisplay\n", {"family.v2_next:fast-3"}),
])
def test_installed_model_catalog_validates_normalized_slugs(monkeypatch, provider, stdout, expected):
    import subprocess

    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "real_command", lambda *_: ["fake"])
    monkeypatch.setattr(profile_stats, "run_text_probe", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout))
    assert profile_stats.installed_models(provider, Path(".")) == expected


AGY_MODELS_OUTPUT = ("Fetching available models...\n"
                     "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
                     "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
                     "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n")


def test_agy_models_catalog_reads_the_shape_agy_prints(monkeypatch):
    import subprocess

    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "real_command", lambda *_: ["fake"])
    monkeypatch.setattr(profile_stats, "run_text_probe", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, AGY_MODELS_OUTPUT))
    assert profile_stats.installed_models("ag", Path(".")) == {"gemini-4-neon-low", "gemini-4-hydrogen-high", "claude-sonnet-5-5-high"}


def test_agy_models_catalog_reads_rows_agy_prints_on_stderr(monkeypatch):
    import subprocess

    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "real_command", lambda *_: ["fake"])
    monkeypatch.setattr(profile_stats, "run_text_probe",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", AGY_MODELS_OUTPUT))
    assert "gemini-4-neon-low" in profile_stats.installed_models("ag", Path(".")) and not profile_stats.catalog_failures


def test_cx_catalog_failure_before_agy_check(monkeypatch):
    import subprocess

    from peerhub.extensions import profile_stats

    monkeypatch.setattr(profile_stats, "real_command", lambda *_: ["fake"])
    monkeypatch.setattr(profile_stats, "run_text_probe",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, '{"models": []}', ""))
    assert profile_stats.installed_models("cx", Path(".")) is None
    assert profile_stats.catalog_failures == {"cx": "no model rows"}


def test_catalog_failures_do_not_leak_between_tests(monkeypatch):
    test_agy_models_catalog_reads_rows_agy_prints_on_stderr(monkeypatch)


@pytest.mark.parametrize("outcome,reason", [
    ("timeout", "no answer in 30s"), ("exit", "exit 3, no model rows"), ("exit_rows", "exit 3"), ("empty", "no model rows"),
    ("missing", "CLI not found"), ("oserror", "PermissionError")])
def test_profile_check_names_why_the_agy_catalog_is_unknown(monkeypatch, capsys, outcome, reason):
    import subprocess

    from peerhub.extensions import profile_stats

    real_run = profile_stats.run_text_probe

    def run(argv, **kwargs):
        if argv[0] != "fake":
            return real_run(argv, **kwargs)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if outcome == "oserror":
            raise PermissionError("denied")
        text = AGY_MODELS_OUTPUT if outcome == "exit_rows" else ""
        return subprocess.CompletedProcess(argv, 3 if outcome.startswith("exit") else 0, text, "")

    monkeypatch.setattr(profile_stats, "real_command", lambda provider, _: None if provider == "ag" and outcome == "missing" else ["fake"])
    monkeypatch.setattr(profile_stats, "run_text_probe", run)
    monkeypatch.setattr(profile_stats, "_installed_version", lambda *_: (None, "test unavailable"))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *a, **kw: [])
    assert main(["profile", "check", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["catalog_status"]["ag"] == "UNKNOWN" and result["catalog_failures"]["ag"] == reason
    assert main(["profile", "check"]) == 0
    out = capsys.readouterr().out
    assert "PARTIAL: model catalog unavailable for " in out and f"ag ({reason})" in out


@pytest.mark.parametrize("scope", ["global", "workspace"])
@pytest.mark.parametrize("schema", ["", "schema_version=1\n"])
def test_pool_only_config_accepts_missing_profiles(tmp_path, monkeypatch, scope, schema):
    from peerhub.extensions.adapters import profiles

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    config = (tmp_path / "global" if scope == "global" else tmp_path / ".peerhub" / "config") / "models.toml"
    config.parent.mkdir(parents=True)
    config.write_text(schema + '[exact_model_pools."test-model"]\npools=["TEST"]\n', encoding="utf-8")

    assert profiles.resolve_model_pools("test-model", tmp_path) == ["TEST"]
    assert profiles.inspect_model_pools("test-model", tmp_path) == {"pools": ["TEST"], "verified": False}
    standard = PACKAGED["profiles"]["cx.standard"]
    assert profiles.resolve_profile("cx", "cx.standard", tmp_path) == (standard["model"], standard.get("reasoning_effort"))
    assert profiles.inspect_profile("cx.standard", tmp_path)["fields"]["model"]["source"] == "packaged"
    assert any(row["profile"] == "cx.standard" for row in profiles.list_profiles(tmp_path))


@pytest.mark.parametrize("reader", ["resolve_profile", "inspect_profile", "list_profiles", "resolve_model_pools", "inspect_model_pools"])
@pytest.mark.parametrize("version", ["2", "true", '"1"', "1.0"])
@pytest.mark.parametrize("scope", ["global", "workspace"])
def test_profile_readers_reject_invalid_schema_in_every_layer(tmp_path, monkeypatch, reader, version, scope):
    from peerhub.extensions.adapters import profiles

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    config = (tmp_path / "global" if scope == "global" else tmp_path / ".peerhub" / "config") / "models.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'schema_version={version}\n[exact_model_pools."test-model"]\npools=["TEST"]\n', encoding="utf-8")
    args = {"resolve_profile": ("cx", "cx.standard", tmp_path), "inspect_profile": ("cx.standard", tmp_path),
            "list_profiles": (tmp_path,), "resolve_model_pools": ("test-model", tmp_path),
            "inspect_model_pools": ("test-model", tmp_path)}
    with pytest.raises(ValueError, match="schema_version"):
        getattr(profiles, reader)(*args[reader])


@pytest.mark.parametrize("reader", ["inspect_profile", "list_profiles"])
def test_profile_inspection_reads_each_layer_once(tmp_path, monkeypatch, reader):
    from peerhub.extensions.adapters import profiles

    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    config = tmp_path / ".peerhub" / "config" / "models.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[profiles."cx.standard"]\nmodel="workspace-model"\n', encoding="utf-8")
    real_load = profiles.tomllib.load
    reads = []

    def load(handle):
        reads.append(handle.name)
        return real_load(handle)

    monkeypatch.setattr(profiles.tomllib, "load", load)
    if reader == "list_profiles":
        result = next(item for item in profiles.list_profiles(tmp_path) if item["profile"] == "cx.standard")
    else:
        result = profiles.inspect_profile("cx.standard", tmp_path)
    assert result["fields"]["model"] == {"value": "workspace-model", "source": "workspace"}
    assert len(reads) == 2 and len(set(reads)) == 2


def test_profile_show_resolves_fields_with_source_provenance(tmp_path, monkeypatch, capsys):
    global_home = tmp_path / "global"
    workspace = tmp_path / "workspace"
    global_home.mkdir()
    (workspace / ".peerhub" / "config").mkdir(parents=True)
    (global_home / "models.toml").write_text(
        '[profiles."cx.effort"]\nmodel = "global-model"\n', encoding="utf-8")
    (workspace / ".peerhub" / "config" / "models.toml").write_text(
        '[profiles."cx.effort"]\nreasoning_effort = "low"\n', encoding="utf-8")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(global_home))

    code = main(["profile", "show", "cx.effort", "--workspace", str(workspace), "--json"])
    data = json.loads(capsys.readouterr().out)

    assert code == 0
    assert data["fields"]["model"] == {"value": "global-model", "source": "global"}
    assert data["fields"]["effort"] == {"value": "low", "source": "workspace"}
    assert data["fields"]["selection_mode"]["source"] == "packaged"


def test_profile_list_is_read_only_and_lists_packaged_profiles(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    code = main(["--db", str(tmp_path / "unused.db"), "profile", "list", "--workspace", str(tmp_path), "--json"])
    data = json.loads(capsys.readouterr().out)

    assert code == 0 and any(item["profile"] == "cx.standard" for item in data["profiles"])
    assert {item["profile"] for item in data["profiles"]} == set(PACKAGED["profiles"])
    for model, entry in PACKAGED["exact_model_pools"].items():
        assert data["known_models"][model]["pools"] == entry["pools"]
    assert all(data["known_models"][model]["pools_source"] == entry["pools_source"]
               for model, entry in PACKAGED["exact_model_pools"].items())
    assert not (tmp_path / "unused.db").exists()


def test_profile_list_table_shows_known_models_and_pool_evidence(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    assert main(["profile", "list", "--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Known models (pool)" in out
    assert all(model in out for model in PACKAGED["exact_model_pools"])
    assert "gemini-4-neon-low" in out and "unverified" in out


@pytest.mark.parametrize("columns", [60, 80, 240])
def test_profile_list_fits_terminal_and_preserves_guidance(columns, capsys, monkeypatch):
    workspace = Path(__file__).parent
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(workspace / "no-global"))
    monkeypatch.setenv("COLUMNS", str(columns))
    args = ["--db", str(workspace / "no-store.db"), "profile", "list", "--workspace", str(workspace)]
    assert main([*args, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    profile = next(row for row in payload["profiles"] if row["profile"] == "ag.effort")
    use_for = profile["card"]["use_for"]["value"]
    assert main(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert all(len(line) <= columns for line in lines)
    assert lines[0] == "Profile details: peerhub profile show ID"
    assert "STATS (asks)" in " ".join(lines) and "no model measurement" in " ".join(lines)
    assert use_for in " ".join(" ".join(lines).split())
    if columns == 60:
        assert any(line.startswith("    ") and previous.startswith("  USE FOR")
                   for previous, line in zip(lines, lines[1:]))
    if columns < 240:
        # #877 B:profile-list: a wrapped value continues under the value, not under the label.
        label = None
        for line in lines:
            if line.startswith("  ") and not line.startswith("   ") and ": " in line:
                label = line[:line.index(": ") + 2]
            elif line.startswith("   ") and label is not None:
                indent = len(label) if len(label) <= columns // 2 else 4
                assert line.startswith(" " * indent) and line[indent] != " ", (label, line)
            else:
                label = None


def test_profile_show_reports_invalid_config_in_json(tmp_path, capsys):
    config = tmp_path / ".peerhub" / "config" / "models.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[profiles.\"cx.effort\"\n", encoding="utf-8")

    code = main(["profile", "show", "cx.effort", "--workspace", str(tmp_path), "--json"])
    data = json.loads(capsys.readouterr().out)

    assert code == 1 and data["status"] == "ERROR"


def test_profile_show_reports_non_utf8_models_as_config_error(capsys, monkeypatch):
    from io import BytesIO

    config = Path.cwd() / ".peerhub" / "config" / "models.toml"
    real_open, real_exists = Path.open, Path.exists
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(config.parent))
    monkeypatch.setattr(Path, "exists", lambda path: path == config or real_exists(path))
    monkeypatch.setattr(Path, "open", lambda path, *a, **kw:
                        BytesIO(b"\xff") if path == config else real_open(path, *a, **kw))

    code = main(["profile", "show", "cx.effort", "--json"])
    captured = capsys.readouterr()
    assert code == 1 and json.loads(captured.out)["status"] == "ERROR"
    assert captured.err.startswith("[profile_config_error]")
