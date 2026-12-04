# Usage and feedback loop

For the stage analysis, handoffs and ranked changes, see the
[2026-12-03 loop review](design/loop-review-2026-12-03.md).

The owner is the human who sets policy. The lead AI dispatches work and peer AIs answer. PeerHub reports facts and enforces owner configuration. Maintainers fold feedback into releases.

## Principles

- **P1. PeerHub reports facts and the AI decides.** PeerHub states the order it used (pool group, then profile ID). Profile selection belongs to the AI. PeerHub displays no profile ranking or best choice. The retired `suggest` command imposed a second selection policy.
- **P2. Owner policy lives in config.** A rule PeerHub can carry, such as a peer ban or a threshold, has one named source in workspace or global `models.toml`. Peer bans combine across layers. PeerHub shows and enforces owner policy and displays other facts for the AI to use. AI instruction files point to `peerhub diag --plan` for policy and thresholds.
- **P3. Guidance is neutral.** Help, guide, explain and docs use placeholders such as `<peer>` and `<profile>` in examples. Evidence-backed capability facts, such as lack of network access or weak short votes, belong on profile cards.
- **P4. Keep per-turn cost low.** The `diag --plan` view fits about 2 KB. Details are one command away with `profile show`, `profile stats --class` or `explain <id>`. Give each fact one source and link to it elsewhere.
- **P5. Label stale or unknown evidence.** PeerHub prints a refresh command and withholds stale or unknown numbers from current choices. `ask` and `batch run` print one warning naming a stale pool and proceed. Staleness is a fact for the lead to consider.
- **P6. A misread is an output defect.** When an AI or a person draws a wrong conclusion from PeerHub output, fix the wording, layout or missing fact and add a regression test. Fix the output itself even when reader instructions could prevent the mistake.

## The loop

1. **Set.** The owner writes policy into config. Durable owner decisions become requirement rows. Changing an owner row requires owner approval.
2. **Decide.** Use `diag --plan` as described in [session setup](collaboration.md#before-the-first-ask). It shows excluded peers, collapses stale and gated pools, then shows eligible pools with each profile's card line (use for and avoid). With `--class C`, a profile shows `usable% (N)` only when `N` reaches the named minimum sample. Choose by policy, then freshness, then task fit, then PACE among comparable candidates.
3. **Use.** Every ask records its class with `--class` and produces a receipt automatically. Mark a reply when you discard it as unusable. An unused but sound reply is not marked. At the time you discard the reply, run `peerhub outcome <id> <rejected|retried>`. At issue triage, if a confirmed defect traces to a reply, mark it `peerhub outcome <id> rejected`. Otherwise usable replies count until marked, so usable% is an upper bound on usefulness and cannot establish correctness. See [Report](#the-loop) for tracing defects to receipts.
4. **Report.** Whoever confirms a defect traces it to the ask receipt that produced it and appends the corrected outcome, even days later. File a redacted [experience report](https://github.com/greatgc-flow/peerhub/issues/new?template=experience_report.md) for a surprise that cost an ask, a working workaround or a measured choice. File an output-defect issue for a misread (P6). Report a permission or classifier denial once and respect it.
5. **Fold.** Each release, maintainers turn reports into lessons, profile card updates with evidence and `card_checked`, guide lines or requirement rows with pinning tests. Recheck a card claim if its evidence is later marked unusable, and harvest downstream lesson files. Before release, pin every incident with a scenario test. For example, a mixed batch with an excluded peer exits 2 with zero launches and zero failures. A fresh reviewer from another model family limits the audit to the changed decision surfaces and commands that state the same rule.
6. **Surface.** `update --plan` ends with `explain lessons --since <installed>`. Cards and per-class usable% appear in `diag --plan`. A card is dropped only when its model binding changes, at which point the plan shows `fit unknown`. A card's `avoid` line stays visible.
