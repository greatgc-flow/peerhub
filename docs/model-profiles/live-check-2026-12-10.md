# Codex model check, 2026-12-10 KST

The lead ran live `tools.model_ping` probes (schema 1) on 2026-12-09 UTC
(2026-12-10 KST) after upgrading `codex` from 0.174.0 to 0.175.0. All four
packaged cx profiles returned exact `PONG` with the requested model and effort.

## Packaged binding evidence

The packaged defaults revision is `2026-12-10.1`. The
[structured probe evidence](probe-evidence.json) records the executable identity,
probe times, and alias target for `cx.deepthink`.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cx.astra` | `codex` 0.175.0 | `gpt-6.2-astra` / `medium` | `gpt-6.2-astra` / `medium` | PONG | `4c07e196b213ef6923839e7cca35c9faa1276e379ccf54a51cb6c2a2b7f57df4` |
| `cx.deepthink` | `codex` 0.175.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `ade1b07c4ea326519c3e3981898ad8e7089fa425c9b29afc57ae1d61bbc3dab0` |
| `cx.effort` | `codex` 0.175.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `48659d5a0fb7757646d232ba65e8f89b82a0b0a7770ce30331ab87f4d3670f4a` |
| `cx.standard` | `codex` 0.175.0 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `150e45311fa28eda5eedff61b34d87c921dae511493cc978934aac62b714f9ef` |

## agy 3P seats, 2026-12-10 UTC

Named `tools.model_ping` probes (schema 1) ran on 2026-12-10 UTC against the
installed `agy` 1.5.27 for the two 3P-pool profiles. Both returned exact `PONG`
from the requested model, clearing the 2026-12-06 `pending-quota` result. The
G-pool ag profiles were not probed, so the packaged `ag` observed version stays
1.5.25 until they are; these rows are recorded in the
[structured probe evidence](probe-evidence.json) but are not yet packaged.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.opus` | `agy` 1.5.27 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `b3783ee0a318a5af01f22f76803b7fbf0ff0b44f2457c6708620a88e90f661bb` |
| `ag.sonnet` | `agy` 1.5.27 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `22bd697967f4629f300851f8b2d4a9672ba9579f12b66d43f6c425e634d4e734` |

## Full refresh, 2026-12-10 UTC

Named `tools.model_ping` probes (schema 1) ran from a clean configuration on
2026-12-10 UTC against `codex` 0.175.0, `agy` 1.5.27 and `claude` 2.1.337. All
15 packaged CLI profiles returned exact `PONG` from the requested model. Codex
also reported the requested effort; agy and Claude Code do not expose observed
effort. The packaged defaults revision is `2026-12-10.2`, and the packaged `ag`
observed version advances to 1.5.27.

The same-day catalogs match the packaged bindings. `codex debug models` lists
`gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-astra`,
`gpt-6-sol`, `gpt-6-luna` and `gpt-5.6-luna`; `gpt-reserve`, `gpt-5.6-sol`,
`gpt-5.6-terra` and `codex-auto-review` are hidden. Every listed model supports
low through max, and all but the Luna models also support ultra. `agy models`
lists the same 20 slugs as on 2026-12-01: Neon and Hydrogen at low, medium, high
and xhigh, Carbon at low, medium and high, three Orchestrators, and Claude Opus 5.5
and Sonnet 5.5 at low, medium and high. Claude Code has no model list; `--help`
still names the `fable`, `opus` and `sonnet` aliases.

The probes did not move any displayed pool reading, so the pool mappings stay
unverified.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.5.27 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `d79c9f8394d76278b55fc27085e52551dee187b3db17c99f058faf669e424425` |
| `ag.effort` | `agy` 1.5.27 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `33a0fa593dd4fd07ef0d3c40eec969c1fa4fda1c8af0e01dd1833e5eb2626e15` |
| `ag.hydrogen` | `agy` 1.5.27 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `e3a513fd0e45f9af617a4f96a72dbad847f7d55ec4127893dd16831ea3be1f23` |
| `ag.neon` | `agy` 1.5.27 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `171e50231868109168b7636720e7d0914800e4b97995ff8fd93634389b3aff1c` |
| `ag.opus` | `agy` 1.5.27 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `6dea6e36b07bded77cb5d0e045f075ec7ca5559236f9e44d36714585782e9c38` |
| `ag.sonnet` | `agy` 1.5.27 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `689576101d82df60a074627b914f39cb30a4dd03edad42f1ddc61b77720e0f96` |
| `ag.standard` | `agy` 1.5.27 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `699d65449c575253a7d6d2a29c8a8f5c2c3e3d50ecf34361d0efd1935d3f87f7` |
| `cc.deepthink` | `claude` 2.1.337 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `7c1295befd093fd8f2fea903f655916b00e62e1f447d25d9d471acfc2cb3416e` |
| `cc.effort` | `claude` 2.1.337 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `422043b93f3124e380bd1612c163a446a5662b14533fadc75f0dbe72cdb4d3e2` |
| `cc.fable` | `claude` 2.1.337 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `14bbf0168f9ee92e984abc809a429b88884b0d490a5b581cb0cb5b8e88295b45` |
| `cc.standard` | `claude` 2.1.337 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `69d7c776216153c1d737bd8957bcac623d12ef6bbe4ef95c0d0318887d83b1a2` |
| `cx.astra` | `codex` 0.175.0 | `gpt-6.2-astra` / `medium` | `gpt-6.2-astra` / `medium` | PONG | `6c8db56433177a435b4f85aef6edc3afa4ab4662cef517884bd2b6b4f1731105` |
| `cx.deepthink` | `codex` 0.175.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `b293a88711c48401cfb84eae32a09f441426fc6d86ca24fb9ca6ce1be42a94e0` |
| `cx.effort` | `codex` 0.175.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `7f40b7160bce4d36598cda18f36f7411b56c7773cc343a927fe15f11a0c0cb43` |
| `cx.standard` | `codex` 0.175.0 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `2f765def8032acc9bf7afab8012c1b71385f2f7d7fd69e13de30560003cab2ca` |
