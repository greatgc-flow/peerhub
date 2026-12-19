# Model profile check, 2026-12-19

`claude` 2.1.353 (npm `@anthropic-ai/claude-code`) was checked side by side with the host `claude` 2.1.352 through the
manual provider CLI gate ([upgrading provider CLIs](../adapters/peer-cli-reference.md#upgrading-provider-clis)). It was
installed into a separate npm prefix and put first on `PATH` for the probes; the host install stayed on 2.1.352.

- `python -m tools.event_shape_probe --yes --peer cc` passed: `cc 2.1.353 (tested 2.1.352): PASS`.
- The cc CLI surface changed in help text only, for the root command, `agents`, `plugin disable` and
  `plugins disable`. No flag or environment variable was added or removed. USED-BY impacts: none.
  - `--strict-mcp-config` now reads "Only use built-in MCP servers and those from --mcp-config". PeerHub passes it
    without `--mcp-config`. A one-line `claude -p --output-format stream-json` ask with PeerHub's flags
    (`--strict-mcp-config --disable-slash-commands --no-chrome --setting-sources project,local`) gave the same init
    event on 2.1.352 and 2.1.353: `mcp_servers` empty, 0 skills, 0 slash commands, the same 27 tools and the same
    7 built-in plugins, and the same input size.
  - `plugin disable --all` now leaves default built-in plugins on. PeerHub does not run it.
- Upstream 2.1.353 changes that touch PeerHub's use: `claude -p` no longer returns an empty result when a reply
  switches to a fallback model partway through, and MCP server skills are generally available (PeerHub loads no MCP
  server). The new `earlier_results` field is in `--output-format json`, which PeerHub does not use.
- The four Claude Code profiles were pinged with `tools.model_ping` from a clean workspace (03:17:49Z to 03:17:59Z)
  and each returned exact `PONG` from the requested model. Claude Code does not expose observed effort.
- The 2.1.353 binary embeds the same Claude model ids as 2.1.352. `claude --help` still names the `fable`, `opus` and
  `sonnet` aliases.

Codex 0.179.0 is unchanged. `codex debug models` (fetched 2026-12-19, client 0.179.0) lists the same models as on
2026-12-12: `gpt-6.3-astra` first, then `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6.1-sol`,
`gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna` and `gpt-5.6-luna`; `gpt-reserve`, `gpt-5.6-sol`, `gpt-5.6-terra` and
`codex-auto-review` are hidden. The 2026-12-18 cx probes stand.

Packaged defaults `2026-12-19.1` advance the observed claude version to 2.1.353. No model, effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cc.deepthink` | `claude` 2.1.353 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `ee991a608903b858ecc211c3c10fce0db00829d0294905f0ca5f66479adb5e4b` |
| `cc.effort` | `claude` 2.1.353 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `b0227899dc3e7623fb12b524a38d389aacef4f8991a5a760a1aeae2028caf510` |
| `cc.fable` | `claude` 2.1.353 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `a12aa343ee49772aa8ee79575eb4ffab5314c1b4d21a50a010b9b7e2ea8921c0` |
| `cc.standard` | `claude` 2.1.353 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `a34a181efd09006b66d3fd264d4a15d7e7cf8948d13ecb5c94bbf3c3ad9e2dc6` |

## agy 1.6.1

The host agy updated itself from 1.6.0 to 1.6.1 on 2026-12-19, and the owner kept it. It went through the manual
provider CLI gate ([upgrading provider CLIs](../adapters/peer-cli-reference.md#upgrading-provider-clis)) on that
executable, with an isolated `PEERHUB_CONFIG_HOME`, so no saved PASS of the host changed.

- `python -m tools.cli_option_probe --live --only ag.read_only_tools` passed on the first run with the unchanged
  probe (policy 11). agy 1.6.1 still names the out-of-grant refusal `unsandboxed`.
- `python -m tools.event_shape_probe --yes --peer ag` passed.
- `python -m tools.cli_surface check` reported only a new `remote-control unpair` subcommand and a changed
  `remote-control` help. USED-BY impacts: only the `--help`/`-h` tokens. No flag PeerHub passes changed.
  `agy --sandbox --version` still prints the version; only `-p --version` now exits 2, which PeerHub never sends.
- `read_file` no longer prefixes lines with `<line>:` in the text it gives the model. The stream-json step still
  reports only the size (`3 lines, 29 bytes`), and PeerHub reads no `read_file` output text, so nothing changes.
- The bypass check's database layout is the 1.6.0 one (`step_payload` and `step_format`, `run_command` calls in
  `steps.metadata`, finished status 3). With 1.6.1 measured, seven sandboxed asks gave `verified` with the stream and
  database counts equal (fresh 1, resumed 2, none 0, denied 1, writable 2), and a `BypassSandbox` run was reported
  and withheld on a fresh and on a resumed turn. `tests/communication/live/test_ag_bypass_live.py` passed. An
  `invoke_subagent` turn was `unverified` with `subagents` named and withheld (#1206). The model is also offered
  `swarm`, whose `add` action spawns workers in their own conversations. It is missing from the stream's `init` tool
  list and was not in PeerHub's delegating tools before (its text is in the 1.5.32 and 1.6.0 binaries too), so a `swarm` turn
  read no delegation. It now counts as one: a live `swarm` turn was `unverified` with `subagents` `["swarm"]` and was
  withheld.
- `agy models` on 1.6.1 still lists every packaged ag model, so each ag `source` now names that catalog
  (`cli:agy.exe models@1.6.1 2026-12-19`).
- The eight agy profiles were pinged with `tools.model_ping` (03:32:17Z to 03:33:31Z) and each returned exact
  `PONG` from the requested model.

Packaged defaults `2026-12-19.2` advance the observed agy version to 1.6.1 and add `ag.helium`. No other model,
effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.6.1 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `246f8ef08e5b83c4c2583a85c50645ed00d6705aca62eb69ce1f6cb897e4e225` |
| `ag.effort` | `agy` 1.6.1 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `1d9baa7295b1b812c75d53e871ed341d287794c5fc0987f0c5bbe2241ed8f295` |
| `ag.helium` | `agy` 1.6.1 | `gemini-helium-medium` | `gemini-helium-medium` | PONG | `3b4af7d07f097fef843e8d8a67ab4bd7911287615e855e46ee305eadda6d06fc` |
| `ag.hydrogen` | `agy` 1.6.1 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `a96d2e833c7ab1f6b612b2910b64d441808276217951833e394616e01409c929` |
| `ag.neon` | `agy` 1.6.1 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `0343afb5beae6de7ca18568b5f10a94eb05c5abe2f90accb32e5b34a2bfd5dda` |
| `ag.opus` | `agy` 1.6.1 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `fea16b5cff21ea1ca8200b94ce0b177e2a014025af784e79ed83144cd5110081` |
| `ag.sonnet` | `agy` 1.6.1 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `ef25df8d9d008b43a0cc5978b6bd69538bdb9baef33d17f902d4622ef661a93e` |
| `ag.standard` | `agy` 1.6.1 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `3416d50d52fa7d2f143be0e7f63a12b7b6d94b6163a79f07f76217d14631172b` |

## Gemini Helium

agy 1.6.1 lists `gemini-helium-low`, `-medium`, `-high` and `-xhigh` (`Gemini Helium (…)`). The slug has no `4`:
`gemini-4-helium-low` is rejected before the turn as not a known model.

- Each of the four slugs returned exact `PONG` from the requested model (`tools.model_ping --peer ag --model`).
- Effort works as for Hydrogen ([ag effort selection](../adapters/ag.md#effort-selection)): `--model gemini-helium
  --effort low` logs `model alias "gemini-helium" resolved to "gemini-helium-low"`, `--effort xhigh` resolves to
  `gemini-helium-xhigh`, the bare `gemini-helium` resolves to `gemini-helium-medium`, and
  `--model gemini-helium-low --effort high` is rejected (`conflicts with --effort=high`, exit 1).
- agy `/usage` shows no separate Helium group. The Gemini five-hour balance fell from 97% to 94% over the ten Helium
  runs below (one small Hydrogen Low ask ran in the same window), so the `G-5H`/`G-7D` mapping is inferred and stays
  `unverified`.

One fresh read-only `peerhub ask` per run, each in its own empty folder, three at a time, agy 1.6.1. Top is the
[regex benchmark](../benchmarks/profiles-top-2026-11-10/README.md) (115 cases), hard the
[interpreter benchmark](../benchmarks/profiles-hard-2026-11-10/README.md) (100 cases) and review the three stage-1
modules of the [effort review benchmark](../benchmarks/effort-review-2026-12-02/README.md) (18 seeded defects). One run
each, so a single bad run moves a score a lot.

| Model | Top | Hard | Review | Time (top / hard / review mean) | Output tokens (top) |
| --- | --- | --- | --- | --- | --- |
| `gemini-helium-low` | - | 98/100 | - | - / 24 s / - | - |
| `gemini-helium-medium` | 115/115 | 98/100 | 18/18, score 100 | 90 s / 34 s / 26 s | 21.6k |
| `gemini-helium-high` | 115/115 | - | 18/18, score 100 | 176 s / - / 58 s | 46.4k |
| `gemini-4-hydrogen-low` | - | 97/100 | - | - / 25 s / - | - |
| `gemini-4-hydrogen-medium` | 18/115 | 100/100 | 18/18 on 2026-12-02 | 117 s / 59 s / - | 28.1k |
| `gemini-4-hydrogen-high` | 115/115 | - | 18/18 on 2026-12-02 | 259 s / - / - | 60.4k |
| `gemini-4-neon-medium` | 115/115 | - | 18/18 on 2026-12-02 | 224 s / - / - | 32.8k |

Hydrogen Medium's top answer raised `UnboundLocalError` on every case, the same failure class as Hydrogen High's
18/115 on 2026-11-13. Hydrogen High scored 115/115 this time; its card keeps the earlier result until more runs exist.

Packaged change: `ag.helium` pins `gemini-helium-medium`, opt-in and not a top tier. Medium matched High on every
task in half the time and output tokens. No default changed: one run each does not meet the paired-round rule of the
effort review benchmark. A switch of `ag.effort` or `ag.deepthink` to Helium Medium needs at least three paired rounds.

Follow-up: the [paired rounds](../benchmarks/helium-paired-2026-12-19.md) moved `ag.effort` to Helium Medium and
`ag.helium` to Helium High in defaults `2026-12-19.3`. `ag.deepthink` stays Neon Medium.
