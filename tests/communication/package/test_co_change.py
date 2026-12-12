"""docs/co-change.md stays true: its paths exist, every PEERHUB_* variable is documented and the permission page
matches what the adapters pass (#514, #515, #512)."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _docs_text() -> str:
    pages = [p for p in (ROOT / "docs").rglob("*.md") if not {"history", "design"} & set(p.relative_to(ROOT / "docs").parts)]
    pages.append(ROOT / "README.md")
    text = "".join(p.read_text(encoding="utf-8") for p in pages)
    return text + (ROOT / "peerhub/config_data/lessons.toml").read_text(encoding="utf-8")


def test_every_path_named_in_the_co_change_table_exists() -> None:
    table = (ROOT / "docs/co-change.md").read_text(encoding="utf-8")
    paths = {match for match in re.findall(r"`([^`\s]+)`", table) if "/" in match and not match.startswith("python")}
    assert paths
    missing = sorted(path for path in paths if not (ROOT / path).exists())
    assert missing == [], f"docs/co-change.md names missing paths: {missing}"


def test_every_peerhub_environment_variable_is_documented() -> None:
    used: set[str] = set()
    for path in (ROOT / "peerhub").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        used |= set(re.findall(r"\bPEERHUB_[A-Z][A-Z0-9_]*\b", text))
        # Names built per CLI peer, such as f"PEERHUB_{peer.upper()}_BINARY", expand to each peer.
        for suffix in re.findall(r"PEERHUB_\{[^}]*\}_([A-Z][A-Z0-9_]*)", text):
            used |= {f"PEERHUB_{peer}_{suffix}" for peer in ("AG", "CC", "CX")}
    docs = _docs_text()
    undocumented = sorted(name for name in used if not re.search(rf"\b{name}\b", docs))
    assert undocumented == [], f"document these variables (docs/co-change.md): {undocumented}"


def test_permission_page_matches_the_adapter_modes() -> None:
    from peerhub.extensions.adapters.ag import READ_ONLY_MODE, WRITABLE_MODE
    from peerhub.extensions.adapters.registry import SPECS

    page = (ROOT / "docs/permissions.md").read_text(encoding="utf-8")
    passed = page.split("## What PeerHub passes", 1)[1].split("\n## ", 1)[0]
    rows = {line.split("|")[1].strip(" `"): line for line in passed.splitlines() if line.startswith("| `")}
    assert f"--mode {READ_ONLY_MODE}" in rows["ag"] and f"--mode {WRITABLE_MODE}" in rows["ag"]
    cx_read, cx_write = SPECS["cx"].argv(None, None, "p"), SPECS["cx"].argv(None, None, "p", True)
    assert f"-s {cx_read[cx_read.index('-s') + 1]}" in rows["cx"] and f"-s {cx_write[cx_write.index('-s') + 1]}" in rows["cx"]
    cc_write = SPECS["cc"].argv(None, None, "p", True)
    assert f"--permission-mode {cc_write[cc_write.index('--permission-mode') + 1]}" in rows["cc"]
    for peer in ("cc", "cx", "ag"):
        assert f"\n## {peer} (" in page, f"docs/permissions.md needs a section for {peer}"


def test_permission_page_is_reachable_from_the_guide_topics_and_indexes() -> None:
    from peerhub.cli.lessons import lesson_by_id

    (setup,) = lesson_by_id("setup")
    assert "docs/permissions.md" in setup["fix"]
    assert "docs/permissions.md" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(permissions.md)" in (ROOT / "docs/index.md").read_text(encoding="utf-8")


def test_provider_refresh_links_reach_the_recipe() -> None:
    adapters = ROOT / "docs/adapters"
    for name in ("ag.md", "cc.md", "cx.md", "peer-cli-reference.md"):
        page = (adapters / name).read_text(encoding="utf-8")
        (target,) = re.findall(r"\[[^\]]*refresh recipe\]\(([^)]+)\)", page)
        assert target == "../model-profiles/README.md#refresh-from-installed-clis", name
    recipe = (ROOT / "docs/model-profiles/README.md").read_text(encoding="utf-8")
    assert "\n## Refresh from installed CLIs\n" in recipe


def test_launch_policy_and_its_historical_inventory_are_reachable() -> None:
    index = (ROOT / "docs/index.md").read_text(encoding="utf-8")
    assert "(adapters/cli-options.md)" in index
    policy = (ROOT / "docs/adapters/cli-options.md").read_text(encoding="utf-8")
    assert "\n## Named options\n" in policy and "\n### Lead verification\n" in policy
    (target,) = re.findall(r"\[December 2026 option audit\]\(([^)]+)\)", policy)
    history = (ROOT / "docs/adapters" / target).resolve()
    assert history.is_relative_to(ROOT / "docs/history")
    assert "\n## 1. Per-CLI MECE Inventory\n" in history.read_text(encoding="utf-8")


def test_ag_schema_help_and_peerhub_verdict_support_are_documented() -> None:
    adapters = ROOT / "docs/adapters"
    contract = (adapters / "ag.md").read_text(encoding="utf-8")
    (ag_verdicts,) = [line for line in contract.splitlines() if line.startswith("- Structured verdicts")]
    assert "`agy --help` for agy 1.5.29 lists `--json-schema`" in ag_verdicts
    assert "only to the final result" in ag_verdicts
    assert "text verdict frame for ag votes and reviews" in ag_verdicts

    policy = (adapters / "cli-options.md").read_text(encoding="utf-8")
    (structured_options,) = [line for line in policy.splitlines() if line.startswith("| `cc.structured_output`")]
    assert "agy 1.5.29 advertises `--json-schema`" in structured_options
    assert "text verdict frames for [ag votes and reviews](ag.md#current-contract)" in structured_options
