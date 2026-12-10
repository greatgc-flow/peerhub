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
