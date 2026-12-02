# CLI model and effort check, 2026-12-01

Each live probe asked for `PONG` once on the local account. The check measures availability and request acceptance. Keep prior benchmarks for task quality and quota attribution.

| CLI | Live results | Evidence |
| --- | --- | --- |
| Claude Code 2.1.333 | Haiku 5.5, Sonnet 5.5, Opus 5.5 and Fable 5.2 all answered at default, low, medium, high, xhigh and max (24/24). | `modelUsage` confirms answering models. The reply does not attest to the effective reasoning budget. |
| Codex 0.172.0 | GPT-6.2 Sol and GPT-6.1 Terra passed low through ultra. GPT-6 Luna passed low through max. GPT-6.2 Astra passed low through max. Its ultra probe timed out (22/23 overall). | Completed turn and matching model/effort in the session log. The catalog still advertises Astra ultra. |
| agy 1.5.20 | Neon (four variants), Hydrogen (four), Carbon (three), all three Orchestrators and Claude Opus 5.5 Low answered (15/20). Five listed Claude variants did not return PONG. A separate Sonnet High probe returned `Third-party quota reached` in `error` with zero tokens. | CLI log identifies model selection. Read-only `/effort` reported zero turns and verified the configured effort for all 20 listed slugs. |

agy lists adjustable low, medium and high for Carbon and Claude variants, and also xhigh for Neon and Hydrogen. Orchestrator (Neon, Carbon or Argon) reports fixed effort. See [Google's CLI effort reference](https://antigravity.google/docs/cli/commands/effort/).

The catalog omitted the direct Gemini 4 Argon and Gemini 3.8 Flash variants. The direct Argon Medium launch returned exit 1 with `invalid model selection` before an init event. PeerHub retired the direct Argon profile. The separately listed `gemini-pro-orchestrator-argon` replied to the probe. Neon Low (10.37 s) and Medium (12.91 s) back the refreshed standard and effort profiles. These single timings do not rank the models. The Neon pool mapping remains unverified. See [#536](https://github.com/greatgc-flow/peerhub/issues/536).
