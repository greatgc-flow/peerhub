# Model profiles: one source, one recipe

`peerhub/config_data/model-defaults.toml` is the only store of packaged profiles, `exact_model_pools`,
`observed_at`, `observed_versions` and `defaults_revision`. See [profile configuration](../config-hierarchy.md#model-profiles) for overrides, effective profiles and cards.

[`model-profiles.json`](model-profiles.json) (schema [`model-profiles.schema.json`](model-profiles.schema.json), `schema_version` 2) is only the refresh
recipe: CLI `sources`, `tier_rules`, `update_targets` and `instructions`. It holds no profile values.

## Add, change or delete a profile

Edit the packaged profile table and its card together. Keep `selection_mode`, `model`, `source`,
`checked`, pools and any effort setting current. Aliases inherit the target binding before applying
their effort override. For an exact-model pool mapping, update `[exact_model_pools."<model>"]` as needed.
Mark the one packaged top-tier profile per CLI family with `top_tier = true`. These profiles are opt-in. Use at most
one seat when the stage's usual tier falls short on hard analysis, design or review. [Choosing profiles](../batch.md#choosing-profiles-and-concurrency-manual)
For a deletion, remove the profile table and add its qualified ID to `retired_profiles`. Keep files LF.

## Profile change checklist

- Run `python -m peerhub profile check` where provider CLI probes are allowed. Resolve missing IDs, unsupported efforts
  and version drift. Investigate `UNKNOWN` results. Claude Code has no model catalog, so use its recorded answering
  model evidence. Use `python -m peerhub profile check --offline` when no provider process may run.
- Run `python -m tools.model_ping PROFILE` with quota approval for each new or changed binding. Add its exact model,
  effort, date and `PONG` to the cited dated evidence table, or record `PONG pending`. Use
  `python -m peerhub profile show PROFILE` to review the card, including the effort rationale or `Unmeasured`.
- Run `python -m pytest -q -n 2 tests/communication/adapters tests/communication/package/test_profile_checklist.py`.
  This checks cards and binding evidence, one top-tier seat per CLI family, pool IDs and fallbacks,
  retired IDs, suggested-seat diversity and rendered guidance. Review any fallback warning from `profile check`.
- Run `python tools/command_inventory.py --check` for the generated command index. If the guidance reference changes,
  regenerate it with `python -c "from pathlib import Path; from peerhub.cli.explain_cmd import render_guidance_reference; Path('docs/guidance-reference.md').write_text(render_guidance_reference(), encoding='utf-8', newline='\n')"`.
- Use `git diff -- CHANGELOG.md` to review the Unreleased entry for the profile change and any pending probes.

### Optional profile fields (0.25.0)

All four are optional; the loader checks their format in every layer (an invalid value is a configuration error).
`peerhub profile list` shows them in its `NOTES` column and `profile show` as rows with the layer that set them.

| Key | Values | Default | Meaning |
|---|---|---|---|
| `alias_of` | `<peer>.<name>` of a profile of the same peer | unset | The profile takes its target's binding (`selection_mode`, `model`, `reasoning_effort`, `pools`) as defaults. Aliases resolve one level. The card is the alias's own. A text `ask` on a stderr terminal prints one notice per alias and process unless `PEERHUB_NO_RECEIPT=1`. |
| `effort_override` | nonempty string | unset | Effort for an alias. Higher layers win across this key and `reasoning_effort`. |
| `suggest` | `true` / `false` | `true` | Legacy key. Either boolean is accepted and ignored for planning. |
| `measurement` | `measured` / `unmeasured` | `measured` | `unmeasured` = no recorded measurement for the model id (the API peers `ca`, `oa` and `ga` until each has one). |

Every `ca.*`, `oa.*` and `ga.*` profile has `measurement = "unmeasured"`.
See [Compatibility](../commands.md#compatibility) for the packaged Codex alias.

Personal opt-in profile (not packaged), in `~/.peerhub/config/models.toml`:

    schema_version = 1
    [profiles."cx.terra"]
    selection_mode = "pinned"
    model = "gpt-6.1-terra"
    reasoning_effort = "low"
    pools = ["X-5H", "X-7D"]
    pools_source = "unverified"

`peerhub profile list` also shows Known models (pool); JSON adds `known_models` from the effective
`exact_model_pools` registry. `agy models` lists vendor slugs; pass one with
`peerhub ask ag ... --model <slug> --writable`. Entries marked `unverified` are declared mappings, not
measured pool evidence. This is registry completeness only; arbitrary-model monitor/readiness
integration remains out of scope (#194).

## Refresh from installed CLIs

The [release workflow](../release-workflow.md#5-profile-track) describes the target overlay refresh and promotion to packaged defaults.

Follow the recipe's `instructions` in order and complete the checklist above. For one exact model without changing
overlays, use `python -m tools.model_ping --peer cc --model MODEL [--effort EFFORT]` with quota approval.
