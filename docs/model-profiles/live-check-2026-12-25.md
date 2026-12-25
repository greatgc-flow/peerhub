# Model profile check, 2026-12-25

`claude` 2.1.358 (from 2.1.357) and `agy` 1.6.4 (from 1.6.3) were installed on the host on purpose. `codex` stays at
0.180.0. Both changed families passed `python -m tools.event_shape_probe --yes`, and their CLI surface baselines changed
in the version line only.

The four packaged `cc` and six packaged `ag` profiles were pinged with `tools.model_ping` from an empty workspace and a
clean configuration (start times: ag 08:38:51Z to 08:39:25Z, cc 08:39:32Z to 08:39:38Z). Each returned exact `PONG` from the requested
model. Claude Code does not expose observed effort.

Packaged defaults `2026-12-25.1` advance two observed versions. No model, effort or pool changed.

## agy 1.6.4

- `python -m tools.cli_option_probe --live --only ag.read_only_tools` ran once and passed; no turn was repeated. A
  read-only `ag.sonnet` ask then delivered.
- 21 conversation databases written by 1.6.4 have the same schema as 30 earlier ones.
- `tests/communication/live/test_ag_bypass_live.py` ran once, with 1.6.4 in the measured set, and passed: a
  `BypassSandbox` run on a fresh read-only turn was reported and withheld. The `ag.sonnet` ask above ran before that
  change and reported the bypass check `unverified`.
- One writable ask used `invoke_subagent` and was `unverified` with the tool named. The subagent called
  `git --version`; the call was recorded in its own conversation and refused by the grant, so it did not run.
- The stream's `init` event lists 60 tools, the same names as in a run recorded before the update.
- Not run again on 1.6.4: a bypass on a resumed or writable turn, a `BypassSandbox` run inside a subagent, a `swarm`
  turn, and the comparison of stream and database command counts over several asks.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.6.4 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `8f908c09f2f82c2567190624dfb2c0c8c63fd706ea80803c8891a8c491323e11` |
| `ag.effort` | `agy` 1.6.4 | `gemini-helium-medium` | `gemini-helium-medium` | PONG | `b3be20296526518b3b2cce5e1fb0a5da332f304551fbad4a04b8dd351e42ca11` |
| `ag.neon` | `agy` 1.6.4 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `7fcc405c8f2be9858447ce6ad2db111332c8c99a2eed118fc4b65a108774c2b6` |
| `ag.opus` | `agy` 1.6.4 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `462740de1906c7266559a5b6c6a9782cbe46f2b15810482194e1b690cbda59d7` |
| `ag.sonnet` | `agy` 1.6.4 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `0f12fd9224325da4a288b0ad5c771606c57f3a422dbccc586819b6159c4bf494` |
| `ag.standard` | `agy` 1.6.4 | `gemini-helium-low` | `gemini-helium-low` | PONG | `6854ff9100bcbe370029dcf62730fa20c6bfa589624d58f88c06856215f6d76d` |
| `cc.deepthink` | `claude` 2.1.358 | `claude-sonnet-5-6` / `high` | `claude-sonnet-5-6` | PONG | `473581a07a291d5725f0e4890f0b3f6d3493487901b0c99ef970c5d773f010a7` |
| `cc.effort` | `claude` 2.1.358 | `claude-sonnet-5-6` / `medium` | `claude-sonnet-5-6` | PONG | `6923a48e704e9639bf729c67580b22b37b227848859013742568cfd8a0ad1440` |
| `cc.fable` | `claude` 2.1.358 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `0d5d4e35a9dd91a1dc52dba687485db300169f1b60a9fa331f33ade62dea131e` |
| `cc.standard` | `claude` 2.1.358 | `claude-haiku-5-5` / `medium` | `claude-haiku-5-5` | PONG | `cbde80184f5a7042d8eeb04e12a0a26455629b368140b8886d7bed16cbd2d875` |
