# Provider CLI launch options

The [December 2026 option audit](../history/adapter-checkpoints/cli-options-2026-12-03.md)
records the CLI versions, captured flags and preliminary recommendations behind these decisions.

<a id="4-owner-decisions-2026-12-03"></a>

## Named options

The packaged table is `[launch_options.<peer>]` in `model-defaults.toml`. Each row below names its key and default.
The equivalents column refers to the captured inventory. An existing related mode is listed with the difference
that matters for peer asks.

| Named option | Default | Scope and provider switch | Equivalents |
|---|---|---|---|
| `cc.no_chrome` | on | Model turns use `--no-chrome`. | cx already disables `browser_use`; ag has no equivalent. |
| `cx.disable_analytics` | on | Asks and probes pass `-c analytics.enabled=false`. | cc has separate telemetry settings; ag's `acp --disable-telemetry` is ACP-only, with no ask equivalent. |
| `cx.disable_workspace_network` | on | Writable asks pass `-c sandbox_workspace_write.network_access=false`. | cc and ag have no equivalent network switch in the inventory. |
| `cc.setting_sources` | probe | The standalone probe uses `--setting-sources project,local`. Writable asks use `--setting-sources user`. Non-restricted read-only asks use `--setting-sources=`. | cx `--ignore-user-config` is broader and is skipped in the [Codex option inventory](../history/adapter-checkpoints/cli-options-2026-12-03.md#12-codex-cli-codex-01730). ag has no equivalent. |
| `cc.restricted` | probe | Eligible read-only asks use `--restricted` (rule below). | cx `-s read-only` and ag `--mode plan` are already used for read-only asks. Neither is a shell-tool removal flag. |
| `cc.disable_claude_mds` | probe | Model turns set `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`. Lane briefs supply the role instructions. | cx and ag have no equivalent instruction-file switch in the inventory. |
| `cc.no_session_persistence`, `cx.ephemeral` | probe | Votes use `--no-session-persistence` or `--ephemeral`, respectively. They start fresh and provide no native resume handle. | ag has no equivalent. |
| `cc.no_write_tools` | probe | Read-only asks pass `--disallowedTools Write Edit NotebookEdit` behind the permission policy (#981). Removed tools are never offered, so they add no `denied_actions`. | cx `-s read-only` and ag `--mode plan` already confine read-only asks. |
| `cx.bounded_retries` | probe | Asks use `--disable unbounded_connection_retries`. | cc's `CLAUDE_CODE_MAX_RETRIES` is a binary-only general retry cap, with no verified reconnect equivalent. ag has no equivalent. |
| `cc.structured_output`, `cx.structured_output` | probe | `vote` and `review` asks request a schema-validated verdict: cc `--json-schema <schema>`, cx `exec --output-schema FILE` (rule below). | agy 1.5.29 advertises `--json-schema`. PeerHub uses text verdict frames for [ag votes and reviews](ag.md#current-contract). `codex review` is not used. |
| `ag.sandbox_read_only`, `ag.sandbox_writable` | probe | ag uses `--sandbox` with plan or accept-edits mode, independently verified. | cx already uses its OS sandbox. cc uses permission policy and has no equivalent terminal-sandbox flag in the inventory. |
| `ag.read_only_tools` | probe | Verifies reading and Git status separately from file creation, editing, and external write attempts. The read reply carries the file token and the stream shows both finished steps. Denial proof uses the matching tool's permission error or the applicable structured refusal evidence. Out-of-grant commands need agy's request-review refusal and an `init` showing `toolPermission` `request-review`. The isolated `always-proceed` control shows what happens without the pin and receives no prompt. A second `init` fails the turn. Every launch must leave the fixtures unchanged from the first baseline. A closed refusal without full proof can be repeated with its preparation up to three times (#1365). The external write turn requests the exact command. [What a PASS shows](ag.md#read-only-probe-scope). | `UNFINISHED` is saved before the first launch, `FAIL` on breach detection, and `INCONCLUSIVE` when a finished check lacks full proof and no breach is found. A policy-13 PASS covers identical bytes. Eligible evidence for other bytes can admit an unconfirmed ask ([procedure](ag.md#read-only-probe-pass)). |
| `cc.add_dir`, `ag.add_dir`, `cx.add_dir` | on | An explicit `--add-dir DIR` adds an existing directory using the native flag. cx requires `--writable` and uses writable-roots config on native resume. | All three CLI adapters support additional roots. |

The restriction applies to cc asks without `--writable` when the recorded class is `vote`, or when the recorded
class is `review` and the brief contains the standalone line `READ-ONLY. No tools; answer in chat.` from the
[inline reviewer packet](../collaboration.md). Matching is case-insensitive. A review that needs Git or pytest
omits that line and keeps its usual read-only permission policy. The read-only flag alone cannot tell the two
kinds of review apart. Restricted mode ignores user, project and local settings, so the two settings-scope switches
are never counted together.

The structured verdict schema (#979) has exactly three required fields: `verdict` (`AGREE` or `OBJECT`), `score`
(integer 0-100) and `report` (string). PeerHub writes it to `verdict.schema.json` in a per-ask temporary directory
for cx and passes it inline for cc. The Windows `claude.cmd` argv check admits the fixed compact JSON as the
value of `--json-schema`. If schema setup fails, PeerHub records `structured_verdict_skipped`. PeerHub reads cc's
`structured_output` result field or parses cx's final message as JSON. A schema-shaped object becomes the usual
`VERDICT/SCORE/REPORT` frame, which is stored as the reply. Without one, the reply text is kept for the existing
text parser. The ask evidence records `structured_verdict` with source `structured` or `text`. Other classes are
unchanged.

For cx role-file asks and batches, the adapter supplies the same `TOOLS` line. Name the authorized workspace
reads and pytest node in the brief. Grant `python -m pyright` explicitly when needed. See the
[per-ask web grant](../permissions.md#web-access) for research.

Follow the [configuration hierarchy](../config-hierarchy.md#launch-options) to select an override file.
To stop passing `--no-chrome` in one workspace, set its key there.

```toml
[launch_options.cc]
no_chrome = "off"
```

`on` applies an option whenever its scope matches. `off` overrides any saved verification. `probe` requires a
saved PASS for that exact peer and option. Missing, failed or malformed evidence leaves that option off.
For `add_dir`, `off` rejects an explicit `--add-dir` ask before launch. These switches apply to new attempts.
Use `peerhub profile stats --json [--class CLASS]` and each profile's `launch_option_cohorts` to compare
recorded outcomes and costs. An empty array means the adapter selected zero named switches. JSON `null`
means the latest attempt has no recorded option set.

### Lead verification

```powershell
peerhub probe --live --only ag.sandbox_read_only --only ag.sandbox_writable --ag-workspace <trusted-parent>
```

The command runs the selected live checks and writes their results with evidence to `launch-option-probes.json`
in the global PeerHub configuration directory. Supply at least one `--only PEER.OPTION`. Repeat it to run
multiple checks in the order given. After upgrading to policy 13, run
`peerhub probe --live --only ag.read_only_tools` once per config home.
The disposable ag workspaces must be trusted under the specified parent, with the provider's normal, narrow
permission for `git status --short`. Both ag checks require observed terminal work, and the writable check also
requires an exact edit in the fixture. These checks measure compatibility with each launch mode.
The Claude scope probe uses a local, nonexistent remote and dry-run push, the restricted and write-tool probes check the
init tool inventory, and the instruction-file probe checks a disposable marker. The vote checks look for the
emitted ID under the selected CLI's session directories. The reconnect check uses a disposable Codex home and a
loopback Responses endpoint that closes every stream, so the retry count and terminal cause are observable.
The structured-output checks request a fixed AGREE 90 verdict and require it in the structured result.
The command exits 1 for a failed check, an inconclusive ag read-only check or an applicable active breach.
To review and clear named records after a complete PASS, follow the [ag recovery procedure](ag.md#read-only-probe-pass).
The command exits 2 for invalid arguments,
an unavailable lock or a result that could not be saved. It exits 5 when the launch probe extension is unavailable.
Run it again after changing the installed CLI or its relevant permissions. The saved results are local.

`--fallback-model` remains omitted so the recorded profile and pool retain their original attribution.

## Re-scan on CLI change

Use `python -m tools.cli_surface status` as a fast version check. When it reports a change or PeerHub reports
`<peer>: version_drift`, run `python -m tools.cli_surface check` from the checkout with all three provider CLIs installed.
The scan reads `--version` and `--help`, including advertised subcommands up to four levels deep, without sending model prompts.

Review the diff and its `USED-BY` section, which points to matching flag and environment-variable references in
adapter sources and packaged model defaults. Fix affected adapters, docs and profiles, then run
`python -m tools.cli_surface update` and include the refreshed JSON under `docs/adapters/cli-surface/`.
Run `update` for a new provider CLI version only after `python -m tools.event_shape_probe --yes --peer FAMILY` passes
for that family on that version ([release workflow](../release-workflow.md#pre-release-review-checklist)). This is a
manual checklist step; `update` does not enforce it.
Use `update` on the provider host to create the initial baseline. Both checks exit 1 on drift and 2 if they cannot complete.
