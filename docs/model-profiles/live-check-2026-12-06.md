# CLI model check, 2026-12-06

Live `tools.model_ping` probes (schema 1) ran on 2026-12-06 UTC for fifteen packaged profiles after the owner-confirmed CLI upgrades (`claude` 2.1.335 to 2.1.337, `codex` 0.173.0 to 0.174.0, `agy` 1.5.22 to 1.5.25). No model id or effort changed; this is a version-only re-verification. Thirteen returned `PONG` (`pass`).

- `cc.deepthink`, `cc.effort`, `cc.fable` and `cc.standard` passed on `claude` 2.1.337. Claude Code reports the answering model and leaves `observed.effort` `null`.
- `cx.astra`, `cx.deepthink`, `cx.effort` and `cx.standard` passed on `codex` 0.174.0 with the requested effort observed.
- `ag.deepthink`, `ag.effort`, `ag.hydrogen`, `ag.neon` and `ag.standard` passed on `agy` 1.5.25.
- `ag.opus` and `ag.sonnet` showed the requested model selection on `agy` 1.5.25 but the 3P pool was out (`pending-quota`), so PONG is pending. Their last PONG was on 2026-12-03 (`agy` 1.5.22); the bindings are unchanged and stay active.

## Packaged binding evidence

Promoted into `peerhub/config_data/model-defaults.toml` (`defaults_revision` `2026-12-06.1`) and [probe-evidence.json](probe-evidence.json).

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cc.deepthink` | `claude` 2.1.337 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` (effort `null`) | PONG | `37e8511dda97d26496272c138a399abfaf4b2590f101460a5f22c99df3bf9ec4` |
| `cc.effort` | `claude` 2.1.337 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` (effort `null`) | PONG | `d18b560e06d009fc30f824cb5dbbd68d555d0b42ab075b9da43653c8002a12c2` |
| `cc.fable` | `claude` 2.1.337 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` (effort `null`) | PONG | `296feff0b3725625445f76792b66eb423f17df389612ca13728ed0835c5b28c8` |
| `cc.standard` | `claude` 2.1.337 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` (effort `null`) | PONG | `656365b62e6521a3472a76971b4d386a58f59bc611db3c84d8c9addadafcb92b` |
| `cx.astra` | `codex` 0.174.0 | `gpt-6.2-astra` / `medium` | `gpt-6.2-astra` / `medium` | PONG | `d021b9340cb573972e3cd927f5228feee20fe98b918c0407d6a2139b08f8e229` |
| `cx.deepthink` | `codex` 0.174.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `86d0a13886f0c2818941bb7638e6a1cd0e86fc78a06085aa5e46afde66721c33` |
| `cx.effort` | `codex` 0.174.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `dd73ab34b919d2fa8239a94af12b2b566c3beb5a6a7b8e290c2cc3b57380bcb7` |
| `cx.standard` | `codex` 0.174.0 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `2cd7378eaa9c82f6086e5865357600cae5d89d295262c63c95fba4ed646fbe12` |
| `ag.deepthink` | `agy` 1.5.25 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `cd3921e847f9b102847b870aa42704dca60566bb9cdc6bd4dd4ef5cee9f98034` |
| `ag.effort` | `agy` 1.5.25 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `ab2c34c1464e25ba49b4b35d30c111c1b5683494986e01412c880c8d5d9e14cf` |
| `ag.hydrogen` | `agy` 1.5.25 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `3e2954cef5308ed7ee467133f06ec7b99f557fe4efc7a38478097cff815cbf94` |
| `ag.neon` | `agy` 1.5.25 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `a9deeceee6dbff21bb0f39280c0044e020526a80bf27c368c64ca4d78f712f24` |
| `ag.opus` | `agy` 1.5.25 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG pending (quota) | `4d9dcde2e2c6b762b045c5eeffb018c1dfdc7cea0fc7b77d02cd616f4f424e6c` |
| `ag.sonnet` | `agy` 1.5.25 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG pending (quota) | `aa517e3d637c8a54002c2ab23796c1b30c07bb7d509403903e5ef6fba32bad71` |
| `ag.standard` | `agy` 1.5.25 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `3757e50a0e7db39daa17f7c39ca37c04365c42a53a0955696284a404e17439c9` |
