# What to update together

One change often touches several surfaces. Use this table before opening a pull request. The last column names
the check that fails when a surface is forgotten; `tests/communication/package/test_co_change.py` keeps this page
itself honest (every path exists, every `PEERHUB_*` variable is documented, the permission page matches the
adapters).

| You change | Also update | Checked by |
|---|---|---|
| A CLI command or option | `docs/commands.md`, `docs/implementation/command_inventory.json`; `peerhub guide` only for a safety fact | `python -m tools.command_inventory --check`, `tests/communication/e2e/test_cli_contract.py` |
| What a peer may do (adapter argv, modes, sandbox, network, tool rules) | `peerhub/extensions/diag_permissions.py` when a new risk is checkable, `docs/permissions.md`, `docs/adapters/peer-cli-reference.md`, the peer's page in `docs/adapters/`, `docs/remote-ask.md`, the `ag-recipe` or `setup` lesson | `tests/communication/package/test_co_change.py`, the opt-in live canary in `tests/communication/adapters/test_ask_writable.py` |
| An environment variable (`PEERHUB_*`) | `docs/config-hierarchy.md`, `docs/commands.md` or `docs/permissions.md` | `tests/communication/package/test_co_change.py` |
| A lesson | `peerhub/config_data/lessons.toml` and `docs/lessons.md`, following [lesson release marks](release-workflow.md#lesson-release-marks) | `tests/communication/e2e/test_cli_lessons.py` |
| An accepted experience report | a lesson or `docs/collaboration.md`, then the lesson row above | `CONTRIBUTING.md` (experience feedback loop) |
| Recovery guidance | `peerhub/cli/recovery.py`, then regenerate `docs/guidance-reference.md` | `tests/communication/e2e/test_cli_recovery.py` |
| Quota meaning (n/a, gates, freshness, retirement) | `docs/monitor.md`, the diagnostics part of `docs/commands.md`, a `docs/requirements.md` row | `tests/communication/package/test_requirements_registry.py` |
| A model profile or effort | `peerhub/config_data/model-defaults.toml` (profile, card, `exact_model_pools`, `observed_versions`, `defaults_revision`), `docs/model-profiles/probe-evidence.json`, generated profile tables and `CHANGELOG.md` | `tests/communication/adapters/test_model_profiles_manifest.py`, `python -m tools.render_model_profiles --check` |
| An owner requirement | `docs/requirements.md` and `tests/communication/package/owner_requirements.json` in the same pull request | `tests/communication/package/test_requirements_registry.py` |
| A bug | a regression test that fails before the fix; a `docs/requirements.md` row when the behaviour is durable | review |
| A new extension module | the allowlist in `tests/communication/architecture/test_arch_extension_graph.py` and the M1/M2/M3 sets in `tests/continuity/test_m2_m3_exit_gates.py` | both tests |
| Repository state or next steps | `NOW.md` | the pull request template |
| A release | `CHANGELOG.md`, `peerhub/_version.py`, `docs/STATUS.md`, `NOW.md` | `python -m tools.release_flow` |
