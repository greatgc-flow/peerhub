# Model profile check, 2026-12-22

`claude` 2.1.354 on the host passed `python -m tools.event_shape_probe --yes --peer cc`. Its CLI surface differs from
2.1.353 in the version only. Two model ids are new to PeerHub and answered `PONG`: `claude-opus-5-6` and
`claude-sonnet-5-6`. `claude-haiku-5-6` returned 404. Codex 0.179.0 and agy 1.6.1 are unchanged.

The bindings changed after the [2026-12-22 matrix](../benchmarks/profile-matrix-2026-12-22.md), which holds the
measurements, the published rates and the reasons. Changed or re-pinned profiles were pinged with `tools.model_ping`
from a clean configuration. Claude Code does not expose observed effort; an agy slug carries it.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.standard` | `agy` 1.6.1 | `gemini-helium-low` | `gemini-helium-low` | PONG | `c0696a53b905dc900cad7eb0606b07c6aabb689bd5f4d3b12c91267549be9d10` |
| `cc.deepthink` | `claude` 2.1.354 | `claude-sonnet-5-6` / `high` | `claude-sonnet-5-6` | PONG | `21130f8f4485340361f77d9bdfb233eb4e40dec74def861915e9cba7188b6fba` |
| `cc.effort` | `claude` 2.1.354 | `claude-sonnet-5-6` / `medium` | `claude-sonnet-5-6` | PONG | `7cb50fd0f4e3c653214f099f96ba6217e439bf4c93b48ea3b98f8ce1d90c3cc8` |
| `cc.fable` | `claude` 2.1.354 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `1747610a706c0396cacd179e6fda60c831aeccd1be3c2269daaed1bc6b3b0530` |
| `cc.standard` | `claude` 2.1.354 | `claude-haiku-5-5` / `medium` | `claude-haiku-5-5` | PONG | `0e735ae671a4ba5ec0fb547c3b76b2cdb85cb650b35b3ef03bd2026d1759f45d` |
| `cx.standard` | `codex` 0.179.0 | `gpt-6-luna` / `medium` | `gpt-6-luna` / `medium` | PONG | `3c72be9498192fec3aa70a7aa215ebdcff00a12aa698ff9d62ac44467a6911e1` |
