# Model profile check, 2026-12-23

`claude` 2.1.357 (from 2.1.354) and `codex` 0.180.0 (from 0.179.0) are on the host. Both passed
`python -m tools.event_shape_probe --yes` for their family, and their CLI surface baselines were updated in #1345.
agy replaced itself on the host with 1.6.3 at 18:43 KST ([self-update](../adapters/ag.md#self-update)). It was not probed
or pinged on that version, so the packaged observed version stays 1.6.1 and the ag version drift alert is expected.

One writable `cx.standard` ask on Codex 0.180.0 (Windows, `elevated` sandbox, a new small repository) edited a file, ran
pytest with `tmp_path` and read `git status`. A write outside the folder was refused.

All packaged `cc` and `cx` profiles were pinged with `tools.model_ping` from an empty workspace and a clean configuration
(09:57:02Z to 09:57:16Z, start times). Each returned exact `PONG` from the requested model. Claude Code does not expose observed effort.

Packaged defaults `2026-12-23.1` advance the two observed versions. No model, effort or pool changed.

| Profile | CLI version | Requested | Observed | Outcome | Evidence digest |
| --- | --- | --- | --- | --- | --- |
| `cc.deepthink` | `claude` 2.1.357 | `claude-sonnet-5-6` / `high` | `claude-sonnet-5-6` | PONG | `a2c45747930d0ceb377ca7abb15c623edc009f9acb063cf5e17c3afcf54ad4d8` |
| `cc.effort` | `claude` 2.1.357 | `claude-sonnet-5-6` / `medium` | `claude-sonnet-5-6` | PONG | `8571376b4959eac7f37876adb033e541687dba9cc0b6385bd5610e325137f915` |
| `cc.fable` | `claude` 2.1.357 | `claude-fable-5-2` / `medium` | `claude-fable-5-2` | PONG | `701bda3c3f68467b078424fb3e6734de5bdbdfd859473e404973289d811f407e` |
| `cc.standard` | `claude` 2.1.357 | `claude-haiku-5-5` / `medium` | `claude-haiku-5-5` | PONG | `da535e294e1577aa58fa990f1246b3e3acdb9a4afa402dd51b17198d56a74647` |
| `cx.astra` | `codex` 0.180.0 | `gpt-6.3-astra` / `medium` | `gpt-6.3-astra` / `medium` | PONG | `02b42b767cd3a39dfca453d2169f54650274db4606a146413ac2b0fc8dcc641b` |
| `cx.deepthink` | `codex` 0.180.0 | `gpt-6.2-sol` / `high` | `gpt-6.2-sol` / `high` | PONG | `29eb871f9278ba00b428e94584d84a7187fbfa4f52ee0547ed106061d67ce4f4` |
| `cx.effort` | `codex` 0.180.0 | `gpt-6.2-sol` / `medium` | `gpt-6.2-sol` / `medium` | PONG | `df6c34a749f4a4b296777af58873dc5c9ded43c1dd1da57ed04c640477f73868` |
| `cx.standard` | `codex` 0.180.0 | `gpt-6-luna` / `medium` | `gpt-6-luna` / `medium` | PONG | `daae02ed01bd080e247da2111c5bf55cee9e4a72ff3be1bf526990e2ea9e7760` |
