# Codex (`cx`) adapter

This page documents the current production contract. Historical migration notes live under
[`checkpoints/`](../history/adapter-checkpoints/) and are not operational guidance.

## Current contract

- Executable: `codex.cmd` ([observed version](../../peerhub/config_data/model-defaults.toml))
- Transport: process pipe; the UTF-8 prompt is written to standard input (`-`)
- Output: JSON Lines events; completed `agent_message` items form canonical
  text.
- Inline prompt limit: 1,000,000 UTF-8 bytes
- Oversized evidence: rejected before spawn
- Self-update: off on every launch PeerHub makes (ask, probes, catalog and quota reads) by `-c check_for_update_on_startup=false` placed before the subcommand (the exact top-level key appears in the installed Codex 0.173.0 Windows binary's `ConfigToml` field list). The override lives in argv (`CxSpec.launch_args`, R-cli-no-self-update). `peerhub update` checks the installed version and the owner runs the update by hand.
- [Named launch options](cli-options.md#4-owner-decisions-2026-12-03) default to analytics off on asks and probes and workspace network off on writable asks. Vote persistence and bounded reconnects are verification-gated.
- Fresh asks and model pings pass `--disable apps --disable plugins --disable browser_use --disable computer_use --disable image_generation --disable tool_suggest` to `codex exec`. Resumed asks pass the same flags to `codex exec resume`, whose 0.173.0 help also lists repeatable `--disable`. In the 2026-12-02 `codex exec --json` comparison on 0.173.0, the same prompt used 14,714 input tokens with these switches, down from 20,542 (28%), and returned the same reply.

Create invocations are equivalent to:

```text
codex.cmd -c check_for_update_on_startup=false -c analytics.enabled=false exec --skip-git-repo-check -s read-only [-m MODEL] [-c model_reasoning_effort=EFFORT] --disable apps --disable plugins --disable browser_use --disable computer_use --disable image_generation --disable tool_suggest --json -
```

PeerHub resolves model configuration centrally (workspace binding, then global
configuration, then packaged defaults). The adapter only translates a resolved
binding into CLI flags.

Profile models and efforts live in the packaged `model-defaults.toml`; list the effective ones with
`peerhub profile list`. The [refresh recipe](../model-profiles/model-profiles.json) explains how to update them. `python -m tools.model_ping` proves the answering model and effort (session log). Each profile has an evidence card: `peerhub explain cx.<profile>`. See [Compatibility](../commands.md#compatibility) for the deprecated Codex profile alias.

`cx.astra` (`gpt-6.2-astra`, medium) is an opt-in top profile on X-5H/X-7D. The
[November benchmark](../benchmarks/profiles-2026-11-08.md) scored `gpt-6-astra`
45/45 at high and ultra, and `gpt-6.1-sol` 45/45 at xhigh. One [`gpt-6.2-astra` ultra PONG probe](../model-profiles/live-check-2026-12-01.md) timed out.
Plans may omit a window (see lesson `plan-windows`).

`cx.effort` uses `gpt-6.2-sol` at medium. The `cx.deepthink` alias inherits the model and overrides effort to high. Use `--effort xhigh` after a verified miss at high.
The [stage 2 pilot](../benchmarks/effort-review-2026-12-02/README.md#stage-2-pilot) measured the same recall at medium, high and xhigh.

## Verify and troubleshoot

```powershell
peerhub observation refresh
peerhub diag
peerhub monitor
```

`ask --writable` selects `-s workspace-write`; fresh sessions otherwise use
`-s read-only`. Compatible continuing asks use `exec resume SESSION_ID` with
`-c sandbox_mode="workspace-write"` (or `"read-only"` when not writable) because
resume does not accept `-s`. Changing writable mode starts a fresh generation.
Codex is the only adapter providing an OS/filesystem sandbox-enforced read-only boundary.
Environment restrictions still apply.
Authentication, quotas, network access, and model availability also remain
vendor-owned.

A nonzero exit with the provider's cybersecurity content-filter refusal and
complete stdout showing only thread setup or no events settles as `not_executed`
with reason `content_filter`. The batch cause names the provider's filter. A turn
or item event, or incomplete stdout, keeps the result `uncertain`.

## Windows sandbox workflow

In restricted unelevated Windows environments, `ask cx --writable` can block
writes to `.git` (including branch creation and commits), venv creation, and
pip installs. Observed restrictions also include a refused sandbox proxy, unavailable GitHub credentials and about 30 seconds per shell command. Use a writable session for edits and a supervised background job for long tasks. Tests that use `tmp_path` cannot run in this sandbox: pytest
creates every temporary directory, also the one named by `--basetemp`, with an
owner-only ACL that the restricted token cannot enter (measured 2026-11-14 on
Python 3.15). cx runs the other targeted tests and reports `tmp_path` tests as
NOT RUN; the moderator runs those tests outside the restricted session. Never
add shims or temporary folders to the repository. For writable canaries use
an ordinary workspace directory with inherited permissions.

`git clone` fails in this sandbox (exit 128, Git `sh.exe`: `CreateFileMapping ... access denied`, also from a Python `subprocess`; observed with peerhub 0.30.1 on Windows 11 and Git for Windows, #547). The same command works outside the sandbox, including `--no-hardlinks` and `--shared`. A check that needs a fresh Git-backed clone, an installer drill or a hook therefore stays UNKNOWN in cx until it runs where the clone works.

Run process and scheduled-task checks in the lead's shell when the sandbox cannot enumerate them. If a cx lane cannot open the store, launch reader asks from the lead. For long asks, request checkpoint receipts and check the working tree for partial edits after a runtime error.

Start a query file with the actual task. Tell an implementer to do the work directly, without forwarding the prompt, running PeerHub or checking quota. Tell cx these constraints in the task prompt: cx edits files and runs focused
tests using an existing development venv; the moderator creates branches,
commits, pushes, and runs the full suite. Keep the sandbox restrictions in place.
