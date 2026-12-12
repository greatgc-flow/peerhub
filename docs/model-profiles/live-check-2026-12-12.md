# Model profile check, 2026-12-12

Named `tools.model_ping` probes (schema 1) ran once per profile from a clean
configuration on 2026-12-12 UTC after the CLIs moved to `codex` 0.177.3, `agy`
1.5.29 and `claude` 2.1.346. All 15 packaged CLI profiles returned exact `PONG`
from the requested model. Codex also reported the requested effort; agy and
Claude Code do not expose observed effort.

## Packaged binding evidence

The packaged defaults revision is `2026-12-12.1`, and the packaged observed
versions advance to agy 1.5.29, claude 2.1.346 and Codex 0.177.3. The
[structured probe evidence](probe-evidence.json) records the executable
identity, probe times, and alias target for `cx.deepthink`.

`codex debug models` now lists `gpt-6.3-astra` first, with default effort
medium and efforts low through ultra plus a new `persistent` level. The other
listed models are unchanged: `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra`,
`gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna` and `gpt-5.6-luna`;
`gpt-reserve`, `gpt-5.6-sol`, `gpt-5.6-terra` and `codex-auto-review` stay
hidden. `cx.astra` moves from `gpt-6.2-astra` to `gpt-6.3-astra` at the same
medium effort, as `cx.astra` followed the newest Astra on 2026-11-18. It stays
the one Codex top-tier profile; the new model is not benchmarked, and its card
keeps the earlier Astra results as history. `gpt-6.1-terra` remains a
candidate without a profile.

`agy models` lists the same 20 slugs as on 2026-12-10. Neon and Hydrogen
`xhigh`, the three Carbon slugs and the three Orchestrators stay without a
profile. Claude Code has no model list; `--help` still names the `fable`,
`opus` and `sonnet` aliases. Claude Code 2.1.345 and later can fall back from
Fable 5.2 to 5.1 on some messages. The `cc.fable` probe reported only
`claude-fable-5-2` in `modelUsage`, so no fallback answered it.

`tools.cli_surface check` found only version changes and no affected flags or
environment variables; the snapshots under `docs/adapters/cli-surface/` record
the new versions. The probes did not verify any pool mapping, so the mappings
stay unverified.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.5.29 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `388d6973d1e02c5d4ffc87a35fb62b8f1bd4703b2f7847f1d6a55207c48bb483` |
| `ag.effort` | `agy` 1.5.29 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `8053c9b2416438683ec34bee88a0d757af8cee98e4c2efab38b26f1c61c910db` |
| `ag.hydrogen` | `agy` 1.5.29 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `fbe7a18983249c4846ad6b823004b99eb7abd27b7b20a480bb4043d51ded9c87` |
| `ag.neon` | `agy` 1.5.29 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `c854b10d41f51b12128f28c05efffbe2ebbf43bd56b2cabefeb1f84a6dd27e85` |
| `ag.opus` | `agy` 1.5.29 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `f130dc188b27e633c211a83a53bdbf51bc74ac20ef6c81f17c51cac759104069` |
| `ag.sonnet` | `agy` 1.5.29 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `fb663186c7c4f67c806412995c5922a3df70f32c596a472256df9a4660d77063` |
| `ag.standard` | `agy` 1.5.29 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `fcf2a523a6dbf9ca447d5735d755323de3aabebc92805e6b1aef35a74a9d089f` |
| `cc.deepthink` | `claude` 2.1.346 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `11975086cffd939ecb82e10276fae51fe8cbd63893bb61419530945e3fba8b2a` |
| `cc.effort` | `claude` 2.1.346 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `66267a8027ede22b1b2c5402010a216f6713405219c5855539ce7c998ca1352a` |
| `cc.fable` | `claude` 2.1.346 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `7394805da7bbcd6f7d115ccbd125f72a955c0951f47267bfabde62ec57598fb8` |
| `cc.standard` | `claude` 2.1.346 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `ad8117f46c55dac5e3a50f7b8ef82b911092e4e4377c448d498ed720bf824d01` |
| `cx.astra` | `codex` 0.177.3 | `gpt-6.3-astra` / `medium` | `gpt-6.3-astra` / `medium` | PONG | `6f73e3582c6f07570e1167f296c2ae53735266c5ae4bec217c76a7c6d46201c5` |
| `cx.deepthink` | `codex` 0.177.3 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `37169c16d3b826af77b1949c4391d11cd2ab1a02336aed5dc2ad2e7668d96767` |
| `cx.effort` | `codex` 0.177.3 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `35afbdc7b4cdfa6b31d600a7c91bfebd4ca2f120e67fc353c50427f14312269f` |
| `cx.standard` | `codex` 0.177.3 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `8487ecca5620a3f2895bf85d0ab649084a3868420bbfe5196d6d5c99eb545ebc` |
