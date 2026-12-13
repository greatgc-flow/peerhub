# Model profile check, 2026-12-13

Named `tools.model_ping` probes (schema 1) ran once per profile from a clean
configuration on 2026-12-13 UTC after the CLIs moved to `codex` 0.177.4 and
`agy` 1.5.30; `claude` stayed at 2.1.346. All 15 packaged CLI profiles
returned exact `PONG` from the requested model. Codex also reported the
requested effort; agy and Claude Code do not expose observed effort.

## Packaged binding evidence

The packaged defaults revision is `2026-12-13.1`, and the packaged observed
versions advance to agy 1.5.30 and Codex 0.177.4. No model or effort changed:
`profile check` found no model missing from the installed lists and no
unsupported effort, and reported only `version_drift` for agy and Codex plus
no current measurement for `cc.standard` before the new probe. The
[structured probe evidence](probe-evidence.json) records the executable
identity, probe times, and alias target for `cx.deepthink`.

`tools.cli_surface check` found no change against the committed snapshots,
which already record agy 1.5.30 and Codex 0.177.4. The probes did not verify
any pool mapping, so the mappings stay unverified. The `ca`, `oa` and `ga` API
profiles have no ping handler and stay `PONG pending`.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.5.30 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `d05280f0cf5c553798d71b3769f02afedefe8bf8230175b9fac5a9dcf540a771` |
| `ag.effort` | `agy` 1.5.30 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `64b3dc979488272fe476caadfbb6bf500dfdf98f0094967b4f7c090a2aaaf55b` |
| `ag.hydrogen` | `agy` 1.5.30 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `694378b33567313f27dea51beed529edcf67599e6d630951d3e148b8b626c4b2` |
| `ag.neon` | `agy` 1.5.30 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `3053aca675518683e5c9ec222360261098302310be7f1a43fb639e4a1f829a91` |
| `ag.opus` | `agy` 1.5.30 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `0d8a78947aa0ee45c8d37e8a00293787a71d56f893ba7eefe8e6f3df7bcb3e65` |
| `ag.sonnet` | `agy` 1.5.30 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `ace0ecc7b6922e9f97bfbf85fdc9d319107acf7b9ed280f283f3acd7344db7de` |
| `ag.standard` | `agy` 1.5.30 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `22d2a2f085c3388508effeb038349e81f121212acd35464939cddb4fe2b4ca30` |
| `cc.deepthink` | `claude` 2.1.346 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `8ebab0f8dd4636938e9f835da450c58c091dfcb2f57da73f9da9614f2733bf60` |
| `cc.effort` | `claude` 2.1.346 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `4712f87d880118384e98ae0398a401614b08443c1532bae9de6d3b0fbb98b87d` |
| `cc.fable` | `claude` 2.1.346 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `043fcf439d3b74a55b1c3e310f8cdaa2cb023c4891bd43e72c6869cb12e69c97` |
| `cc.standard` | `claude` 2.1.346 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `81e16951909753b2f414e8e95f10db7fd95dafd045ffa4894675b31990e7a03e` |
| `cx.astra` | `codex` 0.177.4 | `gpt-6.3-astra` / `medium` | `gpt-6.3-astra` / `medium` | PONG | `734365ab8af6f94dcf6cb626f253a7ea58f379834bc3848ad5b60ffd95eda1e2` |
| `cx.deepthink` | `codex` 0.177.4 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `746a54ca34758f2c51cd6f535b8c3715776e927310e6b9d47a7c8eb96de494f3` |
| `cx.effort` | `codex` 0.177.4 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `3ffe0b8deb840fd6c6491ebb6982db9cfb0ad27ecdcc2a6fd49338e09afd0167` |
| `cx.standard` | `codex` 0.177.4 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `2a07d5fd9283643d70b45487d8f82dcd5fadd383fbc5cf71e39469f79f43e2d9` |
