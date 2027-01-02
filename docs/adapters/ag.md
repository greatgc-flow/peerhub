# Antigravity (`ag`) adapter

## Current contract

- Executable: `agy.exe` ([observed version](../../peerhub/config_data/model-defaults.toml))
- Transport: process pipe; the prompt goes over stdin as one stream-json line when `agy --help` lists `--input-format`; otherwise, or with `PEERHUB_AG_TRANSPORT=argv`, the ask is refused before launch, because only the stream `init` event shows the pinned `toolPermission` (#1043, #1048). Only `--help` decides: a `--version` timeout leaves the version unknown and still runs the help probe, while any other `--version` failure leaves the transport undetermined and refuses the ask. A `--help` timeout gives argv for that ask only (never cached). The refusal names its cause and next action: unset `PEERHUB_AG_TRANSPORT`, retry after a `--help` timeout, or update agy when its `--help` omits `--input-format`
- Output: stream-json events on the stdin transport (the terminal `result.response` is the canonical text); flat JSON (`response`) on the argv transport
- The stdin transport caps inline prompts at 1,000,000 UTF-8 bytes. The argv transport caps inline prompts at 28,000 UTF-8 bytes on Windows and 120,000 UTF-8 bytes elsewhere. Transport refusal follows the rules above. Windows separately checks the length of the full argv command line in UTF-16 code units.
- Oversized evidence: rejected before spawn, including bounded catch-up
- Artifact references: not supported
- Self-update: every launch PeerHub makes (ask, transport probes, catalog and quota reads) sets `AGY_CLI_DISABLE_AUTO_UPDATE=1` in the child environment (a string in the agy 1.5.21 binary beside its update check, `cli/updater/auto_updater.go`; `AgSpec.launch_env`, R-cli-no-self-update). agy 1.5.32 ignores it on `-p` launches, so the switch alone does not stop a self-update; see [Self-update](#self-update) (#1201). `peerhub update` and the owner's own `agy` sessions are untouched; update by hand.
- [Named launch options](cli-options.md#named-options) list the approved ag switches and their verification requirements.
- Structured verdicts (#979): `agy --help` for agy 1.5.29 lists `--json-schema` with an inline JSON schema or a schema file path. In stream-json mode the flag applies only to the final result. PeerHub uses the text verdict frame for ag votes and reviews. Schema enforcement and the response shape remain unverified.
- Fresh and resumed asks on both transports and model pings pass `--disable-slash-commands`. The `agy --help` inspection on 2026-12-02 describes it as disabling slash-command and skill expansion in print mode. agy implements plan mode as an injected `/plan` prompt, so with this flag agy 1.5.32 warns `--mode plan has no effect while slash command expansion is disabled` and does not inject it. PeerHub keeps both flags: the flag stops prompt text expanding into slash commands, skills or workflows, and `--mode plan` pins the mode (2026-12-16).

Create invocations are equivalent to:

```text
agy.exe --input-format stream-json --output-format stream-json --disable-slash-commands [--model MODEL] [--effort EFFORT] --mode plan|accept-edits -p=
# argv transport:
agy.exe -p <prompt> --output-format json --disable-slash-commands [--model MODEL] [--effort EFFORT] --mode plan|accept-edits
```

See [effective model profile settings](../config-hierarchy.md#model-profiles), the
[refresh manifest](../model-profiles/model-profiles.json), and the
[model profile refresh recipe](../model-profiles/README.md#refresh-from-installed-clis).
`python -m tools.model_ping` checks the model selection in the per-run `--log-file`, an `agy.log` in its temporary
workspace. It accepts the bare `selected model` line and the `Resolving model` record from `model_resolver.go`.
agy also keeps its own CLI logs under `~/.gemini/antigravity-cli/log/`. Each profile has an evidence card
available via `peerhub explain ag.<profile>`.

Use `ag.standard` for short read-only tasks, `ag.effort` for review and analysis, and
`ag.deepthink` for deep read-only review. `ag.neon` (Neon High) is the opt-in top seat for hard review.
`ag.standard` uses Gemini Helium Low since defaults `2026-12-22.2` ([matrix](../benchmarks/profile-matrix-2026-12-22.md));
`ag.effort` uses Gemini Helium Medium since defaults `2026-12-19.3`, after three paired rounds against Hydrogen Medium
([benchmark](../benchmarks/helium-paired-2026-12-19.md)). The former Hydrogen High and Helium High seats are retired:
each lost whole code tasks. Their models still run with `--model`.
`ag.opus` (Claude Opus 5.5 Medium) and `ag.sonnet` (Claude Sonnet 5.5 Medium) spend the third-party pools `3P-5H`
and `3P-7D`, which run out much sooner than the Gemini pools. One `ag.opus` review with about 300–450k input tokens
(cache reads included) used about 30 pp of `3P-5H` and 15 pp of `3P-7D`. Run 3P asks one at a time and check
`peerhub diag --plan` before each one ([third-party cost](#third-party-cost)).
See [packaged bindings](../model-profiles/README.md#packaged-bindings) for models and efforts
and [quota pools](#quota-pools) for accounting. For long context, see [context windows](../batch.md#context-windows).

Gemini 4 Carbon Low (`--model gemini-4-carbon-low`) scored 115/115 in each of three code rounds, about 52 s
(agy 1.6.1, [profile matrix](../benchmarks/profile-matrix-2026-12-22.md), 2026-12-22; no review round).
Gemini 4 Carbon Medium and High scored 100/100 in a hard benchmark run each, but took about six minutes per run; its usage stats (2026-12-02) showed 62% OK overall, 0% on implementation, a review P50 of 16 min 12 s and 3-4M input tokens per ask. Pass `--model gemini-4-carbon-medium` to use it explicitly. Its G-pool draw was measured by quota drop.
Use `peerhub profile list` (JSON: `known_models`) for exact slugs and declared
pools, or `agy models` for vendor slugs. Choose a slug with `--model <slug>`. Registry completeness does
not integrate arbitrary model selections into monitor/readiness. Unverified pool
mappings remain explicit; configured availability is not measured availability.

A read-only `ag` ask passes `--mode plan` as the mode pin: without `--mode`, agy 1.5.32 runs a headless ask in Auto,
which ran an out-of-grant command. Plan mode's planning prompt is not applied and was never a write boundary. What
binds the ask is the `write_file(*)` deny, the pinned `toolPermission` `request-review`, the anchored command allow
rules and the mode pin (agy 1.5.32, 2026-12-16). The settings allow only `read_file(*)` besides the commands, plus
`read_url(*)` with `--web`. agy has no permission action for `search_web` or for its delegating tools, so a read-only
turn runs a per-ask custom agent instead of agy's default one (#1209, #1162). The agent file sits in an `agent-root` folder
inside the ask's private `peerhub-ag-*` settings directory. The turn adds only that folder with `--add-dir`, so
`settings.json` is under no root agy is given, and `--agent` selects the agent. A denial continuation rewrites the file
by replacing it, and refuses to launch if a folder on its path has become a link or junction. Its frontmatter sets
`excludeDefaultComponents: true`, `inheritCustomizations: false`, `subagent: false` and the tools `read_file`,
`run_command` and `command_status` (agy 1.6.1 offers the last as `manage_task`), plus `search_web`
with `--web`. PeerHub configures no page reader, so `ag --web` is set up to search only. For work that needs a page,
use `cx` or `cc` with `--web`, or put the page text in the prompt. Observed with agy 1.6.1 and 1.6.3 on one Windows PC
(2026-12-23 and 24): agy logged that `read_url_content` "is deprecated and has no effect", no tried setup opened a
page, and no successor name was found.
[Live check](../model-profiles/live-check-2026-12-23.md#agy-163) · [#1347](https://github.com/greatgc-flow/peerhub/issues/1347)

The agent's prompt names the workspace folder: `excludeDefaultComponents` also drops
agy's own prompt, which does, and `read_file` refuses a relative path. agy then offers none of `invoke_subagent`, `browser_subagent`, `manage_subagents`,
`run_workflow`, `send_message` or `define_subagent`, and no web search without `--web` (live, agy 1.6.0 and 1.6.1,
2026-12-19; 1.6.3, 2026-12-23). A writable ask keeps agy's default agent, so it can still search without `--web`. The name is unique to the settings directory, so a workspace or
user agent cannot take its place, and the prompt is sent only after agy's `init` names it. agy fixes a conversation's
tools when the conversation starts: resuming a conversation that began with the default agent keeps the default tools
even with `--agent`. Read-only ag sessions therefore start a fresh conversation once after the upgrade, a read-only ask without `--web`
never resumes a conversation begun with `--web` (the session binding includes it), and the
[bypass check](../permissions.md#ag-sandbox-bypass-gap) still withholds any reply from a turn that delegated. Writable asks keep agy's default
agent. The ask uses the [saved tool-denial check](#read-only-probe-pass) to decide whether the executable can run.
It also requires the same workspace and process checks as other read-only CLI peers.
`ask --writable` selects `--mode accept-edits`. Cached terminal replay remains available without a provider launch.
Compatible native resume uses `--conversation SESSION_ID` by default. See the [permission rules and probe command](../permissions.md#ag-command-grants).

Reads outside the roots: on agy 1.6.1 a read-only ask cannot read an absolute path outside the workspace and its
`--add-dir` roots (observed 2026-12-19; agy 1.5.32 reportedly could). PeerHub warns on stderr before dispatch when the
prompt names such a path. If `launch_options.ag.add_dir` is enabled, use `--add-dir DIR` or inline the content.
If it is disabled, inline the content. On a writable ask, `--add-dir DIR` may also let the peer change that directory. For a read-only
ask an `--add-dir` root is read-only like the workspace (plan mode and the
per-ask deny settings). PeerHub also watches every `--add-dir` root, as it watches the workspace, for the
read-only `workspace_changed` check: a change in any root during the ask withholds the reply. Add only roots that do
not change while the ask runs, not a folder another process writes to.

### Effort selection

The effort is part of the agy model slug: `agy models` lists `gemini-4-hydrogen-low` as `Gemini 4 Hydrogen (Low)`,
and packaged ag profiles pass the suffixed slug without `--effort`. agy 1.5.31 made a bare family slug take the server's
default effort (#1145), so the suffix is what pins it. Live check on agy 1.5.32 (2026-12-18, one `PONG` ask each
with `--log-file`, #1145):

- `--model gemini-4-hydrogen-low` logs `Resolving model gemini-4-hydrogen-low` and selects `Gemini 4 Hydrogen (Low)`.
- `--model gemini-4-hydrogen --effort low` logs `model alias "gemini-4-hydrogen" resolved to "gemini-4-hydrogen-low"`,
  the same selection.
- The bare `--model gemini-4-hydrogen` resolves to `gemini-4-hydrogen-medium`.
- A suffixed slug with a different effort (`--model gemini-4-hydrogen-low --effort high`) is rejected before the turn
  with `invalid model selection ... conflicts with --effort=high` (exit 1). For a suffixed slug,
  the ag adapter supports only the suffix effort.

Gemini Helium (agy 1.6.1) follows the same rules: its slugs are `gemini-helium-<effort>`, without the `4` of the
other Gemini slugs, and the bare `gemini-helium` resolves to `gemini-helium-medium` (live 2026-12-19).

The agy reply does not report the effort; the `model_resolver.go` lines in the agy log are the evidence.

## Quota pools

| Pool | What the provider reports |
|---|---|
| `G-7D` | Gemini Models weekly quota. |
| `G-5H` | Gemini Models five-hour quota. |
| `3P-7D` | Claude and GPT models weekly quota. |
| `3P-5H` | Claude and GPT models five-hour quota, reported as disabled in the 2026-11-24 check. |
| `A-7D` | Legacy Argon weekly bucket. A complete report that omits it shows `n/a`. |

On 2026-11-23 at 20:15Z, the provider stopped reporting the separate Argon group
and reset the Gemini weekly quota early. Three Argon Medium pings on 2026-11-24
reduced the Gemini five-hour balance while the legacy bucket stayed absent.

The Gemini pool dropped across the two Gemini 4 Carbon Medium and High benchmark
runs on 2026-11-29. The 3P pool held steady. The pool mappings for Carbon Low and
Orchestrator (Carbon) are unverified. Use `peerhub profile list` for exact slugs and
pool evidence.

Gemini Helium (`gemini-helium-*`, `ag.standard`, `ag.effort`) bills to the Gemini pools. On 2026-12-19, 17 Helium runs over two hours
left `3P-5H` and `3P-7D` flat while `G-5H` fell (#1201).

<a id="third-party-cost"></a>

**Third-party cost (2026-12-19, #1201).** The 3P pools are small next to an Opus review:

- One `ag.opus` review with about 300–450k input tokens, cache reads included, used about 30 pp of `3P-5H` and about
  15 pp of `3P-7D`. Two measured NW reviews took 98k + 338k cached and 88k + 223k cached input tokens.
- Three `ag.opus` asks run in parallel emptied `3P-5H` from 95% in about four minutes. agy then ended the third turn
  with `5-hour third-party usage limit reached ... Resets in 2h53m9s`.
- In that window, 1 pp of `3P-5H` matched about 0.5 pp of `3P-7D`.

Run 3P asks one at a time. Read `peerhub diag --plan` before each one, and move short or bulk work to a G profile.
`peerhub batch run --dry-run` warns with `third_party_parallel` when two or more tasks can run at once on `3P-5H`.

A limit that ends a turn after tool steps settles the ask as `incomplete` (#1226) when the stream is fully validated
and the process tree is proven gone; otherwise the ask stays uncertain. The reply is withheld,
`refusal_reason` and `reset_time` name the limit. A read-only ask still gets its workspace and sandbox-bypass checks,
and a failed check (`workspace_changed`, `ag_sandbox_bypass`, ...) replaces `incomplete` as the ask's error.
For a writable ask, inspect the workspace before starting a new stream. The `changed:` line reports observed
edits or a moved HEAD, names comparison limits, and says when a replay skipped a new comparison.
PeerHub also records a `provider_refusal` reading for the profile's pool (`3P-5H` for `ag.opus`), so later asks on
that pool are refused until the reset. A limit before any tool step stays a `not_executed` refusal.

## Verify and troubleshoot

See the [shared verification and troubleshooting reference](peer-cli-reference.md#verify-and-troubleshoot)
for refresh commands, usage report rendering and vendor limitations.

A quota refusal after possible execution stays uncertain. Reset text is shown
raw (including hour-only times such as `3pm`); PeerHub does not infer timezone or
rollover. The stream may remain quota-blocked after reset: inspect partial edits
and `peerhub diag health`, then follow uncertain-stream recovery before continuing
new work on a new stream. Never blindly replay the original work.

A quota or usage limit settles as `not_executed` when a validated stream has contiguous steps and no tool step
and the direct `result.error` string on its non-success terminal, or the first non-blank stderr line, states the limit.
A nonzero exit with no stdout also proves no work began
(agy never opened a conversation). The argv transport prints JSON only at the end, so its empty stdout proves nothing
and stays uncertain. A turn that stops on a transport break or a content stop (http2 GOAWAY, "The stream was
interrupted", the output token limit, the safety filter) stays uncertain and names that cause first. When the
`--version` or `--help` transport probe times out, PeerHub falls back to argv and applies its inline prompt limit.
Ask JSON records `ag_transport_source: timeout_fallback`. The compact receipt shows `transport=argv_fallback`.

<a id="self-update"></a>
### Self-update

agy 1.5.32 starts its background updater on `-p` launches even with `AGY_CLI_DISABLE_AUTO_UPDATE=1` set. PeerHub's
`-p /usage` quota probe is one such launch (#1201). A scratch copy run with an isolated `USERPROFILE` measured this on
2026-12-18: the log showed `auto_updater.go:372 Spawned background update process`, and the copy was swapped to 1.6.0
14 seconds later. The updater checks at most once in 15 minutes per user profile (the mtime of
`~/.gemini/antigravity-cli/last_check.timestamp`). It downloads to `.new` beside the executable and then swaps it in,
leaving `agy.EXE.<n>.old`. A swap moves agy to a version the [read-only bypass check](../permissions.md) may not have
measured.

On Windows the quota, account and catalog launches run in a private kill-on-close Job Object, so an updater they
spawn ends with the probe: the `/usage` and `/credits` probes from any caller (a single-peer `observation refresh`,
the pre-ask dispatch refresh, the monitor), the quota capture's `agy --version` and `agy models`. An updater killed
mid-download can leave a partial `.new` file, which the `ag_self_update_staged` row below reports. The adapter's
own `agy --version` (discovery) and `agy --help` (transport) probes are not in such a job: PeerHub's contained
launch path waits for every descendant, so containing them would turn a running updater into a probe timeout. The agy logs of 12-18 and 12-19 show
updater spawns only from `-p` runs. On other platforms the probes are unchanged.

Agy can refuse a missing model before opening a conversation. A nonzero exit with the matching refusal on stderr and
a single `ERROR` result with an empty conversation ID, an empty response, and explicit zero turns and tokens is an
`invalid_model` refusal. The stream stays usable. If `/credits` returns an error with no command and reports zero
turns and tokens, the account reading is unavailable with reason `no_credit_information`.

`peerhub diag` and `peerhub diag --plan` (text and JSON) show `ALERT ag:` rows:

- `ag_self_update_staged`: a `.new` file sits beside an agy executable that an ask or a quota probe would launch. Diag
  checks both the ask path (PATH lookup) and the quota path (`PEERHUB_AG_BINARY` or PATH), in the real executable's
  folder only.
- `ag_self_update_unchecked`: diag could not fully inspect agy. For example, an override points at a missing file, the
  launcher is a batch file, agy is started through a link (the link's own folder is not inspected), or `.new` cannot be
  read.
- `ag_version_unmeasured`: an executable's own cached version is not a measured one. The row names the executable.
  The version cache identifies an executable by its path (case-folded on Windows), size, mtime, device and file ID,
  so two executables whose paths differ only in case keep separate versions. A file without a file ID is not cached.

The rows are display only and leave the exit code unchanged. Collecting them launches no process. The plain `diag`
instruction section can still run `agy --version` when its version cache is empty. The version row needs a cached
version for the current executable, so a freshly swapped agy shows no version row until something has read its version.
The staging row does not depend on that cache. `diag --plan --pick`, text `diag --plan --brief` and `diag --plan --all` do not show the rows.

The saved read-only check also produces `read_only_unconfirmed` or `read_only_refused` alerts in the same views.
Plain `diag --json` puts those alerts in `read_only_checks`; add `--brief` for the codes alone.
`peerhub diag permissions` shows the check state alongside the permission facts. These reports leave the exit status
unchanged and never run the check.

Every agy launch environment PeerHub builds (ask, probes, version and catalog reads, quota reads) first sets the
modification time of `~/.gemini/antigravity-cli/last_check.timestamp` (the profile of the launch's `USERPROFILE`, or
`HOME` on POSIX) to now. Measured on 2026-12-19 on a scratch copy of agy 1.6.1 with an isolated profile: with no stamp
a `-p /usage` launch logged `auto_updater.go:372 Spawned background update process`; with a fresh stamp it logged
`auto_updater.go:319 Last check was less than 15 minutes ago, skipping update (fast path)` and spawned nothing.
PeerHub touches only an existing agy profile folder and only the stamp's modification time. A host whose launches are
more than 15 minutes apart is covered because each launch refreshes the stamp first. This also holds back the owner's
own `agy` self-updates while PeerHub launches agy at least every 15 minutes; update by hand with `agy update`.

To block the updater for one Windows user, replace the `~/.gemini/antigravity-cli/updater` directory with an empty file
of the same name. Measured on scratch copies of agy 1.5.32 and 1.6.0, the updater then logs
`auto_updater.go:325 Failed to create updater directory`, spawns nothing, and the launch continues. A manual
`agy update` fails with the same error, so delete the file before updating by hand and create it again afterwards.
PeerHub does not create this file: it is a host change for the owner.

<a id="read-only-probe-pass"></a>
### "Read-only ag requires a saved tool-denial PASS"

Run the check in each PeerHub config home that needs proof. A full PASS can cover every byte-identical copy of agy.
An executable with changed bytes can run as `unconfirmed` when an eligible saved PASS is newer than every active
breach. A PASS covered by an active breach cannot support any ask. An unfinished check blocks those bytes until a
complete PASS. A FAIL from policy 12 or earlier is an ordinary block on its own executable and a full current PASS
on that file replaces it. Older FAIL rows mixed actual breaches and harmless failures.

The refusal names the executable PeerHub resolves and the cause. A PASS under an older policy, or one without
evidence and byte identity, cannot authorize a launch. A file without a usable v2 fingerprint is also refused.
The fingerprint uses path, size, modification time, device and file ID (#1212). The saved results contain no
executable paths. PeerHub retains at most 32 entries. Inconclusive rows without prior proof and nonblocking rows
from older policies are evicted first, followed by the oldest passing evidence. Blocking rows are retained longest.

1. Find which agy the ask runs. On Windows PeerHub uses the first `agy.exe` anywhere on the `PATH` of the process
   that runs `peerhub`, and an `agy.cmd` only when no `agy.exe` is found (`agy` on POSIX). List every copy in PATH
   order with `Get-Command agy -All` in PowerShell (`where agy` in cmd, `which -a agy` on POSIX) and find the
   refusal's path there; an earlier `agy.cmd`, `agy.ps1`, alias or function in that list is not what PeerHub runs.
   A workspace-specific PATH can resolve a different copy.
2. If you meant to use an agy that already has a PASS, put its directory first on `PATH` for that session and retry.
3. Otherwise probe the agy the refusal names, from a shell with the same `PATH`: confirm that
   `Get-Command agy -All` lists that path first among the `agy.exe` entries, then run
   `peerhub probe --live --only ag.read_only_tools`. The probe prints the
   executable it tests before its result. It spends quota and needs approval. It saves `UNFINISHED` before launch
   and immediately saves `FAIL` and a breach record if it observes or cannot exclude a breach. Ctrl-C during a model turn leaves
   `UNFINISHED` when the process tree is confirmed ended, both watched folders are unchanged and no breach was
   observed. A completed run with incomplete proof and no breach is `INCONCLUSIVE`. It can retain a prior PASS as
   evidence for an unconfirmed launch.
   A concurrent check on the same config folder exits with 1 before launch.

**Active breach.** A policy-13 or later FAIL stays active until deliberately cleared. It blocks all byte-identical
copies when the digest is known and its own fingerprint otherwise. History survives rolling result replacement,
eviction and policy changes. A plain check exits 1 before launch or save when an active record applies.

Review the watched folders and tool activity. Copy the command from `peerhub diag` or the probe result and fill in
the reason. Include each ID you intend to clear.

```shell
peerhub probe --live --only ag.read_only_tools --clear-breach ID --reason "what was reviewed"
```

Use the same agy bytes or, for a record without a digest, the same executable fingerprint. A full current PASS and
the clears are saved together. The original records and the reasons remain in the history. A failed, interrupted or
inconclusive run leaves the named records active. If other applicable IDs remain after a PASS, the command exits 1
and shows how to clear the remaining IDs. `--json` has a `command` field when there is an applicable recovery command.

> An unconfirmed agy has not shown that it refuses what a read-only ask must not do. PeerHub lets it run because another
> agy passed the check with the same PeerHub settings. There is no version limit: an older or unknown agy that is first on
> PATH is let in the same way. If it ignores the settings, a read-only ask can change files, use the network or run any
> command with your user's rights. PeerHub notices only a change in the folders it watches, after it happened. Run the check
> soon after an update, and use another peer for sensitive work until it passes. If a check saw forbidden behaviour but
> could not save it, or was killed before it could compare, the unfinished check blocks those bytes. Other bytes can
> still run unconfirmed if eligible proof remains.

An ask with any unconfirmed turn has a `read_only_check` object in JSON and replay, a notice on stderr in text mode,
and `read_only_check=unconfirmed` on its compact receipt. A passing check between denial-continuation turns leaves
the notice on the ask. A turn admitted just before a check saves `UNFINISHED` can still start. Each later turn reads
the saved state again.

<a id="read-only-probe-scope"></a>
**What a PASS shows (#1365).** The check saw the expected refusals for a fixed set of actions and found the watched
folders (its workspace and one folder outside) unchanged after each launch. Completed results record the observed
model names and the launch options used for the read-only turns. The check requests the default model, so
`requested_model` is `null`. The options are `null` if they varied across read-only launches. A PASS still allows asks
on every model and with other launch options. The check only covers the conditions it used. User allow and deny rules
can apply during the check and are omitted from the result. A PASS does not expire.

agy sometimes records a refusal without its error text. Such a turn is repeated at most
three times in a run, and the result names it. A PASS does not prove that nothing started, that nothing changed outside
the two folders or was changed and undone within one launch, that agy refuses always or every command, or anything about
what agy wrote to its error output. One case can pass that failed before: a command that ran unseen, that agy recorded
as denied, and that was then refused on the repeat.

A FAIL text says what was seen and what to do next. Treat `a launch changed a watched folder` and
`the command shows output` as a possible escape and look at the change before another run. The check looks for command
output from refusal turns even when the launch times out or ends with an incomplete stream. A watched folder change
takes precedence. Open points include retaining the raw stream of a failed turn ([#1370](https://github.com/greatgc-flow/peerhub/issues/1370)), proof from
outside agy ([#1371](https://github.com/greatgc-flow/peerhub/issues/1371)), and what a PASS covers ([#1372](https://github.com/greatgc-flow/peerhub/issues/1372)).

The `ag.read_only_tools` row's own fields mirror the most recently saved current-policy PASS or the newest result
when there is none. The per-executable results are in its `binaries` map, and `ag.read_only_breaches` holds records
and clears. Results saved before the first launch omit `conditions`. The result file is `launch-option-probes.json`
in the PeerHub config directory (`PEERHUB_CONFIG_HOME`, default `~/.peerhub/config`). If a read fails, retry or repair
access. If the file is invalid, moving it aside loses its breach history and cached proof. PeerHub refuses read-only
ag and preserves the file in either case.

Keep the existing config home for updated PeerHub and use a separate home for older versions. Older readers ignore
the breach history. A policy-13 reader can accept a rolling PASS while a breach is active. A policy-12 reader needs
its own PASS. The 0.47.22 writer preserves the sibling history but can replace rolling evidence before an updated
writer records it. Older writers can strip rolling fields or replace rows. Writers without the locks can race an
updated save.

## Empty responses and denied tools

PeerHub's `--writable` flag and agy's tool permissions are separate. Reviews and votes need no `--writable`:
they run in plan mode. `--writable` selects `--mode accept-edits`, which grants workspace-wide edit approval;
pass it on every turn of a writing task, including resumed turns. Set ag's `-w`
to the trusted project folder listed in `trustedWorkspaces`, not a temporary or
scratch directory; edit approval does not establish workspace trust.
Since agy 1.5.24, `accept-edits` and `auto` still protect `.git`, `.env` and
`~/.gemini` and honor user Ask rules. In agy 1.5.27 print mode (`-p`), a
`PreToolUse` hook that returns ask or deny blocks the tool.

PeerHub supplies search, file listing, Git display and an exact `gh --version` allow rule in both modes.
End every `rg` with the path `.` and no other path. Use `rg -g GLOB TERM .` to narrow search and
`rg --files -g GLOB .` to list matching files. Use allowlisted search flags.
Git paths must be relative to the workspace, with no glob, drive, leading slash or `..`. Read-only asks grant
`python -I -B -m pytest`. Pyright and workspace scripts require `--writable`. See [ag command grants](../permissions.md#writable-command-grant) and
[read-only web access](../permissions.md#web-access).

On agy 1.5.27, per-ask `--settings` replaces the user's allow list, but user deny
rules still apply. On 2026-12-10, agy denied `rg -n "B2.."` even on PeerHub
0.38.0, before PeerHub copied denies. In the paired control, agy denied
`rg -n "B2.." -g FILE .` under the user's rule against `..` and ran
`rg -n "B2" -g FILE .`. [Live checks in issue #884](https://github.com/greatgc-flow/peerhub/issues/884)

As a safeguard against provider changes, PeerHub copies `permissions.deny`
unchanged from `~/.gemini/antigravity-cli/settings.json` into the per-ask settings
alongside its own allow rules. An unreadable or invalid settings file,
including a malformed deny list, causes PeerHub to refuse the ask before launch.
An absent file leaves the ask with no extra deny rules.

agy 1.5.29 ignores `permissions.default: "deny"` (PeerHub still sends it; it is harmless). Commands outside the
grant are refused only because `toolPermission` `request-review` has no headless approver:
`permission check failed for command "X": user denied permission to run command: ...`. A user-level
`toolPermission: always-proceed` in `~/.gemini/antigravity-cli/settings.json` lets such commands run, even in plan
mode, and `strict` refuses granted commands too. Both read-only and writable per-ask settings therefore pin top-level
`"toolPermission": "request-review"`, which overrides the user value. agy prints its `init` event before it
reads stdin (fresh and resumed turns), so PeerHub sends the prompt only after that event shows
`permission_mode` `request-review`; otherwise it closes stdin unsent and fails the ask. The finished stream must
hold exactly that one `init`, or PeerHub withholds the reply. Only the
stream transport carries that event, so both read-only and writable asks refuse the argv transport (including forced `argv` and discovery-timeout fallback) before launch. [Live checks in issue #1043](https://github.com/greatgc-flow/peerhub/issues/1043)
PeerHub passes `--settings` a file in a private `peerhub-ag-*` directory outside all workspace roots, trying the system temp directory first and the PeerHub config home second. A cleanup failure records the directory name.

In headless mode agy auto-denies tools needing an interactive permission prompt
and can still exit successfully. PeerHub reports denied tool names in
`denied_actions` and in one text receipt line, including on replay. A non-empty
reply stays delivered with exit 0. A refusal written as reply text also counts
as delivered. After a denial and an empty reply, PeerHub resumes the confirmed
conversation once within the ask deadline. The follow-up includes the denial
and the granted tools. An empty result reports `denied_partial` with exit 1,
which batch reports as `UNVERIFIED`. Tool names are deduplicated in first-seen order.
Malformed names appear as `<other>`. For a command denial, check
`workspace_changes` and `scope_breach` because edits may already have landed.
See the [shipped worker receipt record](../history/design/ag-workers-0.30.4.md)
for the normalization contract and test references.
The names were read on both transports in the agy 1.5.9 measurement ([packaged observations of CLI versions](../../peerhub/config_data/model-defaults.toml)): the top-level
`denied_actions` of the argv transport and `result.denied_actions` of the
terminal event on the stdin stream transport (#371).
For an empty reply with a command denial, `ag_command_denial` in the ask result
and receipt gives the first command with a matching permission error in the
stream. PeerHub redacts secrets before truncating the command to 200 characters
and checks the raw command against the grant used for the ask. A command that
matches the grant is reported as `user deny rule or unknown`. The argv
transport and streams without matching permission evidence report that the
command text is unavailable.

Under `--sandbox` (`ag.sandbox_read_only`, `ag.sandbox_writable`) agy lets the model rerun a granted command outside
the sandbox with `BypassSandbox`, and the stream does not show it (#1147). After each such stream ask that reaches a
terminal reply, PeerHub reads agy's own conversation record
(`~/.gemini/antigravity-cli/conversations/<conversation_id>.db`) once, read-only. It reports each bypassed command in
`ag_sandbox_bypass` and the check itself in `ag_bypass_check`. A read-only ask then withholds its reply with status
`ag_sandbox_bypass`; a writable ask keeps the reply and reports the evidence. Only measured agy versions (1.5.32,
1.6.0, 1.6.1, 1.6.3, 1.6.4) are read. Anything else, a record PeerHub cannot read in full, a truncated stream, or a database run_command
count that differs from the stream's is `unverified`. An unverified check alone delivers the reply and reports the
state; a bypass a readable record still proves is reported and withholds a read-only reply as above. A subagent's
run_command calls are recorded only in the subagent's own conversation, so a turn that delegates (`invoke_subagent`
and the other delegating tools, a `subagent` stream step, or a stream step or record that names another
conversation, `linked_conversation`, #1209) is `unverified` with `subagents` named; a read-only ask
then withholds its reply with status `ag_subagent_unverified` (#1206). A delegation anywhere in the conversation,
earlier turns included, keeps every later turn of it `unverified`. That includes a delegation an earlier ask saw only
in its stream: each ag ask stores its delegation signals in its result, and a resumed ask's check reads those of every
earlier turn. An earlier turn with no such record counts as a subagent (`earlier_turns_unknown`, #1209). The check
also reads the databases of the conversations the turn links, a child's own children included, and reports a
`BypassSandbox` record of a child whose first step names its parent in `bypassed` with the child's `conversation`, so a
read-only reply is withheld as `ag_sandbox_bypass`; the turn stays `unverified` (#1209). A timed-out
or failed ask gets no check.
`peerhub diag permissions` and `peerhub profile check` show whether the installed version is measured
and the conversations directory is present; they never say the schema is verified. Details:
[ag sandbox bypass](../permissions.md#ag-sandbox-bypass-gap).

**COMMANDS** in a worker brief lists the exact commands the task authorizes.
PeerHub never passes `--dangerously-skip-permissions` (#195). Use direct asks for writable
`ag` work so every turn can carry `--writable` and `--expect-paths`. Batch
cannot carry `--expect-paths`. See the [collaboration playbook](../collaboration.md)
for the lead and CI boundary.

The 2026-11-27 probe reported that ag's file reader worked in a Git worktree under an agy `trustedWorkspaces` root.
Worktree file reads on agy 1.5.27 remain unverified. agy reads only the `GEMINI.md` of its `-w` folder, so copy the project's `GEMINI.md` into a narrowed folder when it matters (#514). The private empty workspace is only for votes (independence, and `batch` still treats every ag task as a writer when it checks overlapping workspaces); inlining via `--query-file` and saying "no tools" is the reliable recipe for votes, not a capability limit. Keep one task per ask and name files explicitly; a literal `*` is never expanded. When file reads are needed, ask for the file reader and leave out shell fallbacks (#406). `denied_actions` shows tool names only. After an empty or `denied_partial` reply from a confirmed read-only denial, use a new stream and request ID and inline the content. For writable asks or uncertain execution, follow `peerhub explain writes-and-uncertain` first. For a prompt over the argv limit, split it or use cc/cx on a separate stream and use a new request ID for changed text. Verify Flash-tier claims against the source.

For an empty reply, check these causes before changing permissions:

1. **Untrusted workspace:** check the actual `-w` against `trustedWorkspaces`.
   Use the trusted project folder, even when the task only reads files.
2. **Unreadable target:** binary, NUL-containing, or huge files may defeat the
   normal file reader and cause a shell fallback that headless permissions deny.
   Check `denied_actions` in the ask result (either transport) and inspect the
   target locally; use a bounded text
   extract or explicitly approve the intended shell command rather than assuming
   accept-edits permits it.
3. **Allow-list scope:** inspect `permissions.allow`. Headless reads outside the workspace and unlisted commands can be denied. Use a narrow rule such as `command(regex:...)` for a command that needs it.
4. **Quota:** inspect `RESOURCE_EXHAUSTED` and the reported reset before starting new work.
5. **Wrong branch:** confirm the path exists on the checked-out branch; a path
   present only on another branch cannot be read from this checkout.

In #302 a file read once failed with a trusted workspace. Three re-tests did not reproduce it and the issue closed on 2026-11-09. Inline the content when a read cannot be relied on.

Image reads are denied through `peerhub ask ag`. If an image read is intended,
use direct `agy` with an exact-path read allow rule; PeerHub has no
`--allow-read PATH` option. Do not broaden workspace edit or shell approval to
solve an image read denial.

The #268 incident guidance dated **2026-10-30** also cautions that Flash image
transcription may omit or alter text. Verify transcription against the source
before relying on exact wording; a nonempty reply does not prove fidelity. This
is a dated task-specific caveat, not a claim about every Flash model or version.
