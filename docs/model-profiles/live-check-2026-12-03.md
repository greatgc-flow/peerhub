# CLI model check, 2026-12-03

Live `tools.model_ping` probes (schema 1) ran on 2026-12-03 UTC for eight packaged profiles. All eight returned `PONG` (`pass`).

- `ag.opus` and `ag.sonnet` passed on `agy` 1.5.22 after the 3P pool reset (previously `PONG pending` on 2026-12-02).
- `ag.hydrogen` and `ag.neon` passed on `agy` 1.5.22 (last measured on `agy` 1.5.21).
- `cc.deepthink`, `cc.standard`, `cc.effort`, and `cc.fable` all passed on `claude` 2.1.335 (advancing the packaged `cc` expectation from `2.1.334` to `2.1.335`). Claude Code reports the answering model and leaves `observed.effort` `null`.

## Packaged binding evidence

Promoted into `peerhub/config_data/model-defaults.toml` (`defaults_revision` `2026-12-03.1`) and [probe-evidence.json](probe-evidence.json).

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.opus` | `agy` 1.5.22 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `eab2ce88e854905214860d9d4df8890758070eaa3d48a16e6ca3354f25457a6a` |
| `ag.sonnet` | `agy` 1.5.22 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `e84fc255cd9b9b02494280d924ba4cd64f1d6930e223994f0cbd9359e79c5b73` |
| `ag.hydrogen` | `agy` 1.5.22 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `75f77434428df08828beba1f74070c9ca8dde6211945a91fe427b2e19e9618bb` |
| `ag.neon` | `agy` 1.5.22 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `c0bb87882a74ed0ba9cc020cfd5200fc3244bd65732db1199432651fcc8f6249` |
| `cc.deepthink` | `claude` 2.1.335 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` (effort `null`) | PONG | `c84cefcbd126ff53013e0ce19e07995378c3593ef1d53011de1f0d612e2bd5f1` |
| `cc.standard` | `claude` 2.1.335 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` (effort `null`) | PONG | `e3d3f08a3986a9f0a15701163cc8a219a56dabf17cc3d000ba37ef62a8431c53` |
| `cc.effort` | `claude` 2.1.335 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` (effort `null`) | PONG | `c7219db1526f2ecd0dfce5cc5697069384c2e8cd7bb2318d016fa590d29d1e6e` |
| `cc.fable` | `claude` 2.1.335 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` (effort `null`) | PONG | `443fd9b527688a3e579eb60b9fbb217582a74521e8b97cf0a65102c74da5d5d2` |
