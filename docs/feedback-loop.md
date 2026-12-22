# Usage and feedback loop

The owner is the human who sets policy. The lead AI dispatches work and peer AIs answer. PeerHub reports facts and enforces owner configuration. Maintainers fold feedback into releases.

## Principles

- **P1. PeerHub reports facts and the AI decides.** PeerHub groups and orders profiles by pool group and profile ID, then PICK names a best eligible profile using its admission facts. Profile selection belongs to the AI. The retired `suggest` command imposed a second selection policy.
- **P2. Owner policy lives in config.** A rule PeerHub can carry, such as a peer ban or a threshold, has one named source in workspace or global `models.toml`. Peer bans combine across layers. PeerHub shows and enforces owner policy and displays other facts for the AI to use. AI instruction files point to `peerhub diag --plan` for policy and thresholds.
- **P3. Guidance is neutral.** Help, guide, explain and docs use placeholders such as `<peer>` and `<profile>` in examples. Evidence-backed capability facts, such as lack of network access or weak short votes, belong on profile cards.
- **P4. Keep per-turn cost low.** The `diag --plan` view fits about 2 KB. Details are one command away with `profile show`, `profile stats --class` or `explain <id>`. Give each fact one source and link to it elsewhere.
- **P5. Label stale or unknown evidence.** PeerHub prints a refresh command and withholds stale or unknown numbers from current choices. `ask` and `batch run` print one warning naming a stale pool and proceed. Staleness is a fact for the lead to consider.
- **P6. A misread is an output defect.** When an AI or a person draws a wrong conclusion from PeerHub output, fix the wording, layout or missing fact and add a regression test. Fix the output itself even when reader instructions could prevent the mistake.

## The loop

1. **Set.** The owner writes policy into config. Durable owner decisions become requirement rows. Changing an owner row requires owner approval.
2. **Decide.** Use `diag --plan` as described in [session setup](collaboration.md#before-the-first-ask). It shows excluded peers, collapses stale and gated pools, then shows eligible pools with each profile's card line (use for and avoid). With `--class C`, a profile shows `usable% (N)` only when `N` reaches the named minimum sample. Route eligible profiles by lowest PACE within the same freshness tier, with no fixed peer order.
3. **Use.** Every ask records its class with `--class` and produces a receipt automatically. Mark a reply when you discard it as unusable. An unused but sound reply is not marked. At the time you discard the reply, run `peerhub outcome <id> <rejected|retried>`. Otherwise usable replies count until marked, so usable% is an upper bound on usefulness and cannot establish correctness. See [reporting](#reporting-issues-and-experiences) for what to include.
4. **Report.** Follow the [reporting procedure](#reporting-issues-and-experiences).
   At triage, whoever confirms an ask-related defect traces it to its receipt
   locally and runs `peerhub outcome <id> rejected`, even days later.
5. **Fold.** Keep reports with evidence that applies beyond one project and
   harvest downstream lesson files. Give each accepted report or lesson one
   destination and one check for the next use. For a lesson, update
   `peerhub/config_data/lessons.toml` with the issue number, follow
   [lesson release marks](release-workflow.md#lesson-release-marks), and run the
   regeneration command in the [lessons reference](lessons.md). Put practices
   spanning several lessons in the [collaboration playbook](collaboration.md).
   Recheck profile card claims when their evidence is marked unusable and
   record new evidence with `card_checked`. Update `peerhub guide` for safety
   facts within its byte budget and pin durable requirements with tests. Use
   [what to update together](co-change.md). Before release, pin each incident
   with a scenario test. For example, a mixed batch with an excluded peer
   exits 2 with zero launches and zero failures. A fresh reviewer from another family checks the
   changed decision surfaces and commands that state the same rule.
6. **Surface.** Name changed lessons in the release notes. `update --plan` ends
   with `explain lessons --since <installed>`. After upgrading, use that command
   with the old version to read the changed lessons. Cards and per-class
   usable% appear in `diag --plan`. A card is dropped only when its model
   binding changes, at which point the plan shows `fit unknown`. A card's
   `avoid` line stays visible. Check a comparable decision after adoption to
   see whether the change reached the caller and whether the mistake recurs.

## Reporting issues and experiences

Search for existing reports with `gh issue list -R greatgc-flow/peerhub --search KEYWORD`.
Use [SECURITY.md](../SECURITY.md) for security vulnerabilities.

- Use a [bug report](../.github/ISSUE_TEMPLATE/bug_report.md) for a defect,
  including a misread caused by PeerHub output (P6).
- Use an [experience report](https://github.com/greatgc-flow/peerhub/issues/new?template=experience_report.md)
  for a surprise that cost an ask, a workaround that helped or a measured
  choice. Include what you expected, what you tried, what worked and any
  measurements. For a docs or CLI issue, suggest wording or behavior that
  would have helped.
- Use a [feature request](../.github/ISSUE_TEMPLATE/feature_request.md) to
  propose a change in capability.

Include `peerhub --version`, the OS, the exact redacted command, the outcome or
exit code, and any workaround. Remove secrets and use neutral examples for
project names, shared-store paths, stream names, labels, prompts and replies.
Report a permission or classifier denial once and respect it.

When filing or triaging a safety or caution change, apply `guide-impact`
(color `#d93f0b`). This covers peer write boundaries, retry or uncertain
handling, store or upgrade hazards, cost side effects, and secrets. The
label tracks required updates to `peerhub guide` and the docs.

See the [M1 development and operation loop](m1_spec/USAGE_GUIDE.md#developmentoperation-closed-loop)
for the original reporting context and the [archived loop review](history/design/loop-review-2026-12-03.md)
for the December 2026 measurements and proposed follow-ups.
