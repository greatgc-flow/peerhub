---
name: refresh-model-profiles
description: Follow PeerHub's profile change checklist when asked to check or refresh model configuration, add/change/retire a profile, or verify which model answers.
---

After the owner upgrades a CLI, use the [local overlay workflow](../../../docs/config-hierarchy.md#refresh-a-local-overlay).
Write a proposal and run `python -m tools.profile_refresh plan` for the intended scope and workspace. Show the
effective diff, including aliases and shadowed fields, and get approval for the change and probe spend.
Run `verify`, review scoped `PARTIAL` or `UNKNOWN` findings, then run `apply` with the verified plan. Read back
the binding and use a fresh ask to exercise it. Keep the plan for `rollback`.

Batch approved packaged changes using the [model profile checklist](../../../docs/model-profiles/README.md).
Record named probes with `tools.model_ping`, generate the tables with `tools.render_model_profiles`, and run
the renderer with `--check`. Keep quota-pending results in the evidence file.
