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

## agy 1.6.0

agy 1.6.0 (official `agy_cli_windows_x64.zip`, SHA-256 matching the release digest) was checked for #1199 side by
side with the host agy, from its own directory with an isolated `USERPROFILE`/`HOME`, `PEERHUB_CONFIG_HOME` and
`AGY_CLI_DISABLE_AUTO_UPDATE=1`. The host agy stayed on 1.5.32.

- `python -m tools.event_shape_probe --yes --peer ag` passed on 1.6.0 with this change's adapter code.
- `python -m tools.cli_surface check` reported the new `server` commands, `agentview`, the remote-control pair and
  `--server`/`--no-server`. USED-BY impacts: only the `--help`/`-h` tokens. No flag PeerHub passes was removed or
  changed. A headless `-p` ask never attached to a running `agy server`, whatever `sharedServer` said, so PeerHub
  passes no new flag.
- `--mode plan` still wins over a saved `agentMode` of `auto` (the log shows `applying agent mode plan`).
- agy 1.6.0 names the command refusal's rule `unsandboxed` and its configured command deny `unsandboxed(...)`; both
  are now read. With that, the `ag.read_only_tools` probe passes on 1.6.0. Some runs fail closed instead: agy cancels
  the headless invocation about 3 s after a review-required command or write (`CancelCascadeInvocation requested` in
  its log), and the stream reports that step as `DONE` with no error. agy 1.5.32 does the same. The probe keeps
  rejecting this and a rerun is needed.
- The bypass check's database layout was measured on 1.6.0 (new `step_payload` and `step_format` columns,
  `run_command` calls still in `steps.metadata`; stream and database counts agreed on fresh, resumed and denied
  conversations), and the live `BypassSandbox` test detected and withheld a bypass on 1.6.0. A subagent's calls are
  recorded in its own conversation, which the check does not read (#1206; the same on 1.5.32).
- The seven agy profiles were pinged with `tools.model_ping` (12:48:46Z to 12:49:58Z) and each returned exact `PONG`
  from the requested model.

Packaged defaults `2026-12-18.3` advance the observed agy version to 1.6.0. No model, effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.6.0 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `fb7cf219b9250093bae97b05797d4f062b85142a297299f164412403d3b20187` |
| `ag.effort` | `agy` 1.6.0 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `761a9c0065988789acd0d0e27aef003b62ba1ba7ef24fd6fcc3a80e903cd0459` |
| `ag.hydrogen` | `agy` 1.6.0 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `85a991584d08f245b4778ad17cbbe0169f6250e246a9d42113f396e6ab0086e0` |
| `ag.neon` | `agy` 1.6.0 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `f7f7efb6506c1ebbbae84ce4915219a059388414b46d24b16fe6581ec928fccf` |
| `ag.opus` | `agy` 1.6.0 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `ab3c35b3774cfc1c51a84070c646571c6aa298d8400435d05ef14b82fc47c894` |
| `ag.sonnet` | `agy` 1.6.0 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `218be43a0458009171bff85410b456abf4a32d49a2f7f21456723e55ab6ec8e3` |
| `ag.standard` | `agy` 1.6.0 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `e4442e8d8cda07d09e7090370c9baa85e6cf8742478be70a7e223037de276c75` |
