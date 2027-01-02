"""Extensions never import each other except along these explicit edges (M2.0: Extension->Extension implementation import is
prohibited by default; the composition root is peerhub/cli). A new edge must be a conscious change to this allowlist."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "peerhub" / "extensions"

# Edges inside one extension family (several modules that are one unit) and edges to neutral, dependency-free helpers.
ALLOWED: dict[str, set[str]] = {
    # M1 Session Bridge entry
    "ask": {"accounts", "ask_budgets", "bridge", "bridge_claims", "observation", "observation_model", "adapters",
            "bridge_control", "bridge_errors", "bridge_ledger", "bridge_sessions", "runtime_contract", "caller", "stream_health",
            "workspace_changes", "quota_refusal", "dispatch_policy"},  # caller: who started an ask (neutral; stdlib and psutil only)
    "adapters": {"accounts", "runtime_contract", "binary_resolution", "process_tree", "usage_normalization", "win_job",
                 "instruction_evidence", "observation_model", "quota_types"},
    "launch_probe": {"adapters", "runtime_contract", "workspace_changes"},
    "billing": {"billing_secret", "observation", "observation_model", "schema_guard", "usage_normalization"},
    "billing_port": {"billing"},  # optional import, exercised with billing blocked by the M1 exit gate
    "bridge": {"bridge_claims", "bridge_delivery", "bridge_schema", "bridge_sessions", "catchup"},
    "bridge_delivery": {"ask_budgets", "billing_port", "bridge_claims", "bridge_control", "bridge_errors", "bridge_ledger",
                        "bridge_sessions", "dispatch_policy", "runtime_contract", "session_receipts", "usage_normalization"},
    "bridge_ledger": {"ask_budgets", "bridge_claims", "bridge_control", "bridge_errors", "bridge_registry",
                      "delivery_projections", "delivery_reads", "liveness", "process_tree", "runtime_contract", "schema_guard", "session_receipts",
                      "usage_normalization", "win_job"},
    "bridge_schema": {"ask_budgets", "bridge_claims", "bridge_control", "bridge_registry", "schema_guard"},
    "bridge_sessions": {"bridge_claims", "bridge_control", "bridge_errors", "bridge_ledger", "bridge_registry",
                        "catchup", "runtime_contract", "session_receipts"},
    "bridge_registry": {"delivery_projections", "session_receipts"},
    "ask_budgets": {"session_receipts", "usage_normalization"},
    "stream_health": {"adapters", "ask_budgets", "bridge_delivery", "bridge_recovery", "cache_estimate", "delivery_reads",
                      "workspace_changes"},
    "cache_estimate": {"adapters", "ask_budgets", "monitor_sessions", "session_receipts"},  # monitor_sessions: cx rollout context
    "run_worker": {"process_tree"},  # capture worker ownership before claiming a run
    # bridge seams for the run worker and the follow-up queue: they compose ask() with their stores
    "run_launcher": {"ask", "bridge_claims", "bridge_ledger", "process_tree", "run_worker"},
    "followup_delivery": {"ask", "bridge_claims", "bridge_ledger", "followup_queue", "process_tree", "run_launcher"},
    "bridge_recovery": {"bridge_claims", "bridge_ledger", "bridge_registry", "delivery_reads", "liveness", "session_receipts", "workspace_changes"},
    "recovery_classification": {"adapters", "ask", "bridge_claims", "bridge_errors", "runtime_contract"},
    "profile_stats": {"adapters", "ask_budgets", "quota_probes", "runtime_contract", "schema_guard", "session_receipts"},  # adapters: limit_reason
    "quota_refusal": {"adapters", "diag_quota", "diag_read_model", "observation", "observation_model", "pool_health", "quota_windows"},
    "delivery_projection_rebuild": {"delivery_projections", "session_receipts"},
    "delivery_projections": {"session_receipts", "usage_normalization"},
    "bridge_control": {"bridge_claims", "bridge_errors", "bridge_registry", "runtime_contract", "workspace_changes"},
    "session_receipts": {"usage_normalization"},
    "monitor_read_model": {"adapters", "ask_budgets", "billing_port", "monitor_activity", "monitor_alerts", "monitor_queries", "monitor_quota",
                           "monitor_sessions", "monitor_spike", "monitor_system", "monitor_view_model", "quota_probes", "quota_read_model"},  # quota_probes: read-only CLI resolution
    "monitor_view_model": {"observation_model", "pool_health", "quota_read_model", "quota_windows"},
    "monitor_activity": {"adapters", "caller", "diag_running", "lead_sessions", "liveness", "monitor_queries", "monitor_sessions",
                         "monitor_values"},
    "monitor_alerts": {"liveness", "monitor_activity", "monitor_queries", "monitor_quota", "monitor_spike", "monitor_values"},
    "monitor_spike": {"monitor_queries"},
    "monitor_queries": {"delivery_reads", "observation_model", "quota_refill", "quota_restarts"},
    "monitor_quota": {"diag_quota", "monitor_queries", "observation_model", "quota_projection", "quota_read_model", "quota_refill", "quota_restarts", "quota_windows"},
    "monitor_sessions": {"adapters", "lead_sessions", "monitor_queries", "monitor_values", "session_receipts", "usage_normalization"},
    "monitor_values": {"adapters"},
    "caller": {"process_tree"},
    "liveness": {"caller", "process_tree", "win_job"},
    "lead_sessions": {"monitor_queries", "monitor_values",  # the activity window and display cleaners (#376)
                      "process_tree", "session_receipts"},  # FILETIME and shared context bounds
    # Read-only current-profile inspection, canonical observation evaluation,
    # shared quota projection math, and provider receipt validation.
    "bridge_claims": {"schema_guard"},
    # M1 Observation
    "observation": {"schema_guard", "observation_model"},
    "quota_capture": {"adapters", "observation", "observation_model", "quota_probes", "quota_types"},  # adapters: shared CLI version cache
    "quota_probes": {"adapters", "quota_types", "observation_model", "binary_resolution", "process_tree", "win_job"},  # adapters: launch switches (R-cli-no-self-update)
    "quota_types": {"observation_model"},
    # M1 Diag
    "diag": {"billing_port", "delivery_reads", "observation_model", "quota_refill", "quota_restarts"},
    "diag_instructions": {"accounts", "adapters", "instruction_evidence", "quota_probes"},
    "diag_readiness": {"adapters", "diag", "diag_quota", "quota_projection", "quota_windows"},
    "diag_running": {"caller", "delivery_reads", "diag", "diag_reapers", "liveness", "workspace_changes"},
    "diag_reapers": {"bridge_ledger", "liveness", "win_job"},  # #1140: display-only scan of live reapers (argv, job membership)
    "download": {"adapters"},  # #987: the folder hold and path checks; it reads no store and starts no peer
    "dispatch_policy": {"accounts", "adapters", "caller", "diag", "diag_read_model", "liveness"},
    "diag_quota": {"adapters", "diag", "observation_model", "pool_health", "quota_projection", "quota_windows"},
    "diag_read_model": {"adapters", "billing_port", "diag", "diag_quota", "observation_model", "pool_health", "quota_projection", "quota_read_model", "quota_restarts", "quota_windows"},
    "quota_projection": {"observation_model"},
    "quota_read_model": {"observation_model", "pool_health", "quota_windows"},
    "quota_refill": {"observation_model"},
    "quota_restarts": {"observation_model"},
    "quota_windows": {"observation_model", "quota_projection"},
    "pool_health": {"observation_model", "quota_projection", "quota_windows"},
    # M2
    "batch": {"chain_storage", "process_tree", "runtime_contract"},
    "followup_import": {"followup_queue"},
    "followup_queue": set(),
    "host": {"manifest", "sqlite_tx"},
    "work": {"authoritative", "sqlite_tx"},
    "skills": {"authoritative", "skill_models", "skill_projection", "skill_source", "sqlite_tx"},
    "skill_projection": {"skill_models", "sqlite_tx"},
    "skill_source": {"boundary", "skill_models"},
    "artifact": {"boundary"},
    # M3
    "search": {"runtime_contract"},
    "a2a_http": {"a2a"},
    "a2a_journal": {"a2a"},
    "orchestration": {"orchestration_deadline", "orchestration_journal", "orchestration_model"},
    "orchestration_deadline": {"orchestration_model"},
    "orchestration_journal": {"orchestration_model"},
}


def edges(root: Path = ROOT, namespace: str = "peerhub.extensions") -> dict[str, set[str]]:
    """Each module or package under root -> the siblings it imports.

    Absolute AND relative imports are resolved, lazy imports inside functions are included (ast.walk), and the Python files inside
    extension packages count as part of their package."""
    modules = {p.stem for p in root.glob("*.py") if p.stem != "__init__"} | {p.name for p in root.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    found: dict[str, set[str]] = {}
    depth = len(namespace.split("."))
    prefix = namespace + "."
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        owner = rel.parts[0] if len(rel.parts) > 1 else rel.stem
        if owner == "__init__":
            continue
        package = [*namespace.split("."), *rel.parts[:-1]]  # the package this file lives in
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package[: len(package) - (node.level - 1)]
                    absolute = ".".join(base + ([node.module] if node.module else []))
                else:
                    absolute = node.module or ""
                if absolute == namespace:
                    targets += [alias.name for alias in node.names]
                elif absolute.startswith(prefix):
                    targets.append(absolute.split(".")[depth])
            elif isinstance(node, ast.Import):
                targets += [a.name.split(".")[depth] for a in node.names if a.name.startswith(prefix)]
            for target in targets:
                if target in modules and target != owner:
                    found.setdefault(owner, set()).add(target)
    return found


def test_the_graph_scan_sees_relative_imports_and_package_internals(tmp_path):
    (tmp_path / "memory.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "eval.py").write_text("def f():\n    from .memory import X\n    return X\n", encoding="utf-8")  # lazy + relative
    (tmp_path / "work.py").write_text("from . import memory\n", encoding="utf-8")  # `from . import x`
    pkg = tmp_path / "adapters"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "inner.py").write_text("from ..memory import X\nfrom peerhub.extensions.eval import f\n", encoding="utf-8")  # inside a package
    graph = edges(tmp_path)
    assert graph == {"eval": {"memory"}, "work": {"memory"}, "adapters": {"memory", "eval"}}


def test_extension_import_graph_matches_the_documented_allowlist():
    actual = edges()
    unexpected = {src: sorted(dst - ALLOWED.get(src, set())) for src, dst in actual.items() if dst - ALLOWED.get(src, set())}
    assert unexpected == {}, f"undocumented extension->extension imports (compose in peerhub/cli instead): {unexpected}"


def test_cli_adapter_layers_import_only_their_dependencies():
    actual = edges(ROOT / "adapters", "peerhub.extensions.adapters")
    allowed = {
        "ag_bypass": set(),  # leaf: stdlib-only read of agy's conversation record (#1147)
        "ag_transport": {"common", "process"},
        "cc": {"cc_instructions", "common", "event_parser", "gate_snapshot", "process", "python_grant", "structured",
               "telemetry"},
        "cc_instructions": {"cc_instruction_hook", "common"},
        "cli_runtime": {"ag", "ag_bypass", "ag_transport", "ask_scratch", "cc", "common", "event_parser", "exclusive_root",
                        "live_output", "process", "profiles", "read_dirs", "registry", "sanitize", "structured", "telemetry"},
        "cx": {"ask_scratch", "common", "cx_rules", "event_parser", "exclusive_root", "process", "structured"},
        "exclusive_root": {"ask_scratch", "common"},  # provider facts are ProviderSpec methods (#1301)
        "event_parser": {"common", "process", "telemetry"},  # the provider decoder hook is a ProviderSpec method (R-adapter-boundary)
        "live_output": {"common", "telemetry"},
        "read_dirs": {"exclusive_root"},  # shares the drive and link checks (#997); provider facts are ProviderSpec members
        "registry": {"ag", "cc", "common", "cx"},
        "structured": set(),  # leaf: stdlib-only verdict schema and parser
    }
    assert {name: actual.get(name, set()) for name in allowed} == allowed
    assert "cli_runtime" not in actual["api"]


def test_m2_m3_extensions_do_not_depend_on_each_other_across_slices():
    from tests.continuity.test_m2_m3_exit_gates import M1_MODULES as CONTINUITY_M1_MODULES

    m1 = {"ask", "billing_port", "bridge", "bridge_claims", "bridge_control", "bridge_delivery", "bridge_errors", "bridge_ledger", "bridge_recovery",
          "bridge_schema", "bridge_sessions", "catchup", "observation", "observation_model", "quota_capture", "quota_probes", "win_job",
          "quota_types", "diag", "diag_quota", "diag_readiness", "diag_running", "schema_guard", "adapters", "quota_projection", "quota_refill", "bridge_registry", "session_receipts",
          "ask_budgets", "delivery_projection_rebuild", "delivery_projections", "delivery_reads", "monitor_read_model", "usage_normalization", "runtime_contract",
          "caller", "liveness", "lead_sessions", "lead_registry", "pool_health", "monitor_queries", "dispatch_policy", "run_worker",
          "run_launcher", "followup_delivery", "binary_resolution", "process_tree", "venv_base",
          "monitor_activity", "monitor_alerts", "monitor_spike", "monitor_quota", "monitor_sessions", "monitor_system", "monitor_values", "monitor_view_model",
          "diag_read_model", "quota_read_model", "quota_restarts", "quota_windows", "recovery_classification", "profile_stats", "workspace_changes", "diag_permissions", "diag_instructions", "instruction_evidence", "stream_health", "quota_refusal", "diag_reapers", "cache_estimate", "download", "launch_probe"}
    assert m1 == CONTINUITY_M1_MODULES
    helpers = {"binary_resolution", "process_tree", "sqlite_tx", "boundary", "authoritative", "manifest", "runtime_contract"}
    families = (
        {"a2a", "a2a_http", "a2a_journal"},
        {"batch", "chain_storage"},
        {"followup_import", "followup_queue"},
        {"skills", "skill_models", "skill_projection", "skill_source"},
        {"orchestration", "orchestration_deadline", "orchestration_journal", "orchestration_model"},
    )
    for src, dst in edges().items():
        if src in m1:
            continue
        local = next((family for family in families if src in family), set())
        billing_inputs = ALLOWED["billing"] if src == "billing" else set()
        unexpected = dst - helpers - local - billing_inputs
        assert not unexpected, f"{src} imports {sorted(unexpected)}: M2/M3 slices connect through public ports, not imports"


def test_the_allowlist_has_no_dead_entries():
    actual = edges()
    dead = {src: sorted(dst - actual.get(src, set())) for src, dst in ALLOWED.items() if dst - actual.get(src, set())}
    assert dead == {}, f"remove edges that no longer exist so the allowlist stays honest: {dead}"
