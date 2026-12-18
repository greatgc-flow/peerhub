# Peer CLI compatibility reference

This is the current cross-peer operator reference. The authoritative runtime
sources are the [shared CLI runtime](../../peerhub/extensions/adapters/cli_runtime.py),
the [provider registry](../../peerhub/extensions/adapters/registry.py),
the [incremental event parser](../../peerhub/extensions/adapters/event_parser.py),
the provider implementations for [ag](../../peerhub/extensions/adapters/ag.py),
[cc](../../peerhub/extensions/adapters/cc.py), and [cx](../../peerhub/extensions/adapters/cx.py),
and the [packaged model defaults](../../peerhub/config_data/model-defaults.toml).
See the [adapter checkpoints](../history/adapter-checkpoints/) for historical snapshots.

## Supported surface

For exact invocation and decoder details, see [Antigravity](ag.md),
[Claude Code](cc.md), and [Codex](cx.md).

PeerHub applies its launch switches to fresh and resumed asks. The permissions reference lists the features disabled on
each CLI. [What PeerHub passes](../permissions.md#what-peerhub-passes)

The packaged model defaults record models, efforts, and observed CLI versions.
The [refresh recipe](../model-profiles/README.md#refresh-from-installed-clis) describes how to update them using the [refresh manifest](../model-profiles/model-profiles.json).

See [ask](../commands.md#ask) for Stream and session selection and [the retained session contract](../implementation/RETAINED_SESSIONS.md) for exact selection and replay rules.

See the [Peer CLI option audit](../history/design/peer-cli-option-audit-2026-10-15.md)
for locally checked optional flags, legacy findings, and options that need
canaries before changing the production invocation.

## Verify and troubleshoot

```powershell
peerhub observation refresh
peerhub diag
peerhub monitor
```

Observed versions and help output are evidence, not self-updating policy. Review
adapter behavior and live results before manually adding a compatible version or
changing a packaged model default.

When a complete, successfully parsed usage report omits a configured pool,
the pool renders as `n/a not reported (plan X)`, where X is the reported plan
or `unknown`.
See [external limitations](#external-limitations) for what the vendor CLI controls.

### Startup errors

A missing executable ends the ask as `failed_not_started`. Put the tool on
the PATH of the process that runs PeerHub. For `cc` the message is
`claude executable not found: install it and sign in (peerhub explain setup)`.
The `cx` and `ca` messages name `codex` and `ant` respectively. For `ag`,
the missing executable is reported after `cannot determine agy stdin support:`.
See [installation](../../README.md#what-each-peer-needs) and
[login checks](../accounts.md#check-the-default-login).

## Upgrading provider CLIs

Policy (owner decision 2026-12-16, #1154): peer CLIs (npm `@openai/codex`, `@anthropic-ai/claude-code`, agy) are
excluded from the host's bulk tool update and are upgraded only by hand, after `python -m tools.event_shape_probe
--yes` passes for that family on the new version. The probe only reports PASS or FAIL; it never installs, rolls back
or blocks anything. PeerHub resolves provider CLIs from PATH, so the probe tests whatever PATH finds first. PeerHub's
own self-update suppression (R-cli-no-self-update, `check_for_update_on_startup=false` for cx) applies to PeerHub
launches and does not stop host-level installs.

Manual upgrade procedure:

1. Probe first. For npm CLIs, stage the candidate without touching the host pin:
   `npm install --prefix STAGE @openai/codex@X.Y.Z` (or `@anthropic-ai/claude-code@X.Y.Z`). Put
   `STAGE/node_modules/.bin` first on PATH for one shell in which `PEERHUB_CX_BINARY`, `PEERHUB_CC_BINARY` and
   `PEERHUB_NPM_GLOBAL_DIR` are unset; the probe refuses a family (`FAIL binary_override_set:VAR`) while its override
   is set, because other PeerHub lookups would then point at a different executable than the ask runs. Check that
   `where codex` (or `which codex`; `claude` for cc) lists the staged `STAGE/node_modules/.bin` shim first, then run
   `python -m tools.event_shape_probe --yes --peer FAMILY --evidence DIR` from a repo checkout with the host-venv
   interpreter. The verdict line reports the version and executable of the binary the ask itself resolves
   (PeerHub's adapter PATH lookup, Windows names in adapter order, with an npm shim unwrapped to its direct target),
   read with `--version` immediately before and after the ask; confirm that it is the candidate. A family fails with
   `version_unknown` when either read reports no version, and with `executable_changed` when the CLI is replaced
   during the probe (a different version, path, size, mtime or sha256).

   agy has no staged install: it replaces its own executable in place (its updater first downloads a temporary
   `.new` file beside it), and `PEERHUB_AG_BINARY` must be unset. The user environment variable
   `AGY_CLI_DISABLE_AUTO_UPDATE=1` is set host-wide (owner, 2026-12-16; set with
   `setx AGY_CLI_DISABLE_AUTO_UPDATE 1`, it applies to newly started processes; undo it with
   `reg delete HKCU\Environment /v AGY_CLI_DISABLE_AUTO_UPDATE /f` and start a new shell). agy 1.5.32 ignores it on
   `-p` launches, so the built-in auto-updater still runs there ([self-update](ag.md#self-update), #1201). Update by hand
   with `agy update`; when the per-user updater block is in place, delete the `updater` file first and create it again
   after the update ([self-update](ag.md#self-update)). After the update, run
   `python -m tools.cli_option_probe --live --only ag.read_only_tools` first, then
   `python -m tools.event_shape_probe --yes --peer ag --evidence DIR`. Both spend quota and need approval. On FAIL,
   restore the `agy.EXE.<n>.old` copy, then rerun the option probe against the restored executable: each outcome
   replaces that executable's saved result (other agy copies keep theirs), and read-only ag asks with the restored
   executable refuse until its PASS is saved again ([procedure](ag.md#read-only-probe-pass)).

   Claude Code's auto-updater is off host-wide the same way: the owner set the user environment variable
   `DISABLE_AUTOUPDATER=1` on 2026-12-17. Claude Code had replaced itself from 2.1.348 with 2.1.351 at
   2026-12-16T23:24Z, outside the manual procedure (gated afterwards in #1173). It takes effect in new shells and
   sessions only. Undo it with `reg delete HKCU\Environment /v DISABLE_AUTOUPDATER /f` and open a new shell.
   Upgrade Claude Code only through the documented manual gate.
2. On PASS, bump the host pin by hand. On an Engram host, edit `version` and `source.url` for the tool in
   `_sys/tool-catalog.v1.json`, keep `discovery_provider: "manual"`, then run
   `python _sys/core/provisioner.py ensure-peer-cli codex` (or `claude`) from the Engram root. Then, in a new shell
   without the staged PATH entry, check that the host CLI reports the gated version (`codex --version` or
   `claude --version`).
3. Refresh PeerHub in one PR: run `python -m tools.cli_surface capture --out DIR` and copy only that family's JSON
   from DIR into `docs/adapters/cli-surface/` (`update` rewrites all three baselines), set that family's
   `[observed_versions]` in
   `peerhub/config_data/model-defaults.toml`, and paste the probe PASS line in the PR (see the
   [release workflow](../release-workflow.md#pre-release-review-checklist)). The profile renderer binds card
   evidence to the packaged CLI version, so the same PR also follows the
   [profile change checklist](../model-profiles/README.md#profile-change-checklist) (`tools.model_ping` for each
   profile of that family).
4. On FAIL, keep the previous version, keep the `--evidence` fixture candidate and file an issue.

Incident finding, 2026-12-16 (#1154):

- codex-cli 0.177.4 -> 0.178.0 and claude-code 2.1.346 -> 2.1.348 were installed at 07:01:37-07:01:48Z by the host
  environment's tool update run (`npm view <pkg>@<ver> dist.integrity`, then `npm install --global`, cwd the host
  root). The same bulk run also replaced VS Code (07:01:27Z) and fzf (07:01:36Z) and froze the venv (07:01:55Z), after
  the host tool catalog pin was rewritten to 0.178.0 at 07:01:09Z. It was not codex's own updater and not the IDE
  extension.
- That install was one `engram update` apply: its receipt plans fzf, vscode, claude 2.1.346 -> 2.1.348 and codex
  0.177.4 -> 0.178.0, and its deploy ran `agy update`. Receipts are irregular (10 runs, 12-07..12-16) and no scheduled
  task exists, so it is not a timed job; who started it is still unverified.
- The half-hourly npm log entries are not the provisioner: each retained one is
  `npm view @anthropic-ai/claude-code@latest version --prefer-online`, Claude Code's own read-only version check.
- Decision taken: every Engram install on the host and the Engram product default (`_sys/defaults/tool-catalog.v1.json`)
  now mark claude and codex `discovery_provider: "manual"` and agy `update.mechanism: "manual"`, and
  `engram update --check` lists them under "Not checked (manual)".
- agy still replaces its own executable outside the provisioner (1.5.31 -> 1.5.32 at 08:16Z, leaving an
  `agy.EXE.<n>.old` copy, with no host update receipt after 07:01Z). Its built-in auto-updater also runs on `-p`
  launches that set `AGY_CLI_DISABLE_AUTO_UPDATE=1`, as PeerHub's launches and, since 2026-12-16, the host user
  environment do (see step 1 and [self-update](ag.md#self-update), #1201). Each new agy executable needs a new `ag.read_only_tools`
  probe PASS before read-only ag asks run.

## External limitations

The vendor CLI controls authentication, account quotas, network access, and
model availability. Quota telemetry and provider-side defaults can change
independently of PeerHub.
PeerHub preserves these boundaries, emits actionable diagnostics, and does not
silently bypass external security controls.

For Windows path, launcher and console issues, see
[Windows operations](../windows.md#windows-launchers-and-encoding).

## Sandbox and event limits

See [peer tool permissions](../permissions.md#what-peerhub-passes) for the mode
PeerHub selects on each CLI and the rules that enforce it.

| Peer | Limits | Knobs / next action |
| --- | --- | --- |
| `cc` | `gh`/`git` commands and reads outside the workspace can require interactive approval. | Keep work within the selected workspace. The caller handles operations that require approval. |
| `cx` | The requested sandbox applies alongside host restrictions. | See the [Windows sandbox workflow](cx.md#windows-sandbox-workflow) for observed limits and who runs checks. |
| `ag` | It can print nothing until the ask finishes. | See [timeouts](../config-hierarchy.md#ask-timeouts) and [the ag transport notes](ag.md) for long asks. |

### cc and cx event size

The cx adapter accepts at most 262,144 bytes (256 KiB) per JSONL record,
excluding the newline; this is separate from the total retained output budget
(`--max-output-bytes`). Oversized records are discarded without retaining their
payloads in warnings or telemetry. `oversized_event_count` records the count.
A later intact answer followed by `turn.completed` establishes delivery after a
skipped record; an oversized final answer/completion or an unresolved gap keeps
the outcome uncertain. A completion alone cannot substitute for a lost answer.

The cc adapter uses the same 256 KiB per-line cap on its `stream-json` output. Since 0.24.5 (#325) a
later intact `result` event establishes delivery after a skipped line (typically a large tool result in a
long ask); an oversized `result` event, a gap after the result, or a gap with no result keeps the outcome
uncertain, and session id and usage are not taken from a stream with an unresolved gap.

## Provider Refusal Classification (NOT_EXECUTED)

Provider refusals (quota exhaustion, invalid model selection, authentication failures,
or usage limits) are classified as a distinct `NOT_EXECUTED` task outcome when
post-spawn evidence proves no tool work occurred. The delivery prompt is
acknowledged (`acked=1`) and offset advanced, unblocking the stream without replaying the prompt. Certainty is preserved as `STARTED` per Bridge
monotonicity. Refusals occurring after tool calls remain uncertain (`blocked_uncertain`)
to guard potential workspace side effects.

Classification uses provider error fields, never successful response text. Codex
item start/update/completion events and Claude tool content blocks count as
execution evidence. Missing, malformed, oversized, or unknown event evidence
prevents automatic refusal settlement. Agy emits its flat JSON output only on
completion, so empty stdout cannot prove absence of tool work. Its recognized
nonzero stderr diagnostics with empty stdout and complete retained output qualify
only for historical read-only invocations (`--writable` off). For example, exit 3 with
`Individual quota reached ... Resets in 20h9m47s` is settled as a refusal only
in historical read-only mode. Current read-only native `ag` runs in plan mode (#512),
and a started ask still cannot prove zero effects; cached terminal replay still works.
Writable Agy runs remain uncertain (`blocked_uncertain`)
unless output carries explicit pre-execution evidence. The stream transport provides it:
a fully validated stream (every step known and finished) whose quota or usage-limit
terminal follows no `tool` step settles as `NOT_EXECUTED` (#503).

Refusal evidence is committed before settlement. Recovery finishes session
invalidation and offset advancement before acknowledging the delivery, without
invoking the provider again. Repeating the same request ID returns its recorded
`NOT_EXECUTED` outcome; a new request uses a fresh session generation.
