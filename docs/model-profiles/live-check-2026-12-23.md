# Model profile check, 2026-12-23

`claude` 2.1.357 (from 2.1.354) and `codex` 0.180.0 (from 0.179.0) are on the host. Both passed
`python -m tools.event_shape_probe --yes` for their family, and their CLI surface baselines were updated in #1345.
agy 1.6.3 (from 1.6.1) replaced itself on the host at 18:43 KST ([self-update](../adapters/ag.md#self-update)) and then
went through the manual gate; see [agy 1.6.3](#agy-163).

One writable `cx.standard` ask on Codex 0.180.0 (Windows, `elevated` sandbox, a new small repository) edited a file, ran
pytest with `tmp_path` and read `git status`. A write outside the folder was refused.

All packaged `cc` and `cx` profiles were pinged with `tools.model_ping` from an empty workspace and a clean configuration
(09:57:02Z to 09:57:16Z, start times). Each returned exact `PONG` from the requested model. Claude Code does not expose observed effort.

The six packaged `ag` profiles were pinged with `tools.model_ping` on agy 1.6.3 (10:09:52Z to 10:10:30Z, start times), each with exact
`PONG` from the requested model.

Packaged defaults `2026-12-23.1` advance the three observed versions. No model, effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `ag.deepthink` | `agy` 1.6.3 | `gemini-4-neon-medium` | `gemini-4-neon-medium` | PONG | `735478dfd9b50125d3268a74ac1de754b5c61156d695e135470c4eda49fb495d` |
| `ag.effort` | `agy` 1.6.3 | `gemini-helium-medium` | `gemini-helium-medium` | PONG | `ca25f2b80df890abe27fa5e9b16d3180a58c5e0b7313588cb24155fc4b6e974d` |
| `ag.neon` | `agy` 1.6.3 | `gemini-4-neon-high` | `gemini-4-neon-high` | PONG | `fa2fe1e2ac9229e6fbc0eb02f540779cc878e0da47fa6d8c44518cd31fa7c1be` |
| `ag.opus` | `agy` 1.6.3 | `claude-opus-5-5-medium` | `claude-opus-5-5-medium` | PONG | `b7fbc98c983c4aa31932a448de6d0257c81e35766d936dfcada722f4e357a1b1` |
| `ag.sonnet` | `agy` 1.6.3 | `claude-sonnet-5-5-medium` | `claude-sonnet-5-5-medium` | PONG | `0b6ee5af3c848dd09dedb5036591a8137cc21163db71929ce8afa2944f47eb63` |
| `ag.standard` | `agy` 1.6.3 | `gemini-helium-low` | `gemini-helium-low` | PONG | `67cf10dfc65dedf2699d348acaa994ec02bff96e8157610e0882d61ea2b151e7` |
| `cc.deepthink` | `claude` 2.1.357 | `claude-sonnet-5-6` / `high` | `claude-sonnet-5-6` | PONG | `a2c45747930d0ceb377ca7abb15c623edc009f9acb063cf5e17c3afcf54ad4d8` |
| `cc.effort` | `claude` 2.1.357 | `claude-sonnet-5-6` / `medium` | `claude-sonnet-5-6` | PONG | `8571376b4959eac7f37876adb033e541687dba9cc0b6385bd5610e325137f915` |
| `cc.fable` | `claude` 2.1.357 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `701bda3c3f68467b078424fb3e6734de5bdbdfd859473e404973289d811f407e` |
| `cc.standard` | `claude` 2.1.357 | `claude-haiku-5-5` / `medium` | `claude-haiku-5-5` | PONG | `da535e294e1577aa58fa990f1246b3e3acdb9a4afa402dd51b17198d56a74647` |
| `cx.astra` | `codex` 0.180.0 | `gpt-6.3-astra` / `medium` | `gpt-6.3-astra` / `medium` | PONG | `02b42b767cd3a39dfca453d2169f54650274db4606a146413ac2b0fc8dcc641b` |
| `cx.deepthink` | `codex` 0.180.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `29eb871f9278ba00b428e94584d84a7187fbfa4f52ee0547ed106061d67ce4f4` |
| `cx.effort` | `codex` 0.180.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `df6c34a749f4a4b296777af58873dc5c9ded43c1dd1da57ed04c640477f73868` |
| `cx.standard` | `codex` 0.180.0 | `gpt-6-luna` / `medium` | `gpt-6-luna` / `medium` | PONG | `daae02ed01bd080e247da2111c5bf55cee9e4a72ff3be1bf526990e2ea9e7760` |

## agy 1.6.3

- `python -m tools.cli_option_probe --live --only ag.read_only_tools` passed with the unchanged probe (policy 12), then
  `python -m tools.event_shape_probe --yes --peer ag` passed. An event-shape run before it was refused because it used an
  empty configuration folder without the saved PASS.
- `python -m tools.cli_surface check` reported that `plugin link` is gone, that `plugin uninstall --help` now exits 1
  and that the plugin help text changed. No flag PeerHub passes changed. The model catalog was not read again, so each ag `source` still names the 1.6.1 catalog.
- The bypass check's database layout is the 1.6.1 one: the same schema in 24 conversation databases from before and after
  the update, `run_command` calls in `steps.metadata`, finished status 3. With 1.6.3 measured, five sandboxed asks gave
  `verified` with equal stream and database counts (fresh 1, resumed 1, none 0, denied 1, writable 2).
- A `BypassSandbox` run was reported and withheld on a fresh and on a resumed read-only turn. A writable ask kept its reply
  and reported it.
- `tests/communication/live/test_ag_bypass_live.py` ran four times: two passes and two failures. In both failures agy's
  record shows the command without the requested bypass (the argument was missing once and `false` once), so the record
  held nothing to detect.
- Writable turns that used `invoke_subagent` or `swarm` were `unverified` with the tool named. In the `invoke_subagent` turn
  the subagent ran a command, and both the asking conversation's database and its stream held no `run_command`. A
  `BypassSandbox` run inside a subagent was reported with the subagent's conversation.
- The stream's `init` event lists 60 tools, the same for writable and read-only asks. Every name is also in the 1.6.1
  binary, and `swarm` is still missing from the list. Asked for its tools, a writable model named `invoke_subagent`,
  `manage_subagents`, `run_workflow`, `send_message` and `swarm`, all on PeerHub's list of delegating tools, and a
  read-only model named none of them. So the withholding of a read-only turn that
  delegates was not run live on 1.6.3.
- The model listed `read_file`, `run_command` and `manage_task` for a read-only ask. In all four read-only `--web` asks
  on agy 1.6.3 it listed `search_web` and omitted `read_url_content`, which PeerHub then named in the agent file. The page
  reader observation rested on the model's own answers. [#1347](https://github.com/greatgc-flow/peerhub/issues/1347)
  Cause, measured 2026-12-24: agy 1.6.1 and 1.6.3 logged that `read_url_content` "is deprecated and has no effect".
- Two read-only asks received PeerHub's Git guidance (#997) and ran one plain `git log`, without `git -C`. In a folder above
  a repository Git answered `not a git repository`, and PeerHub had printed the nested-repository warning before launch.
