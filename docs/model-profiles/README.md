# Model profiles: one source, one recipe

`peerhub/config_data/model-defaults.toml` stores the approved packaged profiles, `exact_model_pools`,
`observed_at`, `observed_versions` and `defaults_revision`. See [profile configuration](../config-hierarchy.md#model-profiles) for overrides, effective profiles and cards.

[`model-profiles.json`](model-profiles.json) (schema [`model-profiles.schema.json`](model-profiles.schema.json), `schema_version` 2) is only the refresh
recipe with CLI `sources`, `tier_rules`, `update_targets` and `instructions`.
[Probe evidence](probe-evidence.json) records observations. The approved CLI binding matrix lives in the adapter tests.

## Add, change or delete a profile

Edit the packaged profile table and its card together. Keep `selection_mode`, `model`, `source`,
`checked`, pools and any effort setting current. Aliases inherit the target binding before applying
their effort override. For an exact-model pool mapping, update `[exact_model_pools."<model>"]` as needed.
Mark the one packaged top-tier profile per CLI family with `top_tier = true`. These profiles are opt-in. Use at most
one seat when the stage's usual tier falls short on hard analysis, design or review. [Choosing profiles](../batch.md#choosing-profiles-and-concurrency-manual)
For a deletion, remove the profile table and add its qualified ID to `retired_profiles`. Keep files LF.

To decide which model and effort a profile should pin, follow the [profile matrix procedure](../benchmarks/profile-matrix/README.md):
ping, look up the rates, measure, and take the cheapest setting that meets the seat's quality bar.

## Profile change checklist

- Run `python -m peerhub profile check` where provider CLI probes are allowed. Resolve missing models and unsupported
  efforts. Review installed versions, locally verified revisions and packaged drift. Investigate `UNKNOWN` results.
  Claude Code uses answering-model evidence. `python -m peerhub profile check --offline` skips provider processes.
- With quota approval, run `python -m tools.model_ping PROFILE` for each changed binding from a clean config.
  The probe appends a JSON attempt to [probe-evidence.json](probe-evidence.json). A selected model with a quota
  refusal records `pending-quota` and exits 1. Codex can show observed effort. Claude Code and agy show observed
  model selection and leave the observed effort field empty. An agy slug carries its effort as a suffix, so for agy
  the effort is read from the observed slug ([ag effort selection](../adapters/ag.md#effort-selection), #1145). Use
  `--evidence PATH` for local runs kept outside the checkout.
- When recording a new packaged check, cite `docs/model-profiles/README.md` in the card and set `checked` to the
  probe start date in UTC. The renderer matches the named profile, effective model, effort, alias target, date
  and packaged CLI version. Review effort rationale in `python -m peerhub profile show PROFILE`.
  Run `python -m tools.render_model_profiles` to generate the tables and repeat with `--check` in verification.
- Run `python -m pytest -q -n 2 tests/communication/adapters tests/communication/package/test_profile_checklist.py`.
  This checks cards and binding evidence, one top-tier seat per CLI family, pool IDs and fallbacks,
  retired IDs, suggested-seat diversity and rendered guidance. Review any fallback warning from `profile check`.
- Composition review: each CLI family keeps the standard / effort / deepthink ladder plus exactly one `top_tier`, no two
  profiles of a family share model, effort and pools, and each `use_for` is distinct. The test checks this.
- Pool coverage: every quota pool PeerHub knows (agy `AGY_QUOTA_FAMILIES`, claude `_CC_CONFIGURED_POOLS`, codex
  `CODEX_QUOTA_POOLS`) is mapped by a packaged profile or listed with a reason in `[unmapped_pools]` (now `A-7D`).
  Adding a pool to a probe fails the test until one of the two is done.
- Run `python tools/command_inventory.py --check` for the generated command index. If the guidance reference changes,
  regenerate it with `python -c "from pathlib import Path; from peerhub.cli.explain_cmd import render_guidance_reference; Path('docs/guidance-reference.md').write_text(render_guidance_reference(), encoding='utf-8', newline='\n')"`.
- Use `git diff -- CHANGELOG.md` to review the Unreleased entry for the profile change and any pending probes.

### Optional profile fields (0.25.0)

All five are optional; the loader checks their format in every layer (an invalid value is a configuration error).
`peerhub profile list` shows them in its `NOTES` column and `profile show` as rows with the layer that set them.

| Key | Values | Default | Meaning |
|---|---|---|---|
| `alias_of` | `<peer>.<name>` of a profile of the same peer | unset | The profile takes its target's binding (`selection_mode`, `model`, `reasoning_effort`, `pools`) as defaults. Aliases resolve one level. The card is the alias's own. A text `ask` on a stderr terminal prints one notice per alias and process unless `PEERHUB_NO_RECEIPT=1`. |
| `effort_override` | nonempty string | unset | Effort for an alias. Higher layers win across this key and `reasoning_effort`. |
| `suggest` | `true` / `false` | `true` | Legacy key. Either boolean is accepted and ignored for planning. |
| `measurement` | `measured` / `unmeasured` | `measured` | `unmeasured` = no recorded measurement for the model id (the API peers `ca`, `oa` and `ga` until each has one). |
| `top_tier` | `true` / `false` | `false` | Opt-in top tier. `diag --plan --pick` skips it without `--tier top`. Read from the effective layers; an alias keeps its own value. |

Every `ca.*`, `oa.*` and `ga.*` profile has `measurement = "unmeasured"`. The API peers have no quota pool, so
`diag --plan` reports their mapping as `n/a` (pick blocker `no quota pool`), not as an unverified mapping.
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

When an installed version changes, [re-scan the provider CLI surface](../adapters/cli-options.md#re-scan-on-cli-change)
and review any affected flags or environment variables before refreshing profiles.

Use [the overlay workflow](../config-hierarchy.md#refresh-a-local-overlay) after manually upgrading a CLI. Run
`tools.profile_refresh plan`, review the effective diff, and use `verify` with quota approval before `apply`.
Keep the plan for `rollback`. Packaged changes follow the recipe and checklist above.

Known limit (#561 item 6): `tools.profile_refresh` serializes cooperating `profile_refresh` writers, but a
noncooperating manual editor racing with `apply` or `rollback` is not prevented.

For an exact model test, use `python -m tools.model_ping --peer cc --model MODEL [--effort EFFORT]` with quota
approval. Exact-model attempts record delivery evidence without naming a profile. Model pings resolve launch
options from `--workspace`, which defaults to the invoking directory. The packaged live-check table uses named
attempts and the archived dated observations.

## Profile refresh and release

### Apply now through the overlay

The target is **4–10 minutes** after a manual CLI upgrade for one to a few
bindings. Larger refreshes need their own measurements. The refresh advisory
supplies these target minutes per step.

1. **Discover (1–2).** Resolve the intended executable, installed version and
   catalog. Resolve affected profiles and alias dependants in each target
   workspace. Workspace fields take precedence over global fields and explicit
   ask flags win over the resolved profile.
2. **Plan (1–2).** Show the effective before/after model, effort, pools, fallback,
   card and winning layer. Binding changes can drop inherited cards. Record
   owner approval of the effective delta, target scope and probe spend.
3. **Verify (1–4).** Stage the overlay and use fresh probes for each distinct
   changed binding, including affected bindings on a changed executable. Run
   scoped online `profile check`. Inspect `PARTIAL` and `UNKNOWN` findings even
   when the command exits successfully. Evaluate each binding against the
   evidence rules below.
4. **Apply (1–2).** Apply the approved fields atomically against the checked
   overlay revision. Preserve unrelated fields, including dispatch exclusions.
   Re-read from the intended workspace and exercise the effective binding in
   a fresh ask. The change applies in that scope to new turns. If the readback
   or ask contradicts the receipt, roll back the applied fields.

### Promote to packaged defaults

Batch owner-approved deltas. Copy the approved fields to packaged defaults and
regenerate the current views and card status from the approved matrix and
structured probe evidence. Preserve dated evidence. Resolve the packaged values
in a clean configuration without personal overlays. Check alias resolution and
launch arguments against the independently approved effective matrix.

Apply the [release checklist](../../CONTRIBUTING.md#releasing) to the cumulative
diff and run the normal release gates. Updates to existing bindings can enter
under the Tier 1 approved-data criterion. Preserve frozen owner rows and obtain
an explicit owner decision superseding an incompatible dated decision before
promotion.

### Drift, rollback and evidence

- Show the current installed version, locally verified revision and packaged
  revision together. `profile check` resolves effective bindings and compares
  installed versions to packaged `observed_versions`. A verified overlay can
  coexist with packaged `version_drift`. Monitor can display drift from current
  executable-keyed cache evidence. Missing or stale version evidence stays
  unknown. Only a fresh probe renews local verification after an executable or
  effective-binding change.
- Roll back only the tool-owned fields that still match the apply receipt.
  Check the current revision before writing, hold for conflicting edits and
  preserve unrelated changes. After upgrading PeerHub,
  offer to prune only fields that still match the apply receipt and now match
  the packaged values.
- Record the approved delta, executable identity and version, probe version,
  time, requested and observed binding, outcome and sanitized provider cause
  with an attempt digest. Verify trusted producer provenance at promotion.
  An exact PONG plus matching observable selection proves delivery and
  observed selection. Record effort observation only where the provider exposes
  it. A recommended effort needs benchmark evidence or an explicit `Unmeasured`
  rationale. A quota refusal can show selection and still leave PONG pending.
  Keep the last verified working default active while a replacement is pending,
  and keep the documented fallback for an explicitly quota-pending seat.

## Packaged bindings

<!-- BEGIN GENERATED bindings -->

Defaults revision `2026-12-22.1`.

| Profile | Model | Effort | Pools | Alias of | Fallback | Top tier |
| --- | --- | --- | --- | --- | --- | --- |
| ag.deepthink | gemini-4-neon-medium | medium | G-5H, G-7D | - | - | - |
| ag.effort | gemini-helium-medium | medium | G-5H, G-7D | - | - | - |
| ag.helium | gemini-helium-high | high | G-5H, G-7D | - | - | - |
| ag.hydrogen | gemini-4-hydrogen-high | high | G-5H, G-7D (unverified) | - | - | - |
| ag.neon | gemini-4-neon-high | high | G-5H, G-7D | - | - | Yes |
| ag.opus | claude-opus-5-5-medium | medium | 3P-5H, 3P-7D | - | ag.deepthink | - |
| ag.sonnet | claude-sonnet-5-5-medium | medium | 3P-5H, 3P-7D | - | ag.effort | - |
| ag.standard | gemini-4-hydrogen-low | low | G-5H, G-7D (unverified) | - | - | - |
| ca.deepthink | claude-opus-5-5 | default | - | - | - | - |
| ca.effort | claude-sonnet-5-5 | default | - | - | - | - |
| ca.standard | claude-haiku-5-5 | default | - | - | - | - |
| cc.deepthink | claude-sonnet-5-6 | high | C-5H, C-7D | - | - | - |
| cc.effort | claude-sonnet-5-6 | medium | C-5H, C-7D | - | - | - |
| cc.fable | claude-fable-5-2 | medium | F-7D, C-5H, C-7D | - | - | Yes |
| cc.standard | claude-haiku-5-5 | medium | C-5H, C-7D | - | - | - |
| cx.astra | gpt-6.3-astra | medium | X-7D | - | - | Yes |
| cx.deepthink | gpt-6.2-sol | high | X-7D | cx.effort | - | - |
| cx.effort | gpt-6.2-sol | medium | X-7D | - | - | - |
| cx.standard | gpt-6-luna | medium | X-7D | - | - | - |
| ga.effort | gemini-3.6-flash | default | - | - | - | - |
| ga.standard | gemini-3.5-flash-lite | default | - | - | - | - |
| oa.deepthink | gpt-6-astra | default | - | - | - | - |
| oa.effort | gpt-6.1-sol | default | - | - | - | - |
| oa.standard | gpt-6-luna | default | - | - | - | - |

<!-- END GENERATED bindings -->

## Current live check

The evidence ID refers to the digest in [probe-evidence.json](probe-evidence.json). Archived rows retain the
details recorded at the time. A dash means the source has no value for that field.

<!-- BEGIN GENERATED live-check -->

| Profile | Checked | CLI version | Observed | Probe | Cause | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| ag.deepthink | 2026-12-19 | 1.6.1 | gemini-4-neon-medium | PONG | - | 246f8ef08e5b |
| ag.effort | 2026-12-19 | 1.6.1 | gemini-helium-medium | PONG | - | 28a279008f4d |
| ag.helium | 2026-12-19 | 1.6.1 | gemini-helium-high | PONG | - | dc44658a1942 |
| ag.hydrogen | 2026-12-19 | 1.6.1 | gemini-4-hydrogen-high | PONG | - | a96d2e833c7a |
| ag.neon | 2026-12-19 | 1.6.1 | gemini-4-neon-high | PONG | - | 0343afb5beae |
| ag.opus | 2026-12-19 | 1.6.1 | claude-opus-5-5-medium | PONG | - | fea16b5cff21 |
| ag.sonnet | 2026-12-19 | 1.6.1 | claude-sonnet-5-5-medium | PONG | - | ef25df8d9d00 |
| ag.standard | 2026-12-19 | 1.6.1 | gemini-4-hydrogen-low | PONG | - | 3416d50d52fa |
| ca.deepthink | 2026-11-15 | - | - | PONG pending | - | [96993dec3072](live-check-2026-11-16.md#packaged-binding-evidence) |
| ca.effort | 2026-11-15 | - | - | PONG pending | - | [33f82b1bf58d](live-check-2026-11-16.md#packaged-binding-evidence) |
| ca.standard | 2026-11-15 | - | - | PONG pending | - | [955ad97e0671](live-check-2026-11-16.md#packaged-binding-evidence) |
| cc.deepthink | 2026-12-22 | 2.1.354 | claude-sonnet-5-6 | PONG | - | 21130f8f4485 |
| cc.effort | 2026-12-22 | 2.1.354 | claude-sonnet-5-6 | PONG | - | 7cb50fd0f4e3 |
| cc.fable | 2026-12-22 | 2.1.354 | claude-fable-5-2 | PONG | - | 1747610a706c |
| cc.standard | 2026-12-22 | 2.1.354 | claude-haiku-5-5 | PONG | - | 0e735ae671a4 |
| cx.astra | 2026-12-18 | 0.179.0 | gpt-6.3-astra/medium | PONG | - | 3ec4b30b9e15 |
| cx.deepthink | 2026-12-18 | 0.179.0 | gpt-6.2-sol/high | PONG | - | 21ac9a10b686 |
| cx.effort | 2026-12-18 | 0.179.0 | gpt-6.2-sol/medium | PONG | - | 1e4b29fc4521 |
| cx.standard | 2026-12-22 | 0.179.0 | gpt-6-luna/medium | PONG | - | 3c72be949819 |
| ga.effort | 2026-11-16 | - | - | PONG pending | - | [e04e4182f2a1](live-check-2026-11-16.md#packaged-binding-evidence) |
| ga.standard | 2026-11-16 | - | - | PONG pending | - | [238ab84140dd](live-check-2026-11-16.md#packaged-binding-evidence) |
| oa.deepthink | 2026-11-15 | - | - | PONG pending | - | [fe7cd6a3bdba](live-check-2026-11-16.md#packaged-binding-evidence) |
| oa.effort | 2026-11-15 | - | - | PONG pending | - | [74b73a6b4ee0](live-check-2026-11-16.md#packaged-binding-evidence) |
| oa.standard | 2026-11-15 | - | - | PONG pending | - | [78d75a9903b6](live-check-2026-11-16.md#packaged-binding-evidence) |

<!-- END GENERATED live-check -->
