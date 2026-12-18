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
