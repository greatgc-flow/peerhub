# PeerHub

PeerHub stores prompts and replies so AI peers can collaborate across sessions.

## Install

Use Windows with Python 3.14 or 3.15. Run one of these commands.

```powershell
pipx install peerhub
uv tool install peerhub
python -m pip install peerhub
```

Give PeerHub its own environment: `pipx` and `uv tool` do that, and `pip` should
run inside a virtual environment made for PeerHub, so another project's packages
cannot change it.

### What each peer needs

Set up one peer. PeerHub never downloads or runs an installer for a provider. See
`peerhub explain setup` for the offline onboarding checklist.

| Peer | Needs | Official page | Check |
|---|---|---|---|
| `cc` | the `claude` CLI, signed in | https://code.claude.com/docs/en/setup | `claude --version` |
| `cx` | the `codex` CLI, signed in | https://developers.openai.com/codex/cli | `codex --version` |
| `ag` | the `agy` CLI, signed in | https://antigravity.google/docs/cli/install | `agy --version` |
| `ca` | the `ant` CLI, signed in with `ant auth login` | https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart and, for Windows binaries, https://github.com/anthropics/anthropic-cli/releases | `ant --version` |
| `oa` | the environment variable `OPENAI_API_KEY` | a key is made at https://platform.openai.com/api-keys | the variable is set in the environment of the process that runs PeerHub |
| `ga` | the environment variable `GEMINI_API_KEY` | a key is made at https://aistudio.google.com/apikey | the variable is set in the environment of the process that runs PeerHub |

Keep API keys in the launch environment and off command lines and out of files.
[Default login checks](docs/accounts.md#check-the-default-login) and
[peer tool permissions](docs/permissions.md) cover CLI setup.

## First ask

From an empty directory, run `peerhub profile list` and pick a qualified
profile for the peer you set up. Substitute both values below. This ask
creates a separate store and spends provider quota or API credits.

```powershell
peerhub --db .peerhub/core.db ask <peer> "Reply OK" --profile <profile> --stream smoke --request-id smoke-1 --verbose
```

Use [ask](docs/commands.md#ask) for follow-ups and retries.

## Doc map

[Documentation map](docs/index.md) · [Usage and feedback loop](docs/feedback-loop.md)

Run `peerhub guide` for the offline quick reference and `peerhub explain setup`
before delegating.

Run `peerhub temp` to list names used by PeerHub in system temp folders. [Temp command reference](docs/commands.md#temp-folders)
