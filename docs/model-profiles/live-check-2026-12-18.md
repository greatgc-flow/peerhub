# Model profile check, 2026-12-18

`claude` 2.1.352 was on the host while PeerHub recorded 2.1.351 (#1183). It went through the manual provider CLI gate
([upgrading provider CLIs](../adapters/peer-cli-reference.md#upgrading-provider-clis)), starting at the probe because
the CLI was already installed.

- `python -m tools.event_shape_probe --yes --peer cc` passed:
  `cc 2.1.352 (tested 2.1.351; executable ...\claude-code\bin\claude.exe): PASS`.
- `python -m tools.cli_surface capture` changed only the version line of the cc baseline; USED-BY impacts: none.
- The four Claude Code profiles were pinged with `tools.model_ping` from a clean workspace (07:36:24Z to 07:36:33Z)
  and each returned exact `PONG` from the requested model. Claude Code does not expose observed effort.

Packaged defaults `2026-12-18.1` advance the observed claude version to 2.1.352. No model, effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cc.deepthink` | `claude` 2.1.352 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `624bf737d2d6a645fe923d9592679462e66cb7a128a2ca987cb17167f32f235f` |
| `cc.effort` | `claude` 2.1.352 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `bee142ae421f4878e7f57cc6292aea29bb67ebc015ffe27b7ce0090060b20e9b` |
| `cc.fable` | `claude` 2.1.352 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `301734025db55aa9251b215518954d0876f5b274872fe12a418174da53d5de5e` |
| `cc.standard` | `claude` 2.1.352 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `68e1eafc82dbb6da729df3a472cbe9253d7a6547f7993133b3ec862c636dc3ec` |

## Codex 0.179.0

`codex` 0.179.0 was installed on the host for #1199 (from 0.178.0, npm global) and went through the same gate.

- `python -m tools.event_shape_probe --yes --peer cx` passed:
  `cx 0.179.0 (tested 0.178.0; executable ...\@openai\codex\bin\codex.js): PASS`.
- `python -m tools.cli_surface check` reported new `--subagents`/`--no-subagents` flags on `exec` and `e`, a new
  `app-server --log-dir` flag and help text changes in `exec review`, `e review` and `update`. USED-BY impacts: none.
  No flag PeerHub passes was removed or changed. PeerHub does not pass the new subagent flags.
- The four Codex profiles were pinged with `tools.model_ping` from a clean workspace (12:09:32Z to 12:10:02Z) and
  each returned exact `PONG` with the requested model and effort observed.

Packaged defaults `2026-12-18.2` advance the observed Codex version to 0.179.0. No model, effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cx.astra` | `codex` 0.179.0 | `gpt-6.3-astra` / `medium` | `gpt-6.3-astra` / `medium` | PONG | `3ec4b30b9e155300f52822a3f323ab285045265e276bae02f47811d7817828f1` |
| `cx.deepthink` | `codex` 0.179.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `21ac9a10b68608e8c26d95f51d57062053e329dfcdced9c2071132a2b5bf982f` |
| `cx.effort` | `codex` 0.179.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `1e4b29fc4521c885745d9bf073197629d3bb219518934e2cea242abf799e2ba7` |
| `cx.standard` | `codex` 0.179.0 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `6c552c93f5868d609f9f13da477339e10904c495e8e6c6743ade5fce73b5a22c` |
