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
