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

Policy: a provider CLI upgrade (npm `@openai/codex`, `@anthropic-ai/claude-code`, agy) should be accepted only after
`python -m tools.event_shape_probe --yes` passes for that family on the new version, and the previous version should
be kept when it fails. The probe only reports PASS or FAIL; it never installs, rolls back or blocks anything, and
host-level installs are not gated yet (an owner decision tracked on #1154). Accepting a version into the cli-surface
baseline and the packaged observed version is a manual checklist step (see the
[release workflow](../release-workflow.md#pre-release-review-checklist)); nothing in `tools.cli_surface update`
enforces it. PeerHub's own self-update
suppression (R-cli-no-self-update, `check_for_update_on_startup=false` for cx) applies to PeerHub launches and does
not stop host-level installs.

Incident finding, 2026-12-16 (#1154):

- codex-cli 0.177.4 -> 0.178.0 and claude-code 2.1.346 -> 2.1.348 were installed at 07:01:37-07:01:48Z by the host
  environment's tool update run (`npm view <pkg>@<ver> dist.integrity`, then `npm install --global`, cwd the host
  root). The same bulk run also replaced VS Code (07:01:27Z) and fzf (07:01:36Z) and froze the venv (07:01:55Z), after
  the host tool catalog pin was rewritten to 0.178.0 at 07:01:09Z. It was not codex's own updater and not the IDE
  extension.
- What started that run (scheduled job or manual start) is UNVERIFIED: no scheduled task referencing it was found; a
  host launcher start followed at 07:03:55Z.
- The host-side fix (stop automatic pin bumps for peer CLIs, or have the provisioner run the probe and roll back) is
  outside this repo and is an owner decision tracked on #1154.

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
