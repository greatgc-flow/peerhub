# Model profile check, 2026-12-16

Named `tools.model_ping` probes (schema 1) ran once per profile from a clean
configuration on 2026-12-16 UTC (11:56:48Z to 11:58:27Z) after the CLIs moved
to `agy` 1.5.32, `claude` 2.1.348 and `codex` 0.178.0. Thirteen of the 15
packaged CLI profiles returned exact `PONG` from the requested model. Codex
also reported the requested effort; agy and Claude Code do not expose observed
effort. A later `claude` 2.1.351 check is in
[claude 2.1.351 re-check](#claude-21351-re-check-2333z).

- `ag.opus` and `ag.sonnet` showed the requested model selection on `agy` 1.5.32 but the 3P pool was out (`pending-quota`, "Third-party quota reached"; 3P-7D exhausted), so PONG is pending. Their last PONG was on 2026-12-13 (`agy` 1.5.30); the bindings are unchanged and stay active. PONG passed on 2026-12-17 (`agy` 1.5.32) after the 3P pool reset; see the [structured probe evidence](probe-evidence.json).

## Packaged binding evidence

The packaged defaults revision is `2026-12-16.1`, and the packaged observed
versions advance to agy 1.5.32, claude 2.1.348 and Codex 0.178.0. No model or
effort changed; this is a version-only re-verification. The model catalogs
were not re-observed, so each `source` line keeps its earlier catalog
observation. The [structured probe evidence](probe-evidence.json) records the
executable identity, probe times, provider cause for the two pending rows, and
alias target for `cx.deepthink`.

Event-shape probe evidence for the new versions: `claude` 2.1.348 passed
(#1156) and `codex` 0.178.0 passed on 2026-12-16T11:04Z (#1165). The `agy`
1.5.32 event-shape probe runs after the v0.47.2 host upgrade, because
read-only ag asks need a new tool-denial pass on that build. The probes did
not verify any pool mapping. The `ca`, `oa` and `ga` API profiles have no ping
handler and stay `PONG pending`.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.5.32 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `6dd30b22e4a0249c545d073ad931f7f67aa7051ec0544a9eddbc7b0abefc02cb` |
| `ag.effort` | `agy` 1.5.32 | `gemini-4-hydrogen-medium` | `gemini-4-hydrogen-medium` | PONG | `c3c2e67b18c4591b79ff0143ea1806a8a45b58ad0104ce9cd96d648e8d662a37` |
| `ag.hydrogen` | `agy` 1.5.32 | `gemini-4-hydrogen-high` | `gemini-4-hydrogen-high` | PONG | `687cc21d9ca6561a9403754bee597e5df6f6fe6b7f342abed0d042e74a556f0e` |
| `ag.neon` | `agy` 1.5.32 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `63ec78c724315830ba80a65ce9b72db6799c36d4ca258da38582667f979188c5` |
| `ag.opus` | `agy` 1.5.32 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG pending (quota) | `78a3aea79cd068438c67674d2e4ae58055d2eab10fef3637378ec8febe6b57c8` |
| `ag.sonnet` | `agy` 1.5.32 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG pending (quota) | `bb9eee28ea08448ff5487bc38921a97b45f83bcf80ccad4835909359e3776f9c` |
| `ag.standard` | `agy` 1.5.32 | `gemini-4-hydrogen-low` | `gemini-4-hydrogen-low` | PONG | `ce52bb08bf6b4d9b00c4bcbfaca0c3a051a381f8ca745ab26c03187041103418` |
| `cc.deepthink` | `claude` 2.1.348 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `f2bd9cb299e5ada88a35af54dc3e1baaa3aa0abc7942105b3db6bf590e0d7299` |
| `cc.effort` | `claude` 2.1.348 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `00b59f127a22045e4d828315a49ac93a3e6e47225282636e12e58b963a4832ca` |
| `cc.fable` | `claude` 2.1.348 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `2ee7368a78854dcde0becdc47f3e37cf588ea00dc2c6e6f9c46baa1b547a1970` |
| `cc.standard` | `claude` 2.1.348 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `cacba2ec1afe8a6d682bc8c3f75fc4a4dc2655792214a2befe059f21d9edd0d2` |
| `cx.astra` | `codex` 0.178.0 | `gpt-6.3-astra` / `medium` | `gpt-6.3-astra` / `medium` | PONG | `3ad46c9907892d151676bae87f24bb8c6a43ba864cb6d27f783f5ca57a4158c1` |
| `cx.deepthink` | `codex` 0.178.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `dc1e7cc49df83b6437027ee5f28d84ee91353ae92f8acbc21ecfd87ba9fc750b` |
| `cx.effort` | `codex` 0.178.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `85a4cb6fe7867a903586309508bfd5a60659c13d918206676e9209ad7d7e1b4e` |
| `cx.standard` | `codex` 0.178.0 | `gpt-6-luna` / `low` | `gpt-6-luna` / `low` | PONG | `08e516b238ef2455e8424499b7b907310a3155cc618d1f125011b93f813e5d51` |

## claude 2.1.351 re-check (23:33Z)

Claude Code replaced itself on the host with 2.1.351 at 2026-12-16T23:24Z, outside the manual upgrade procedure, which
raised the cc `a6` version drift alert. `python -m tools.event_shape_probe --yes --peer cc` then passed on 2.1.351
(about 23:31Z), and `python -m tools.cli_surface check` showed only a changed `claude mcp --help` hash, a subcommand no
adapter or profile uses. The four Claude Code profiles were pinged again from a clean configuration (23:33:40Z to
23:33:50Z) and each returned exact `PONG` from the requested model. Packaged defaults `2026-12-16.2` advance the
observed claude version to 2.1.351; no model or effort changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cc.deepthink` | `claude` 2.1.351 | `claude-opus-5-5` / `medium` | `claude-opus-5-5` | PONG | `17969f348171717321ab7dc4c3f89e1d5e25536cfcfdc081f7facbd5633c5ef4` |
| `cc.effort` | `claude` 2.1.351 | `claude-sonnet-5-5` / `medium` | `claude-sonnet-5-5` | PONG | `4f090195b749fde951209becd2942ef11584e2f0dfc4a4143cb88d4f1e4fdee1` |
| `cc.fable` | `claude` 2.1.351 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `032aac2ca65f2a42ba46104be8eda1f3219d78d2ab1f39194db05d798194f584` |
| `cc.standard` | `claude` 2.1.351 | `claude-haiku-5-5` / `low` | `claude-haiku-5-5` | PONG | `801134478c859ee187bfb5d77a461f5104a1c286835d7e9f95e8d8f9de856b01` |
