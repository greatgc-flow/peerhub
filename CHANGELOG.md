# Changelog

All notable changes to PeerHub are recorded here, following
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
PeerHub remains on 0.x; breaking changes are called out explicitly.
Historical entries are reconstructed from Git tags, commit subjects and PR titles;
they do not claim new validation or publication evidence.

## [Unreleased]

## [0.47.32] - 2027-01-02

- Detached run results are withheld when the receipt cannot be matched to its reserved invocation and submitted prompt. Prompts containing a BOM, CRLF or lone CR remain readable by run ID when the receipt matches (#1470).
- The Windows Codex workspace check uses the system command interpreter and identifies an unavailable interpreter as the reason for refusing the ask (#1472).
- Claude account checks share one deadline across discovery and both auth attempts; an unconfirmed probe exit keeps scratch and blocks launcher reuse. Cancellation during launch setup preserves prior account and quota readings (#1484, #1459).

## [0.47.31] - 2027-01-02

- CX parse errors now name unknown items that started before the reply failed to parse (#1475).
- Antigravity recognizes the zero-work invalid-model result and reports zero-work `/credits` errors as unavailable (#1478).
- Local ask errors include the extended SQLite code, selected store and known send state (#1438).
- The `exclusive_root_refused` guidance explains hard links in local Git clones and the shared-clone workaround. Permissions guidance covers CX delete limits (#1461, #987).
- Record fixed failure diagnostics for Claude quota collection, including the phase of a timeout.
- Share automatic quota retry cooldowns across dispatch and monitor, including when saving a capture fails.
- Claude quota reads allow 120 seconds by default. Ask dispatch and monitor frames continue during automatic quota collection, and monitor shows when a read is still running.
- Single-cycle monitor watches read committed quota evidence. Run `peerhub observation refresh` to collect fresh readings explicitly.
- Clarify which monitor options apply to automatic refresh during multi-cycle terminal watch.
- The `peerhub observation refresh` help lists the default probe timeout of 120 seconds for Claude and 15 seconds for other providers.
- `diag --plan` reports the first eligible PACE retry instant in JSON and retains the ceiling-expiry condition when a quota reset coincides with it. (#1468)
- The quota report uses the stored refill baseline for open-window PACE, and `diag --plan --brief` shows the baseline with eligible pools.
- The plan and monitor show a cache-expiry cue for eligible Claude leads. (#1295)
- Label the age of failed quota readings and show the recorded reason code and a retry command.
- Support JSON for default and pace `diag --plan --pick`, including the reason when no profile qualifies.
- Collect quota once per account when a refresh names both a peer and its alias, and show the result under both names.
- Require pre-release sign-off for the verified candidate commit and staged receipt before publication.
- Include prepared changelog entries and pending fragments in the pre-release report, and require a clean checkout with unchanged HEAD across collection.
- Document how to check the installed PeerHub version from a Windows source checkout.
- Save each monitor quota result as its provider finishes and stop promptly on confirmed agy token use, including at the final frame.
- Preserve agy exit grace for automatic quota probes and identify the slash command in token warnings.
- Clear a live retry after a newer complete same-account reading and keep quota report and plan pacing aligned after a slow refill capture.
- Monitor reports confirmed token use once and exits with code 1 even if its shutdown join is interrupted.
- Cancelling a watch leaves interrupted quota and account probes immediately eligible and preserves completed sibling readings.

## [0.47.30] - 2027-01-01

- Claude quota probes fall back to the system temp folder when the caller's temp folder is inside a project or cannot be used.
- Verify nonblank Codex replies with sub-agent activity and name the item type when the selected reply is missing or blank. (#1460)
- `peerhub result` reports delivery certainty, recorded failures and recovery guidance for held asks in the caller’s scope when looked up by prompt ID or STREAM@POSITION. The caller ownership guide explains how to read those asks after a session restart.

## [0.47.29] - 2026-12-30

- Calculate `diag --plan` retry PACE from the earlier of the reported window start and the measurement time. Preserve fractional seconds in JSON retry timestamps and round retry clocks up in text. (#1464)
- Fixed `diag --plan` skipping valid retry times shortly before a quota reset. Retry estimates now use the same refill baseline as the displayed PACE.
- Block companion Claude quota launches when a previous probe's tree exit becomes unconfirmed after scratch admission.
- Recheck the default Claude login after waiting for a companion probe to exit and count that wait against the probe timeout, including auth retries.
- Use the recovered absence's own freshness basis and clock skew in the human quota read model after an inconclusive retry.
- Verify the platform-sensitive marker inventory in the local pre-PR checks.

## [0.47.28] - 2026-12-30

- Isolate Claude Code quota refresh from project start hooks while preserving the selected login.
- Windows live verification covered the default Claude launcher. Native POSIX and other live launcher variants were not run for this release.
- Show the oldest fresh quota age once, keep verified stale low warnings until reset, replacement or invalidation, and show a busy cue when a status-line draw times out.
- Keep retired quota windows hidden through partial refreshes, preserve confirmed absences across aliases, and show each stale quota reading with its original age.

## [0.47.27] - 2026-12-29

- Read a Claude usage reset date that carries a year (`resets Jan 5, 2027, 10pm`), so the cc quota pools are measured again after a weekly reset whose next reset lies in the next year instead of failing with `claude_usage_unparseable`. (#1453)

## [0.47.26] - 2026-12-29

- Show compact LEFT and signed PACE together for each visible statusline pool, fitting the six-pool example on one quota row at 80 columns. (#1447)

## [0.47.25] - 2026-12-28

- Make every `peerhub explain` Avoid message name an action to avoid and put positive instructions in the recovery steps where needed. (#1439)
- Keep valid measurements when stored profile stats data has the wrong shape and report asks omitted or partly read because of invalid stored data in text and JSON (#1392).
- Host-upgrade resume instructions pin the published commit and show how to return to your branch afterward.

## [0.47.24] - 2026-12-27

- Report repeated Windows Codex sandbox startup failures even when the worker exits successfully. Verified read-only asks preserve a partial reply. Writable asks hold the stream and report cause-specific recovery advice.
- Explain when a shell may have dropped an empty CLI option value. Refuse blank `ask --stream` values with a usage error; omit `--stream` to select its default. Worker-exit recovery keeps its structured hint and adds same-store running-check and separate-work guidance to human stderr. (#1426)
- Report the Codex Windows `mxc` and `prefer_mxc` modes in `peerhub diag permissions`. Warn about fallback that may weaken network isolation and about MXC disabled in the configuration.

## [0.47.23] - 2026-12-27

- Keep ag read-only breaches in history across reruns, cache eviction and policy changes. Clear named breaches with a reason and a complete passing check.
- Every launch probe refuses to overwrite a damaged or unreadable results file and stops before launching.
- Report structured usage limits after tool execution in Codex, Claude Code and Antigravity ask results and receipts. Antigravity records the limit even if the stream remains uncertain, and third-party evidence gates the profile's third-party pool. A transient Claude Code throttle leaves the pool open (#1422).
- Keep read-only workspace verdicts and their recovery advice ahead of quota diagnosis. Preserve a settled Antigravity limit in ask results and replay, and use only the first nonblank terminal error line or first nonblank stderr line after tool execution (#1422).
- Keep a complete workspace comparison when a host-check retry is blocked before its turn. Document when the JSON workspace change count can be null or absent (#1402).
- On a narrow terminal the status line removes GPU, RAM, CPU and RUN from the right before it shortens context and the model name, and never removes model, effort or context; below their shortest form the line is cut at the right with a mark. Pool entries lose bars and pace before any pool is removed; healthy pools go before attention (`!`) pools, each from the end.

## [0.47.22] - 2026-12-26

- Run `peerhub probe --live --only ag.read_only_tools` once after this PeerHub upgrade to save a policy-13 PASS. The check is included in the installed package.
- A passing read-only ag check covers byte-identical executables. An eligible prior PASS can let changed executables run as unconfirmed. Diagnostics show the current state. Ask receipts and replay keep the notice even if a check passes before a denial continuation. A breach or unfinished check blocks identical copies, including when the check started over an older FAIL.
- The external write check requests the exact command and saves a detected breach immediately.
- Interrupting a check leaves it unfinished if the process tree is confirmed ended, both watched folders are unchanged and there is no breach evidence.
- Loading CLI help and running core commands works with extensions disabled. `peerhub probe` reports when its extension is unavailable.
- `peerhub probe --json` reports each check's status, evidence, and save state, with progress on stderr.
- Failed writable native asks now show Git workspace evidence before the recovery hint and include a workspace state in single-ask receipts (#1402).
- Writable cx asks combine workspace evidence across host-check retries. Writable added directories inside the scanned workspace no longer make that comparison incomplete (#1402).
- Withheld-reply receipts keep a bounded prefix of the first Antigravity sandbox bypass command when it would exceed the receipt limit.
- Read NVIDIA GPU utilization and VRAM in process for the Claude Code status line and monitor. Report used VRAM separately from driver reservations and round to whole MiB like `nvidia-smi`, with a bounded `nvidia-smi` fallback when NVML memory info v2 is unavailable.
- Give the Claude Code status line time to print `peerhub` when collection overruns its deadline.
- `show ask PROMPT_ID --full --json` now exits 3 for eligible held prompts and returns the incomplete-reply diagnosis with a null response. Pollers previously received exit 1 for these prompts.
- Incomplete asks now explain why PeerHub withheld the reply and whether reply text was found. Fresh asks and same-request replays show the same stored diagnosis, and receipts keep its code and prompt reference.
- Withheld replies include a next step. When wrapper output breaks JSON capture, the next step is to fix stdout before asking again. Receipts retain the sandbox-bypass warning when it fits within the size limit.

## [0.47.21] - 2026-12-26

- `peerhub explain orchestrator-check` says that a Claude Code subagent started without a model runs on the lead's model, so name a model on every delegation.
- `peerhub explain store-and-upgrade` says that the backup copies of the store made before an upgrade are not deleted by PeerHub and when to delete them.
- Fixed CX startup error notices before the first `turn.started` so they no longer mark an intact reply and its usage as unattributed.
- Show how many running asks belong to the Claude session in the status line and to the identified caller in the diagnostic plan.
- Use one compact format for token counts and byte sizes, with uppercase units and counts such as 1M instead of 1000k.

## [0.47.20] - 2026-12-25

- One command, `peerhub statusline install`, adds a status line to Claude Code. It shows model and effort, context, quota pools with pace in the monitor's order and colors, running asks, and CPU, RAM and GPU readings of the host.
- Limits: a draw can take about a second on a large store, because it reads the same sources as `peerhub monitor`. A quota reading is only as new as its last observation, and a stale one is dimmed and shows its age. GPU readings cover NVIDIA cards only. `--format` and `--project` are not there yet.
- Added a Claude Code status line that uses the monitor's quota facts, wraps related pools together, and samples CPU, RAM and GPU directly on each draw.
- Added `--max-lines` for quota rows and a 2.5-second draw deadline, including stdout.
- Added Claude Code settings management that records the absolute launcher, checks ownership, and preserves the surrounding settings bytes.

## [0.47.19] - 2026-12-25

- Fixed: the pace, margin and exhaustion of `diag` and `monitor` are right after a quota pool is refilled inside its window, and `diag --plan` says where the line starts (`paced from ...`).
- Fixed: a refused or withheld ask says why and what to do next; a refused read-only baseline names the file or folder that broke the limit.
- New: `peerhub profile stats --since 24h` reports recent asks only.
- Fixed: a failed `ag.read_only_tools` check now reports command output it saw, and the saved result records the model and launch options it ran with.
- Known limit: reviewing a big folder with a read-only `cx` ask is still refused (#1366), and a later passing `ag.read_only_tools` run still replaces an earlier failed result, so read a FAIL before you run the check again (#1369).
- Not in this release: the shared status line.
- The cx prompt now says that on Windows Git Bash may fail to start inside an ask (Win32 error 5) and that PowerShell is the way then (#1367).
- Unsafe config file refusals group writable accounts by path and show separate counts for omitted accounts and paths (#1373).
- The ag read-only check reports command output seen on failed refusal turns and saves observed model names and the read-only launch options for each executable (#1370, #1372).
- The collaboration guide shows how a caller that detaches `peerhub ask` learns that it ended: the wrapper records the exit code in a log per launch.
- Ask failures with an existing error, confirmed pre-start refusals, and CLI exceptions include a recovery hint in structured output. A refused read-only baseline names the file or scanned folder that broke the limit. A reply withheld after a workspace change has dedicated guidance (#1366, #1381).
- PACE, margin and exhaustion in `diag` and `monitor` are now right for a pool that was refilled inside its window: the even line starts at the refill, and `diag --plan` says so (`paced from ...`; `pace_since` in JSON). (#1368)
- Added `peerhub profile stats --since DURATION` to report recent ask measurements, with periods such as `90m`, `24h` or `7d` and optional `--class` filtering.

## [0.47.18] - 2026-12-25

- New: `peerhub download ID` saves the files that a verified reply lists (saving on Windows), `peerhub temp` lists PeerHub's leftover temporary folders, and a writable `cc` ask on Windows takes read-only input folders with `--read-dir` (Claude Code 2.1.357+).
- Fixed: the `ag.read_only_tools` check now repeats a step, instead of failing at once, when agy records a refused command without its error text (#1365); a writable `cc` ask no longer allows `git mv` out of the workspace through a link.
- Not in this release: the delete half of #987, and the marking or removal of temporary folders (#1375); `peerhub temp` only lists.
- Known limit: after a quota pool is refilled inside its window, the pace, margin and exhaustion of `diag --plan` can be wrong until the window resets (#1368). Judge by `left` and recent use.
- Known limit: a later passing `ag.read_only_tools` run still replaces an earlier failed result, so read a FAIL before you run the check again (#1369). A check that is killed or cannot save no longer leaves an old PASS. The repeated step was not exercised in a live run.
- Provider versions measured for this release: Claude Code 2.1.358, codex 0.180.0 (unchanged since 2026-12-23) and agy 1.6.4. Not run again on agy 1.6.4: a bypass on a resumed or writable turn, a `BypassSandbox` run inside a subagent, a `swarm` turn, and the comparison of stream and database command counts over several asks.
- Add `peerhub temp [--json]` (#1285, #1376) to list matching temporary names, sizes and ages without selecting a store.
- Expanded the collaboration, batch, workspace pact and upgrade guidance with lessons from shared-host work (#1334, #1335, #1339).
- An invalid subcommand suggests the full help command when its name matches exactly one listed command elsewhere. Profile resolution and `explain` identify names retired by a release (#1335).
- When more than five resume hints are available, `update --plan` shows their total and lists the five most recent, newest first. Use `--json` for the full list (#1349).
- Store-wide `diag health` (without `--stream`) shows when the last record was appended and, when `PEERHUB_DB` selects the store, may hint at another store that it hides (#1341).
- Documented how to move from a shared store to one store per project, without moving anything, with a launcher check and the way back (#1341).
- New command `peerhub download ID` (#987, #1363): it shows the files that a verified reply lists and, on Windows with `--to DIR --host HOST`, saves them over HTTPS in a new folder with a receipt that holds each SHA-256. Nothing is saved until the owner lists folders in `<config home>/download-roots.toml`. The text for the brief, the limits and the reasons: `peerhub explain download_refused`.
- `host-checks.toml` and its approval record are now read by the same stricter reader as `download-roots.toml` (#987). A config home at a relative path or on a network drive, and a file that another program holds open for writing, are refused as `allowlist_unsafe`; before, they were read. A refusal for access rights names the writable path and the account, and says what to change.
- On a writable `cc` ask on Windows with `launch_options.cc.add_dir` on, the `ask` warning about paths outside the workspace now recommends `--read-dir DIR` for folders that are only read, before `--add-dir DIR` for folders that may also be changed, and counts the `--read-dir` folders of that ask as granted, naming them in its scope text. Every other ask gets the warning as before (#997).
- `peerhub ask cc --writable --read-dir DIR` (Windows, Claude Code 2.1.357+) adds Claude Code file-tool rules for an input folder outside the workspace, subject to managed policy: its file tools may read there and are refused edits, by the folder's full path. It is not a sandbox: scripts are not limited (#997).
- The `ag.read_only_tools` check no longer fails when agy records a refused command without its error text (#1365, #1374). It repeats that step, at most three times in a run; only a turn with the full refusal proof passes.
- The `ag.read_only_tools` check compares its workspace and outside folder after every agy launch, saves FAIL before the first launch and replaces it only by a complete PASS, and runs once at a time per config folder. Its FAIL text gives the reason and the next step.
- `ag --web` is set up to search only: PeerHub no longer configures `read_url_content`, and the documents and the peer's `WEB:` line say that there is no page reader. Observed with agy 1.6.1 and 1.6.3 on one Windows PC: agy logged that the tool is deprecated and has no effect. For work that needs a page, use `cx` or `cc` with `--web`, or put the page text in the prompt (#1347).
- A writable `cc` ask no longer allows `git mv` through a symlink or junction. Before, the gate checked only the text of the command, so with a junction `j` in the working directory that led outside it, `git mv b.txt j/b.txt` was allowed and moved the file outside the workspace. Each operand written in the command is now checked on disk under the ask's directory, as `rg` paths are, and any link on the way is refused, also one that stays inside the workspace. A granted Git command now also refuses a word that begins with a dash after `--`, which Git reads as a path. Read-only asks never had `git mv`. This limits the granted command only: scripts that the peer runs can still write outside the workspace.
- `docs/commands.md` has a "For scripts" section: read `diag --plan --json --brief` by the names in `pool_cols`, not the columns of the text table.
- Packaged observed versions are now Claude Code 2.1.358 and agy 1.6.4 (defaults `2026-12-25.1`). The `ag` bypass check reads agy 1.6.4 records. No model, effort or pool changed.
- `ask --response-out`: when the reply file cannot be written, the result now carries the error's code (`response_output_code`, for example `winerror_32`). On Windows, a replace that fails with error 5 or 32, as when another program holds the file, is tried again for up to two seconds before the ask fails.

## [0.47.17] - 2026-12-23

- Maintainer tools (#1333): the pre-release report, the CLI surface scan, the event-shape version check and the model ping give a provider version or help command 60 seconds and one retry after a timeout. The first two show the limit when both attempts time out.
- A cc peer can again search for words with a capital O after an option, such as `git grep -n TODO`. The rule against `git grep -O` matched them too (#1342).
- `ask` prints its warnings before dispatch about inlined queries over 64 KB, Python site imports, an unreadable `.venv` base interpreter, paths outside readable roots, nested Git repositories and stale pool readings by one rule (#1342; machine load notices are unchanged): on stderr, except with `--quiet` or `--response-out`. Plain `--json` also prints them on stderr and records them in the JSON `stderr` field. `--json --quiet` keeps them in that field only. `--final-only` always prints them, because its output has no field for them. The warning about an unreadable `.venv` base interpreter is now printed too, not only stored in the JSON.
- The cc quota probe runs `/usage` with `--no-session-persistence` to avoid saving a Claude Code transcript (#1344). PeerHub leaves earlier transcript files in place.
- Documented Codex 0.180.0's automatic approval review default for eligible workspace-write sessions and PeerHub's existing `approval_policy='never'` pin. [Codex adapter](docs/adapters/cx.md)
- Recorded one writable ask in the elevated Windows sandbox on Codex 0.180.0. It ran pytest and Git status inside the workspace, and an outside write was refused. The approval reviewer setting was not tested on 0.180.0. [Live check](docs/model-profiles/live-check-2026-12-23.md)
- cc briefs and Bash denials now give supported Git commands, including a full HEAD lookup.
- Standalone read-only cc and ag asks warn before launch when the workspace has no `.git` entry and a direct child directory has one. Symlinks and other reparse points are excluded.
- Outside-root warnings suggest `--add-dir` when it can open reads and mention possible writes on writable asks.
- Packaged model defaults `2026-12-23.1`: the observed versions are now Claude Code 2.1.357, Codex 0.180.0 and agy 1.6.3, which clears their version drift alerts. All three passed the event-shape probe and every packaged cc, cx and ag profile answered on them; no model, effort or pool changed ([live check](docs/model-profiles/live-check-2026-12-23.md)).
- The ag sandbox bypass check now reads agy 1.6.3 conversation records. It was measured live, so sandboxed asks on 1.6.3 can be `verified` again instead of `unverified`.
- In four read-only `--web` asks on agy 1.6.3, the model listed `search_web` and omitted the configured page reader (`read_url_content`). [Open issue #1347](https://github.com/greatgc-flow/peerhub/issues/1347)

## [0.47.16] - 2026-12-23

- `diag --plan --class` and `profile stats --class` read the evidence of that class only. On a store with 17,000 asks the statistics for a rare class take 0.7 s in place of 8.4 s.
- Changed: `followup list` and `record read` of an unknown stream are `stream_not_found` with exit 1 (before: exit 0 with an empty answer).
- Changed: `offset get`, `offset advance`, `record append` and `stream create` report an unknown stream or peer as `stream_not_found` or `peer_not_found` (before: `delivery_failed`); exit 1 is unchanged. With `--json` these commands, `followup list` and `record read` print `{"status": "NOT_FOUND", "error": {...}}`.
- Changed: without `--json`, a refused `result` or `diag health --stream` lookup writes nothing to stdout; the exit code is unchanged.
- Changed: a locked store is `storage_busy` with exit 4 in every command without its own per-row or in-report status, except `store retarget`, which keeps `store_retarget_failed` (before: `delivery_failed` exit 1; `monitor repair`, `diag integrity` and `update --plan`: `storage_corrupt` exit 4; `session list`, `session show` and `monitor open`: `diag_unavailable` exit 4).
- Changed: SQLite sidecar files that stay are the new code `store_unsettled` with exit 4 (before: `update --plan` `storage_corrupt`, `diag --stale-roots` `diag_unavailable`), and a store that changes during a `--stale-roots` read is `storage_busy` (before: `diag_unavailable`). Both `--json` reports add `error_code`.
- `update --plan` retries a locked or changing store up to four times and never reports `READY` from such a read.
- An argument the parser rejects names the command's `--help`.
- A refused retry of a stored ask says that the prompt is stored and whether an earlier attempt may have run; a closed follow-up or detached run prompt is no longer to be sent again with a new request ID.
- The full `ASK-RESULT` line shows `started_at`, and `ask --json` of an executed ask adds `started_at` and `ms`.
- A receipt shows why a writable Windows cx ask had no test scratch (`scratch_unavailable`, `test_scratch`; batch rows too), and for cc which denied file paths lie outside the granted roots (`denied_outside_roots`). A `NotebookEdit` denial now names its path.
- A held ask whose own prompt is stored reports `prompt_stored: true` (before: `false`), and names it in `evidence_ref` when the held turn is its own.
- `run`'s disabled message, `sandbox grant-read` help and `diag --plan` help no longer carry internal or incomplete wording.
- Changed: `ask --dry-run` answers what the ask would answer on a stream with earlier work, and writes nothing. Where it previewed a clear run for an ask that is refused, the exit code is now 1 (before: 0): a failed or unused retry, a cancel, a stored result not yet acknowledged, a record without an `ask:` key ahead, a provider job with no verified exit, or a claim by an initial downstream ask.
- Changed: the preview says that the ask would store a prompt and queue it, where it said that nothing was stored; `processed_status: would_run_earlier` is new and comes only from a preview.
- A preview of a request whose stored result is not yet acknowledged reports `replay: true`.
- `pending_earlier_record` with `processed_status` `truncated`, `incomplete`, `paused` or `cancelled` carries no recovery code: this prompt did not run. Except: `paused` behind a turn that may have run keeps `ask_blocked_uncertain`.
- `diag --plan`: a `POOL` row under a scoped parent shows the usable share and its reset, with a note below (#1278). The summary without a monitor frame shows the same share.
- `diag --plan --json --monitor summary` and `--brief`: `action` is the plan row's unless the monitor says `refresh`, so `ok` or `use` can become `rest`, `wait` or `ok`.
- `diag --plan` adds three kinds of line: the parent note, a legend for `rest` and `wait`, and `SKIP` with the reasons profiles were skipped beside a pick. Match the `PICK` prefix; `USABLE` stays last.
- `diag quota`: `effective` is absent when the parent or the pool's own window has reset or the parent reading is only historical, and present under `--pool` and `--max-age-seconds`.
- The reset-credit text changed: `diag quota` prints `reset_credits=N` in place of `available=N` under a new heading, and bare `diag` prints `Reset credits cx:N available`. A script that matches the old text stops matching. JSON is unchanged.

## [0.47.15] - 2026-12-23

- `ask --deliver-followups` (opt-in): after a successful turn, the ask sends this caller's queued follow-ups for the stream as one more turn with the same options and within the same total limit, and prints a `FOLLOWUP-RESULT` line. Without the flag nothing changes for an ask (#681).
- `run work` now delivers an entry queued behind the newest clean turn even when an earlier delivery ran under another binding; such an entry was held `frontier_unrelated` before.
- A writable ask with its own temp folder now tells the peer, on fresh and resumed turns, that files the brief asks for go where the brief says, otherwise into the workspace, and that the temp folder is only for disposable files (#1304). This replaces the note that only `--exclusive-writable-root` asks had. Stored prompts and replay by request id are unchanged.
- An ask runs only its own prompt (#1308). A prompt whose ask stopped before the provider started is now closed, not run, by the next ask on its stream: that ask reports the record and request ID on stderr (and `closed_unstarted` in `--json`), and the closed request ID replays `failed_not_started`. This also applies to a prompt queued by `paused`: the first ask after the resume closes it, so send it again with a new request ID.
- Behind a retry of an uncertain ask that failed before start, or an unused `reconcile.retry`, a new ask now waits (`pending_earlier_record`, `blocked_uncertain`) instead of running that attempt; its message names the ways on.
- A `control.cancel` no longer releases a stream whose earlier attempt may have run: a retry that receives one while being prepared now reads `blocked_uncertain`, not `cancelled`.
- A prompt kept by `monitor abandon --queue keep` runs only on a retry of its own request ID; an ask with another ID closes it unrun.
- `resume_costly` now means a fresh session is at least 2x cheaper by a list-price estimate (cc and cx with a known model), not "over 500k input tokens"; sessions without an estimate get no warning, and `PEERHUB_REVIEW_RESUME_INPUT_TOKENS` restores the token rule (#1295).
- `ask --dry-run`, `diag health` and `session list` show the estimate as `resume_estimate`; the ask result carries it when resuming is costly (`resume_costly` or `review_resume_advised`).
- Fixed: a resumed cc ask showed no token count, or too small a one. Past cc asks now count in full too, so cc numbers rise (stats, monitor, resume advice), and JSON reports their usage scope as `delivery`, not `session_cumulative`. Monitor USAGE also counts a cc or API-peer session as the sum of its asks, not its last ask. A token count that misses some usage shows as a lower bound (`>=91,800`).
- `peerhub ask cx --writable --exclusive-writable-root DIR` (Windows) lets the turn write only in DIR, temp files included, and `peerhub ask PEER --capabilities --json` says whether a peer has the option (#1301).
- `peerhub diag permissions` on Windows no longer reports cx as OK whatever its sandbox mode (#1311). It names the `[windows] sandbox` mode of the cx home it reads, reports `unelevated` (no network isolation) as a finding and an unset or unrecognized mode as unknown, and gives the fix `elevated`. It exits 4 in those cases.
- `peerhub explain lessons --since VERSION` now also lists lessons changed since the last release, marked `unreleased`.
- Release preparation writes the release version into those lessons.
- Fixed: `monitor` sampled the first 100 stored sessions in stream-name order when activity and context were selected (the default), so SESSIONS, USAGE and CONTEXT could describe old work. The sample is now the most recently created sessions for every group selection, plus the running ones when activity is selected. Page cursors from an older version, including the integer `--session-before` value, are refused; take a fresh snapshot.
- Fix the expanded monitor RUNTIME line, which always read `current unknown / UNKNOWN`; it now shows the profile's current model and effort with their config layers, or why they cannot be read.
- The monitor footer reads `Coverage: partial` only when a read failed or was cut, no longer for an `UNKNOWN` or `STALE` value.
- A short monitor viewport keeps the LEADS and TOKENS headings, so those blocks can be reopened; a printed frame without a viewport now counts their rows in its hidden-rows line.
- A monitor `--expand` frame cut to the terminal height keeps the RUNNING heading and the first ask's state mark, cutting that ask at its end; further asks are shown whole.
- That frame drops the coverage footer before it drops any detail row.
- `diag --plan` and the monitor read quota history much faster (#1299). An existing store gets an index at the next command that saves an observation, for example a quota reading. Building it takes about a second on a large store; until then these reads can be slower than before.
- Quota, account and version probes read CLI output as UTF-8, not the host code page.
- A startup notice before a CLI's version line no longer hides the version. When two lines that start like a version line name different versions, no version is reported instead of the first one.
- A relative `PEERHUB_*_BINARY` such as `./codex` launches that file instead of a same-named program on `PATH`.
- A translated "not a git repository" message no longer fails the read-only submodule check.
- A launcher banner before a pretty-printed JSON reply no longer discards the reply. A banner that is itself a one-line JSON object is still read in its place.
- On POSIX, probe cleanup also ends child processes left behind by a probe that has already exited.
- On POSIX, a Git worktree path with non-UTF-8 bytes no longer fails scratch allocation.
- On POSIX, scratch allocation no longer writes a probe file into a temp directory inside the checkout, and skips a temp directory it cannot write to.
- Read-only asks: the baseline refusal now names its cause, limit and next step, deadline hits are recorded as `time_limit`, and a snapshot uses about 20% less CPU time.
- Read-only asks on a busy host (CPU 80% or more) now allow 60 s a snapshot instead of 30 s; ask and batch leases are 90 s longer. To tell a busy host, PeerHub samples the CPU for 0.25 s before each snapshot, about 1 s per read-only ask and folder.
- `diag --plan`: when nothing is pickable, `next` now gives the earliest time PICK would choose a profile if nothing more is used, as `not before ... (in ...)` or `resets ...`, with `next.not_before` in full, summary and brief JSON (#1283). `next` can change from `unknown` to `wait` with a pool, a `rest` pool shows an earlier time than its reset, and `next.reason` then holds the time instead of the skip counts, which stay on the `PICK` line.

## [0.47.14] - 2026-12-22

- Remove Windows per-ask scratch folders when Job Object accounting briefly lags behind worker exit; they were left in the temp folder.
- docs: `docs/permissions.md` records what the Windows Codex sandbox blocked (Codex 0.179.0, 2026-12-23): to one public host on TCP 443, `elevated` could not connect and `unelevated` failed only at TLS; both reached a listener on 127.0.0.1. Other ports, UDP and DNS were not tested.
- Security: cx asks no longer accept approval requests. With `approvals_reviewer = "auto_review"` in the user's Codex config, Codex could approve a command of a read-only ask and run it outside the sandbox. Writable asks can no longer escalate either, so work that relied on such an approval (for example network access) now fails.
- Fold 0.47.13 operational lessons into `parallel-quota`, `monitor-states`, `store-and-upgrade`, `discovery-commands`, `cc-allow-rules`, and `collaboration` (#1259, #1267, #1272, #1278). `instruction-diet` no longer advises a repo-local pytest launcher for headless cc. `parallel-quota` now names `--max-pace-pp` and `--pace-until`.
- Check the model matrix pages and the packaged bench cards against the stored benchmark rows, and add an index of all measurements (docs/benchmarks/README.md).
- Added layered CLI model rates and measured benchmark cards (#1294), value PICK, and the shared DECIDE board (#1296). Monitor and plan show a recommendation by family, cost per task, score, duration, quota and blockers. The board includes host load and lead context size, honors temporary pace ceilings, and preserves pool priority on short screens. Expanded monitor and profile inspection show rate sources and dates.
- Aligned default PICK across plan and monitor views, compacted JSON candidate references, and applied active pace ceilings to unknown readings.
- Add a monitor field catalog (docs/monitor-fields.md) that lists each item's terminal label and JSON path and is checked against real output.
- Add concise onboarding for PeerHub leads and peers, and align review and hand-back instructions across the collaboration docs and CLI lessons.
- Add a peer feature matrix (docs/adapters/feature-matrix.md) that shows which peer supports what and is checked against the adapter code.
- Repin packaged profiles by measured quality and cost: `cc.effort` is Sonnet 5.6 medium, `cc.deepthink` is Sonnet 5.6 high (was Opus 5.5 medium), `cc.standard` and `cx.standard` run at medium, and `ag.standard` is Gemini Helium Low (was Hydrogen Low). Retire `ag.hydrogen` and `ag.helium`; use `--model` to reach their models. The `cx.deepthink` card now says to use it only after a verified miss at medium. Add a reusable measurement procedure with rates and results (docs/benchmarks/profile-matrix/README.md).
- Keep every message of a cx reply until the output limit is really reached. Messages past half of the limit could be dropped, and the ask failed with `response_output_failed` or was marked truncated.
- Read a provider reset such as `resets in 1h 30m` whole instead of as `1h`.
- Documented contribution rules from the 0.47.13 retrospective (#1288): group small fixes per area, run `ci_local pre-pr` before every push, `Refs #N` for partial fixes, review rubric per change type, reviewer exports include the code, and the known limits of cx resume roots.

## [0.47.13] - 2026-12-21

- Fixed CLI help, recovery guidance and command docs (#1267): `ask --dry-run` notes `read_only_workspace_contains_store` for read-only CLI asks, `ask --add-dir` states per-peer writability under `--writable`, `peerhub explain read_only_workspace_contains_store` gives concrete `--db`/`PEERHUB_DB` and `-w` recovery commands instead of pointing to itself, and `docs/commands.md` recommends `peerhub result ID --full` to retrieve a reply.
- cx writable resumes use the Windows Profile known folder when `CODEX_HOME` is unset. An unresolved profile, conflicting user configs, or a dangling `.codex` or `config.toml` link keeps only the ask's `--add-dir` roots and records `config_roots_unread` (#1259).
- Changed `diag --json` to emit the stream summary by default. Use `diag --json --all` to include the full stream list (#1267).
- Fixed `diag --plan` so PICK skips compatibility aliases and HOST shows a cached latest release only when it is newer than the installed version. `monitor --snapshot` and `diag --plan` use the pool reading's own age after a peer-wide probe delay caused by load (#1267).
- `peerhub monitor` keeps whole pool families visible on short terminals and keeps SYSTEM when both fit, even when that leaves no room for an omission hint (#1268).
- Release flow now ignores lease-active asks from other PeerHub installations when upgrading the selected host venv. Host asks, unknown ownership and truncated reports still defer the upgrade with a reason and resume commands (#1272).

## [0.47.12] - 2026-12-20

- Safety: read-only metadata probes now persist a delivery-scoped start marker (`workspace_probe_started`) before probing and their comparison outcome (`workspace_probe_finished`) as soon as the probe finishes, and pre-invoke cancellation reads that evidence inside its fenced `cancelled_before_invoke` write. A claim takeover between a mutating probe and cancellation settlement followed by a metadata cache hit now preserves the observed `workspace_changes` (and reports an unfinished probe as uncertain) instead of losing them (#1065).
- Safety: read-only workspace probe receipts merge persisted path identities before applying the 50-file display limit, so a claim takeover preserves the latest changes and total even when distinct paths redact to the same name (#1260).
- ag: on Windows, a read-only ask's gated stdin now stops when agy itself exits, not only when the job supervisor does. The supervisor reports the exit on a private pipe before it waits for remaining job members, so a descendant that still holds the inherited stdin cannot receive the prompt after a published init (#1057).
- Added `peerhub explain` guidance for detached runs, unavailable follow-ups, invalid monitor session cursors, unavailable result reads, and exhausted provider quotas.
- `peerhub sandbox grant-read --help` now names both groups that receive inheritable read and execute access, including the built-in Users group, and advises using it only for directories whose contents may be read by local users.
- cx: a resumed writable ask checks the workspace and every ancestor for `.codex/config.toml`, even above a project root marker. An ancestor outside the original marker-based scan is excluded when its layer and the user config have the same filesystem identity and both have nonzero inode numbers. A project layer or an indeterminate check, including a dangling `.codex` or `config.toml` link, keeps only the ask's `--add-dir` roots and records `project_roots_skipped`. A dangling link at the user config directory or file keeps only the ask's roots and records `config_roots_unread` (#1259).
- cx: a resumed writable ask no longer restores the user config's `writable_roots` when a project `.codex/config.toml` layer exists (Codex may replace them with it, and `exec resume` has no `--add-dir`): it passes only the ask's `--add-dir` roots and records `project_roots_skipped`. User roots are kept only when every project layer is cleanly absent. Filesystem probes on this path are tri-state (only a clean missing file or path counts as absent; any other error, symlink loop or non-regular file is indeterminate and also keeps the ask's roots alone), and relative `writable_roots` entries are skipped with a note (#1253).
- Monitor now shows CPU, available RAM, GPU and VRAM readings, and running asks by provider on one SYSTEM line above POOLS. Expanded SYSTEM adds the store volume's free and total disk space. Short frames give up SYSTEM and its omission hint to keep whole pool families visible.

## [0.47.11] - 2026-12-19

- Every agy launch PeerHub makes (ask, probes, version and catalog reads, quota reads) now first sets the modification time of agy's own `~/.gemini/antigravity-cli/last_check.timestamp`, so agy takes its 15-minute fast path and spawns no background updater. agy ignores `AGY_CLI_DISABLE_AUTO_UPDATE=1` on `-p` launches: a scratch copy of agy 1.6.1 spawned the updater without the stamp and did not with it. Nothing is created outside an existing agy profile folder. The owner's own `agy` self-updates are held back while PeerHub launches agy at least every 15 minutes (#1201).
- ask: a spent shared storage admission budget no longer makes later claim and connect steps fail at once with "database is locked", and a locked store now reports `storage_busy` (exit 4) with retry guidance instead of `ask_unexpected_failure` (#1246).
- cx: the Windows workspace probe timeout now scales with machine load, retries one clean timeout once, and `cx_workspace_unverified` names the cause (#1247).
- cx: a resumed writable ask now keeps the `[sandbox_workspace_write] writable_roots` of the Codex config (`CODEX_HOME`, else `~/.codex`). `codex exec resume` has no `--add-dir`, and the `-c` list PeerHub passed there replaced the config's roots, so a resumed turn lost write access a fresh one had. The `-c` list is now the config roots followed by the ask's `--add-dir` roots (never more); a config that cannot be read keeps the ask's roots alone and records `config_roots_unread` (#1250).
- Monitor quota refresh no longer stacks probes on a loaded host: while the store shows a peer's newest probes only failed, the watch waits 60, 120 then 210 seconds before probing again, across processes. Readings keep their age (#1245).
- An ask no longer refuses as uncertain ("orphan deadline reaper did not become ready") on a busy host: the reaper helper now has 30 s instead of 5 s to start, and still fails closed past that (#1241).

## [0.47.10] - 2026-12-19

- ag: the `--sandbox` bypass check now also reads the conversation databases of the subagents a turn starts (and their own subagents). A `BypassSandbox` run a child recorded is reported in `ag_sandbox_bypass` and in `ag_bypass_check.bypassed` with the child's `conversation` id, so a read-only reply is withheld as `ag_sandbox_bypass`. A linked conversation counts only when its first step names its parent. A delegating turn stays `unverified` (#1209).
- An agy `/usage` 5-hour window that lapsed after use is read again. agy 1.6.1 reports it as `remaining_fraction: 1` with no `reset_time`, which PeerHub treated as malformed: every capture after a lapse was incomplete, and the monitor and `diag` kept asking for ag refreshes until the pool was used again. Such a bucket now reads as a full window starting at the capture, as the 1970 reset of an unused pool already did; a bucket without a reset whose fraction is not exactly 1 still gives no reading (#1201).
- Continuous `peerhub monitor` watch no longer reprobes a peer every 60 seconds while its refreshes keep answering without a required window. Each further partial refresh in a row doubles the wait up to 210 seconds, the normal refresh age; any other refresh outcome retries after 60 seconds or clears the backoff (#1201).
- When a peer's newest quota capture is fresh but partial, `diag`, `diag quota`, `diag --plan` and the ask stale-pool warning mark each pool it left out as `not reported by the last refresh` and no longer suggest a refresh that would omit it again (#1201).
- cx: writable Windows cx asks can run one owner-approved host check after the turn (`peerhub ask cx --writable --expect-paths GLOB --host-check ID --host-check-arg NAME=VALUE`), for test suites that cannot pass inside the Codex sandbox. The owner lists exact argv entries with typed slots in `~/.peerhub/config/host-checks.toml` and approves them with `peerhub host-check approve`; every edit refuses the check with `allowlist_changed` until approved again. The check runs only on a tree that differs from the launch `HEAD` inside `--expect-paths`, with no changed or untracked execution-config file and no other live writable cx ask, at Low integrity in a kill-on-close job with an allowlisted environment and a private Low-labelled temp folder. The result (`host_check`: `pass`, `fail`, `skipped`, `refused` or `uncertain`, exit code, integrity, output tails) is recorded on the ask; `--host-check-retries N` (up to 3) resumes the session with a failed check's output. Off by default; see `peerhub explain host_check` (#1213).
- Safety: PeerHub's own Git reads (the workspace change checks, the read-only Git filter and submodule listing, the ask scratch placement, the cc rules copy and store discovery) now start Git by absolute path: the first `git` on an absolute `PATH` entry that lies neither inside the current folder nor inside the workspace or an `--add-dir` root of an ask running in the same PeerHub process, also once links are resolved (a current folder that is a drive root excludes only itself). Git runs from its own folder, with `-C` naming the repository. Before this, they started the bare name `git`, so on Windows a `git.exe` that a writable peer left in the current folder (often the workspace) could run as the user. A Git installed inside the current folder, such as a per-user Git when PeerHub runs from the home folder, is no longer used. Without a usable Git, a read-only ask is now refused before launch (`cannot list the Git filters to disable for this read-only ask: git was not found on PATH ...`) instead of running with no filters pinned, and the other reads report Git as unavailable. On Windows the `peerhub` command also sets `NoDefaultCurrentDirectoryInExePath=1` at start-up, which peers inherit (#1233).
- Safety: PeerHub's own Git reads (the workspace change checks, the read-only Git filter and submodule listing, the ask scratch placement, the cc rules copy, store discovery and the host check) now run with the repository config a writable peer can edit neutralised. Before this, a filter driver, `core.fsmonitor`, `diff.external`, textconv or a hook planted in `.git/config` or a linked worktree's config could run as the user when PeerHub ran `git status` or `git diff` in the workspace. Inherited `GIT_*` variables no longer apply to these reads, every program-starting setting is pinned off (transports also by an empty `GIT_ALLOW_PROTOCOL`, which outranks `protocol.<scheme>.allow`), replace objects are ignored, and each configured filter driver is pinned off by name, with the read failing closed when the drivers cannot be listed or change during it. A workspace with `.gitmodules` now reports its change comparison as incomplete, because PeerHub no longer starts Git inside a submodule (#1236).

## [0.47.9] - 2026-12-19

- ag: the bypass check now remembers delegation across asks. Every ag stream ask, with or without `--sandbox`, stores its delegation signals in its result (`ag_delegations`), and a resumed ask's check reads those of every earlier turn of the session from the Bridge store. A delegation an earlier ask saw only in its stream now keeps every later turn of that conversation `unverified`, and a later read-only reply is withheld as `ag_subagent_unverified`. The memory fails closed: an earlier turn without a readable record reports the signal `earlier_turns_unknown`, so a read-only ask resuming a conversation whose earlier asks ran without `--sandbox` before this version is withheld; start a new stream (#1209).
- docs: the ag adapter page notes that agy 1.6.1 read-only asks cannot read absolute paths outside the workspace and `--add-dir` roots, and that every `--add-dir` root is watched by the read-only `workspace_changed` check, so add only roots that do not change during the ask.
- ag: the bypass check now reads delegation from its shape, not only from the delegating tool names. A stream step or a conversation record that names another agy conversation (a renamed or new delegating tool included) reports the signal `linked_conversation`, so the check is `unverified` and a read-only reply is withheld as `ag_subagent_unverified`. The resume baseline also keys each `run_command` call by a digest of its arguments: a call the baseline read that is later found with other arguments makes the check `unverified` (`conversation record changed after the baseline`), and its bypass record is reported again (#1209).
- `ag.effort` now uses Gemini Helium Medium (`gemini-helium-medium`) instead of Hydrogen Medium (defaults `2026-12-19.3`). In three paired rounds on the regex, interpreter and review benchmarks it lost no case or defect that Hydrogen Medium found and was faster; Hydrogen Medium crashed on the regex task in two of three rounds. `ag.helium` now pins Helium High, and `ag.deepthink` stays Neon Medium. The `ag.hydrogen` card now records two crashes in five regex runs. See `docs/benchmarks/helium-paired-2026-12-19.md`.
- ag: when agy ends a turn at a provider usage limit after tool steps ran (for example `5-hour third-party usage limit reached ... Resets in 2h53m9s`), the ask now settles as `incomplete` instead of staying `uncertain` and blocking its stream, provided the stream is fully validated (every step known, finished and contiguous; the limit on the first line of agy's error or stderr; the init session and agent match) and the whole process tree is proven gone. Otherwise it stays uncertain. `batch` reports it as `FAILED` with reason `incomplete:usage_limit` (quota was spent, so it is not `quota_refused`). The reply is withheld, `refusal_reason` and `reset_time` name the limit, and a read-only ask still gets its workspace and sandbox-bypass checks: a failed check ends the ask with that check's error (`workspace_changed`, `ag_sandbox_bypass`, `ag_subagent_unverified`, `workspace_check_unavailable`) instead. PeerHub records a `provider_refusal` reading for the profile's pool (`3P-5H` for `ag.opus`), so later asks on that pool are refused until the reset, and profile stats count the ask as `failed/quota`. A limit before any tool step stays `not_executed`. The `<N>-hour` and `<N>-day` `third-party usage limit reached` texts are now recognised as usage limits everywhere (#1226).
- `batch run --dry-run` warns with `third_party_parallel` when two or more tasks can run at once on the ag `3P-5H` pool. On 2026-12-19, one `ag.opus` review with 300–450k input tokens used about 30 pp of `3P-5H` and 15 pp of `3P-7D`, and three parallel `ag.opus` reviews emptied `3P-5H` in about four minutes (docs/adapters/ag.md#third-party-cost, #1201).
- The `gemini-helium-*` pool mapping (G-5H, G-7D) is confirmed: on 2026-12-19 the 3P pools stayed flat over 17 Helium runs while G-5H fell (#1201).
- Per-ask pool deltas (`profile stats` `pool_delta_pp`, `bridge_ask_pool_deltas`) are written again. An uncertain delivery whose invoke marker predates `quota_invoked_at` had no start time, so it counted as a call that never ended and blocked every later delta of its provider. The shared store had 0 rows. Such a call is now dated by its session call or, failing that, by its prompt's append time. On a copy of the 2026-12-19 store, 25 of the last 600 terminal asks would get a delta; most others overlap a genuinely parallel ask on the same pool (#1226).
- ag: a read-only ask now runs a per-ask custom agy agent that is offered only `read_file`, `run_command` and `command_status` (plus `search_web` and `read_url_content` with `--web`), so agy no longer offers it web search without `--web` or the delegating tools (`invoke_subagent`, `browser_subagent`, `manage_subagents`, `run_workflow`, `send_message`, `define_subagent`). The agent file is written into its own folder inside the ask's private settings directory; only that folder is added with `--add-dir` (settings.json is not), and `--agent` selects it; the prompt is sent only after agy's `init` names that agent. agy fixes a conversation's tools when it starts, so read-only ag sessions start a fresh conversation once after the upgrade, a read-only ask without `--web` never resumes one begun with `--web`, and a resumed conversation that began without the agent stays covered by the fail-closed bypass check. Writable asks are unchanged. The read-only probe policy is now 12: rerun `python -m tools.cli_option_probe --live --only ag.read_only_tools` for each agy executable (#1209, #1162).
- Executable fingerprints are now version 2 and include the device and file ID, so two executables whose paths differ only in case, with equal size and mtime, no longer share a read-only ag probe PASS, cc or cx instruction evidence or a profile verification. A PASS saved under the old fingerprint is refused, not migrated, and must be probed again. Profile verifications made before the upgrade show `executable-changed` until they are verified again. An executable on a filesystem without file IDs cannot be fingerprinted: read-only ag refuses it, `tools.model_ping` records no CLI identity for it, its profile verification cannot reach `verified`, and its cc or cx instruction evidence is collected every run instead of cached (#1212).

## [0.47.8] - 2026-12-19

- agy 1.6.1 support: the sandbox bypass check now reads 1.6.1 conversation records (measured: same layout as 1.6.0; stream and database counts agreed, and a `BypassSandbox` run was detected and withheld). The `ag.read_only_tools` probe and the ag event-shape probe passed on 1.6.1 unchanged. Packaged model defaults `2026-12-19.2` advance the observed agy version to 1.6.1 after all agy profiles returned exact PONG.
- New opt-in profile `ag.helium` (Gemini Helium Medium, `gemini-helium-medium`, new in agy 1.6.1): not a default and not a top tier. One run each scored 115/115 on the regex benchmark in 90 s, 98/100 on the hard benchmark and 18/18 on the review benchmark. The four `gemini-helium-*` slugs are registered with inferred Gemini pools.
- The sandbox bypass check now treats agy's `swarm` tool as a delegation, like `invoke_subagent`: a turn that spawns swarm workers is `unverified` and a read-only reply is withheld (`ag_subagent_unverified`). agy offers `swarm` to the model without listing it in the stream's tool list, so before this such a turn could read `verified` while a worker's commands were never checked (on 1.5.32 and 1.6.0 too).
- On Windows, every synchronous provider probe now runs in its own kill-on-close Job Object: `agy -p /usage` and `/credits` from a single-peer `observation refresh`, the pre-ask dispatch refresh and an account read without options, the quota capture's `--version` read, and the `agy models` / `codex debug models` catalog read. The whole process tree, including a background self-updater agy starts, now ends when the probe returns, so an updater can no longer outlive a short probe and replace agy (#1201). On a Windows host where a probe cannot be started suspended (no `NtResumeProcess`), these probes now fail closed instead of running uncontained. On every platform the catalog read now drops `PEERHUB_PEER` and `PEERHUB_STREAM` from its environment, as the quota probes already did (#514).
- Packaged model defaults `2026-12-19.1`: the observed claude version is now 2.1.353, which clears the cc version drift alert once the host runs it. Claude Code 2.1.353 passed the event-shape probe, all four Claude Code profiles returned exact PONG from the requested model on 2026-12-19, and its CLI surface changed only in help text: `--strict-mcp-config` now keeps built-in MCP servers, and `plugin disable --all` leaves default built-in plugins on. With PeerHub's flags the init event still lists no MCP servers, skills or slash commands (see the [live check](docs/model-profiles/live-check-2026-12-19.md)). No model, effort or pool changed.
- The shared CLI version cache and the ag transport cache now also key an executable by its device and file ID, so two executables whose paths differ only in case (in a case-sensitive Windows directory) with equal size and mtime no longer share one cached version or transport. On a filesystem that reports no file ID, the version and transport are probed each time instead of cached. The caches move to new namespaces, so each executable's version and transport are probed once more after the upgrade (#1204).

## [0.47.7] - 2026-12-19

- agy 1.6.0 support: the `ag.read_only_tools` probe and the stream parser read 1.6.0's `unsandboxed` command refusal and configured command deny (before this, the probe failed on 1.6.0 and a configured command deny produced no `command` denial). The sandbox bypass check now reads 1.6.0 conversation records (measured). A subagent's calls are not covered on any version (#1206). Packaged model defaults `2026-12-18.3` advance the observed agy version to 1.6.0 after all seven agy profiles returned exact PONG (#1199).
- ag: the sandbox bypass check no longer reports `verified` for a turn that ran an agy subagent (`invoke_subagent` and the other delegating tools), whose commands agy records only in the subagent's own conversation. Such a turn, and every later turn of a conversation that delegated, is `unverified` with `subagents` named, and a read-only ask withholds its reply with status `ag_subagent_unverified` (#1206).
- ag: a bypass check that cannot read every row, or whose stream is unreadable, still reports each bypass the readable records prove, so a read-only ask withholds its reply instead of delivering it as merely unverified.
- `peerhub diag` and `peerhub diag --plan` now show display-only alerts about agy self-update. `ag_self_update_staged` means a self-update staging file (`.new`) sits beside an agy executable that an ask or a quota probe would launch. Only the real executable's folder is checked. `ag_self_update_unchecked` means diag could not fully inspect agy: a link, a batch launcher, a broken override or an unreadable `.new`. `ag_version_unmeasured` means an agy executable's own cached version is not one the read-only bypass check has measured. Collecting the alerts launches no process. `diag --plan --pick`, text `diag --plan --brief` and `diag --plan --all` omit them. agy 1.5.32 starts its background updater on `-p` launches, PeerHub's `-p /usage` quota probe included, even with `AGY_CLI_DISABLE_AUTO_UPDATE=1` set. `docs/adapters/ag.md#self-update` describes a per-user block that the owner applies by hand (#1201).
- `peerhub diag running` now lists live reaper processes (orphan-deadline observers) for the store in a `reapers` list and a text REAPERS section, so they are no longer mistaken for providers. Each entry shows the delivery, age, latest exit time and whether its delivery still runs. On Windows it also shows whether the reaper sits inside an ask's provider job and so keeps that job non-empty. A failed process scan sets `reapers_error` (reapers unknown, not none). The section is display only: job-empty checks, reaping and claims are unchanged (#1140).
- `peerhub diag --plan --json --monitor summary` now carries the `helper_python` key (`class` and `path`, as in `--brief`) when PeerHub runs on an embedded Python whose `._pth` imports `site`, like the other diag JSON views.
- Packaged model defaults `2026-12-18.2`: the observed Codex version is now 0.179.0, which clears the cx version drift alert. Codex 0.179.0 passed the event-shape probe, its new CLI flags (`exec --subagents`/`--no-subagents`, `app-server --log-dir`) touch nothing PeerHub passes, and all four Codex profiles returned exact PONG with the requested model and effort on 2026-12-18 (see the [live check](docs/model-profiles/live-check-2026-12-18.md)).

## [0.47.6] - 2026-12-18

- `peerhub ask` argument errors (for example an `--add-dir` that is not a directory, or an unknown option with `--json`) now carry guidance `invalid_arguments` instead of `ask_unexpected_failure`, so the next step is to fix the argument rather than inspect `peerhub diag health`. The exit code (2) and `error.code` (`invalid_arguments`) are unchanged, and `ask_unexpected_failure` now documents exit 1 only (#1061).
- `peerhub explain cc-allow-rules` no longer advises a `Bash(peerhub:*)` settings rule for headless cc denials: as `docs/adapters/cc.md` says, editing Claude Code settings does not widen the PeerHub grant, so the lesson now says to rephrase the ask to a granted form or use a writable ask (#1145).
- `docs/adapters/ag.md` records how agy selects the effort: the packaged ag profiles pass an effort-suffixed slug (such as `gemini-4-hydrogen-low`), which agy 1.5.32 resolves to that effort, so the agy 1.5.31 change that gives a bare model slug the server's default effort does not affect them. A suffixed slug with a different `--effort` is rejected by agy (#1145).
- cc adapter docs now list workspace scripts (`python <relative>.py`) and workspace modules (`python -m <workspace package>`) in the read-only and writable cc grant, and no longer advise a `Bash(python pt.py:*)` settings rule, which never widened the grant (the script grant already covers a `pt.py` launcher). They also note that since Claude Code 2.1.347 bound accounts (`CLAUDE_CONFIG_DIR`) no longer load `~/.claude/CLAUDE.md` (#1145).
- Packaged model defaults `2026-12-18.1`: the observed claude version is now 2.1.352, which clears the cc version drift alert. Claude Code 2.1.352 passed the event-shape probe, its CLI surface changed only in the version line, and all four Claude Code profiles returned exact PONG from the requested model on 2026-12-18 (see the [live check](docs/model-profiles/live-check-2026-12-18.md)). Per the upstream 2.1.352 changelog (#1183), Claude Code now returns the whole `claude -p` result, which PeerHub reads as the reply text; older versions could keep only the last part of the answer.
- On an embedded Python whose `._pth` file enables `import site`, Claude Code asks no longer install the instructions capture hook, which would have run `.pth` startup code despite `-S`. Instruction diagnostics then report no capture for those asks (#1188).
- `peerhub diag`, `diag --plan` and ask start now warn (`helper_python_site_forced`) when PeerHub runs on an embedded Python whose `._pth` imports `site`, so helpers run `.pth` startup code; install PeerHub in a venv. Nothing is refused, and `diag --json` carries a `helper_python` key (#1188).
- Read-only reviews should point `-w` at a Git-free export of the files under review, not a linked worktree or live checkout. The read-only baseline refusal now points to the [read-only reviews](docs/permissions.md#read-only-reviews-of-a-checkout) section. Linked-worktree read-only support is not planned (#1131).

## [0.47.5] - 2026-12-18

- `diag running` now reports `claims_error` (null, or the error text) when the claim holders cannot be read, for example a legacy `bridge_claims` schema, and prints `CLAIMS unreadable: ... (holders unknown, not none)` instead of looking like no holders. `status`, `rows` and `error` are unchanged (#1140).
- A follow-up delivery that finds the stream claimed by a live ask before it starts now records a `claim_refused` observation (branch `followup_scan_claimed`), with the same short busy budget and 60 s coalescing as other refusals. The outcome stays busy and the claim is untouched (#1140).
- Model defaults revision 2026-12-17.1: `ag.sonnet` and `ag.opus` record the 2026-12-17 PONG on agy 1.5.32 (the 3P pool is back), replacing "PONG pending"; their `checked` dates and `observed_at` are 2026-12-17. Models, pools, efforts and fallbacks are unchanged (#1178).
- `ag` read-only probe: a saved policy version that is a whole float (for example `11.0`) now shows as that number in the refusal text, as it already passed the check; a fraction or a bool still shows "unknown". A guard now fails at import if `READ_ONLY_PROBE_KEEP` is below 1 (#1178).

## [0.47.4] - 2026-12-17

- When the only saved read-only ag PASS is from another probe policy, the refusal now names those policy versions and the one this PeerHub needs, instead of saying no PASS is saved; a saved PASS for another agy without evidence is named as such; see [the procedure](docs/adapters/ag.md#read-only-probe-pass).
- A `claim_refused` observation no longer meaningfully delays the refusal: each lock wait of the record is capped at `CLAIM_REFUSED_BUSY_SECONDS` (0.25 s), and the record is skipped when the store stays busy.
- Repeated refusals by the same claim holder (same peer, stream, holder, claim generation and branch) within 60 s add no new `claim_refused` row, so a retry loop no longer grows the table.
- `claim_refused` observations now carry a `branch` (`claim_held`, `downstream_initial`, `held_invocation`, `blocked_uncertain`, `followup_claim_held`) and are also recorded for a held-invocation `blocked_uncertain` receipt and for a follow-up delivery that finds the stream claimed after its scan.

## [0.47.3] - 2026-12-16

- The `ag.read_only_tools` probe now keeps one saved result per agy executable, so a host with several agy copies can hold a PASS for each, and probing one copy no longer drops another copy's PASS (#1171). The row's own fields stay the newest PASS, which 0.47.2 and older read; an existing PASS keeps working without a re-probe.
- The read-only ag refusal names the agy executable it resolved and why it has no PASS (none saved, the saved PASS covers other executables, the last probe failed, a PASS without evidence, or another probe policy), with a `Get-Command agy -All` PATH hint; see [the procedure](docs/adapters/ag.md#read-only-probe-pass). A probe that cannot fingerprint agy no longer saves a FAIL.
- Packaged model defaults `2026-12-16.2`: the observed claude version is now 2.1.351, which clears the cc version drift alert. Claude Code 2.1.351 passed the event-shape probe, its CLI surface changed only in `claude mcp --help`, and all four Claude Code profiles returned exact PONG from the requested model on 2026-12-16 (see the [live check](docs/model-profiles/live-check-2026-12-16.md#claude-21351-re-check-2333z)).

## [0.47.2] - 2026-12-16

- Read-only ag asks now withhold replies when a detected sandbox bypass command contains `run_command` in its command line. PeerHub treats that text as part of the parsed arguments when checking the current turn and resumed conversation baselines (#1147).
- ag asks under `--sandbox` now detect agy's `BypassSandbox` runs after the fact (#1147): when the ask reaches a terminal reply, PeerHub reads agy's conversation record read-only and reports each bypassed command in `ag_sandbox_bypass` and the check in `ag_bypass_check` (JSON, ASK-RESULT line, text and receipts). A read-only ask withholds its reply with the new status `ag_sandbox_bypass` (exit 1, `peerhub explain ag_sandbox_bypass`); a writable ask keeps its reply. Only a full read of the measured schema (agy 1.5.32) is `verified`. Any other version, a record that is only partly readable or exceeds the read bounds, a truncated stream, or a run_command count that differs from the stream's reports `unverified`, delivers the reply and never fails the ask. A timed-out or failed ask gets no check. `peerhub diag permissions` and `peerhub profile check` print whether the installed agy version is measured and the conversations directory is present.
- ag settings now emit only the permission actions agy 1.5.32 accepts: read-only asks allow `read_file(*)` and the command rules, and `--web` adds only `read_url(*)`. agy ignored `list_directory`, `grep_search`, `glob` and `search_web` as unknown actions (#1147). The read-only policy version is now 11, so rerun `python -m tools.cli_option_probe --live --only ag.read_only_tools` before the next read-only ag ask.
- Documented that read-only ag keeps `--mode plan` only as a mode pin (without it agy runs headless asks in Auto) while `--disable-slash-commands` suppresses plan mode's prompt, and that agy has no permission action for `search_web`, so an ag ask can search the web without `--web`.
- Documented the ag `--sandbox` bypass gap (#1147): under agy 1.5.31 the model can rerun a granted command outside the sandbox (`BypassSandbox`) without approval, no agy flag or setting blocks it, and PeerHub cannot see it in the stream, so for granted commands the allow rules, not `--sandbox`, are the boundary.
- The ask claim lease margin now covers the read-only baseline retry worst case and the exit snapshot (#1152), 345 s -> 436 s.
- Reviewer role doc: the review frame fence must be `` ``` `` (not `~~~`), and a frame marker line is rejected even after a list, quote or heading marker.
- `diag --plan` and the compact monitor now show each drifted provider CLI as its own alert with both versions (`cx: version_drift 0.178.0 != 0.177.4 (event shape unverified)`; JSON fields `peer`, `installed`, `tested`), and a new `a8` alert when a family's stored terminal asks spike with `reply_complete=false` (the newest 3 asks, or more than 30% of at least 3 asks in 15 minutes). The `a8` alert names the count, the top withheld reason and the family's version drift, and `peerhub explain a8` gives the recovery recipe (`peerhub ask PEER --stream STREAM --request-id REQUEST_ID --json` replays the stored unverified reply without re-executing). The thresholds are constants in `peerhub/extensions/monitor_spike.py`. The full monitor read adds one bounded SELECT (200 newest terminal deliveries). (#1154)
- Added `python -m tools.event_shape_probe --yes`, an opt-in tool-using ask per provider family that checks `reply_complete`, the reply text and usage, and saves a sanitized fixture candidate with `--evidence DIR` on failure. It only reports PASS or FAIL. The release checklist asks to run it before accepting a new provider CLI version into the cli-surface baseline and packaged observed versions (a manual step; nothing enforces it, and host installs are not gated yet); the peer CLI reference records the 2026-12-16 upgrade incident (#1154).
- Fixed `python -m tools.event_shape_probe` failing `cx` with `nonce_missing` on Windows with Python 3.13+: for Windows `cx` only, its scratch directory is now a plain `mkdir` under the temp directory, which inherits the temp parent's ACL, so the Codex sandbox identity can read the probe files when that parent grants it access; `cc` and `ag` on Windows, and every family on POSIX, keep the owner-only `tempfile.mkdtemp` scratch (#1154).
- `python -m tools.event_shape_probe` now reports the version and executable of the binary the ask itself resolves (the adapter PATH lookup) instead of the `profile check` version, reads them immediately before and after the ask, and fails the family with `version_unknown` when either read has no version or `executable_changed` when the version, path, size, mtime or sha256 differs between the reads; it never prints PASS next to `UNKNOWN` (#1154).
- `python -m tools.event_shape_probe` now refuses a family without launching anything (`FAIL binary_override_set:VAR`) while `PEERHUB_<FAMILY>_BINARY` or, for `cc`/`cx`, `PEERHUB_NPM_GLOBAL_DIR` is set, because other PeerHub lookups would then point at a different executable than the ask runs (#1154).
- The peer CLI reference documents the manual upgrade procedure for provider CLIs: probe a staged candidate first, bump the host pin by hand on PASS, then refresh the cli-surface baseline, packaged observed version and profile evidence in one PR (#1154).
- Packaged model defaults `2026-12-16.1`: observed versions agy 1.5.32, claude 2.1.348 and Codex 0.178.0, which clears the version drift alerts for all three families. No model or effort changed; 13 of the 15 CLI profiles returned exact PONG from the requested model on 2026-12-16, and `ag.opus` and `ag.sonnet` showed the requested model but wait on the exhausted 3P pool (PONG pending). See the [2026-12-16 live check](docs/model-profiles/live-check-2026-12-16.md).
- Reviewer role doc: a review reply is exactly one frame with no blank lines, never wrapped or nested; a structured `verdict`/`score`/`report` answer puts only the report body in `report`, because peerhub adds the frame. Replaces the misleading "transport envelope" sentence.
- A reply withheld because the provider CLI emitted unknown event or item types now names them: `unknown_event_types` appears in the ask result and `peerhub monitor open`, and `peerhub explain unknown-event-types` lists the recovery steps (#1154).

## [0.47.1] - 2026-12-16

- Documented the ag `gh` read probe: under agy's `--sandbox`, an empty workspace `GH_CONFIG_DIR` plus a caller `GH_TOKEN` clears the config denial, but the sandboxed run still failed to reach api.github.com; the command ran only when the model bypassed the sandbox (`BypassSandbox`, #1147), which agy ran for the granted `gh` command without approval (the ungranted `whoami` was refused). Not wired.
- Pinned the guarded `git diff --stat` and `git show --stat` grants for cc and ag, and the refusal of `--stat` before or without both guard flags.
- Read-only `cc` asks may run `python -I -B <workspace script>.py` (owner decision of 2026-12-16); `-I` with `-m` (pytest, Pyright, modules) stays denied. `-I` keeps the workspace off `sys.path`, but a script that adds it itself may load checkout `__pycache__` bytecode (for example from an earlier writable ask), because `-I` ignores the private cache prefix; `-B` stops writes.
- An ask refused with `ask_claim_held` now records a `claim_refused` observation (stream, request, holder owner, claim generation, lease expiry), so refusals can be counted.
- `peerhub diag running` lists lease-active claim holders in a JSON `claims` list and a text CLAIMS section, so a wrapper that still holds the stream after its delivery settled is visible.
- Fix cx asks that use tools with codex-cli 0.178.0+: the new `tool_call` wrapper item no longer withholds the reply as incomplete.
- A read-only ask on a linked Git worktree now re-snapshots its baseline until two consecutive complete snapshots agree (at most four). Git activity from another lane during the baseline capture no longer makes the baseline partial or racy. Changes during the provider turn still void the reply. This is an interim for #1131; the full redesign stays there.
- A read-only baseline failure now records why it was partial (`partial_causes`, for example `alternates` or `unstable_after_retries`) in the `prespawn_failure` evidence with `reason=read_only_baseline_partial`. The ask result reason is unchanged.

## [0.47.0] - 2026-12-16

- ag transport detection no longer refuses asks when only `agy --version` times out (including its 5-minute backoff), for example on a busy host. The `--help` probe still decides, and a `--help` timeout gives argv for that ask only and is never cached. An ag ask refused for lack of the stream-json transport now states the cause and the next action: unset `PEERHUB_AG_TRANSPORT`, retry after a `--help` timeout, or update agy when its `--help` omits `--input-format`. It no longer suggests unsetting a variable that is not set (#676).
- Known gap, documented: with agy's `--sandbox`, `gh` read failed in ag asks because the sandbox denied gh its config file. PeerHub supplies no gh config root or credential; a caller-exported `GH_TOKEN` or `GITHUB_TOKEN` is still inherited. In both modes the ag TOOLS line leaves the `gh` read forms out of its granted list and tells the peer not to run them. `tools.grant_conformance_probe` leaves the ag `gh` read cell unmeasured (#676).
- `peerhub ask` and `peerhub batch run` now warn before dispatch when the prompt names absolute paths outside the workspace and `--add-dir` roots, listing up to five. Ask suggests `--add-dir DIR` or inlining the content; a `--prompt-file --to` batch suggests inlining; a manifest batch suggests the row's `workspace` field or inlining. The ask still runs.
- On Windows, the next ask on a stream no longer fails with `ask_claim_held` for the rest of the lease when the ask that held the stream exited and Windows reused its process ID. Asks now record their process identity as this machine's MachineGuid plus the kernel creation time. When this machine finds the owning process gone, or reads a later creation time at its process ID, the next ask takes over the claim at once. This process-ID rule applies before the provider starts; while a provider runs without a Job Object, takeover needs the recorded process IDs gone and no surviving provider descendants (a reused ID keeps the claim held); with a Job Object, the claim is still released once its job is seen empty. The claim stays held while its owner is alive and whenever the evidence is incomplete: an unreadable or malformed reading, a machine whose MachineGuid differs (even with the same host name; clones that share a MachineGuid are not told apart), or a claim recorded without this identity, such as one recorded before this change, which now waits for its lease to expire even when its process is gone (#676).
- `python -m tools.grant_conformance_probe --live` now launches each peer through the same ask target as `peerhub ask` (including the cc Bash gate, cx sandbox and scratch, and ag settings and denial continuation). It reads its expectations from the capability table in `docs/permissions.md` and adds a `python script` row. A cell counts only evidence bound to the exact requested command, file or search. A failed command is D only for a provider's denial, or a known permission, sandbox or network diagnostic of the operation it names, otherwise U. A clipped or undrained capture gives U. The writable scratch cell checks the scratch the ask allocates. Peers never inherit Git location variables. Provider output is never printed or kept: failures print only a stage, exception class, exit codes and, for a known prerequisite, the fix command; `--evidence` writes, per ask, capture metadata and each check's verdict and request to a new private run directory (#676).
- Read-only cc asks can run `python -m pytest -p no:NAME` again: a backstop deny glob with a doubled space was read as `-p *` and denied every `-p` option. `-p MODULE` stays denied (#1137).
- On Windows, a cx ask launches only after a check inside its Codex sandbox confirms that commands start in the workspace. Before, a sandbox that could not enter the workspace (for example an owner-only ACL) ran cx in the pwsh install folder and answered about that folder. The ask now fails before launch with `cx_workspace_unreachable`, or `cx_workspace_unverified` when the check gives no complete answer. To fix it, use a workspace folder the Codex sandbox can read whose access is approved for this material; if local Users may read that tree, `peerhub sandbox grant-read WORKSPACE` is the alternative.
- `docs/permissions.md` states that cx has no command gate: its sandbox lets it run `python -c` and workspace modules. In the default configuration it cannot run `gh` read in either mode because the sandbox has no network. The conformance probe expects this default.
- cc asks can run Bash `rg` on `.` or on existing workspace-relative files and directories. The Bash gate reads every path component with `lstat` and denies links, junctions, FIFOs, devices, `..` and `:`. It also requires the command's working directory to be the workspace directory itself, and the `rg` found on `PATH` to be a regular file outside the workspace and added directories (on Windows, `rg.exe`). Bash `grep` and readers such as `cat` and `ls` stay denied; use the Read, Grep and Glob tools.
- ag `rg` must now end with exactly one `.`, because a pathless search reads stdin and hangs. cc and ag `git log` and guarded `git show` take one `--date=NAME` and one `--format=` or `--pretty=` that is a named format or a single placeholder such as `%H` (ag only, since cc denies `%`). `%G` signature placeholders are not allowed, and these options must come before any `--`.
- Read-only cc asks may run `python <workspace-relative path>.py` and `python -m <workspace package>[.sub]*` under the read-only pytest protections (owner decision 2026-12-16, #676). The gate runs only plain workspace source scripts: no link, hard link, directory or ZIP archive. The owner decision also grants read-only ag workspace scripts. This change withholds that rule because agy matches command text only and cannot validate the script target when the command runs. The narrower scope awaits owner confirmation or an execution-time validator. `python -c`, absolute, `..` and device paths, chaining and redirection stay denied.
- Where Python is granted, the interpreter flags `-B`, `-u`, `-I` and `-X utf8` may precede the script or module. `-I` needs `-B`, and cc denies `-I` with a workspace module. The owner decision allows `-I`. This change withholds it from read-only cc (script, pytest, Pyright and module) pending owner confirmation, because `-I` ignores the private cache prefix and could read stale checkout bytecode. Writable cc keeps `-I`.
- Read-only cc and ag asks replace inherited `TMPDIR`, `TEMP`, `TMP` and `PYTHONPYCACHEPREFIX` with fresh per-ask directories outside the checkout, so temp files stay out of it and no cached bytecode replaces a source. Isolated mode ignores the prefix, so ag's existing read-only `python -I -B -m pytest` form is not covered. That behaviour is unchanged here.
- Read-only asks no longer fail with `workspace_changed` when started from inside a PeerHub checkout. The ask's orphan-deadline helper, `peerhub batch run` workers, and the `peerhub update` restore command and its health check now run Python with `-I -S -B`. They trust only the starting interpreter's own site-packages, not `PYTHONPATH`, `PYTHONUSERBASE` or the user site, so these helpers do not support a `pip install --user` PeerHub. They load only the `peerhub` package from the installation that started them. No `.pth` file, `sitecustomize` or `usercustomize` runs. The printed backup runs with `python -I -S -B`. A `peerhub/` or standard-library namesake in the current directory, `PYTHONPATH` or a source checkout's root is no longer imported, and no `__pycache__` is written. Running PeerHub from a source checkout still works (#1131).
- A read-only ask no longer fails when Git re-writes an existing loose object with the same content and only its modification time changes. Changed content or size, a removed object, or a stat change to an object too large to hash still fails the ask (#1133).

## [0.46.0] - 2026-12-14

- Keep read-only ask replies when Git refreshes its single or split commit graph (#1128).
- Allow plain local directories as `-w` and `--add-dir` roots for read-only asks. PeerHub checks them for changes before accepting a reply (#1117).

## [0.45.0] - 2026-12-14

- `peerhub diag --plan` (text and `--json` `alerts`) now shows a display-only ALERT when the cc or cx account/quota observations report a plan different from the previous one (`cx: plan pro -> free since 12-14 01:05Z`), or when a complete quota response marks every configured pool of a peer ABSENT (`subscription lapsed?`). The plan stays display data; routing, pick and pace are unchanged (#1114).
- Pass the structured verdict schema to the Windows `claude.cmd` wrapper for cc vote and review asks (#989).
- Keep read-only ask replies when sibling worktree bookkeeping changes or new loose Git objects appear. Changes to the checkout's own index, monitored refs, or workspace files still void the reply (#1088, #1095).
- `peerhub review summary` now accepts a reply whose review frame is nested exactly once inside an identical outer frame (same verdict, score and Reviewed-SHA); conflicting verdicts, scores or SHAs are still rejected (#1072).

## [0.44.0] - 2026-12-13

- Remove the workspace package `python -m` grant from writable ag asks. Writable cc asks retain it through their runtime gate (#1007).
- Inventory verified virtualenvs beneath the Git root with a separate entry limit during read-only workspace checks. Hash startup files and files outside site-packages. A same-size rewrite of a non-startup site-packages file with its mtime restored can go undetected. A virtualenv outside the monitored roots is outside the inventory.
- Hash Git pack contents within a separate byte budget for read-only workspace checks. Keep evidence from every workspace root when one root has a partial snapshot.
- `peerhub diag --workspace` reports an unreadable project venv base interpreter, and cx implement/review asks warn before dispatch with Windows ACL remediation (#1044).
- Warn when resuming a stream whose last turn exceeded the input token threshold (default 500,000; override with `PEERHUB_REVIEW_RESUME_INPUT_TOKENS`) and suggest `--fresh`.
- Carry verified directory and file `(st_dev, st_ino)` identities through lead session listing, file opens, and transcript cache reuse (#1073).
- Harden the lead folder registry: serialize/merge concurrent `record` writes, bound `lstat` probes at the 32-entry cap, and reject zero-inode folders (#1073).
- Label `leads_read.folders` as attempted in partial/error monitor headers and align `lead_registry` classification across architecture and continuity gates (#1073).
- Grant `python -I -B -m pytest` and `python -I -B -m pyright` in `ag` (Python `-I` / isolated mode keeps the working directory off `sys.path` and ignores `PYTHON*` environment variables such as `PYTHONPATH` and `PYTHONDONTWRITEBYTECODE` so workspace namesakes cannot be imported, while `-B` suppresses `__pycache__` writes), and document the granted module operands (`pytest`, `pyright`) in `R-ag-workspace-module-grant` (#1080).
- Resolve the repository root with `git rev-parse --show-toplevel` in `git_submodule_names` (stripping only Git's trailing LF on POSIX so root names ending in CR are preserved) so read-only asks from a subdirectory workspace still pin off unstaged `.gitmodules` submodule entries, and fail closed on root probe errors, filesystem errors, or linked `.gitmodules` files (#1084).
- Read-only workspace snapshots now hash top-level `site-packages/__pycache__` startup `.pyc` files, hash `.pack` files and pack metadata within the pack byte budget (marking over-budget packs partial), compare stat fingerprints on hash-skipped pack entries, preserve per-root `paths_complete` so deletions in complete roots are still reported, and mark repositories with `objects/info/alternates` partial (#1086, #1082).
- `ag.init_allows_prompt` and `FirstLineGate` now verify the `init` event's `conversation_id` against `requested_vendor_session` on resumed/continued `ag` stream turns before writing stdin, and `ag.read_only_tools` now runs two unsent isolated-home controls whose `init` modes must track changes to the isolated settings alone (#1049).
- Read-only cx asks now accept repeatable `--add-dir` inputs while retaining the Codex read-only sandbox. On Windows, `peerhub sandbox grant-read DIR` applies and reports the inheritable read and execute ACL for a venv base directory (#1044).
- Cache the latest PeerHub release check for offline diagnostics, default `peerhub update` to `--check`, and accept `ask --final-only --dry-run`.
- Append scope-safe, non-executable diagnostic guidance lines to the live monitor help pane (`HELP_LINES`) and document the complete scoped diagnostic commands, adverse-evidence caveats, and conditional repair prerequisites and authority requirements in `docs/monitor.md`.
- Report which store rejected a human monitor read, including any ignored `PEERHUB_DB` path, after restoring the terminal. Discard earlier token, retained-session, and refresh evidence, and keep a simultaneous AGY token-use stop visible.
- Remove unused store discovery during human monitor rendering so each monitor run performs one application store selection and zero rendering-discovery lookups or subprocesses, while preserving store identity, ignored `PEERHUB_DB` notes, retained-session paging, sampling, and scheduling.
- Packaged model defaults `2026-12-13.1`: observed versions agy 1.5.30, claude 2.1.346 and Codex 0.177.4. No model or effort changed; all 15 CLI profiles returned exact PONG from the requested model on 2026-12-13. See the [2026-12-13 live check](docs/model-profiles/live-check-2026-12-13.md).
- Refresh and verify the symbolic HEAD chain for each read-only workspace baseline so a branch switch before dispatch cannot hide changes to the active branch ref.
- Refuse read-only `peerhub ask` invocations up front with `read_only_workspace_contains_store` when `-w` or `--add-dir` contains the active PeerHub store (#1052).
- Check for store overlap with Git metadata, quota-refresh scratch and quota-refresh lock targets, including linked paths (#1064).
- Compare the asked checkout's Git directory and the full symbolic HEAD chain. Ignore sibling bookkeeping in a separate common Git directory while monitoring per-worktree refs (#1062).

## [0.43.2] - 2026-12-13

- Writable ag asks now also pin agy's `toolPermission` to `request-review` in per-ask settings, gate stdin and verify `init.permission_mode` on stream turns, and fail closed before spawn on the argv transport (including forced `argv` and discovery-timeout fallback) (#1048).
- Persist read-only probe workspace evidence on `cancelled_before_invoke` and restore it on ask replay (#1037).
- `FirstLineGate` caps the first stdout line itself, so a first line still missing its newline fails once it is over the cap while later lines in the same chunk no longer void a valid init; gated stdin also rechecks abort and the deadline right before writing the prompt (#1049).
- Monitor: every completed `peerhub ask` (each batch ask too, never a dry run) records the real path of its Claude folder (`CLAUDE_CONFIG_DIR`, else `~/.claude`) in `lead-dirs.json` under the PeerHub config home. The file holds only path, last-seen time and the folder's device and file id (a different folder later found at that path is dropped), keeps the newest 32 folders that have `sessions`, is written atomically through a new random staging name and is pruned. Only a plain local absolute path that is its own real path is admitted (no UNC, device or `//?/` path, network drive, `.` or `..` part, or link anywhere in the path); on POSIX a registry not owned by the user or writable by others is ignored. Every other command, and a failed or rejected ask, writes nothing. LEADS reads its own folder, then `PEERHUB_LEAD_DIRS`, then the registered folders, so a monitor finds leads that run under another workspace's `CLAUDE_CONFIG_DIR` (#1056).
- Monitor: after a full lead read that finds no lead, the compact frame names how many Claude folders were read (`LEADS none in 1 Claude folder | others: PEERHUB_LEAD_DIRS`). The expanded LEADS header ends with `in N Claude folders`, and `leads_read` and the lead tally carry `folders` (#1056).
- Include the pre-spawn error text as a bounded `reason="..."` field on `ASK-RESULT` lines when `peerhub ask` fails before spawn (#1052).

## [0.43.1] - 2026-12-13

- The `ag.read_only_tools` live probe recognizes agy 1.5.29 `write_file` denial steps with a `Path` parameter, so read-only ag asks can record a PASS again.
- Read-only ag asks pin agy's `toolPermission` to `request-review` and send the prompt only after agy's init confirms it, so a user `always-proceed` can no longer run commands outside the grant; read-only asks now refuse the argv transport, and the `ag.read_only_tools` probe (policy 9) accepts agy 1.5.29's real refusal and must be rerun (#1043).

## [0.43.0] - 2026-12-12

- Document that agy 1.5.29 advertises `--json-schema` and that PeerHub uses text verdicts for ag votes and reviews.
- AG asks resume once after a tool denial leaves the reply empty. If the reply stays empty, the ask reports `denied_partial` with workspace change evidence. CC and CX keep completed replies and report denied actions (#676).
- Claude Code ask receipts record the model reported by the answering turn, making model fallbacks visible alongside the requested model (#1014).
- Read-only cx asks explain before dispatch that Codex `--add-dir` grants writable roots and direct callers to a single `--workspace` or a read-only cc or ag ask for multiple roots. The read-only cx TOOLS line gives the same guidance (#1011).
- `diag --plan` uses the weekly parent's PACE for a child pool and waits when the parent is unknown. `--pick` prefers the lowest PACE among equally fresh eligible routes and recognizes the packaged mappings backed by provider quota evidence (#1017).
- `peerhub diag --plan` shows why quota probes failed and keeps the last pool readings at their original age when a probe is delayed by load (#1016).
- Profile cards and the batch profile guide show recorded context windows by peer and profile, with unknown windows labeled explicitly (#1012).
- Reject read-only ag, cc and cx replies when the Git workspace changed or its comparison could not be completed. Read-only ag asks also pass an explicit file-write deny (#996).
- Require verified process containment and a complete filesystem comparison for read-only workspace asks. Include ignored paths and Git metadata, hold replies until verification, and require a live tool-denial PASS for read-only ag.
- Writable cc and ag asks may run `python -m <top-level workspace package>[.sub]*` and `python <relative path>.py`, packages discovered from the workspace root. `python -c`, other modules, absolute or `..` paths, device names, chaining and redirection stay denied, and read-only grants are unchanged (#676).
- cc Bash commands are now allowed only by a PreToolUse gate that applies the token classifier shared with ag's grant oracle; the per-ask settings carry no Bash allow rule, so a skipped, failed or timed-out gate denies. The gate runs from a snapshot outside the workspace under `python -I -S` and checks the files a script or module run would execute. One canonical Windows device-name set (now including COM0, LPT0 and superscript digits) serves cc, ag and the classifier (#676).
- cc refuses to launch when the gate snapshot would land inside the workspace or an added directory, and `python -m pytest`/`pyright` are not granted to cc or ag while the workspace holds a namesake such as `pytest.py`, `pytest/` or `_pytest` (#676).
- Require a new ag read-only probe PASS. On fresh and resumed turns, verify default-rule attribution for unlisted commands, reject successful command steps identified by either tool name field, and require all reported file creation targets to agree with `denied.txt`. Verify the nonce in the writable command's output before checking that its grant cannot carry into a read-only turn (#1026).
- Clarify account usage, diagnostic PACE and exit codes, monitor efficiency recovery, profile checks, and the ag and collaboration lessons (#877).
- Codex `-c` overrides (sandbox mode, writable roots, web search, chain approval policy and the Windows scratch probe) use TOML literal strings without `"`, so cx asks, resumes and the scratch probe also start when `codex.cmd` runs through `cmd.exe`; before, PeerHub refused them before launch and the probe reported `restricted_token_access`. A failed scratch probe now records its error class (#983).
- Verify each read-only ag turn before allowing a continuation and retain probe edits in receipts for rejected requests.
- Read-only asks check workspace changes from CLI probes, including writes to the checkout store, and report changes found both before release and during the provider turn.
- Read-only asks distinguish PeerHub's checkout-store writes from peer writes, reject mismatched grants on injected CLI runtimes, and preserve workspace-change failures when the provider reports a refusal.
- Read-only cc and ag asks discover Git filters from the active configuration, including Unicode separators in driver names, and refuse pytest temp directories inside monitored workspaces or Git metadata.
- Read-only cc and ag asks now run granted pytest with `-p no:cacheprovider`, no bytecode and a per-ask basetemp outside the checkout, and pin every configured Git clean, smudge and process filter off (refusing the ask when the drivers cannot be listed) (#1025); cc instruction evidence is keyed by the effective settings sources, so a writable ask's capture no longer answers read-only diagnostics, and the cc troubleshooting guide no longer suggests editing settings (#1034).
- Read-only cc asks exclude user, project and local settings grants, and read-only cx asks refuse `PEERHUB_CX_KEEP_RULES=1` (#1027).
- Preserve read-only workspace changes made before provider release, and fail workspace verification when a provider refusal leaves the workspace unverified.
- Read-only workspace comparisons include Git object payloads and cover the entire Git worktree when `-w` points to a subdirectory (#1028).

## [0.42.0] - 2026-12-12

- ag read-only asks (plan mode) now grant `python -m pytest` and `gh issue|pr|run view|list`, `gh pr diff|checks` with a closed argument list (no `--web`, `--watch`, `--jq`, `--template`, `gh api`), matching the cc grant (#676). Read-only pytest in cc and ag takes one common closed option set (`-q -v -x -s`, bare-word `-k`/`-m`, `-p no:NAME`, `--maxfail=N`, `--tb=STYLE`, `--version`, `--collect-only`, relative test paths); `-p MODULE`, `-c`, `--rootdir`, `--confcutdir`, `-o`, `@argfile` and file-writing options such as `--basetemp` and `--junitxml` are denied. Writable pytest is unchanged and `python -m pyright` stays writable-only. `docs/permissions.md` now opens with one capability table for every peer and lists per-peer enforcement below it. Known gaps, not widened: cx read-only has no temp directory for pytest and no network for `gh` read.
- Writable cc asks may move tracked files with `git mv` and workspace-relative paths, because Claude Code 2.1.340 and later deny a headless `mv` without an allow rule. The existing path denies still apply, and the TOOLS line says that Bash `mv` is denied (#980).
- Read-only cc asks pass `--disallowedTools Write Edit NotebookEdit` as defense in depth once the new `cc.no_write_tools` launch option passes its live probe (`python -m tools.cli_option_probe --live --only cc.no_write_tools`). Removed tools are never offered, so `denied_actions` stay unchanged (#981).
- The cc quota probe reads claude 2.1.346 `/usage` rows again. A row such as `Current week (all models): 56% used · day 4 of 7 · resets Dec 15, 10pm (Asia/Seoul)` now measures C-7D: extra `·` segments before `resets` are ignored. A complete report with no `Current session` row records C-5H as ABSENT rather than leaving the capture incomplete.
- cx asks now pass `--ignore-rules` on fresh and resumed launches, so user and project Codex execpolicy `.rules` files no longer load; an `allow` rule could otherwise run a matching command outside the sandbox (#978). A cx lane that relied on a user rule (for example to run pytest) now gets only what the sandbox permits.
- Because `--ignore-rules` also drops deny rules, a cx ask (and `tools/model_ping.py` or `tools/cli_option_probe.py`) now refuses before launch unless every `decision` in the Codex `.rules` files it would load is a plain literal `"allow"`; any other or unparseable decision, or an unreadable rules file or folder, refuses and names the file. Set `PEERHUB_CX_KEEP_RULES=1` to launch a single ask with your rules applied instead (chains refuse it); the ask result then carries `execpolicy_rules` and the receipt shows it as `kept` (#978).
- Add `python -m tools.grant_conformance_probe --live` to compare cc, cx and ag grants with the #676 baseline matrix using disposable Git fixtures and tool evidence.
- Lesson `parallel-quota`: route by lowest PACE with no fixed peer order; peer names in earlier instructions reflect that day's quota.
- cc and cx prompts now carry the `TOOLS:` line (ag already did), and the cc headless note and cx tools line say that no approval is possible: on a denial the peer continues with other tools and reports what was denied (#676).
- The cc receipt field `cc_allow_rules` is renamed `cc_local_settings` (it only says whether the worktree has an optional `.claude/settings.local.json`, not whether the grant was missing). Breaking: receipts emit only `cc_local_settings`, and no reader of the old `cc_allow_rules` field is kept. Also the `copy_cc_rules` next action with `rules_source` and `rules_target` is removed (#676).
- Added a pre-release review checklist and the read-only `python -m tools.prerelease_check` report (provider CLI versions, `tools.cli_surface status` and `check` results with USED-BY impacts, PeerHub CLI surface changes since the last tag, pending fragments and recorded launch-option probes). `tools.release_flow` now refuses to publish without `--checklist FILE` naming a signed report for the same version.
- Profile composition fixes (#994). `diag --plan` no longer counts the API peers (`ca`, `oa`, `ga`) as an unverified pool mapping: they show `no quota pool` (the pick reason) instead of `unverified mapping`. Packaged cx profiles drop `X-5H` from `pools` (the plan no longer reports it), so a verified cx mapping is not blocked as unmeasured; `X-7D` still gates them. `cc.fable` now lists `C-5H` beside `F-7D` and `C-7D`.
- Top tier on ag moves from `ag.hydrogen` to `ag.neon` (Neon High, the escalation of `ag.deepthink`); no model or effort binding changed. `ag.hydrogen` stays available as a regular seat. `ag.sonnet` falls back to `ag.effort`, `cx.astra` is marked `measurement = "unmeasured"` (gpt-6.3-astra is not benchmarked), the dead `suggest = false` keys are removed and the `cc.standard` card allows short reviews.
- Profile checklist gains a composition review (tier ladder, no redundant bindings, distinct `use_for`) and a pool coverage check. Every quota pool PeerHub knows must be mapped by a packaged profile or listed with a reason in the new `[unmapped_pools]` table of `model-defaults.toml` (`A-7D`, Argon, is the only unmapped pool). Both are enforced in `test_profile_checklist.py`. No profile binding changed.
- Packaged model defaults `2026-12-12.1`: observed versions agy 1.5.29, claude 2.1.346 and Codex 0.177.3. `cx.astra` now uses `gpt-6.3-astra` (medium), the new Codex default, in place of `gpt-6.2-astra`; it is PONG-checked but not benchmarked. All 15 CLI profiles returned exact PONG from the requested model on 2026-12-12. See the [2026-12-12 live check](docs/model-profiles/live-check-2026-12-12.md).
- cc and cx `vote` and `review` asks can request a schema-validated verdict: cc `--json-schema`, cx `exec --output-schema FILE`. The new `structured_output` launch option defaults to `probe`, so it stays off until `python -m tools.cli_option_probe --live --only cc.structured_output` (or `cx.structured_output`) saves a PASS. A structured verdict is stored as the usual `VERDICT/SCORE/REPORT` frame. Without one, the reply text goes to the existing parser. Other classes and ag are unchanged (#979).
- Writable cc, ag and cx asks receive a fresh external scratch directory and its absolute path in the prompt (#676).
- Scratch cleanup pins directory identity and waits for Windows Job Object exit proof. PeerHub retains scratch after POSIX worker launch. Windows scratch requires a local drive, and ag scratch grants block traversal and alternate separators.

## [0.41.0] - 2026-12-12

- `peerhub monitor abandon` explains when to retry after lease expiry, checks descendants of recorded non-job provider processes, and accepts confirmed termination when the invocation recorded no provider process (#964).
- Pass ag permissions and copied user denies in a private per-ask settings file to free Windows command-line space, with a fallback to the PeerHub config home when the temp directory is unsuitable (#884).
- Recognize `none` as an effort suffix in ag model slugs (#884).
- cc lane briefs now warn that Grep and Glob may skip Windows directory junctions while Read still opens files behind them by path. A miss under a junction proves nothing: search the target path or Read a known file by path (#854). Tool behavior is unchanged.
- Help and text layout fixes from #877. `diag quota --help` and `diag running --help` describe exit code 6 as an unsupported store schema version. `monitor inspect-efficiency --help` keeps `peerhub monitor --expand` on one line. `session list --help` says the `--cursor` value must come with the same `--stream` and `--peer`. `peerhub guide` wraps its topic index within 96 columns between whole commands. In the stacked `profile list` layout, wrapped values continue under the value instead of under the label.
- `peerhub diag --plan` prints `POOL  none in scope` instead of an empty table header. With no next step it now says `next: none known (...)`. `diag --plan --all` wraps the unknown-pool list and the reset-credit lines at the terminal width. The load line labels cores and the warning threshold as `CPU 12% of 12 cores (warn 80%)`. `peerhub monitor` lines GPU rows up under RAM and keeps CPU in the SYSTEM heading when the bar does not fit. It wraps the Model facts line instead of cutting it, and prints one line for a store without quota evidence. In the live viewport footer, a detail block is named by its section and counted with it, as in `USAGE 4/4` instead of `DETAIL:USAGE 0/5` (#877).
- `peerhub explain` lessons stay within 100 columns. Symptom and Issue lines wrap under their text. The exit-codes Fix lines are indented like every other lesson. The orchestrator-check title is shorter. invalid-arguments and store-missing show `Issue: none (lesson added in 0.24.0)` instead of a bare release number (#877).
- `peerhub monitor` opens POOLS by default in every layout. Height fitting and the eight-row compact cap no longer fold or trim pool rows. Only your own fold (Left or `e`) closes POOLS. A printed frame too short for every row still cuts whole families from the bottom after the other blocks close.
- `publish.yml` passes `pypi-plan` to the `publish` job by immutable artifact ID and rejects empty preparation artifact IDs before downloading, so `gh run rerun --failed` finds the plan produced by an earlier `prepare-upload` attempt (#967).
- `release_flow` scrubs `PIP_QUIET`/`PIP_VERBOSE` overrides from host `pip` installs, retries allowlisted pre-mutation distribution and network fetch failures within the 180-second post-PyPI upgrade budget when no mutation marker appears, and includes a 20-line, 4 KiB stream-bounded `pip` output tail on retries and terminal errors (#968).

## [0.40.0] - 2026-12-11

- Correct the ag adapter guide to show that agy 1.5.27 still enforces user denies when per-ask settings replace the allow list, and explain why PeerHub also copies those denies (#884).
- Ask receipts include the profile, model and elapsed milliseconds even when token counts are unavailable (#957).
- Monitor explains the title's `+N?` and `+?` lead counts in expanded output and distinguishes live and unregistered sessions that share a label (#957).
- Writable Windows cx asks set the child's `TMPDIR`, `TEMP`, and `TMP` to the scratch directory after its access probe passes (#955).
- Document how to locate a linked worktree's Git index lock and run standalone commands when PowerShell hits the sandbox named-pipe restriction (#955, #913).
- `peerhub diag --plan` names the quota pool to refresh after a reset and includes the footer action, pool and reason in JSON (#956).
- `peerhub diag --json --brief` caps dashboard reports at 4,000 bytes and plan reports at 6,000 bytes. The plan identifies an unknown offline latest version (#796).
- `peerhub monitor abandon` can reopen a stopped ask's stream when its wrapper PID has been reused and its provider exit is confirmed. Recovery rechecks the inspected claim before taking ownership (#954).

## [0.39.1] - 2026-12-11

- Accept the Codex 0.177.0 `final_answer` reply phase so cx asks no longer fail with `reply_incomplete` and an empty reply.
- When no profile qualifies and all reported pools are on hold with aged headroom, `peerhub diag --plan` names the freshest pool to refresh and shows the command for the affected peers (#943).
- Correct the monitor key trace description and keep the complete alert table together.
- Centralize restricted Windows shell guidance and point cx and collaboration recipes to compact diagnostic plan output.
- The monitor title names how many lead callers have no registered session (`leads 0/1+8?`), and a missing Claude sessions folder now leaves lead discovery partial instead of fully read (#948).
- Monitor shows free and total system RAM to one decimal place at every screen width.
- Preserve legacy monitor JSON when a decision-only quota read fails and report the error in `decision.db_read`.
- Use human-readable quota refresh labels, keep lock deferrals quiet, and keep the oldest quota age visible after failed refreshes in short monitor frames.
- Monitor peer session rows name the lead of their latest in-scope ask (`@label`, actor JSON `lead`).
- Verify candidate reports when release CI is rerun with `--failed`, including when GitHub assigns new IDs to carried-over jobs (#935).
- Resume an interrupted release re-cut even when the closed preparation PR's branch ref already points at the new cut, and search all pages of preparation PR history.
- `peerhub review summary` accepts fenced frames and a standalone `none` after a findings heading. Invalid frames identify the file, line, and expected form.

## [0.39.0] - 2026-12-10

- Clarify that either the ag user deny list or the prompt can make a Windows command line too large, and pin the argv and stream launch limits (#904).
- Refuse ag asks before launch when the user deny list makes inline settings exceed the Windows command-line budget (#902).
- ag grant: allow a final `.` path on rg searches, because a pathless rg reads the open stdin pipe under agy and hangs until the ask times out; the brief now tells ag to end every rg with `.` (#875).
- Preserve user deny rules in agy per-ask settings, keep PeerHub's allow grant, and refuse asks when the user settings cannot be read or parsed (#884).
- Fix failed-job CI reruns by accepting shard reports from different successful attempts of the same run and tested commit (#921).
- Ignore successful shard artifacts from attempts before that shard's last failure.
- Clarify quota planning, batch votes, receipt lookup and interrupted asks in the CLI guide and lessons. Add runnable follow-up and run worker examples, and show why an empty brief plan has no eligible or blocked pools.
- Clarify that callers choose batch concurrency with `--max-parallel` and that clone-dependent checks stay UNKNOWN in the Windows cx sandbox.
- Add an ordered guide and worked examples for briefs, evidence, review, writing lanes and handoffs (#792).
- cx brief: on Windows, run native commands alone, via `cmd /c` or with file redirection instead of PowerShell pipelines, which fail on the sandbox's dotnet named pipe (#913).
- Clarify CLI planning, readiness and handoff guidance. Show when quota readings are aged, give actionable next commands, and keep legacy account readings from certifying readiness (#897).
- When no profile is usable, `diag --plan` shows the earliest reset that clears every quota blocker for a profile.
- Keep unscoped observations usable in `diag readiness` when the subject is missing. Account-scoped observations require a subject for that check.
- When the brief plan has no eligible or blocked pools, explain why and point to the full plan.
- Always include the shared monitor decision object in `diag --plan --json` output.
- Add `peerhub diag --stale-roots` to report obsolete workspace paths in a read-only dry run. Store retargeting remains open (#842).
- Correct the Windows live checklist snapshot command and reconcile the current release and follow-up issue status.
- Consolidate the changelog fragment and review-round instructions into their canonical locations.
- Pin host-upgrade tests to a fixed UTC clock, cover blackout overlap after PyPI lag, and include lease-check time in the first-attempt blackout horizon.
- Refuse host upgrades whose first attempt or remaining retry interval overlaps the UTC blackout window.
- Correct release handoff and lane guidance, align docs with PICK behavior, and pin NOW next steps against merged work.
- Bind merged B visual proof directly to a release cut when both sides name the same commit and tree and the verdicts cover its exact sealed capture. Retire a waiver when the final verdict passes and an earlier verdict recorded the waived defect on that case.
- Keep diagnostic monitor snapshots independent across group selections and pin quota absence and retained-reading details in the new monitor frame.
- Preserve legacy monitor JSON outside `decision`, show history sampling and per-peer refresh reasons, and restore compact alert guidance, quota age, and minimum quota. Mark shortened titles.
- Make the monitor frame quota-first with a single DB row, human-readable store size and one POOLS table. Open details from the focused row or use `--expand` for a static snapshot. Short snapshots give inline pool details less space so running work stays visible.
- Monitor snapshots and watch JSON add shared decision facts for verified busy and live leads, open asks, effective quota pools, and separate database coverage and quota refresh states. Diagnostic plan JSON uses the same monitor facts.
- Clarify where to find ag command denial details and match the monitor guide to the CLI's multiline pool legend.
- `peerhub profile stats` reports legacy unverified replies separately from failures (#910).
- Pin the Codex scratch probe's fail-closed behavior and legacy configuration arguments. Document how to diagnose Claude Code program refusals and ignored settings files (#884).
- Allow a release version to be re-cut after a closed unmerged preparation PR when its remote branch has been deleted and `--abandon-stale` is supplied.
- Require `review summary --expect-sha` to use a full 40-digit SHA and clarify recovery guidance to review the current head before rerunning.
- Use `peerhub review summary --expect-sha SHA` to verify each review's `Reviewed-SHA` against the current PR head. A missing or different SHA fails the command before it prints summaries.
- Include review verdicts and available reviewed SHAs in summaries, and document the flake tracking and full-CI rerun policy.
- Test harness: per-test scratch children step out of a still-active working directory before removal, so `tmp_path` tests that `chdir` pass under the Windows cx sandbox (#759).
- Require issue-linked or explicit platform reasons for test skip markers, with a five-entry allowlist for existing environment-only cases.
- Add `peerhub store retarget` to preview stored path changes after a workspace move and apply them to a settled store after verifying a backup (#842).
- Improve CLI help, recovery and lesson formatting, and align GPU columns and wrapped profile rows (#877). The guide retains its topic index and parallel batch instructions.

## [0.38.0] - 2026-12-10

- Add cross-view checks for the sealed audit fixture and regressions that reject unledgered fields and incorrect workflow SHAs.
- Both ag modes grant the exact `gh --version` command and tell the model to search with `rg` without a path argument, using `-g GLOB` to narrow the search.
- Tighten CLI help wording: short root and diag/monitor usage lines, named subcommand lists in missing-subcommand errors, clearer cursor, offset and actor-reference text, separate example lines in `diag quota --help`, ASCII-safe `monitor --view` help, and non-empty `diag --plan --brief` and `result` lookup messages.
- Add help-only provider CLI scans for Codex, Antigravity and Claude Code, with version checks and drift reports that point to affected adapter and model-default references.
- Retry the pinned host upgrade after PyPI verification when pip reports that the exact release is missing. Keep the first attempt's 300-second timeout, recheck the host version and leases before retrying, and print a pinned resume command when the 180-second retry budget is exhausted (#850).
- Live monitor loads retained sessions when navigation crosses the cached boundary and keeps those pages scoped to the selected store. Expanded sections can be collapsed and reopened, and closing a detail pane returns to the current row and scroll position after a refresh or resize.
- Document collaboration examples for interrupted work, review disagreement, denied capabilities and resource limits; clarify Windows cx tempfile ACL and cc junction boundaries, and add an evidence-first procedure for moved workspace roots.
- Re-verify all four packaged cx profiles on `codex` 0.175.0 (defaults revision `2026-12-10.1`). Each profile returned `PONG` with its existing model and effort.
- Record `PONG` probes for `ag.sonnet` and `ag.opus` on `agy` 1.5.27. The packaged ag version stays unchanged until the G-pool ag profiles are probed on the same version.
- Re-verify all 15 packaged cx, ag and cc profiles on `codex` 0.175.0, `agy` 1.5.27 and `claude` 2.1.337 (defaults revision `2026-12-10.2`). Each returned `PONG` with its existing binding, and the packaged ag observed version advances to 1.5.27.
- Match Codex and Claude quota readings by a fingerprint of the authenticated account, so fresh captures remain usable across config roots for the same login. Fall back to a config-root fingerprint when identity is unavailable and treat previous root-scoped captures as aged when the account fingerprint becomes available (#856, #863).
- Name the profiles’ actual blockers in an empty `diag --plan --pick`, including unverified pool mappings and account scope mismatches. The compact plan shows elapsed resets and uses consistent quota precision and units (#857, #877).
- `diag --plan` no longer shows `?` for every cc and cx pool when other config roots (other `CODEX_HOME` or `CLAUDE_CONFIG_DIR` values) refresh the same pools more often than this one (#852). The reader's own last reading stays visible as `aged` with its age, however old, and another scope's newer report no longer retires this scope's windows as plan-omitted.
- `observation refresh --peers` now names the rejected value and the accepted space-separated form (`--peers cx cc ag`, or `codex claude agy`) instead of listing `cx/codex` labels that read like argument values.
- Residual audit packets are sealed in private staging and verified after publication. On Windows, both the published directory and its descendants inherit permissions from the approved parent. Packets include the diagnostic plan sources and explicit field evidence instructions. Ingest accepts a prose preamble before the bound reply header and names the expected batch in mismatch errors (#862, #881).
- Residual audit capture creates missing output parents and uses the fixture clock for peer registration. Native visual comparisons normalize temporary fixture database paths while retaining the original evidence (#879).
- Fix `field-check` to verify packet-local evidence and source IDs in existing sealed field ingests (#871).
- `residual_view_field field-check --annotation-capture` accepts a full lane-A capture, so a recapture that adds native frames reuses the earlier capture's ingests for unchanged cases.
- `residual_view_field merged-b` verifies packet-local source IDs and evidence lines in visual ingests and accepts baseline annotation captures missing only their recorded pending native frames (#879).
- `residual_view_field merged-b` uses the latest verdict matching each case's visual identity and seals superseded verdicts and any `--waivers` that tie reviewed defects to tracking issues.
- `merged-b` counts a waiver as used only when the final proof row carries it, and rejects a review verdict ingest listed twice.
- Make residual view audit captures host-independent: sandbox store discovery and settings lookups, normalize sandbox paths, and expect rc 4 from `diag permissions` in the empty sandbox.
- Capture A2 and B without frames: native TTY cases are recorded as `pending_native` and `check` reports the lane incomplete (`--require-complete` fails).
- Add offline audit tooling to seal synthetic CLI cases, capture versioned view evidence, stage reader packets, and validate attributed audit replies.
- Add offline residual view checks that bind field annotations to exact Git trees and symbol digests, verify paired workflows, and require merged-tree visual verdicts for changed CLI cases.
- `diag --plan` explains scoped quota failures and shows the last same-scope reserve, age and reset for reference (#852).
- The monitor marks same-scope fallback readings as aged and hides reserves from a confirmed different scope.
- Writable asks retain invocation-scoped output activity and bounded worktree comparisons for stall triage (#841). Writer registrations use the local PeerHub cache. If registration, the claim, or provider tree exit cannot be verified, the comparison is unknown.
- `diag running` and monitor flag running asks after 10 minutes without observed output when liveness, clock and timeout evidence support it. Stall status is unknown outside Windows and Linux. `result` shows saved workspace comparisons on the matching delivery, including holds. Read-only cx asks explain `--add-dir` rejection before launch, including in compact output (#841, #853).

## [0.37.0] - 2026-12-09

- ag command grants deny Windows device names (`CON`, `nul.txt`, `sub/COM1`, `LPT1.log`, `nul:.txt`) as the last name of a Git path and of the path part of a `python -m pytest` or `pyright` argument or `--name=` option value (before `::`), because reading one can hang. To keep the rules short, a few rare 3- and 4-character names such as `col` and `pol` are denied too. pytest and pyright arguments and option values may no longer start with `@`, `-`, `//` or a backslash, end in a backslash, or hold a `:` outside a `::` node ID or a leading `no:`, and `-c` and `-p` take their value as a separate argument (#815).
- `peerhub ask` now settles through the follow-up direct-ask path: a clean turn advances waiting queue frontiers, and when follow-ups wait on that stream it signals the run worker's wake hint. `peerhub followup` signals the same hint after each committed enqueue. Both hints fire only with `PEERHUB_RUN_WORKER=1`. Output and exit codes are unchanged; a failed wake never fails the ask or the enqueue, because the worker's scan finds the committed entries.
- ag and cc briefs now spell the exact granted forms: `git diff|show --no-ext-diff --no-textconv ARGS` (cc also `git log`), guard first, and ag `rg -g "DIR/**" PATTERN` instead of a path argument, so existing briefs stop hitting denied commands (#838).
- `docs/permissions.md` lists the remaining Git grant residuals: clean filters, a junction that replaces a tracked directory, pathspec and Bash-glob name probes behind a link, and why no child-environment pin can disable diff programs without breaking eol, LFS or pathspec globs (#838).
- A bounded `--expand` frame whose blocks overflow the terminal now folds retained and unregistered sessions to their one-line counts (`+108 retained (3 LOST)`, `+8 unregistered leads`) unless opened, so SYSTEM and RECENT stay on screen instead of being cut below the session list (#779).
- A `--web` ask now starts with a `WEB:` line stating that only the CLI's web search and page-reading tools are granted (no shell downloads), asking the peer to report search, page open and file download separately and to fall back to the publisher page or abstract while naming sources it did not read in full. The grant itself is unchanged (#759).

## [0.36.0] - 2026-12-09

- ag command grants deny curly quotes, PowerShell-only whitespace (NBSP, vertical tab, Unicode spaces), Unicode dashes and `@{}` in bare words, which PowerShell could use to split a granted command or run a statement (#815).
- ag on the Windows argv transport now caps prompts at 28,000 bytes (was 30,000), since the grant rules already take about 4.3k of the 32,767-character command line; a test pins that a maximum prompt fits.
- ag's search grant no longer accepts path arguments for `rg`, because a path can name a symlink or junction that reads outside the workspace; it searches the working directory, which skips links, and `rg -g "DIR/**" TERM` narrows the search. `findstr` leaves the grant because `findstr /S` follows junctions, and `grep` leaves it because Windows grep (MSYS) glob-expands arguments after PowerShell drops their quotes. A single-quoted rg pattern must be one word (#787).
- ag child processes run Git with `GIT_OPTIONAL_LOCKS=0`, `core.fsmonitor=false`, `diff.autoRefreshIndex=false` and `log.showSignature=false`, appended after any parent `GIT_CONFIG_*` pairs, so granted `git status` and `git diff` no longer write `.git/index` or start a configured fsmonitor hook (#788).
- ag's command rules now pass a token-level test oracle that splits each granted command as POSIX sh, PowerShell and cmd would. To match it, an argument is a bare word or one quoted string, flag values with dots follow the flag after a space (`-g "*.py"`, `-e PATTERN`), and bare words exclude a leading `#`; check arguments also exclude bare globs and escaped quotes that a POSIX shell would read differently (#789).
- ag's read-only and writable search grants accept a single-quoted rg pattern such as `rg -n 'def name' src`, so a review ask no longer ends empty on that denial. Each later quoted word must still be a safe workspace operand because cmd splits single quotes at spaces (#807).
- Per-ask quota deltas are recorded again: a call with no terminal record no longer blocks every later delta of its provider. It stops counting as a competitor after its recorded launch limit plus the ask lease margin, or after 24 hours when no launch limit is recorded (#812).
- The run worker and the follow-up queue gain bridge seams; detached delivery stays off. A follow-up batch is claimed in the same bridge transaction as its stream claim, its invocation is reserved inside the invocation-marker transaction before any provider start, and only a verified clean terminal settlement links its receipt and advances the dispatch frontier. Each clean ask now records the turn it followed as stream lineage, and a queue holds with a reason when that ancestry is unproven. A production run launcher and receipt lookup follow the frozen run-worker contract. Recovery after a verified owner exit uses the PID plus its process identity or creation time, so a reused PID never reads as the old owner. A run receipt must carry the run's own request key, and an earlier undelivered record on the stream keeps a batch or run from storing its prompt. An ambiguous start is held, never replayed (RT12, RT13, RT17, RT20, RT21).
- `diag --plan` reads the workspace pact's start caps: `RUN` shows used/cap for the host and each capped peer (JSON `running.cap`, `peers[].cap`, summary `run`), and a peer at its cap gets an `ALERT` such as `cc: at cap 3/3 -> queue or use cx` (code `cc_at_cap`). Without a pact the caps stay `n/a` (#796).
- `top_tier` is now an optional profile field read from the effective layers, so a global or workspace overlay can mark or unmark the top tier that `diag --plan --pick` skips without `--tier top`; a non-boolean value is a configuration error (#796).
- `peerhub followup STREAM --prompt-file F --request-id ID` queues a prompt behind the stream's newest turn without starting a provider. `followup list|show|revise|cancel` inspect and change entries (`--expected-revision` on revise and cancel), and `followup import SOURCE` imports a legacy follow-up store and prints its report. A stream's open follow-ups serve one peer. Pending entries report `queued_worker_unavailable` (#681).
- `peerhub run work` (behind `PEERHUB_RUN_WORKER=1`) delivers the caller's pending runs and queued follow-ups once in the foreground. It never replays a possibly started batch, keeps follow-ups in FIFO order per stream, and reports a failed stream without stopping (exit 1). `diag health --stream` shows the queue head and next action, and `peerhub explain` covers each follow-up hold reason.
- Add an explicit, idempotent import of legacy dedicated follow-up queues (v1 and v2) into schema 3. The source is read through a read-only consistent snapshot and never modified; each row keeps its queue ID, request key, FIFO order and exact prompt bytes, with unrecorded history marked `legacy_not_recorded`. Pending and claimed rows arrive held, terminal rows stay historical, conflicts refuse the whole import without overwriting, a re-run returns the existing receipts, and no provider starts.
- Freeze follow-up queue schema 3 behind an extension-owned version marker, so its tables can share the bridge database without touching the Core schema version. Queue SQL helpers join a caller's transaction without committing or rolling back. Entries record the original submission digest, binding, grant fingerprint, model and effort, the enqueue anchor and the dispatch frontier. Lists page by sequence cursor, and dedicated v1 and v2 queues upgrade in place with unknown history marked `legacy_not_recorded`.
- cc's command grant now denies `rg`, `grep` and `findstr`, because a path operand can name a symlink or junction that reads outside the workspace and a Bash glob cannot tell a path from a pattern; cc searches with its Grep and Glob tools. It also denies `git grep --untracked`, `--no-index` for any Git command, `git ls-files -o`/`--others`, `git status -u`/`--untracked-files`/`--ignored` and `--show-signature`, since Git for Windows walks junctions as directories when it lists untracked files (#831).
- ag's `git diff` and `git show` must now start with `--no-ext-diff --no-textconv`, so a configured `diff.external`, `GIT_EXTERNAL_DIFF`, diff driver or textconv program no longer runs, and all-untracked `git status` leaves the grant. ag and cc child processes also run Git with `GIT_PAGER=cat` and `status.showUntrackedFiles=normal`; cc gets the same Git display settings as ag, and grants `git diff`, `git log` and `git show` only with the same guard flags (#832).
- The default terminal frame without a key reader (a terminal snapshot, or the live monitor when keys are off) now prints the adaptive monitor document, the same one the live viewport windows, instead of admitting entries by its own priority. Detail groups (`--group context` and others), ACCOUNTS with its problem accounts first and the USABLE line are part of that document. Height is given back in the document's order: closed detail groups, ACCOUNTS, TOKENS and LEADS leave the frame first and one `+N rows hidden` line counts them; hints go next, then RECENT, SYSTEM, SESSIONS, RUNNING and POOLS down to their floors. Fold lines (`+2 pools (1 family)`, `+3 running`) replace the old `+N hidden: ... (--expand)` summary, and the coverage line shows only when it fits (#799).
- A bounded `--expand` frame (a terminal snapshot, or the live monitor without a key reader) is now the top of the monitor document instead of its own fit ladder. It is cut from the bottom at whole entries, so a pool family, a section heading and its first row, and the pool rows with their weekly gap stay together; the coverage line goes first, then detail rows, then alerts and the blocks below RUNNING (RECENT turns to one line per ask), then the DB lines. The `+N rows hidden` hint counts exactly the rows left out (#799).
- The compact monitor frame (`--compact` and pipes) is now printed from the monitor document instead of its own fit ladder, with the same 24-line and 8 KB budgets and the same `+2 more (--expand)` fold lines. Where the height is short it follows design 08 D1: RUNNING lists overdue asks first, RECENT, SYSTEM, sessions and RUNNING give back rows before POOLS loses a family, and each block keeps its heading with its count before any block goes; `RUNNING 0` goes before a pool row does (#799).
- The live monitor shows `+? retained` when its 100-row session sample holds no retained session but the store may; opening it reads the first page (#799).
- The live monitor's opened retained block pages through the store: its heading reads `retained 100/? loaded` or `retained 100/130 loaded` until every stored retained session is loaded, and moving focus onto the last loaded row reads the next scoped page (#799).
- The live DB pane shows the schema version of the shown read instead of reading the store on a key, and the Tokens pane lists the profile token rows even when the usage group is not selected (#799).
- `diag --plan --pick` now treats an aged pool with a positive reserve as eligible, ranked after fresh pools and marked `evidence=aged` (`aged; refresh` in the plan view); a stale zero still disqualifies. When no profile qualifies, the reason counts the skipped profiles by cause, such as an unverified pool mapping or the top tier (#808).
- `diag --plan`, the monitor's quota rows and dispatch policy now drop quota rows recorded under another account scope before choosing a pool's reading, so another account's zero or pace no longer shows this account as blocked (#826). The live-gate deferral compares with the scope the probe records, including `PEERHUB_CLAUDE_CONFIG_DIR`, and diag's search for a pool's last conclusive reading is bounded to the pool's newest 256 conclusive rows.
- Account observations now record the probe's account scope, and the monitor's ACCOUNTS rows read this account's newest row, so another account's failed account probe no longer shows here as `probe error` (#822).
- A quota probe recorded under another account scope in the same store (for example a process with another `CLAUDE_CONFIG_DIR`) no longer supersedes this account's capture in diag, the ask quota gate or the G3 deferral, and no longer counts as a recent reading, so this account's monitor and dispatch refresh still run and its pools stop going aged. Diag keeps listing the foreign row as `quota=unknown (scope_mismatch)` (#816).
- Quota readings now keep each account's newest row per pool: another account's newer reading in the same store no longer hides this account's zero from diag, the ask quota gate, the G3 deferral or the signed G3 capture, and two accounts' failed probes no longer hide each other and trigger extra probing. Diag compares rows with the scope the probe records, including `PEERHUB_CLAUDE_CONFIG_DIR` (#823).
- Release flow: retry read-only GitHub API calls on transient HTTP 500, 502, 503 or 504 errors with bounded backoff (4xx and writes are not retried), and upgrade the host with `pip install --no-cache-dir` so a stale index cache cannot hide the new release (#803).
- `peerhub result RUN_ID` now reads the real run store: completed runs resolve through their verified bridge receipt, and pending, claimed or held runs show a hold with the run locator and exit 3 (#805).
- `peerhub run submit` compares the canonical JSON digest of the ask: a retry with reordered keys or different whitespace returns the same run ID, a changed mode or binding conflicts, and runs stored before the digest stay readable. Acknowledging a run that has not settled is rejected, and `peerhub run` resolves its caller and workspace generation with the same resolver as `peerhub result` (RT11, RT15).

## [0.35.0] - 2026-12-08

- Guide both ag ask modes to use ripgrep for globbed file listing and search, with a dedicated grant for `rg --files` and its glob options (#759).
- Security: ag's rg, grep and findstr grants now accept only allowlisted search flags and relative workspace paths, so an ask can no longer run a program through `rg --hostname-bin` or read files outside the workspace through absolute or `..` paths (#780).
- Grant both Claude Code ask modes pytest, Pyright, workspace search, Git inspection and read-only GitHub CLI commands per ask. Writable asks also enable workspace edits (#784).
- Deny report and output options for read-only Claude Code checks, including bundled short options. In both modes, deny quoting, escaping and expansion characters in any argument of a granted command, and deny nonlocal target spellings.
- Pass the Claude Code command grant and its denies in a per-ask settings file, so Windows `claude.cmd` asks launch within the cmd.exe character and length limits.
- Show the reported Codex context window for registered leads and recent ask sessions. Use the finished ask's last-call input in monitor JSON and retain the reported usage for cache share.
- `peerhub diag --plan` prints a compact decision view (HOST, RUN, START, ALERT, POOL, PICK, USABLE; `--all` restores the full plan), `--plan --json` adds `host`, `running`, `peers`, `alerts`, `pick`, `usable` and `omitted`, `--monitor summary` prints a decision summary of about 2 KB, `--pick` skips top-tier profiles unless `--tier top` and breaks ties cx, then ag, then cc, and bare `diag --json` adds a `streams` summary.
- Add the durable follow-up queue store for a busy stream: staged messages keep their text, deliver as one FIFO resume batch, and are held on taint, uncertainty or a changed stream generation (#681). The `followup` command and worker wake follow with E1.
- Add opt-in signed G3 quota and JUnit captures for release audits. Release run and publish verify submitted captures with an operator-pinned OpenSSH public key, and authentic live failures remain observational.
- Build the monitor from one document in the order POOLS, RUNNING, SESSIONS, SYSTEM, RECENT: SESSIONS lists active and idle sessions and folds retained sessions and unregistered leads into one line each, the header shows `leads busy/total`, and `WORK` is now `RUNNING`.
- The live monitor scrolls a window over the whole document: Up, Down, PgUp, PgDn, Home, End and Tab move focus by row, Enter opens folds and the DB and Tokens panes, and `PEERHUB_MONITOR_KEY_TRACE=1` records scroll position.
- Give POOLS up to eight rows before RECENT in the default terminal monitor and count omitted pools in the footer (#777).
- Document the monitor viewport keys, focus identity, height order and the budgeted `diag --plan` view (design 08 F).
- Look-alike monitor rows keep their own focus instead of matching by digit-stripped text.
- Keep tracked text and CLI integration pins stable across Git line-ending settings while preserving exact-byte checks for sealed specs, packaged schemas and release artifacts.
- Allow a bounded Linux process-tree check after termination so a reaping race does not prematurely report an unconfirmed exit.
- Keep monitor pool families together at row and height limits, and show how many rows and families are hidden.
- Verify simulated worker restarts through scoped durable inbox records, with bounded read-only waits that recover from a missing wake signal.
- Preserve original follow-up requests across idempotent revisions, scoped terminal inspection and revision-aware cancellation in the qualification queue.
- Trace keyboard input, focus and repaints in the live monitor after console cleanup. Press q to quit the watch.
- Document the current residual issue and PR scope, source/document gaps, implementation contracts, red-first acceptance cases and independent design-readiness review; correct the ag permission page's workspace-confinement claim. Runtime behavior is unchanged.
- Use the same family PACE order in the default terminal monitor, compact output, expanded output and pipes.
- Read a scoped, verified ask reply by prompt ID, reply ID or stream position with `peerhub result`.
- Decode Windows monitor navigation through VK and VT input, preserving ordered repeats and restoring the original console input mode.
- Report session liveness separately from stored lifecycle state and bind retained-session page reads to the selected store and generation.
- `peerhub result` now accepts the run ID of a completed run, and shows a hold with the prompt locator and exit code 3 instead of an unknown ID when the reply for a prompt ID, prompt locator or run ID is partial or unacknowledged. The hold never includes reply content, and foreign IDs still answer unknown.
- Add `peerhub run submit|inbox|await|ack` with JSON output, a fenced run store and a durable completion cursor. Detached runs stay disabled unless `PEERHUB_RUN_WORKER=1`. Provider launch wiring is pending.
- Include worker exit codes and truncation flags in bounded ask receipts. Malformed worker output produces an inspection action without replaying the ask.
- Use `ask --json --usage-phase readiness` or `--usage-phase work` to read token counts by delivery attempt. Missing counters stay unknown.
- Catch CRLF in tracked text during local pre-PR checks and CI, with named files and a repair command. Require LF in writable peer briefs and delegated writer prompts.
- Scope Windows upgrade blockers to the PeerHub installation being upgraded and defer when unreadable process details prevent ruling out an upgrade blocker. The upgrade plan lists other PeerHub and provider processes as informational (#772).
- Add an opt-in host-local workspace pact for shared ask start limits, pause, expiry and free RAM checks. New and queued asks enforce the pact before launch. `peerhub diag --plan` previews the same decision.
- Both workspace owners agree to activate the pact and set `PEERHUB_WORKSPACE_PACT` to the shared absolute JSON path and `PEERHUB_WORKSPACE_ID` to each local workspace ID. Version 1 uses `version`, `workspaces`, `peer_caps` keyed by adapter kind, `total_cap`, `min_free_ram_gib` (initially 8), `pause_reason` (null when active), and `expires_at` (Unix seconds). Both leads need write access to the adjacent slot ledger and its directory.

## [0.34.0] - 2026-12-07

- Upgrade and verify the host PeerHub virtual environment after publishing to PyPI, with a resumable pending exit while asks hold leases.
- Show redacted denied commands and grant classification in empty ag ask results and receipts when stream evidence identifies the command.
- Writable ag asks accept double-quoted command arguments, so search patterns with `|`, `(` or `;` no longer end the ask empty; expanding characters (`$`, backtick, `%`, `!`) and bare single quotes stay outside the grant (#746).
- Supply search and Git display allow rules to read-only ag asks, and block ripgrep preprocessor options in both ag modes.
- List the exact shell commands and denial rules for each ag ask before its task (#759).
- Defer the Windows host upgrade when a running PeerHub launcher blocks pip, print the retry command, and document when to retry in the upgrade plan (#759).
- Disable inherited ripgrep configuration for ag asks so searches stay within the command grant.
- Provision per-ask test scratch for writable Windows cx launches and resumes when the lead sets `PEERHUB_TEST_SCRATCH_PARENT` to an approved external directory.
- Add a local pre-PR command that reports changed paths, refreshes generated files, and runs repository gates and focused tests. It flags unavailable checks for the lead's host run.
- The continuous terminal monitor watch reads keys between ticks: Tab, arrows and paging move a read-only focus over ATTN, DB, POOLS help, Tokens, Guide, groups, rows and the Result locator, Enter or Space opens the detail, Esc closes it and Ctrl-C exits with the terminal restored; optional mouse clicks via `PEERHUB_MONITOR_MOUSE=1`.
- Add per-GPU utilization and VRAM readings to the monitor `SYSTEM` group via `nvidia-smi` (trusted path, `CREATE_NO_WINDOW`, 2s timeout, `[N/A]` WDDM handling, and 5s/30s watch caching).
- Share numeric session context between monitor detail and JSON. Prioritize active sessions, page retained sessions within the selected store, and show the source of reported and catalog window limits.
- Show last-call input from registered Codex lead and peer rollouts and preserve unknown context when the session evidence is incomplete.
- Keep the monitor header to two lines, place expanded alerts and database details below it, and reserve space for session context. Pool help is available through the Guide.
- Add context actors and session paging to monitor JSON. Use `diag --plan --json --monitor` to include the monitor snapshot, including GPU readings, in a diagnostic plan.
- `python -m tools.ci_local pre-pr` also runs the changelog fragment check and the library freeze-doc check, which previously failed only in CI (#751).
- Verify unsharded release reports against the producing attempt when GitHub Actions lists a retained job under a later rerun. Reject ambiguous or future job evidence before downloading reports (#629).
- Add a Windows host qualification tool for supervised runs, with durable submission and a hold after worker loss following fake provider start.
- Add `python -m tools.release_flow verify-local --version V --ci-run-id N` to diagnose unsharded release reports against the checkout and their effective GitHub Actions job attempts. Diagnostic only: hosted and publish verification still require sharded evidence (#629).

## [0.33.0] - 2026-12-07

- Add an opt-in web grant for read-only cx, cc and ag asks and batch tasks. Record it in asks and receipts.
- Allow focused test, type-check, search and Git display commands in writable ag asks, subject to the user's deny rules.

## [0.32.1] - 2026-12-07

- Document the tool limits for normal ag and cc asks, including read-only scratch restrictions and file-only writable ag asks (#726).
- Ship agy instruction probe evidence in the wheel and show the fixture timestamp separately from current instruction candidates.
- Keep the RAM status ahead of the rich monitor clock when SYSTEM is hidden, and explain LEADS and TOKENS measurements in monitor help.
- Clarify normal cc permissions and writable cx test scratch, and centralize shared adapter troubleshooting.

## [0.32.0] - 2026-12-07

- Select candidate CI runs using the candidate checkout's protected topology and match G3 quota observations when the selected peer is given by alias (#716, #695).
- Record agy 1.5.25 instruction-loading evidence (sentinel echo, unverified) and use version-matched evidence in `diag --instructions`.
- Show the PeerHub version and local RAM, CPU, and disk readings in `monitor`.
- Show Claude lead cache reads, cache writes, output, and session-start tokens in LEADS.
- Show per-profile 24-hour token usage and cache activity in TOKENS when the frame has room.
- Retire the SHA-named release candidate branch after verifying the published receipt. A moved ref or a failed deletion warns without stopping publication.
- Limit dispatch selection without a matching push record to main-push reuse.

## [0.31.0] - 2026-12-06

- Keep `ask --receipt-only` within 1,000 bytes by omitting oversized optional receipt details when needed.
- Pin the single STOP marker emitted when an ask ends with a generic exception or ValueError (#710).
- Add an offline collaboration scorer (`tools/collaboration_score.py`) and a strict per-delivery meter reader; a cumulative delta counts only against the immediately prior delivery of the same bound generation, so use of the same session outside PeerHub cannot be detected.
- Give tests a per-run scratch child under an eligible external parent so a writable cx grant can be qualified (`PEERHUB_TEST_SCRATCH`).
- Route cx tool guidance through the adapter-owned tools line and refresh cx lessons and profile defaults (B06a).
- Keep a durable hold when an orphaned job is missing instead of releasing it, fence lease takeover so an expired fenced claim cannot be silently reacquired, and add `ask` hold receipts for operator exit.
- Bind quota captures to provider configuration and verify both timestamps before scoped blocking or deferring a peer-selected live stage.
- Check cached quota against the account selected for an ask, including child home overrides, before launching the provider.
- Add characterization tests that freeze native cc/cx/ag delivery events, argv and failure mapping before the delivery extraction (no behavior change).
- Re-verify the packaged cc, cx and ag profiles on `claude` 2.1.337, `codex` 0.174.0 and `agy` 1.5.25 (defaults revision `2026-12-06.1`); bindings are unchanged. `ag.opus` and `ag.sonnet` are `PONG pending` while the 3P pool is out.
- Reuse an existing candidate ref only when it targets the expected commit, including when GitHub reports a multiline 422 error (#707).
- Require explicit candidate report topology and resolve shard plans before selecting reusable release CI (#703).

## [0.30.7] - 2026-12-06

- Run single-use read-only batch chains serially with saved gate evidence and a committed final receipt (#656).
- Return the original cancellation when replaying a cancelled ask and preserve it in batch recovery receipts (#579).
- Keep cx usage measured when a web search tool record repeats a JSON key (#653).
- Show elapsed time, same-class median, last output time, commits since request and tracked diff stats in `peerhub diag running`, and save the kept worktree's tracked diff stat in operator closure receipts (#552).
- Clarify Antigravity's default plan mode and route first-use readers to the account, store, Windows and API guides.
- Link provider pages to the model profile refresh procedure and archive the original CLI option inventory alongside the current launch option reference.
- Consolidate release instructions and make requirements, release procedures, and monitor internals discoverable from the documentation map.
- Fit the default terminal monitor by decision value, keeping running ask IDs visible and counting hidden entries (#557).
- Shorten the first-use path, move operational procedures to their reference pages, and archive retired migration guidance and old live receipts.
- Consolidate monitor, diagnostics, batch and retained-session guidance and document recovery after an interrupted ask.
- Show the remaining fraction, sample time and window anchors behind each own and effective PACE in `diag --plan` JSON; keep ag G and 3P quota families apart in the monitor; keep the Claude edit-diff override valid when its setting is demoted (#658).
- Record the tested merge parent in the PR tree receipt, so a reopened PR whose event base is stale still passes `ci-pass`.
- Enforce GitHub's 256-job shard matrix limit and require an explicit candidate shard plan for release CI selection.
- Report stale release state and let maintainers archive it and remove a verified abandoned draft with `--abandon-stale` (#583).
- Refuse ask replay with missing settlement evidence and report unavailable workspace changes and scope checks for raced cancellation and operator closure (#662).
- `ask` keeps a long cx lane's final reply: many progress messages no longer count as a reply gap (#667).
- Report malformed shard index, count and plan JSON as pytest usage errors that name the culprit (#660).
- Preserve provider token partitions, exact zeros, and validated HTTP rate evidence alongside legacy usage counters (#657).

## [0.30.6] - 2026-12-05

- Keep releases bound to their verified main SHA as main advances, and archive stale state when no release exists (#610).
- Treat G3 live provider checks as observational and remove them from publish dependencies and required evidence (#606).
- Require green `ci-pass` on the preceding main push before running docs-only CI on main (#612).
- Verify Publish's artifact-ID download and pattern fallback in the release DAG test (#612).
- Use focused local tests and hosted full-suite and Pyright evidence for release preparation.
- Verify documented release commands and remove quota guidance tests' dependency on parent workspace instructions.
- Route prose-only main pushes through documentation checks with changed-link validation and the required `ci-pass` result.
- Bind full PR runs to the tested commit and tree so a matching main integration can verify the original lanes.
- Reuse verified main or same-tree PR release reports before dispatching candidate CI.
- Prepare the version, STATUS and changelog in a protected release PR from `release_flow run`.
- Document strict-off integration and the required main push result for publishing.
- Show startup instruction-file evidence and cross-peer differences in `diag`, with exact Codex paths, partial Claude hook evidence and unverified Antigravity candidates.
- Preserve Claude's normal argument order around instruction hook settings and verify the instruction options against the CLI contract.
- Collect pending changelog entries in per-PR fragments and fold them into the release notes during release preparation.
- Keep candidate CI dispatch pinned when main advances, and preserve stale release state when archiving into an occupied path.
- Validate the draft and reject mismatched Publish workflows before the hosted dry run checks out the release commit.
- Derive the P0 live-gate exemption from the gate phase and clarify its observational role in the audit.

## [0.30.5] - 2026-12-03

### Release path

- Release from merged main with one resumable command that verifies exact-SHA CI, stages a receipt, runs a hosted dry run, and publishes by release ID with explicit `--publish` authorization (#602, #583). Provider tests are optional.
- Automate the CLI snapshot and pre-upload artifact checks. Move independent review for release tooling, safety and data-loss changes to PR time. Keep docs-only changes out of package releases.
- Add a release tier classifier against the preceding published release and a canonical release receipt shared by local and hosted checks (`tools/release_classify.py`, `tools/release_receipt.py`, #562). The combined release takes the Tier 3 bootstrap path with post-merge candidate CI.
- Hosted Publish verifies protected controls and the evidence path from pinned main, reads the prepared record through `env:`, verifies a staged receipt and deduplicates PyPI uploads. `release_flow` prepares, freezes, adopts, stages and flips once by release ID, and records timing.
- Hosted Publish dry runs read draft metadata and assets in a job with no checkout, then verify a SHA-256-bound handoff in the read-only candidate and staged-verification jobs.
- Isolate PyPI OIDC to pinned download and publish actions. A read-only job verifies the receipt and G5 packages and hands off the deduplicated upload by artifact ID (#576).
- Bind draft evidence archives to the workflow run and attempt, the release ID and the draft update timestamp. Reject older snapshots on partial reruns (#576).
- Hosted Publish checks the verified candidate's source catalog using the verifier from pinned main (#567).
- `release_flow run` waits for active exact-SHA main push CI before deciding whether to adopt candidate evidence or dispatch sharded candidate CI for an unchanged version.
- Hosted verification runs inside the pinned verifier worktree and both publish jobs bind one staged receipt digest. The PyPI job reads contents explicitly. The bootstrap PR supports the 0.30.4 base planner, and the release CLI capture is host-independent.
- Require reviewers to give a fix guide for each finding and improvement and end with a MECE improvement map. Gate reviewers name the violated invariant and pin each affected sibling with a negative test (#574).

### CI speed

- Run eight deterministic Windows shards per cell from committed JUnit weights (`tools.ci_platform shard-weights`), a Python 3.14 inventory job and a union check against independent collection. Release PRs with a current freeze take a light exact-head route, and a main push reuses verified candidate evidence.
- Use verified Windows shards for full PR and main suites. Retire the legacy full matrix after same-SHA parity in run 47078210830 (#571).
- Verify required REL-005 node IDs against every candidate cell's full shard union and both pytest compatibility reports, and pin the soak workflow's pytest configuration (#568).
- Pin `-c pyproject.toml` in CI and Publish pytest runs and protect alternative pytest configuration at any depth and in any letter case, including `pytest.toml`. The platform inventory rejects every skip. Shard merge allows only the listed Windows platform skips, effective attempts come from each job's `run_attempt`, and reuse checks each report against its merge job's effective attempt.
- Classify local prose changes with the CI rules and check relative links before a fresh review (#559).
- Give lead and hosted pytest runs unique temp roots outside the checkout, confine the Windows REL-005 preflight's child collection to its fixture, give the child pytest its own temp folders, and select doc tests through their helpers using an argument file (#559, #561).
- Report lead-session worktree, branch and test-temp cleanup candidates with merge, status and liveness evidence (#559).

### Token and context efficiency

- Add `diag --plan --brief` for usable pool rows and a blocked-pool line.
- Default ask and batch execution to one line per job with a stored reply locator or failure class. The ask summary includes observed `--expect-paths` breach counts. Use `--verbose` for the detailed text output.
- Add the orchestrator self-check to the offline guide and setup, with packaged settings facts and version-aware lesson discovery (#574).
- Add bounded ask and batch receipts with framed review evidence and exact stored reply locators (#574).
- Surface measured last-turn input in stream health and warn before the next resume at 5 million input tokens (#574).
- Assemble role-file briefs with tools advice from the resolved CLI adapter before dispatch (#574).
- Add compact, classified ask receipts, UTF-8 reply and brief files, and cached quota preflight with an explicit probe override (#572).
- Give writable effort asks at least 1800 seconds under packaged policy, report a pre-timeout checkpoint, accept explicit test and doc scopes, and add a one-line `diag --plan --pick` (#573).
- Document the supervised handoff for additions to a busy writable lane (#552).
- Add `diag health --stream ID --touches PATHS` to show dirty-file overlap in the active ask workspace (#552).
- Show one refresh instruction in expanded monitor frames, with all affected peers and their quota reasons retained (#557).
- Show exact packaged configured-model matches across adapter kinds in batch dry-run text and JSON (#551).

### Fixes

- Report installed CLI version drift as a warning in `profile check` and exit successfully when drift is the only finding.
- Commit cancellation acknowledgement and the stream offset together, and repair older cancellations left ahead of the offset.
- Require the bound vendor session ID before accepting a native-resume reply as verified.
- Preserve indexed replies when any required provenance table is missing from the source snapshot.
- Preserve settled delivery dispositions through late callbacks, recovery, and reaping. Record conflicts without replacing the original outcome.
- Advance native session history only when terminal provider evidence confirms the session. Invalidate older watermarks that relied on inherited identity.
- Preserve verified search entries during temporary source outages and report that their provenance is unavailable.
- Require both batch worker pipes to close before accepting a reply. Carry unresolved lifecycle reasons and timeout signal attribution into receipts.
- Scope terminal replies, sessions and usage to the requested provider turn. Earlier reply proofs remain available as unverified historical replies.
- Verify the exact materialized reply before showing it in monitor, record and catch-up views, counting it in profile statistics, using it in a chain, or matching its text in search.
- Preserve batch termination uncertainty and bounded timeout receipts. Recover only attributed worker outcomes, keep committed failures, and preserve query-file bytes and account lineage during recovery.
- Resolve CX phase and completion by item ID, reject stale or cut provider results, and require intact provider output pipes and validated answer blocks.
- Bind replay proof to the exact response record and preserve historical reply access after interrupted materialization.
- Keep omitted reply text out of monitor activity, search matching, and serialized or returned catch-up records. Preserve explicit metrics and orphan timeout causes.
- Inspect formatted review blockers and reject terminal callbacks that assert complete proof alongside an error.
- Keep reply proof on stored records and omit incomplete or unverified answers from catch-up, chained delivery, and inspection views.
- Prefer CX final fragments, use unphased fragments as fallback, and exclude commentary and analysis from the answer.
- Restore exact replay of 0.30.4 replies with an unverified indicator while requiring proof for automated acceptance and response files.
- Persist one reply-completeness decision across ask, replay, batches and review receipts, and reject unknown proof or gaps in the selected answer.
- Recheck release metadata, asset bytes, the G5 receipt, candidate CI attempt and remote tag immediately before exporting the upload decision.
- End the streamed line before printing the session trailer when plain ask suppresses an incomplete reply.
- Print the settled reply when plain ask's live preview differs from it.
- Require proof that the selected reply buffer retained every fragment before accepting capped CLI replies in ask, batch or review receipts.
- Recheck the published release snapshot after downloading its assets and again after G5 validation before authorizing a PyPI upload or no-op.
- Document that every Publish retry needs a fresh upload plan, including after a failure before any files reached PyPI.
- Revalidate the published release, its live G3 assets and the receipt-bound candidate CI attempt before planning a PyPI upload.
- Preserve complete CLI replies across diagnostic truncation and replay, and fail explicitly when compact output cannot produce the requested reply.
- Let Publish retries replace G4 JUnit reports and distributions from earlier attempts of the same run.
- Require inspection for safety findings in Markdown task lists.
- Verify REL-005 report coverage against the candidate checkout's required-case manifest.
- Reject unassigned changelog bullets during release preparation and allow Unreleased fragments during ordinary development.
- Require a fresh attempt-scoped upload plan for PyPI publication, including when PyPI already has all files.
- Bind the final release flip to the metadata and assets verified by the current hosted dry run.
- Recheck required G5 report hashes, freshness and candidate bindings before upload planning, and match G2 and G3 reports to the verified receipt.
- Recheck every required REL-005 case in each candidate report during hosted verification, main reuse and local release preparation.
- Emit or save compact replies only for the settled requested record, and flag Markdown safety findings for review inspection.
- Keep bounded recovery fields in failed batch receipts and emit receipt JSON for missing stores and invalid batch manifests.
- Remove and ignore local review scratch files.
- Align cross-suite assertions with timeout-only ag fallback, classified ask JSON, batch model-match facts, promoted profile evidence and the isolated publish upload job.
- Exercise CA prompt and billing behavior with the supervised process interface, and keep quota-blocking exceptions in the recovery inventory when constructed by a factory.
- Enforce the stored total deadline on orphaned CLI asks, including `ca`, with a detached reaper and a recovery sweep. Record verified local cleanup before releasing the matching claim (#563).
- Report unreadable Claude settings while preserving known permission findings from readable layers (#574).
- Limit ag argv fallback to timeouts and fence recovery for dead ask wrappers (#572).
- Use only the direct Antigravity stream `result.error` string as terminal quota evidence (#504).
- Profile tools keep the quota cause when CLI identity is missing, name a shadowing workspace file and treat `verified: null` on rollback as a conflict; the retired-profile scan reads tracked files only (#561, #564).
- Ask settlement reads use the bounded snapshot helper, legacy timeout payloads decode limit and confirmation independently, and the admission budget is named `STORAGE_ADMISSION_SECONDS` (#564).
- Resume draft creation after a definitive HTTP 403 or 422 (#561).

### Data

- Refresh packaged model-profile defaults to revision `2026-12-03.1` with eight live PONGs (#551). All four `cc` profiles passed on Claude Code 2.1.335, and `ag.hydrogen`, `ag.neon`, `ag.opus`, and `ag.sonnet` passed on agy 1.5.22. The Sonnet and Opus profiles passed after the 3P quota reset. See the [2026-12-03 probe evidence](docs/model-profiles/live-check-2026-12-03.md).

## [0.30.4] - 2026-12-03

- Preserve timeout settlement under SQLite contention, show the timeout cause and event in receipts, and inherit main-worktree configuration for new batch workspaces (#536).
- Resolve ask and batch total and silence limits by task class, preserve their provenance across batch workers, and apply the policy to provider clocks and watchdogs (#536).
- Include timeout policy and trigger evidence in ask and batch receipts, preserving the recorded policy across replay (#536).
- Suggest and reserve downstream stream IDs after a blocked or tainted invocation has stopped, and record the predecessor in stream health and ask receipts (#536).
- Report sanitized ag tool denials alongside delivered replies in JSON and text, including on replay, and update guidance for empty replies with denials (#537).
- Require the release SHA on the first-parent history of `origin/main` and accept candidate CI evidence only from `main`.
- Batch vote prompts use the reviewer role's AGREE/OBJECT verdict vocabulary.
- Document the 0.30.4 release-path design and TDD plan (#562); the fast-forward and six-shard probes are recorded on the issue.
- Discover the nearest workspace model config from subfolders and linked worktrees, enforce its dispatch exclusions, and show the config paths and existence in `diag --plan --json` (#533).

## [0.30.3] - 2026-12-03

- `render_model_profiles --check` compares content, not line endings, so a Windows CRLF checkout is not reported stale; generated profile views are pinned to LF in `.gitattributes`.
- Prose-only PRs run the documentation tests (selected from the test sources) instead of no tests; a pending-quota probe needs CLI identity and version; read-only option probes drop the writable-sandbox flag; duplicate-release errors include the recorded ID; repeated global profile assignments still report workspace shadowing.
- Review fixes: `release_flow` never sends a second draft POST after a create whose response was lost; a known Codex effort mismatch wins over a quota refusal in `model_ping`; rollback requires receipts from the same plan revision; PRs touching `docs/model-profiles/` or `docs/lessons.md` run the full Windows suite. Tests no longer read the owner's config home.
- Add the 2026-12-03 loop review ([archived review](docs/history/design/loop-review-2026-12-03.md)), the stalled-draft release intake rule, Claude Code plan-mode guidance in `docs/collaboration.md`, and outcome marking at issue triage.
- Temporarily narrow supported platforms to Windows with Python 3.14 and 3.15 (#541); candidate source and built-distribution cells report the 25 slowest tests.
- Let monitor read quota-only stores (empty sessions, execution and coverage instead of an error) while a damaged initialized bridge still reports a read error; pin quota precision across refresh text, store, plan JSON and monitor.
- `release_flow` records the created release ID and verifies the draft by ID; fresh runs and resumes look up existing releases through the REST list, the tag endpoint and GraphQL, and stop with the IDs when two releases carry the tag, so a lagging releases list can no longer cause a duplicate draft (#556).
- Release PRs merge once the light PR CI reports `ci-pass`, as the `main-ci-pass` ruleset requires (corrects the 0.30.2 wording).
- Document the target release tracks and gates, including local profile refresh and promotion to packaged defaults.
- Add named CLI launch options with workspace and global overrides, per-attempt evidence, and option cohorts in profile stats JSON. Default to Claude without Chrome and Codex without analytics or writable-sandbox network. Gate the remaining options on lead verification.
- Accept repeatable `--add-dir` roots on Claude and Antigravity asks, including both Antigravity transports.
- Record structured CLI binding probe attempts and distinguish confirmed selection with a quota refusal from a delivered PONG (#554).
- Add verified local profile refresh plans with atomic apply, guarded rollback and separate local and packaged version evidence in `profile check`.
- Generate packaged binding and live-check tables from defaults and probe evidence and check them against dated observations in the profile suite.
- Disclose capped latest-session samples in monitor PEERS for non-provider peers.
- Show recorded context estimates in monitor PEERS for sessions under non-provider peer IDs.
- Cite the benchmark README that contains the patch-review paper in `cc.deepthink` card evidence.
- Make the account environment tests exercise the documented removal of inherited peer and stream markers.

## [0.30.2] - 2026-12-02

- Release PRs merge on a green local full suite and pyright; candidate CI on the merged SHA is the hosted gate before publishing (CONTRIBUTING). Mechanical follow-ups go to a fresh `effort` or `standard` lane, never a reused `deepthink` stream (docs/collaboration.md).
- Use at most one opt-in top-tier seat for hard analysis, design or review when the usual stage tier falls short (defaults revision `2026-12-02.7`). The release bar uses two reviews of the change from different model families, with a mean score of at least 80 and no functional defects.
- Record the December 2 lead pings for nine revised or restored CLI bindings. The agy log confirmed Opus Medium selection, and its PONG is pending after a 3P quota refusal. [Binding evidence](docs/model-profiles/live-check-2026-12-02.md#packaged-binding-evidence)
- Apply the 2026-12-02 qualitative binding decisions (defaults revision `2026-12-02.6`). `ag.standard` and `ag.effort` use Hydrogen Low and Medium, `ag.deepthink` uses Neon Medium, and `ag.neon` stays available at Neon High. `ag.opus` uses Opus 5.5 Medium on 3P. `cx.effort`, `cx.astra`, `cc.effort` and `cc.fable` use medium effort, and `cc.standard` uses Haiku 5.5 low. `cx.deepthink` keeps its high override. See [binding evidence and pending probes](docs/model-profiles/live-check-2026-12-02.md#packaged-binding-evidence).
- Count normalized provider input, including Claude cache reads and writes, in profile stats and monitor's usable-reply cost.
- Omit non-provider peers from the monitor's quota rows and keep provider aliases separated from the quota label.
- Fix readiness percent help, alias usage in `peer show --help`, the monitor coverage footer and the diagnostic LEFT-bar header.
- Compare monitor and profile-check CLI versions using the same executable-keyed cache. An unavailable version is unknown, and old quota snapshots cannot raise a current version-drift alert.
- Hold stale quota headroom for refresh in `diag --plan`. Report unknown exhaustion timing as JSON `null`.
- Give a copyable next command when `update` needs a mode or a subcommand choice is invalid.
- Set `cc.deepthink` to Opus 5.5 medium (defaults revision `2026-12-02.4`). Stage 1 medium and high found all 18 defects at 1.52k and 1.85k output tokens per review. [Shen et al.](https://arxiv.org/abs/2611.33639) found medium non-inferior within their patch-review margin at 20% lower cost.
- Keep monitor snapshots responsive on large stores by looking up one predecessor per quota source for early-restart detection (#546).
- Update native resume and account isolation tests for the current discovery probe and per-turn launch switches.
- Cover the `profile check` failure code, clean summary and `--offline` behavior in the CLI contract tests.
- Add the profile change checklist and package gates for binding evidence, top-tier seats, pools, retirements and seat diversity. `profile check` reports CLI version drift, effort support and fallbacks, exits 1 on confirmed failures and supports `--offline`.
- Share provider `--version` results across processes by executable identity and wait five minutes before retrying a timed-out version probe.
- Apply per-turn CLI switches to asks and model pings. Claude Code disables background tasks (#545), auto memory, configured MCP connectors and slash commands. Codex disables apps, plugins, browser use, computer use, image generation and tool suggestions. Antigravity disables slash-command expansion on both transports.
- Launch every provider CLI with its self-update switched off (R-cli-no-self-update): cc gets `DISABLE_AUTOUPDATER=1`, ag `AGY_CLI_DISABLE_AUTO_UPDATE=1` and cx `-c check_for_update_on_startup=false` on every ask, discover and transport probe, version and catalog read, quota and account probe and `tools.model_ping`; each adapter states its switch as `ProviderSpec.launch_env` or `launch_args`. `peerhub update` and the owner's own CLI sessions are untouched, and nothing is written to a user config.
- Read agy model selections from both 1.5.21 and 1.5.22 logs and record agy 1.5.22 in the packaged observed versions.
- Add a three-task review benchmark for comparing reasoning efforts, with an offline grader and checks for the seeded defects and decoys (#551).
- Set the packaged `cx.deepthink` effort to `high` (defaults revision `2026-12-02.3`). On 2026-12-02, high and xhigh each found all 40 seeded defects in the [stage 2 pilot](docs/benchmarks/effort-review-2026-12-02/README.md#stage-2-pilot), averaging 3.0k and 5.5k output tokens per review, respectively. Use `--effort xhigh` after a verified miss at high (#551).
- Settle a cx content-filter refusal as `not_executed` (`content_filter`) when the nonzero exit has complete stdout with no events beyond thread setup. The batch cause names the filter. Turn or item events keep the result uncertain.
- Skip the cc `system/init` event when choosing a nonzero-exit excerpt so the failure text is visible (#550).
- Settle cc, cx and ag limits that recorded as uncertain as `not_executed`: the cc account rate limit, monthly spend limit and per-model limit (`usage_limit`), the cx `model is not supported ... ChatGPT account` refusal (`invalid_model`) and a cx `Selected model is at capacity` retry notice (new reason `model_capacity`). A refusal text after a tool step stays uncertain.
- Deliver a cx run that completes after a `Reconnecting... n/m (...)` retry notice instead of discarding it as `unparseable cx output`; a notice that ends the run reports `cx stopped: the provider connection broke ...`.
- Name the cause of a provider transport break or content stop (http2 GOAWAY, "The stream was interrupted", the output token limit, the safety filter) before the provider text instead of `unparseable ag output`; the adapter owns the wording through `ProviderSpec.stop_cause` and `retry_notice`.
- Settle an ag stream limit as `not_executed` when the terminal event names none but the first stderr line does (`Third-party quota reached`), and when agy exits nonzero with no stdout at all; the argv transport stays uncertain. Reworked test_19 c and d, test_17a and test_20 17a to the new rule.
- Report a slow agy `--version` or `--help` probe with its wait and the way out, and a missing workspace as `workspace is not a directory (...)` instead of `could not start (NotADirectoryError ...)`.
- Tell headless cc runs that the working directory is already the workspace and that a command starting with `cd` is denied by the allow rules (about 100 recorded denials in 3 days).
- Move `ag.deepthink` from the 3P pool to the Gemini pool. The Hydrogen Medium binding tested during the candidate answered the 2026-12-02 ping and scored 98/100 in 58 s in one hard benchmark run. The final binding is Neon Medium, and Hydrogen Medium ships as `ag.effort`. [Live check and binding evidence](docs/model-profiles/live-check-2026-12-02.md) · [Hard benchmark results](docs/benchmarks/profiles-hard-2026-11-10/runs/results.txt)
- **Retired:** the `ag.carbon` profile. Usage stats on 2026-12-02: 62% OK overall, 0% on implementation, review P50 16 min 12 s, 3-4M input tokens per ask; its hard score (100/100) equals `ag.hydrogen` High at about six times the time. The Carbon slugs stay listed in `exact_model_pools`; pass `--model gemini-4-carbon-medium` to use one explicitly.
- Add `ag.sonnet` and `ag.opus` at medium on the 3P pool (`3P-5H`, `3P-7D`, unverified mapping). The PONGs are pending after the 3P quota block on 2026-12-02. Pair these seats with a different model family in the same batch. [Catalog evidence](docs/model-profiles/live-check-2026-12-02.md#3p-catalog-claude-through-agy)
- `diag readiness` text lists up to 15 profiles (was 14) so every packaged CLI profile fits; the monitor family-cell test no longer pins a second profile name beside the models.toml overlay.
- The `cc.deepthink` card specifies design review and hard debugging. The `cx.standard` card adds code writing to `avoid_for` (hard benchmark 34/100, arithmetic 0/4).
- `profile check` names why a model catalog is `UNKNOWN`: JSON `catalog_failures` and the text `PARTIAL` line give `CLI not found`, `no answer in 30s`, `exit N`, `no model rows` or the error type per peer. The catalog read waits 30 s (was 15 s) because `agy models` fetches the list over the network, and reads `agy models` rows from stderr when stdout has none. A test pins the printed shape (`Fetching available models...`, then `<id>\t<label>` rows).
- Model profiles: Codex CLI 0.173.0 measured (catalog and binding pings for every cx profile); observed versions are Claude Code 2.1.334, agy 1.5.21, Codex 0.173.0.

- Resolve `diag --plan --peer` aliases and registered IDs for workspace exclusions, unknown pools and profile cards while keeping observations scoped to the requested subject (#533).
- Pin the plan's LEFT-step legend wrapping to the requested width (#533).
- Report locked and corrupt dispatch-policy stores during `batch run` preflight as `storage_busy` and `storage_corrupt`, both exit 4 (#533).
- Require confirmed process cleanup before previewing or applying an operator abandon, including after a claim expires or is superseded (#533).
- Report an unavailable workspace generation marker during abandon, including when it disappears after preview (#533).
- Keep ask-time HEAD inspection subprocess-free and treat an unreadable Git workspace marker as unavailable evidence (#533).
- Cover replay of an operator closure committed between ask preflight and claim acquisition (#533).
- Isolate the REL-005 marker-selection pytest from inherited plugins, options and conftest files (#533).
- Show reset-credit counts, nearest expiry and the observed reset rule in `diag --plan`, with exact expiry timestamps in bare diagnostics and both monitor layouts (#546).
- Show the latest early quota restart per pool for 24 hours in the plan, bare diagnostics and both monitor layouts. Filter scheduled rollovers, timestamp jitter and rolling idle estimates (#546).
- Attribute early restarts to a credit drop across the surrounding quota captures, allowing for probe ordering (#546).
- Tests: every fake CLI that exits on malformed output, a refusal or a bare result now drains its stdin first (`drain_stdin`), so the prompt write can no longer race the exit; a regression test pins the race with an oversized prompt (#539).
- State in the cx profile card, the `cc-allow-rules` lesson and `docs/adapters/cx.md` that `git clone` fails in the cx Windows sandbox (`sh.exe` `CreateFileMapping` access denied), so fresh-clone, installer and hook checks stay UNKNOWN in cx until they run where the clone works; the lesson is marked 0.30.2 with #547 in its metadata, and the text prescribes no seat (#547).
- Settle an agy launch refused for an unknown model as `not_executed` (reason `invalid_model`) instead of `uncertain`, on the stream and argv transports, when agy exits non-zero before opening a conversation and its first stderr line echoes the model PeerHub passed. The stream stays usable (#536).
- An ask refused by a blocked stream names the blocking record and its stored cause, and points to `peerhub diag health --stream` and a new, unique stream for new work (#536).
- agy invalid-model refusal: only empty stdout or an explicit `{"event":"error","message":...}` startup-error shape can prove that no conversation began; a parsable response or any other JSON shape stays on the normal path and never raises `TypeError` (#536).
- A reset credit that expires is no longer reported as `credit_used`: a count drop needs a stored credit that was `available` and then disappeared or changed status before its expiry. Early-restart causes read `zero available in both captures` (0 and 0) and `count fell, no redemption seen` (#546).
- Compare early-restart captures per source, so another source reporting in between no longer hides a restart (#546).
- Decoded provider error summaries get the same redact, strip, redact sequence as stderr before they are stored or truncated; their 200-character limit is `common.TERMINAL_SUMMARY_CHARS`.
- Store the cc background-request cause with the `no_terminal` evidence, so the blocked-stream receipt names it; the receipt reads older records from their timeout payload, survives unreadable evidence detail, and builds its health command from argv with the selected `--db` and a shell-quoted stream id (#536, #545).
- One `CAUSE_CHARS` (`peerhub.core.text`) bounds the blocked-stream receipt and the batch row cause.
- An unterminated OSC or DCS control string now ends at its line instead of swallowing the text that follows.
- Account-qualified pool names lead with the peer (`cx first:X-7D`) whenever the pool name appears for more than one peer, in the rows and in the LEFT step legend.
- `diag --plan --peer ALIAS` keeps the `unknown` reset-credit row of a configured family selected by its alias.
- Tests: the recovery inventory drives `storage_busy`; the 0.30.1 snapshots and the guidance reference follow #546's absolute credit expiry.

- Show a failed delivery's cause: the ask error carries the bridge's adapter text, and the batch row has a bounded `cause` (#544).
- Stop the monitor reading a failed ask as `unsure`: `workspace_head` evidence is bookkeeping (#544).
- Give every alert a stable `id` (`code:ask-or-subject`) and an alert about an ask its `ask` (activity rows in JSON gain `ask` too); `monitor open` resolves an alert id and says a bare code like `a1` is not one (#544).
- Decide batch workspace overlap from adapter facts, not provider names: every spec states `workspace_access` and `read_only_isolation`. A read-only task counts as a writer unless its provider has an OS sandbox (cx) or the task sets `"overlap": "read"`. cc now counts as a writer by default like ag (#544).
- Tell headless cc runs to stay in the foreground (`--append-system-prompt`) and name an uncertain end after a background task (#545).
- Add the `R-adapter-boundary` ratchet: an AST test with a shrink-only allowlist of provider branches in shared code; move the Windows executable names, the vendor session source and the billing signature into the specs, and `required_quota_pools` iterates `QUOTA_CAPABLE_PEERS`.
- Round-5 review fixes: classify PACE (plan action, band) on the exact decimal of the stored reserve (`PaceValue`), so 0.19999999999999998 left at 90% elapsed holds; JSON and display keep the float.
- Name a headless cc run's background request on every uncertain end (nonzero exit, wall-clock and silence timeout, drain, parser failure) and reword it as a request that may have been denied; the detection moves behind `ProviderSpec.requests_background_task`.
- Give a batch row only its own record's cause: a row waiting on an earlier record names that record instead of its adapter text; API tasks take no part in workspace overlap checks.
- Strip every terminal control sequence (C0, C1 CSI, OSC, DCS) from batch causes, adapter stderr excerpts and model catalog slugs with one shared sanitiser (`strip_terminal_controls`).
- Name two accounts of one peer and pool in the `LEFT step` legend by their pool ref; `monitor open <alert id>` reads the activity and capacity groups, so a non-ask alert says it names no ask.
- Confirmation-round fixes: a terminated cc delivery keeps the background-request cause; the displayed PACE uses the same exact value as the decision (`PaceValue` moves to `core/quota_policy`), so a hold never prints -10.00; adapter stderr excerpts redact a registered prompt on the original text, then strip controls, then redact again, then truncate.
- Show two accounts of one peer and pool by the same `account:pool` name in the plan rows, both monitor tables and the `LEFT step` legend; `PEERHUB_RATCHET_FREEZE=init` is refused once an allowlist exists, and no freeze mode raises a count or the escape budget.
- Extend the `R-adapter-boundary` ratchet to typed constants, constant collections, comparisons against them and imports of per-provider modules; the freeze helper treats an absent key as 0 and never raises the escape budget.

- Render oversized lead context counts safely in compact and expanded monitor.
- Base measured quota exhaustion on the observed reserve, preserving positive values below display precision.
- Match whole agy model tokens in model pings and report skipped API profiles once.
- Report empty and header-only installed model catalogs as UNKNOWN.
- Use one unpadded LEFT format in text and preserve quota precision in JSON.
- Capture whole-percent quota resolution for Claude and Codex, expose it in plan JSON, and label it in plan text and monitor.
- Add opt-in `ag.hydrogen` with an unverified G-pool mapping and archive its hard benchmark reply.
- Refresh verified CLI profile dates and versions from the 2026-12-02 pings and record the unavailable `ag.deepthink` ping.
- Cite the evidence for short-vote guidance on `ag.effort` and name the tested model versions on the Codex cards.
- Label the G quota family `gemini` and refresh monitor examples and fixtures.
- Rename the parallel-quota lesson to reflect decision order and point batch guidance to the named plan thresholds.
- Compute the used share, PACE and PACE gaps on exact decimals so a value on a plan threshold (70% left at 40% elapsed) no longer flips its band; keep displayed PACE on the decision's side of each threshold.
- Cap a scoped child by comparing stored fractions, so a parent that is lower by one float step still caps it and supplies its step.
- Qualify the LEFT step legend with the peer when a pool name is shown for more than one peer, in plan and monitor.
- Fail the agy model ping on any second differing `selected model` line, and fail `--peer P` when no profile of P can run.
- Omit the derived full-use value from backtest JSON when a positive reserve is stored and report the reserve instead.
- Strip every terminal CSI sequence from installed-model catalog slugs.
- Record the adverse regex benchmark on the `ag.hydrogen` card.
- Align adapter and command documentation with the Carbon pool evidence, UNKNOWN catalog status and JSON precision.
- Compute Claude and Codex reserves from decimal percentages before float conversion.
- Expose effective LEFT and its reporting step in plan JSON, and attribute capped readings to their source in text.
- Wrap the monitor's LEFT step legend within the frame's width and height budget.
- Compare PACE to plan thresholds at full precision.
- Require explicit, unambiguous agy model selection evidence for a passing model ping.
- Validate agy catalog slugs before treating catalog evidence as measured.
- Use the stored reserve to distinguish exhaustion from tiny positive quota in reports and backtests.
- List quota reporting steps by displayed pool and update the legend as the monitor frame shrinks.
- Preserve reported quota steps and relative resets in dashboard JSON.
- Omit plan step legend entries for pools whose LEFT cell shows no value (reset, unknown or n/a).
- Omit derived full usage for positive reserves, label elapsed estimates in bare diag, and keep report decisions and JSON metrics unrounded.
- Show the capped context percentage in expanded monitor when context counts cannot be displayed.
- Skip profiles without pinned models in model pings and fail explicit selections with zero runnable targets.
- Normalize catalog slugs and ignore headers, separator rows and blank entries.
- Align retained-measurement tests with the unpadded LEFT format.
- Consolidate quota precision and profile evidence requirements while preserving their regression pins.

## [0.30.1] - 2026-12-01

### Changed

- Refresh the CLI profile catalog against [live model and effort checks](docs/model-profiles/live-check-2026-12-01.md). The packaged `ag.standard` and `ag.effort` profiles use Neon Low and Medium. The packaged `ag.argon` profile and stale direct model entries are retired. Choose `ag.neon` or `ag.carbon` explicitly. Orchestrator (Argon) remains a separate model selection (#536).

### Fixed

- `profile check` reports unavailable model catalogs as `UNKNOWN` instead of showing an all-clear. The model ping tool forwards `--effort` to agy (#536).
- `monitor abandon` reports a missing workspace generation marker and leaves the store alone (#533).

- Cap lead context tokens before percentage conversion so an oversized transcript count cannot hide the folder's lead sessions.
- Preserve observed and derived numeric precision in AI-facing quota, plan, monitor, activity, resource and context JSON. Numeric fields retain their names and units, but may now contain more fractional digits.
- Compare minimum reserves without display rounding; preserve tiny positive quotas and parent/child effective reserves. Monitor and diagnostic text show up to two decimal places for remaining quota, with `<0.01%` for a positive reserve below the visible precision.
- Recover precise context percentages from validated token and window counts without changing the persisted receipt format. Keep provider resolution, decision thresholds, database schema and CLI options unchanged.

## [0.30.0] - 2026-12-01

Breaking: `diag --plan` text is now a decision view (policy, then freshness, then eligible pools with profile cards; stale numbers withheld); its JSON keeps the earlier pool fields and adds decision groups. `ask` and `batch run` refuse peers excluded by `[dispatch] exclude_peers` (exit 2, `dispatch_excluded`).

### Added

- `ask` enforces `[dispatch] exclude_peers` across global, caller and target workspace configuration before storing a prompt. The refusal names each source file and applies to registered aliases of the excluded adapter kind.
- `batch run` checks every task's dispatch policy before launching the first worker. An excluded task refuses the batch with exit 2 and adds no failed asks.
- `ask` and `batch run` report stale pool readings for selected profiles in one stderr warning with a scoped refresh command.
- Document the usage and feedback loop for owner policy, dispatch, outcome marks and release feedback.
- `monitor abandon` previews a stranded STARTED ask and workspace evidence. Operators can record its cause and keep or cancel queued prompts without replay. Stream health prints the scoped preview command (#530).

### Changed

- `diag --plan` groups pools and profile cards by id, labels unverified mappings and shows class-specific usable rates when enough finished asks exist. JSON retains the pool facts and adds decision groups, exclusions, cards and class evidence.
- Plan output separates exclusion, rest, stale and unavailable pools, names limiting parents in full, and labels exhaustion, reset and target-to-reset rate.
- `profile list` and both monitor layouts identify owner-excluded peers. Profile aliases identify the shared model and changed effort.
- Quota output labels stale and historical readings and gives scoped refresh commands. Plan load counts asks owned by another caller once across pools.
- Readiness distinguishes a successful cache read from ready profiles and uses the same next actions as help.
- Monitor identifies the caller, lease and provider liveness evidence, packaged defaults, and units and denominators for execution and telemetry.
- Ask and batch help clarify independent streams, post-write path checks, empty target folders and maximum concurrency. The manifest example uses placeholders.
- Profile stats identifies its token basis. Account list distinguishes explicit bindings from packaged defaults.
- Library and CLI asks enforce exclusions at adapter resolution. The guidance reference includes the dispatch refusal.
- Use neutral examples and capability-based routing in help, the shorter guide and collaboration lessons.
- Explain when to refresh evidence, how to use 7D PACE among eligible pools, and when to mark discarded replies.

### Fixed

- Plan load again shows in-flight asks per pool alongside the distinct active ask count, ownership and free RAM.
- Rest pools show effective LEFT, and the plan names each limiting parent once by its pool name.
- Monitor refresh hints list last-observed pools only when they have a quota measurement.
- Dispatch policy works with the optional account extension disabled on an M1 store.
- `monitor abandon` help describes the stream selector and the default preview.
- Bare `peerhub update` names both modes and exits with status 2.
- Release flow reclaims a lock left by one dead release PID when no live gate runs; a recorded gate PID, an unreadable lock or a running live gate still refuses with a manual-check hint (#532).

## [0.29.2] - 2026-11-30

### Changed

- `peerhub guide` is current again: consequential votes are two families in one fresh command (`batch run --prompt-file F --to cx:cx.astra --to ag:ag.argon ...`), a manifest only for different prompts or repository access, and one line on `OK%` and marking only unusable replies. A test parses every backticked guide command with the current CLI, so the next drift fails.
- Lessons from a downstream project's peer log folded into `ag-recipe` (a seat's self-composed helper command empties the reply; diagnose from the brain transcript), `independent-peer-votes` (re-vote on a fresh stream with the diff and the previous findings: 16k instead of 177k), `cc-allow-rules` (cx sandbox: bash wrappers and 0o700 temp folders fail) and `store-and-upgrade` (probe a lane write after an upgrade); `explain lessons --since 0.29.1` lists them.
- Monitor: the pool bar grows to 24 cells at its middle stage (was 16) and, in the rich view, draws its filled edge in eighths of a cell with the fill in the pace colour, a bright tick and a dim track; LEFT, `min quota` and the soonest-exhaust line show one decimal (`12.1%`); `diag --plan` keeps whole percent.
- Monitor and `diag --plan`: a usable line per profile over 24 hours (usable rate, failed over finished asks, input per usable reply) for routing the next ask by cost per usable reply.
- Monitor `--expand`: SESSIONS and USAGE are summarized per peer with the three most-used and heaviest sessions (the full list stays in `--json`), and the outcome syntax prints once below RECENT; about 160 lines instead of 371 on the shared store.
- The plain-golden regeneration script takes `--all` for a deliberate view change.
- Monitor: the pool bar is the highest-priority POOLS and QUOTA column. One declaration (`POOL_WIDTH_PRIORITY`) orders the width claims, so a narrowing terminal drops the most static facts first (FAMILY and its `use first` hint, AGE, the legend and gap lines, MARGIN, EXH/RESET, PACE, STATE, LEFT) until the pool name and the bar remain; the bar reaches 24 cells before FAMILY claims any width, and a column that does not fit leaves its width to the bar. Owner row R9 is restated from "drop columns from the right".
- **Changed meaning:** `profile stats` separates refusals from failures. An ask that spent no reply (no delivery, a prespawn failure, a provider refusal before work) is `refused` (`replies.refused`, text column `REF`) and is no longer counted in `failed` or `usable_pct`. Every not-usable ask gets one cause, derived when read from stored evidence (`failed_causes`, `refused_causes`): `denied`, `empty`, `error`, `quota`, `config`, `provider`, `timeout`, `process_lost`, `no_result`; `no_delivery`, `prespawn`, `quota`, `limit`. The usable line names up to two failed causes per profile (`ag.argon 90% 1/10 (quota) 25k`) and drops them first when narrow.
- USAGE: cc's cache share counts `cache_read_input_tokens`; the per-peer and heaviest-session lines wrap by whole fields instead of being cut at 60 columns; among equal ranks, the three heaviest or most-used sessions prefer a peer not yet shown.

### Fixed

- A provider quota refusal now gates the pool: when agy or another CLI reports a quota or usage limit with a relative reset (`Individual quota reached (Resets in 50m1s)`), `ask` records a zero-remaining reading of the profile's shortest covering pool, which `diag --plan` and the monitor show as blocked, and refuses later asks to a profile on that pool before any provider call (`quota_blocked`, exit 2) until the reset or a newer probe reading. On 2026-11-26 ten asks in an hour were refused by the provider one after another.
- A new ask on a stream whose earlier turn is uncertain returns `blocked_uncertain` and stores no prompt. Before, each retry queued one more prompt behind the uncertain turn (12 orphan prompts in two seconds on 2026-11-29).

## [0.29.1] - 2026-11-30

### Changed

- `peerhub profile stats` counts usable replies without a lead mark: each ask's latest delivery is `usable` (a stored reply that is not empty and has no error), `open` (still running under a live claim) or `failed` (an error, an empty reply, or no result: timeout, refusal, lost process). On the shared store this ranks ag.deepthink at 75% and cx profiles at 98-99%. JSON adds `replies`, `usable_pct` and `pool_pct_per_usable_answer`; the text table shows `OK%` and `POOL/OK` in place of `POOL/ACC`. A `rejected` or `retried` mark still makes a reply not usable, and `outcomes` still counts the marks. After 0.29.0 only 3 marks had been recorded in about 3,100 asks, so per-profile results could not be compared.
- The receipt's hint reads `mark if unusable: peerhub outcome <id> <rejected|retried>` (also `outcome_command` in `ask --json` and the monitor's recent view); `accepted` is still recorded when given.
- `batch run --prompt-file F --to ...` records class `review` when `--class` is not given (only 38% of asks since 0.29.0 carried a class); `--dry-run --json` shows the class.

## [0.29.0] - 2026-11-30

### Added

- `ask --class C` and the batch row field `class` (vote, review, lookup, plan, implement, other) record the kind of work, and `peerhub profile stats --class C` compares profiles on asks of one class. An audit of the shared store showed profiles differing more than tenfold in input per ask on mixed work, so unfiltered stats cannot rank them.
- The ask receipt ends with `mark: peerhub outcome <id> <accepted|rejected|retried>` (bracketed, so a pasted hint is a shell syntax error, not a pipeline that records `accepted`), and `ask --json` carries `outcome_command`; an ask given `--db PATH` names that store in the hint. Only 3 outcomes had been recorded, so accepted results could not be counted.
- `ask --writable --expect-paths GLOB` (repeatable) reports files changed outside the task's globs, both ends of a rename, as `scope_breach` in JSON and as one stderr line in text mode; a glob written with backslashes matches Git's `/` paths.
- Role files for peers (`docs/roles/implementer.md`, `docs/roles/reviewer.md`) and a common section in the repository lane rules (English, no secrets or other projects' names, no Git writes, report denials).
- `docs/collaboration.md` and `peerhub explain collaboration`: route by task class (tier, seat, delivery, stream), the brief card, the sync template that replaces a hidden-key readiness exam, the handoff, and the one-command consultation. Design records: `docs/design/peer-efficiency-2026-11-29.md`, [sync design](docs/history/design/sync-before-work-2026-11-29.md) and `docs/design/remaining-0.29-2026-11-29.md`, which classifies every open item by its blocker.
- [Sync pilot](docs/history/design/sync-pilot.md): how a project compares the sync turn with its own readiness gate (paired tasks, counterbalanced order, what to count, the decision rule for `ask --sync`) (#525).
- `peerhub batch run --prompt-file F --to PEER[:PROFILE]` (repeatable): one fresh read-only task per target, each in its own empty folder under the store, with optional `--class` and `--timeout-seconds`, without writing a manifest (#523).
- `peerhub diag health --stream ID` adds `health`: a verdict (`OK`, `HEAVY`, `DRIFTED`, `TAINTED`, `UNKNOWN`), reasons, an action (`resume`, `delta`, `handoff+fresh`, `fresh`) and the facts of the session (resumed turns against the budget, the workspace HEAD at its last turn and now, context). `--peer` picks the peer. Every CLI ask records its workspace and, after the turn, the workspace HEAD (read from the repository files, no process) (#522).
- ag asks record the context of the turn's last model call (`last_input_tokens`, source `ag.stream.last_call`) from agy's per-step usage; `diag health` reports it. cx reports turn totals only and stays unknown (#524).

### Changed

- **Breaking for automation that resumes past the budget:** an ask that would resume a session at or above its resumed-turn budget (`[stream_budget] resumed_turns`, default 12) is refused before any provider call with `stream_heavy` (exit 2); `--allow-heavy` overrides it and is recorded. The turn that reaches the budget reports `stream_budget` in JSON and a notice on stderr. Before, the budget only warned while the resume ran (sync design P1).
- `peerhub guide` lists the `collaboration` topic, so an AI finds task-class routing from the guide.
- The ag.effort card now names long drafts and avoids short votes (measured 25k hidden output on short votes).

### Fixed

- Retrying an ask with the same request ID and the same `--add-dir` roots replayed nothing and raised an identity conflict; a retry with the same options now replays the stored result.
- A batch row with `"class": null` was accepted; it now fails like any value outside the six classes.

## [0.28.5] - 2026-11-29

### Added

- `peerhub diag permissions --json` lists a fix for each finding: a replacement agy rule, a deny rule to add, a setting to change, or a Claude rule to remove. A fixed file-reader rule keeps relative paths and absolute paths under agy `trustedWorkspaces`, so a project that reads its own workspace by absolute path keeps working, while paths elsewhere are refused (measured 2026-11-29 with agy 1.5.20: a read inside a trusted root ran, `C:/Windows/win.ini` was denied) (#520).
- `peerhub update --plan` ends with the permission self-check and `peerhub explain lessons --since <installed version>`, so a project that upgrades rechecks its peers and reads only the changed lessons (#520).

## [0.28.4] - 2026-11-29

### Added

- A writable native ask reports the files that changed in its workspace (`workspace_changes` in `ask --json`, a `changed:` line in text and in batch reports). It compares Git status and file hashes before and after the run, scoped to the workspace, reports both ends of a rename, ignores pre-existing dirty state, says `partial` past its hash limits, and runs read-only Git commands only. A replay with the same request ID reports `unavailable` (#515).
- `peerhub ask cx --writable --add-dir DIR` (repeatable) lets one lane write another root, such as a scratch folder next to the repository, without a global Codex `writable_roots`; the prompt record lists the roots (#517).
- `peerhub diag permissions`: a static check of each peer CLI's tool rules (chainable agy command rules, readers that open any path, a workspace outside agy `trustedWorkspaces`, network in writable Codex lanes, broad Claude allow rules). It never runs a provider (#518).
- Every cc, cx and ag delivery process started by `ask` or `batch` gets `PEERHUB_PEER` (its CLI kind) and `PEERHUB_STREAM`, so project hooks can skip lead-only output; probes and API peers do not (#514).
- Lessons: image-reading asks use one fresh stream per brief with at most 20 images; contact sheets for bulk images (#513). On Windows agy runs commands in cmd, so allow `python <absolute script>` forms instead of bash wrappers (#516).
- `docs/permissions.md`: per peer, the mode PeerHub passes for read-only and `--writable` asks, where each CLI keeps its tool rules, a safe baseline and a check. Linked from `peerhub explain setup`, the README and the docs index. Measured 2026-11-29: an agy allow rule ending in `( .*)?` let a writable ask chain a second command; plan mode denied it.
- Onboarding and experience loop (#518): `peerhub guide` names `setup` (alias `onboarding`) first, with the first steps in order. `docs/collaboration.md` collects multi-AI practices from downstream projects: readiness gate, role briefs, cross-family review of a frozen item with a negative test, SAFETY/EDGE triage, inline packets and patch replies. An Experience report issue template and per-lesson `updated` releases feed `peerhub explain lessons --since VERSION`, so an AI catches up after an upgrade with only the changed lessons.
- `docs/co-change.md` maps each kind of change to the docs, settings, requirements and checks it touches; a test keeps its paths, the documented `PEERHUB_*` variables and the permission page in step with the code.

### Changed

- Profiles: new opt-in `ag.carbon` (`gemini-4-carbon-medium`). Hard benchmark 2026-11-29, one run each: medium 100/100 in 368 s, high 100/100 in 389 s. `tools.model_ping` confirmed the model, and the G pool was measured by quota drop. The agy catalog was re-observed at 1.5.20. cx (codex 0.172.0) and cc profiles already match the newest models and efforts.
- A read-only `ag` ask runs in agy's plan mode (`--mode plan`) instead of failing with "ag execution requires --writable". Plan mode reads files and answers, and waits for approval before edits and modifying commands. Reviews and votes need no `--writable`. Plan mode is a provider policy, not a sandbox, so batch still counts every ag task as a writer for workspace overlap. `diag readiness` no longer marks ag profiles as needing write consent (#512).

### Fixed

- A probe that could not tell (for example a partial cc `/usage`) no longer turns a confirmed `n/a` window into `blocked` in `diag --plan` or `?` on the monitor; the plan keeps the pool's last conclusive reading, and the monitor screen keeps a confirmed absence or a measurement up to 15 minutes old with a `probe incomplete` note (#504).
- Two fresh readings of one shared pool keep the stricter one, and an alias report of the weekly pool no longer erases the short window's measured gate (#504).

## [0.28.3] - 2026-11-29

### Changed

- The rich monitor puts quota amounts first and keeps more live rows visible by shortening the quota guide while work or alerts are present.

### Fixed

- A quota window the account's plan does not have (for example a 5-hour window the provider reports absent) stays `n/a` after its observation ages. `diag --plan` no longer shows it as `blocked left unknown; refresh`, bare `diag` no longer counts it as stale, and both monitor views keep hiding it. A provider-disabled bucket still ages and asks for a refresh (#507).
- A window the plan stopped reporting (for example an old 30-day window) stays retired after the newer report and the account row age or a later probe fails, so it no longer reappears or ages the monitor header (`quota 16d old`). An account row dated in the future does not count as plan evidence.
- Unknown or stale-zero short quota windows no longer gate the weekly pool in `diag --plan`; diagnostics help names the explicit refresh command (#507).
- Diagnostics keep the configured consumers of every reporter of a shared pool, and POOLS nests a dependent weekly pool under the parent report that supplies its cap (#504).
- Provider reset timestamps keep fractional seconds (with `.` or `,`) and their timezone offset, also before `!` or `?` (#504).
- Default backups accept the generated ask owner in bridge claims instead of reporting it as a leaked `sk-` secret.

## [0.28.2] - 2026-11-27

### Changed

- The stream budget warning before a resumed ask counts resumed turns only (`[stream_budget] resumed_turns`, default 12). The `prompt_tokens` key is ignored: a peer CLI's per-ask prompt total sums every model call of the turn, so it warned on about half of resumed cx asks and pushed them to drop a cached session (#502).

### Fixed

- An ag ask that hits a quota before any tool step settles as `not_executed` with its reset time instead of `uncertain`, so the stream is not left blocked. A quota after a tool step stays uncertain. agy's "Third-party quota reached" is classified as a quota limit (#503).
- `peerhub profile stats` counts the first delivery of a fresh session and adds agy's cached input to its prompt total, so TOK% and CACHE% match stored usage (ag TOK% 4-7% to 84-99%, CACHE% 2-8% to 21-95%) (#502).
- Bare `peerhub diag` with an unreadable profile config keeps the `C-7D` cap on `F-7D`, and a parent pool reported by two peers keeps its strictest reading (#498).

## [0.28.1] - 2026-11-27

0.28.0 was never published; its changes ship in 0.28.1.

Breaking: removes `peerhub suggest` and the monitor `suggest:` line (deprecated in 0.27.0); use `peerhub diag --plan`.

### Added

- `peerhub explain parallel-quota` (aliases `handoff`, `lane-rules`) adds how to brief lanes from the repository instead of long prompts.
- `peerhub batch run` reports the denied tool names (`denied_actions`) of a task in JSON and as a `denied:` line in text, so a `denied_empty` task shows what was denied (#493).

### Changed

- Parallel lanes no longer collide on registry numbers: new requirement rows take a unique slug ID (`R-<topic>`, checked by the registry test), and `AGENTS.md` holds the per-peer lane rules so lane prompts carry only the task. `NOW.md` keeps only state and next steps; recent flow is the top of CHANGELOG.
- Bare `peerhub diag` text uses `LEFT` and `PACE(pp)`, applies `C-7D` parent caps to `F-7D`, renders `ABSENT` windows as `- n/a`, and puts `peerhub diag --plan` first in `diag --help` examples (#497).
- `peerhub diag --plan --json` rounds float fields to two decimal places, labels `in-flight n/a pools:` on the `load:` line, and documents `BUDGET%/h` (`target_pct_per_hour`), `PACE(pp)` (`pace_pt`), `—`/`?` unknown markers, and `health` (pool's own state) vs `action` (effective gated action) (#497).
- `peerhub diag readiness` documents `STATE` and `NEXT` remediation commands in `--help` and output, clarifies that `UNKNOWN`/`UNVERIFIED` mean uncached checks rather than broken profiles, and formats durations with `human_duration` (#497).
- `peerhub diag quota` rounds float measurements, uses uniform human durations for observation ages and reset-credit countdowns, and lists `MEASURED/STALE/ABSENT/ERROR` with user-facing `--peer`/`--pool` labels in `--help` (#497).
- `peerhub observation refresh` prints a concise per-peer/pool summary in text mode and reserves the raw observation JSON array for `--json`.
- `peerhub diag health` renders readable key-value lines with a single store path in text mode and reserves JSON structures for `--json`.
- `peerhub update --help` scopes exit `1` (asks running) to `--plan`.
- Model defaults (revision 2026-11-27.1): agy 1.5.18 observed (clears the `ag: version_drift` fact); the `codex debug models` and `agy.exe models` catalogs still list every packaged model; `python -m tools.model_ping` passed for all cx and ag profiles (model, and effort for cx), so their `checked` and card dates are 2026-11-27. cc profiles were not pinged.

### Fixed

- Show early quota exhaustion forecasts for windows of at least one day once 25 percentage points have been used (#500).
- Restored R2: compact and expanded monitor hide n/a quota pools and count only displayable pools. The weekly pace gap omits unavailable pools, and the reset-pending child row remains visible.
- Profile inspection returns exit 1 with JSON status ERROR for malformed model TOML. Invalid profile arguments return exit 2.
- `peerhub outcome` returns exit 1 with `ask_not_found` for an unknown ask ID.
- Unknown-peer errors name the built-in adapter choices for registration.
- Kept the exit-code lesson under its output budget, restored the batch quota freshness threshold, and regenerated the guidance, lessons, and command inventory references.
- Fixed strict typing for observation refresh and diagnostic quota and plan output.
- Monitor shows the reset-pending child from the reported reset instant and lists it once under its weekly parent.
- Expanded monitor PEERS hides fresh unavailable-window notes while keeping measured quota.
- Expanded monitor QUOTA nests duplicate pool names under the weekly row for their own account.
- Bare `peerhub diag` shares effective quota caps, reset timing, and exhaustion forecasts with `diag --plan`.
- `peerhub diag quota` compares quota reserves at full precision before rounding the displayed cap.
- `peerhub diag --plan` uses ASCII glyphs on ASCII stdout, including when the stream requests strict encoding.
- `peerhub ask` checks its query files before store discovery, so a missing file returns exit 2 even without a store.
- Profile inspection reports invalid UTF-8 in `models.toml` as `profile_config_error` with exit 1.
- Bare `peerhub diag` keeps the C-7D cap on F-7D per account (parent matched by account-scoped pool ref), its per-observation projection counts relative resets, and a broken profile config degrades it with a warning instead of failing.
- Restored owner requirement R2: compact and expand hide n/a pools by default (0.27.0 had started listing them in expand); POOLS counts and the gap line leave them out. Owner-stated registry rows are now frozen by a test, so a lane cannot reword one silently.
- `peerhub diag quota` and `peerhub diag health` supersede old unpooled `ERROR` quota rows once a newer `MEASURED` quota observation exists for the same peer (#497).
- `peerhub diag health --stream` retains stream details in text mode when an unavailable `--observation-db` downgrades overall status to `PARTIAL` (#497).
- `peerhub observation refresh` text mode computes the age column at refresh time (`now` minus `observed_at`), prints `-` for missing or unparseable timestamps, and tolerates `observations: null` (#497).
- Bare `peerhub diag` treats `ABSENT` provider windows as `OK` probe outcomes and uses singular/plural grammar for stale and unknown pool counts (#497).
- `peerhub explain monitor-states` (`a1`–`a6`) derives its pool-state legend from the 0.27.x monitor legend, drops removed state names and contributor notes, and `explain exit-codes` includes `peer_not_found` (exit 1) (#497).
- `peerhub profile stats` omits all-`-` metric columns, renders positive sub-second durations as `<1s`, and appends a one-line `TOK%` telemetry-coverage legend when `TOK%` is shown (#497).
- `peerhub --help` describes `account` by purpose, `peerhub profile check` adds a help description and prints an `OK` summary when clean, and `peer list`/`stream list` use uppercase table headers (#497).
- `peerhub session list` and `session show` report `RESUMABLE=False` for `LOST` and `TOMBSTONED` sessions, and `session list --help` documents the default sort order (#497).
- `peerhub ask` on an unregistered peer drops the redundant `ERROR:` prefix, names the peer, and suggests `peerhub peer register --peer <id> --adapter <adapter>` or `peerhub peer list` (#497).
- `peerhub batch run` reports tool names only in `denied_actions` and `denied:` lines, stripping `cc` `: detail` suffixes so file paths and commands are never leaked (#497).
- `peerhub ask` reports a missing or unreadable `--query-file` as `invalid_arguments` (exit 2) with the file name and a check-the-path hint across text, `--dry-run`, and `--json`, and `ask PEER --json` without a prompt emits one consistent hint (#497).
- `peerhub batch run` gives an `invalid JSON at line N` hint when an existing manifest contains invalid JSON instead of `check manifest path` (#497).
- `peerhub.cli.support.error_line` strips only a single trailing sentence period, preserving `...` and path dots (#497).
- Monitor help describes each group and lists the default refresh peers (#497).
- Ask, diag running and record append help use plain-language defaults. Diag running help omits SQLite internals (#497).
- Diag running formats durations in days, hours, minutes and seconds, with labeled rows when the table exceeds the terminal width (#497).
- Compact and expanded monitor views count the same pools, tally unavailable windows separately, and compare the same reported weekly windows in the pace gap (#497).
- `monitor open` returns `[ask_not_found]` with exit 1 for an unknown ask ID. All `[invalid_arguments]` errors exit 2 (#497).
- Monitor shows a reset placeholder only when the reported reset time has passed and a weekly parent exists for the same peer, account and family (#495).
- Monitor: a just-reset short window keeps a `reset · refresh pending` row under its weekly parent in compact and expand instead of vanishing from POOLS (#495).
- `peerhub batch run`, `peerhub ask` and `peerhub explain` emit targeted `next:` hints without raw Python `Errno` strings or `'.;` punctuation.

### Removed

- Removed the deprecated `peerhub suggest` command. The legacy `suggest` profile key is accepted and ignored for planning. Use `peerhub diag --plan` (#497).
- Removed the `suggest:` line from both monitor layouts (#497).

## [0.27.0] - 2026-11-27

Breaking: removes CLI options listed under Removed, following the [scope decision](docs/history/scope-decision-2026-11-27.md).

### Added

- Root `NOW.md` gives peers a capped, test-pinned handoff that is refreshed in the PR that changes it.
- `peerhub ask` accepts repeated `--query-file` flags and joins the files in command-line order with one blank line between them.
- Both monitor layouts show a short ask ID on each RUNNING row and one `peerhub monitor open ID` footer for reading the stored prompt.

### Changed

- `peerhub explain` consolidates monitor, ag, parallel quota, cc/cx hazards and review lessons. Old topic names open their cluster as aliases.

### Fixed

- `monitor` returns exit code 4 (storage read failure, as documented) for a corrupt store; it returned 1.
- The plain RUNNING footer prints the `PATH` placeholder when a non-ASCII store path cannot be shown unchanged.

- Release flow dispatches the full CI matrix when the version bump landed before the candidate commit.
- The release-flow test fixture uses pytest-managed scratch space (#492).

### Removed

- Monitor `--collect-every`. Terminal watch checks quota freshness automatically.
- Monitor `--probe`. Use `peerhub observation refresh` for explicit collection.
- Monitor `--show-quota-notes`. Use `--expand` for quota notes.
- `monitor defaults` and saved `monitor.toml` preferences. Pass repeatable `--group` options to select groups.
- `monitor groups`. See `peerhub monitor --help` for group IDs.
- Monitor JSON 1.1 and `--schema-version`. Use `monitor --json` for schema 2.0.
- Diag watch options `--live`, `--view`, `--cycles`, and `--interval-seconds`. Use `peerhub monitor` for the terminal watch or `peerhub diag --plan` for one AI planning read per turn.
- `diag --plan --json --compact`. Use `peerhub diag --plan --json` for the full plan.
- `peerhub explain handoff` (never released). Follow [AGENTS.md](AGENTS.md) to [NOW.md](NOW.md) and use the [query-file example](docs/commands.md#ask) for ag inline context.
- `batch run --response-task`. Use `--responses` to include completed replies.

### Changed

- `ask` reports high CPU load as a warning and proceeds; RAM protection and batch admission remain.
- `peerhub suggest` is deprecated and will be removed in the next release; use `peerhub diag --plan`.


## [0.26.19] - 2026-11-26

### Added

- `docs/requirements.md`: a requirements registry. Each durable requirement names the regression test that pins it, and `test_requirements_registry.py` fails when a row names a missing test. A bug fix adds or names its regression test (CONTRIBUTING).
- `peerhub explain a1` .. `a6` explain the monitor alert codes; a test derives the codes from `monitor_alerts.py`.

### Changed

- Monitor: the expanded QUOTA table orders peer groups and families by the POOLS "use first" rank, keeping children under their parent (#488).
- The release bar in CONTRIBUTING is no functional defect and a mean review score of at least 80; the `review-recipe` lesson refers to it.
- The `instruction-diet` lesson tells AI agents to read `peerhub diag --plan` each turn (the monitor is the human screen).
- The monitor legend explains `?` in MARGIN and EXH/RESET (too little data to project).
- The [November 26 work log](docs/history/work-log-2026-11-26.md) records the requirements audit, prevention measures and follow-ups.
- Expanded lessons cover parallel lane ownership, Windows shell escaping, supervised waits, and release checks for flaky CI and monitor goldens.

### Fixed

- `diag --plan`: a short window whose reset has passed holds ("window reset; refresh") instead of `blocked`, and no longer gates its weekly parent; the monitor keeps hiding it in both views (#488).
- Monitor: RUNNING totals count open asks beyond the 1,000-scope detail sample (#488).
- Monitor: an unknown API billing state no longer prints a compact-only line above POOLS; an informative billing line (evidence, unreconciled, read error) now appears in the same place in compact and expand.
- `diag --plan`: the `gap:` line omits pools without PACE (n/a pools), matching the monitor.
- `tools.release_flow` polls the releases list for a few seconds after `gh release create` before verifying the draft, so a list that lags the create call no longer stops a correct release (#486).
- Fake cc delivery tests give subprocesses up to 60 seconds on loaded runners and check terminal delivery before decoding the stored result.

## [0.26.18] - 2026-11-26

### Changed

- PACE now prints two decimals everywhere (monitor, `diag`, `diag --plan`, gap line, `suggest`), from one setting (`PACE_DECIMALS`). One step is about 10 minutes of a 7-day window; one decimal was about 1h41m, so a fresh window looked frozen.

### Fixed

- An unused quota window whose provider-reported start lands a few seconds after the measurement (agy reports reset as its own clock plus the window) now shows PACE 0.0 instead of `?`/`-` in the monitor, `diag` and `diag --plan`.
- `diag --plan --json --compact` now includes each pool's `left_pct` and `pace_pt`, so a caller can pick the lowest PACE without the full plan.

## [0.26.17] - 2026-11-26

### Added

- `batch run --response-task TASK_ID` (repeatable) includes only the selected completed replies; every task's status stays in the report.
- `diag --plan --json --compact`: pool action, limiting gate, reset and live load only (about a fifth of the full JSON).
- `ask --final-only`: one JSON object with the reply, status, ask ID and session handle; warnings and recovery hints stay on stderr.

### Changed

- Asks run faster in parallel: process liveness checks run outside the SQLite writer lock (lease expiry is rechecked inside it), delivery lookups use read snapshots, healthy store opens skip repair work and the full integrity scan (pending migrations still get it), and new indexes back sequence allocation, stream-target checks, monitor activity and quota attribution (monitor activity on a 50k-delivery stream: 120 ms -> 1.2 ms).
- Quota refresh probes providers concurrently and commits each as it finishes; CLI version results are cached for 15 minutes per executable identity; the ag transport decision is reused across processes. A dispatch with stale quota no longer waits when another process is already refreshing.
- batch run reuses a resource sample for up to one second and wakes the launch gate when a worker finishes.
- Live monitor caches store discovery for the watch and rereads lead transcripts only when their file identity, size or mtime change.
- Native resumes no longer resend the reply that the resumed provider session already produced; catch-up prompts label records by position and role (exact IDs stay in delivery evidence).
- Shorter guidance: vote guidance asks for a new stream per voter, failure-site recovery hints keep the immediate action and retry constraint (details in `explain CODE`), `explain --json` keyword searches return IDs and titles, the guide keeps one discovery line, and the parallel-quota recipe refreshes only the peers the next wave may use.
- Release cycle: version-bump pushes to main run the candidate matrix that release_flow adopts (no second dispatch on the same SHA), publish reuses the validated candidate reports for source gates (traceability, G3 live and digest-bound G4 checks stay), workflow edits use the targeted Windows inventory unless they change Windows execution or suite selection, release_flow --resume reuses fresh CI and completed live stages, and serial latency checks run on one cell per OS.
- Faster tests: REL-005 reruns 10 representative offline cases, and the slowest ag, catch-up paging and fake-process tests no longer pay real setup or wall-clock waits.

### Fixed

- ag quota refresh no longer fails as a whole when agy reports an unused pool with reset time 1970-01-01: the pool reads as a full window starting now, and one unusable bucket no longer drops the other pools' readings.
- cc C-5H shows n/a again on plans without a session window (regression in 0.26.16): the claude 2.1.33x plan banner and the "What's contributing to your usage?" tips no longer make `/usage` look incomplete, which had recorded C-5H as unknown (`?`).
- Live monitor: a terminal resize clears the screen and repaints every row, so cells left beyond the new width do not linger.
- Monitor: a pool note that does not fit its row (`limited by C-7D (own 92%)`, `(X-30D n/a)`) is indented under the pool name instead of starting at column 1.

## [0.26.16] - 2026-11-25

Includes the unreleased 0.26.15 audit fixes.

### Added

- `peerhub ask` samples machine load before launch. On high CPU or low free RAM it waits up to 120 seconds while other asks hold active leases. Dry runs report the load without waiting.
- API peers retain scoped billing observations in `core.db` and expose them in diag and monitor JSON. Offline balances, estimates and charges stay separate from usage and unreconciled execution evidence (closes #472).

### Changed

- Lowered the CPU warning threshold for asks and batches to 80%. The guide and parallel quota lesson tell callers to check load before starting work and count other sessions' asks.
- Quota and Antigravity transport probes get twice the timeout at high CPU load. Transport detection retries a timeout once and can reuse a successful result for the same installed binary when the machine is busy.
- Packaged defaults record agy 1.5.17 in revision 2026-11-25.2. The model lists are unchanged and will be rechecked when the machine is idle.
- Monitor and `diag running` identify local asks whose caller, wrapper and provider processes have exited. The `a2` alert clears immediately for dead asks and remains visible for live orphans. The next ask start, batch run or monitor repair releases dead leases and records uncertain abandonment.
- CI runs the full deterministic suites and the publish verification suites in parallel, with the monitor latency limit checked serially. Publish runs the G7 invariant tests as part of G0, and the release recipe puts the version bump in the last feature PR.
- An internal refactor shares the monitor group catalog and saved preference reader below the CLI, enforces the extensions-to-CLI import boundary, and centralizes the provider usage candidate factory and shared A2A journal types. Binary resolution and peer-kind imports use their canonical modules.
- Diagnostics and monitor share quota-row projection, pool health, and CLI formatting for quota bars, durations, and percentages.

### Fixed

- The command reference records retained compatibility forms and their canonical replacements.
- Fixed the monitor defaults reset example and retired adapter links in historical reviews. User-facing Markdown is checked for common encoding damage.
- Batch runs validate every task's effective local profile before workers start and use request IDs for Windows-safe prompt filenames (from PR #470).
- Continuous monitor watch updates activity alerts and read status with the activity rows. JSON `min_quota.state` reports stale zero as `aged` (from PR #470).
- `diag readiness` stops using remaining quota at reset, including when a parent pool would otherwise limit a child (from PR #470).
- Core Stream reads return the Stream row and its ordered members from one snapshot (from PR #470).
- Core and account recipes keep the same explicit store throughout, and the guide describes offline batch profile checks (from PR #470).
- API billing uses private per-store HMAC scopes, preserves validated usage on uncertain replies, and omits unexpected response bodies from diagnostics. Custom API peers show provider monetary facts, offline monetary storage is capped with replay protection, and the Bridge and diagnostics work with the billing extension disabled (#472).
- Claude Code `/usage` recognizes ASCII progress bars and rejects inline readings whose reset belongs to an unfamiliar section (#472).
- Claude Code `/usage` preserves recognized measurements from partial reports and leaves configured windows unknown when unfamiliar sections may account for them (closes #472).
- Deterministic tests use a quiet CPU and RAM sample and isolate the Antigravity transport cache. The ask gate and probe tests supply their own resource readings.
- Linux ask liveness uses the boot ID and process start ticks, so wall-clock corrections do not revoke live leases. Legacy timestamp mismatches and unverified leaderless sessions remain unknown.
- POSIX asks record their launch identity before the provider can execute. The reaper leaves unresolved invocations with missing process evidence unknown.
- The reaper and `diag running` follow the current invocation when a retry reuses a delivery. The reaper can also expire a dead wrapper's pre-invocation claim without changing delivery certainty.
- Under resource pressure, asks check for activity and reserve a launch in the same store transaction. Confirmed-dead asks do not make the gate wait, and the existing wait limit still applies.
- Antigravity transport detection verifies the running version before using a cached result, tracks the executable behind recognized Windows launchers, and renews the ask lease between probes.
- Monitor keeps the orphan alert for an unresolved delivery after another ask takes over its claim.
- CI failure artifacts and G2 release evidence include the outcomes of the serial monitor latency checks.
- Package tests retry interrupted builds and installs in fresh directories and share only completed attempts across workers.
- The monitor activity SQL wall-clock check runs in the serial CI step. VM-step and query-plan checks stay in the parallel suite.
- CLI adapters kill and reap a spawned child if a worker fails to start, and report the delivery as uncertain.
- Claude Code and Codex CLI deliveries report uncertainty when the prompt was only partially written, even if the CLI exits successfully.
- Antigravity argv parsing applies the event-size limit to the JSON object and validates trailing whitespace independently of pipe chunk boundaries.
- Antigravity commands with wrapper arguments probe their own help output instead of reusing a transport decision for the same interpreter and version.
- Monitor hides expired quota windows in both layouts and excludes them from the header age. `--show-quota-notes` names the retired windows.
- Monitor updates exhaustion alerts and PEERS quota summaries when windows expire between reads.
- Monitor retires stored relative quota resets using the observation timestamp and reports the expiry in quota notes.
- The live monitor calculates title age from the same retirement-filtered quota evidence as snapshots, scoped to the watched peers.
- Hidden quota windows can no longer distort pace gaps or flatten the expanded QUOTA tree when they share a visible window's name.
- Monitor and diagnostics report quota probes that still time out under high CPU load as delayed by load.
- Filter lease-active asks by peer before applying the `diag running` limit.
- Validate explicit batch task profiles during dry runs using the ask resolver.
- Hide unavailable quota windows in both human monitor layouts by default and omit unread pools from the pace gap. Use `--show-quota-notes` to restore the count, names, reasons and gap placeholders.
- Reject `diag --plan --view rich` and open the lesson index with bare `explain` or `explain list`.
- Fit profile lists and monitor help to narrower terminals while preserving complete profile guidance.

### Documentation

- Consolidated the command, monitor, adapter, store and maintainer references, shortened overlapping offline lessons, and moved historical implementation and design records into `docs/history/`.
- Archived dated lesson observations and M1 skill examples, identified the monitor and prompt-cache decisions as active, and labeled the frozen M1 audit as historical evidence.
- Correct quota refresh and unavailable-window descriptions, the monitor snapshot example and redraw behavior, and guide help and size measurements.
- Clarify batch resource throttling, per-task quota refusals, and Argon's shared Gemini pools.
- Fix the profile smoke recipe and add API peers and links to packaged CLI version observations.

### Changed (internal)

- Documented the repository maintenance tools' import and packaging boundaries and added architecture checks.
- Moved plan models, durable journaling, deadline execution, skill source and projection code, and delivery projection rebuilds to dedicated modules.
- Architecture tests enforce the Core, extensions, and CLI import direction and public cross-layer imports.
- The command inventory checks that the command reference lists every argparse command, including aliases. The documentation map and offline lessons link to the owning procedures.
- Split provider lookup, CLI subprocess lifecycle, output parsing and display, and Antigravity transport detection into dedicated adapter modules.
- Separate recovery guidance data, outcome classification, and CLI rendering, and split monitor activity rendering into running asks, recent asks, and lead sessions.
- Consolidate scalar, text, timestamp, and digest helpers in Core, unify CLI quota refresh scheduling, and move profile telemetry into its extension.
- Split quota and account probes into provider modules with shared probe helpers.
- Split the Claude Code, Codex, and Antigravity CLI adapters into provider modules. Antigravity owns stream parsing and transport detection.
- Split session receipts, delivery projections, and ask budgets into separate modules and moved provider usage validation alongside normalization.
- Split bridge exceptions and durable control handling into dedicated modules.
- Split Bridge schema initialization, retained sessions, fenced delivery, and the certainty and reconciliation ledger into dedicated modules.
- Split monitor terminal links, formatting and layout, and bounded SQLite queries into dedicated modules.
- Split monitor frame rendering by section and separate alert, activity, quota, and session projections from snapshot assembly.
- Move CLI parser registration and handlers into command-family modules.
- Extract terminal output helpers, diagnostic dashboard and quota-plan read models, and explain command rendering into dedicated modules.
- Move dated design plans, audits, debates, and scoring evidence to the design archive.

### Removed

- Removed internal compatibility import shims. See the [command compatibility reference](docs/commands.md#compatibility) for retained forms.

## [0.26.14] - 2026-11-25

### Fixed

- The live monitor turns terminal auto-wrap off while it draws. A row wider than the terminal (symbols drawn double-width on CJK consoles) is now clipped at the edge. Since 0.26.12 rewrote only changed rows, such a row spilled onto the next row and left stale fragments there until the next full repaint.

## [0.26.13] - 2026-11-25

### Changed

- Parallel asks have no PeerHub count cap. Batch runs require a positive caller-chosen `--max-parallel` and wait to launch more work when free RAM is below 6 GB or CPU load reaches 90% while other asks run; with none running the task starts with the warning. Already running asks continue.
- The JSON `load` object drops `limit_default`, `limit_ceiling`, `slots_free`, and the per-peer `limit` and `free` fields. It adds `cpu_busy_pct`, `cpu_busy_warn_pct`, and `cpu_logical_cores`. Batch dry runs now use the same `load` object, with `load.active` and `load.active_by_relation` replacing the top-level `active_now` and `active_by_relation`.
- Packaged defaults record cc 2.1.332 (2026-11-25); the cx and agy model catalogs were re-observed unchanged.

## [0.26.12] - 2026-11-25

### Fixed

- The live monitor rewrites only the rows that changed each second and repaints the whole frame when its row count changes (a resize) and once a minute. Repainting the full frame (colour and hyperlinks included) every second for a day filled a VS Code terminal until its window hung.

## [0.26.11] - 2026-11-25

### Changed

- On 2026-11-24, the lead measured `ag.argon` drawing from the shared Gemini quota after Antigravity stopped reporting A-7D and reset the Gemini weekly quota early on 2026-11-23 at 20:15Z. Packaged defaults now reflect the shared quota, show the legacy bucket as `n/a` when absent, and list the new Carbon models and Orchestrator aliases with unverified pools.

## [0.26.10] - 2026-11-24

### Added

- Monitor POOLS and QUOTA show `MARGIN` beside `PACE(pp)` so readers can see how early or late exhaustion is expected relative to reset. `diag --plan --json` adds `exhaust_margin_seconds`.

### Changed

- Monitor POOLS and QUOTA give quota bars room to grow before expanding FAMILY with full profile lists and inline notes. The bar grows again with any remaining space. The POOLS rule aligns with the data columns.

### Documentation

- The monitor guide and design record `docs/design/monitor-pace-health-2026-11-23.md` describe the owner's MARGIN amendment implemented in lane K (PR number pending).

## [0.26.9] - 2026-11-23

### Changed

- Compact and expanded monitor tables share pace colours, even-burn ticks, exhaustion and reset times, configured profiles, and weekly pace gaps.

- `peerhub monitor` reads activity more often during terminal watch, keeps the Guide visible in the header, and links to existing local files and documentation on supported terminals.

### Added

- `diag running` reports caller evidence and session ownership, with ownership counts in `diag --plan` and batch dry runs and setup guidance in `peerhub explain caller-ownership`.
- `diag --plan` shows quota exhaustion alongside reset and weekly pace gaps against `X-7D`, with pool health, freshness, and parent limits in JSON.

### Fixed

- A fresh zero from any reporter gates configured pools on the same account. Monitor and plan count only samples from the same reset window for `fast` and agree at the pace band boundaries.

- `diag --plan` ranks each pool's own action alongside its effective parent and applicable gates, and keeps the refresh reason for stale zero readings. Quota projections accept both `Z` and `z` timestamp suffixes.

- `diag --plan` uses the most restrictive applicable gate for pool advice. Monitor and plan share relative reset handling and missing quota markers. Expanded QUOTA uses spare width for its bar, and redirected rich frames show the Guide trailer when it fits.

- `diag --plan` applies exhausted gates to all configured pools for the same profile and account and shares the monitor's plan-omission rule. Monitor frames show an early margin for tied display times, keep AGE ahead of the bar, and show a Guide trailer when the link is unavailable.

- Monitor and `diag --plan` agree on displayed quota, including small positive balances, reset windows and parent-limited budgets. The monitor keeps even-burn ticks at the filled edge and weekly gaps with POOLS, links STATE and FAMILY details, and prints a plain Guide on a terminal when space permits.

- `diag --plan` identifies scoped weekly parents using complete configured profile IDs and shows the effective quota of limited children.

- The live monitor's "oldest quota age" counted a measured reading of a pool the peer no longer needs (for example an old `X-30D` window), so it showed days while every shown pool was fresh; it now counts only the pools the peer requires.

### Documentation

- Design record `docs/design/monitor-pace-health-2026-11-23.md` documents the monitor pace-health and caller ownership work implemented in PRs #460-#468. The nine debate rounds and scoring through round 5 are in `docs/history/design/monitor-pace-health-2026-11-23/`.

## [0.26.8] - 2026-11-23

### Fixed

- On Windows, synchronous `peerhub observation refresh` uses Job Objects to clean up Claude and Codex probe subprocesses and their children (#453).

### Changed

- `batch run --dry-run` previews named defaults using ask's profile resolution, and `diag --plan` identifies other mapped in-flight pools by name in its `n/a pools` clause (#447).

## [0.26.7] - 2026-11-23

### Added

- Added CLI aliases `peer show` for `peer get`, `-w` for `--workspace` on all four `profile` commands, and `ask --prompt-file` for `ask --query-file` (#446).
- `diag quota --max-age-seconds N` filters quota readings by age and reports how many older readings it hid. `diag --plan` accepts repeatable `--peer` and a read-only `--observation-db` while load remains global to the selected store (#446).
- `peerhub ask --dry-run` previews the resolved settings, stream, session and replay status offline without writing to the store (#446).
- `peerhub suggest --candidates` shows profile eligibility, quota facts and reasons for the selected tier, with the same facts in a `candidates` array when using `--json` (#446).
- `session list` and `session show` report the monitor's stored context estimate and its age, with token count in JSON (#446).
- `peerhub explain exit-codes` documents process exit codes and where commands report errors (#446).

### Changed

- `diag --plan`: the `(stale)` tag leads the reason, so an 80-column terminal cannot cut it off; `suggest --candidates` says `not suggested (profile setting)`; the `update --plan` steps check store health (`diag health`) before the monitor restart; the README upgrade waits for running asks and its restore step names the interpreter that runs PeerHub.
- CLI help explains positional arguments, option units and defaults, record inputs, and how `suggest --task` builds the suggested ask command (#446).

### Fixed

- Windows background quota refresh cleans up the probe's Job Object on cancellation, timeout and completion, including when the wrapper has exited (#444).
- `LOW_QUOTA_FRACTION` has one source in `peerhub/core/quota_policy.py` (the monitor, diag and suggest read it; `peerhub suggest` stays importable with the extensions disabled).
- Monitor account snapshot tests use a fixed terminal width so the failed-probe row keeps its stale marker in parallel CI (#442).
- `diag --plan` names only applicable table pools in the profiles footer and in-flight list, counts other mapped in-flight pools in an `n/a pools` clause, and keeps all per-pool counts in JSON.
- `batch run --dry-run` gives one active-ask warning when the projected total exceeds the ceiling.
- `explain discovery-commands` points AI sessions to `peerhub diag --plan` and identifies `peerhub monitor` as the human screen.
- The README upgrade steps check store health before restarting the monitor and show one installer example with the alternatives in prose.

## [0.26.6] - 2026-11-22

### Added

- Dry-run batch previews use ask's resolved profile when available, and the diagnostic plan footer names in-flight pools that lack applicable rows (#447).
- Windows quota refresh results include an API and WinError warning if a background probe cannot be contained in a Job Object (#444).
- `update --plan`: the printed backup and restore commands run the interpreter that runs PeerHub (not a bare `python`, which may lack peerhub for a pipx or uv install); the scoring record `docs/history/design/scoring-2026-11-22/` (rubric, six rounds, overall 95.2) documents why 0.26.6 ships.
- `diag --plan`: a stale window keeps its own `(stale)` tag even when a sibling window decides the reason; `explain parallel-quota` says a profile listed under several pools spends each of them.
- `diag --plan` tags fast pools and family gates in the text table, emits compact JSON, and counts lease-active asks with no quota pool. `update --plan` prints a restore command for the selected store after the backup command.
- `diag --plan` tags fast pools and family gates in the text table, emits compact JSON, and counts lease-active asks with no quota pool. `update --plan` prints a UTC-stamped backup path followed by a restore command for the selected store. Restoring validates the backup and rotates `workspace.generation`.
- `diag --plan` load line adds `in flight POOL N` (and `by_pool` in `--json`): lease-active asks per quota pool, the spend the readings do not show yet. Docs sections H and J say which ranking answers which question.
- `diag --plan`: a pool is `rest` only above PACE +20 (was +10; owner: up to +20 ahead of an even burn is fine); `--json` rows add `profiles`; README gets a First ask section and an upgrade plan with a real restore step. A `profiles:` footer before the load line lists the profiles that spend each applicable pool in table order.
- `diag --plan --json` reports quota age, TTL, FAST state, family and parent per pool, with unavailable sibling windows listed on weekly rows.
- `peerhub batch run` dry runs show task profiles, including `(peer default)`, and resolved workspaces, report writable workspace overlaps and low free RAM, and compare concurrent batch tasks plus sampled active asks against the default and ceiling. An unavailable active-ask count displays as `active now ?`, and dry runs report settled and uncertain counts for replayed batch IDs. Help includes a valid manifest example, the warning kinds, batch-ID replay and reconciliation guidance, and the full-reply behavior of `--responses`. Final reports summarize outcomes and include diagnostic commands for the selected store on failed or uncertain tasks.
- `diag --plan` load line: a failed or cut-off lease read shows `?` (it counted at most 20 rows before and could show 0); the limit is 500.
- `explain parallel-quota` and `docs/batch.md` J cover in-flight spend, per-task quota refusal, one wave per manifest and batch-ID replay; the top-level `--help` epilog gives a start line (AI, human, first ask, bugs).
- `peerhub explain <words>`: one match prints in full, several print one `id: title` line each (`vote` was 6 KB, now about 0.3 KB; `--json` is unchanged); everyday words (`model`, `ram`, `free ram`, `memory`, `slots`, `diag plan`) now find a topic.
- CLI audit (three peer reviews, #446): `profile stats/check --workspace` (as `list/show`), `diag running --peer/--limit` (its JSON adds `limit` and `peer`), `profile check --json` adds `workspace`; clearer help for `ask` and `diag` (`diag` is the low-token command for AIs, `peerhub monitor` the human screen). Other findings are listed in #446.
- `peerhub diag --plan` ends with a `load:` line (`--json`: a `load` object): lease-active asks against the limits, per-peer slots and free RAM, sampled at query time; the numbers live in `peerhub/core/load_limits.py`. `peerhub monitor` is documented as the human screen and the guide tells AIs to read `diag --plan`.
- `peerhub explain parallel-quota` (named by `peerhub guide`): facts first, the AI decides. AIs read `peerhub diag --plan` (pools, the `load:` line, `--json` rows with the `profiles` that spend each pool) and never `peerhub monitor`; a default plan with a wave size n as quota and load allow; `docs/batch.md` J has the same recipe.

## [0.26.5] - 2026-11-21

### Changed

- Packaged model defaults 2026-11-21.1: observed versions agy 1.5.14, claude 2.1.330, codex 0.171.0. The model lists of `codex debug models` and `agy.exe models` match the profiles; no model was added or removed. `tools.model_ping` on 2026-11-21 confirmed the answering model for ag.neon, ag.argon, cx.effort, cx.astra, cc.fable and cc.effort.
- `peerhub guide` gets a Models line: the opt-in tops (cx.astra, ag.neon, ag.argon, cc.fable) are underused; use them for design, hard review and final checks, vary model and effort per task, and give each vote a different model.
- Compact and expanded monitor frames now trim sections from the bottom up. POOLS lists usable families by their weekly parent's PACE, most under-used first, followed by unknown PACE and exhausted pools.
- Continuous terminal monitor watch refreshes each peer's quota in the background before its readings expire and retries failed peers independently.

- The built-in peer ids and the default quota peers have one core registry, `peerhub/core/peer_kinds.py` (the old module path stays as an alias), and the quota freshness TTL lives in `peerhub/core/quota_policy.py`; the monitor section fixtures have stable names. Output is unchanged (#436).

### Added

- The live monitor title shows a heartbeat, the oldest selected quota age, and the next refresh, active probe, or retry timing in both layouts.

### Fixed

- Quota probe cleanup skips exited processes, waits briefly for terminated probes to exit, and preserves Windows process creation flags.
- Continuous monitor watch commits each peer's quota readings as soon as its probe finishes. If the refresh lock is busy, watch waits through the cooldown before retrying and continues to show committed readings.
- In compact and expanded monitor views, POOLS moves families with an exhausted binding short window to the end. The live title shows each countdown once, and short expanded frames use a one-line hidden-rows hint when it makes room for more rows.
- The monitor guide clarifies that finite scripted cycles refresh synchronously and continuous TTY watch refreshes in the background.

## [0.26.4] - 2026-11-21

### Added

- `python -m tools.release_flow run --version X.Y.Z` runs candidate CI and the local live gate, then verifies a GitHub release draft. It supports a dry run, CI-first ordering and resuming with verified evidence. Publishing remains manual (#437).

### Changed

- The monitor section order and headings of both layouts come from one catalog, `FRAME_SECTIONS`; tests and docs read it, and the release-notes test follows `__version__`. Output is unchanged (#436).

### Fixed

- The batch scratch test no longer fails intermittently on Windows: `Path.resolve()` can return the same directory in extended-length form when two threads create it at once, so the test compares directories by identity (#434). Product behaviour is unchanged.

## [0.26.3] - 2026-11-21

### Changed

- The quota thresholds each have one named source: `QUOTA_MAX_AGE_SECONDS`, `MONITOR_QUOTA_MAX_AGE_SECONDS`, `QUOTA_NOTICE_AGE_SECONDS` (the 60-minute refresh hint) and `LOW_QUOTA_FRACTION` (10 %). Code and tests read them and a test pins the README, monitor guide and lesson wording to the values. Output is unchanged.

### Fixed

- README, `docs/monitor.md`, `docs/lessons.md` and the packaged monitor lesson name the sections in the order the monitor prints them (POOLS, the suggestion, ALERTS, RUNNING, RECENT, LEADS); a test pins the text to `FRAME_HEADS`.

## [0.26.2] - 2026-11-21

### Fixed

- The monitor shows POOLS directly under the title again, in compact and `--expand`: ALERTS and RUNNING come after the `suggest:` line and before RECENT, not above POOLS (0.26.0 moved them above POOLS, #430). The section order is one constant, `FRAME_SECTION_ORDER`, and the tests derive their expected order from it.

## [0.26.1] - 2026-11-21

### Fixed

- The monitor title and stale-quota line no longer show a days-old age (for example cx X-30D 8d) after a successful refresh: a STALE pool of a peer that has a fresh reading is one the provider stopped reporting and no longer ages the peer (#426).

## [0.26.0] - 2026-11-21

### Added

- `peerhub update --check` compares installed versions and packaged model defaults with available release metadata and the local Codex catalog. `peerhub update --plan` checks for running asks and prints blockers, store backup and upgrade commands, and resume hints. Both modes are read-only.
- Rich terminal monitor frames link eligible `--query-file` inputs in RUNNING and RECENT to existing files inside the ask workspace. Monitor and human `diag quota` and `diag --live` show a refresh hint when quota readings are missing or over an hour old.
- The [0.26.0 plan](docs/history/design/plan-0.26.0-2026-11-21.md) and [regression audit](docs/history/design/audit-0.26.0-regressions.md) document the release decisions and the behavior reviewed.

### Changed

- Terminal monitor watch refreshes quota automatically again when the newest reading for the selected peers is missing or over five minutes old, so an idle watch keeps the readings used by `diag` and `suggest` current. Use `--no-probe` to opt out. Snapshots and diagnostics read committed evidence.
- Automatic watch, ask dispatch, and `peerhub suggest` share a per-store refresh lock. Ask dispatch waits at most one second for the refresh and proceeds quietly on failure. `suggest` gates on measured 5H usage at 90%, skips that gate for fresh provider-reported absence, and ranks eligible profiles by 7D PACE. Unknown quota ranks last and remains a fallback.
- Publishing requires green full-matrix CI and verified reports for the exact release commit before live evidence validation. The release keeps its installed-wheel smoke checks and records the CI run URL with the evidence.
- Batch query files use the selected store’s scratch directory (`.peerhub/tmp`) and are cleaned up when the batch exits. Capability-job spools support an explicit scratch directory and are cleaned up on orderly exit.

### Fixed

- An ag ask that returns `ask_denied_empty` after a `command` denial now tells the caller to request file reads with the read tool only.
- Monitor watch retries a timed-out quota probe once. Both layouts retain a recent measured value after a timeout and show its age in a probe note.
- Both monitor layouts give ALERTS and RUNNING space before RECENT and count unavailable pools while naming them inline. Only the newest ask per stream and peer can show live session details, including available context estimates from SESSIONS. Expanded output keeps the full store path in the header, explains unavailable quota windows, and restores the full sampled history when unbounded.
- Continuous VT watches use the full alternate screen and print the final frame on exit. Finite watches keep their output on the normal screen, and the plain expanded Guide trailer respects terminal and link settings.
- `peerhub guide` names explain topics and clarifies that batch `--dry-run` only validates. Ask receipts and alias notices require a stderr terminal in text mode and honor `PEERHUB_NO_RECEIPT=1`.
- Profile aliases honor workspace reasoning effort, and `peerhub profile list` shows the catalog with stats marked unavailable when the store cannot be read.
- Ask catch-up drops its preamble when that alone would exceed the prompt limit. A settled Codex ask can replay across packaged model or effort changes for the same request, profile, and execution scope.

## [0.25.0] - 2026-11-20

### Fixed

- Profile stats, terminal ask receipts, and stream budget warnings use per-ask token counts. Session-cumulative counters contribute deltas from the previous delivery of the same session. A missing baseline or a counter reset leaves that metric unknown.
- `peerhub profile stats` prints a compact table with token coverage and rounded token counts. `--json` retains the full measurements and per-metric coverage.

### Added

- `peerhub outcome <ask-id> accepted|rejected|retried` appends an outcome correction in the selected SQLite store. `peerhub profile stats [--json]` reports ask counts, per-metric coverage, reported usage, wall time, quota deltas per accepted answer, and measurement freshness. `peerhub profile check` checks model IDs against installed Codex and agy catalogs when available and flags profiles without a current measurement in 30 days.
- Asks print a one-line terminal receipt on stderr. `PEERHUB_NO_RECEIPT=1` silences it. Resuming a stream over its configured budget prints a fresh-stream command with a handoff hint. Inlining a query file over 64 KB prints a warning and sends the full query.
- Benchmark suite v1 (0.25.0 plan D10/A8) adds six fixed Python tasks and an offline runner for grading saved replies against hidden cases. The runner verifies all references and records versioned JSONL measurements with the effective profile settings for `peerhub profile stats`. [Benchmark instructions](docs/benchmarks/suite-v1/README.md)
- `peerhub suggest --tier standard|effort|deepthink [--task review|code|read]` prints an ask command and a reason, with structured output via `--json`. It applies the 5H usage gate and ranks eligible profiles by 7D PACE.

### Changed

- `peerhub profile list` shows ask counts and stale measurements in `STATS`. Profile measurements reuse the existing Bridge evidence. SQLite adds outcome corrections and quota deltas with links to the source readings. Quota intervals require a single observed in-flight ask on the pool and comparable readings from the same reset window.
- PeerHub prompt templates put the full fixed instructions before task and stream facts. Cache savings remain unproven until 0.25.0 telemetry shows them.
- Monitor watch reads committed quota by default. Pass `--probe` to collect during watch. CLI dispatch for subscription peers on default accounts and `suggest` attempt a quota refresh only when the snapshot is missing or older than 15 minutes.
- The monitor's `suggest:` line honors `suggest = false` in profile configuration, matching `peerhub suggest`.
- `peerhub monitor` (#414): a child pool in POOLS (`└─ F-7D`, `└─ 3P-5H`, `└─ G-5H`) has its own bar, so it no longer looks like its parent: filled `▬` in the state colour and empty `╌` in dim, 20 cells with the same shrink rule (to 4 cells, then hidden); the ASCII form is `=` filled and `-` empty. A parent keeps `█░` (`#.`). The plain `--expand` QUOTA `[BAR]` column draws a child row the same way. An empty cell is never a space, so 0% still shows.
- `peerhub monitor`: one `Guide` link (OSC 8) at the right end of line 2, in the compact and the `--expand` frame, in the rich view on a terminal only. It points at `docs/monitor.md` of the running version (`https://github.com/greatgc-flow/peerhub/blob/v<version>/docs/monitor.md`) and is left out of a development build (no tag to point at) and with `PEERHUB_NO_LINKS=1`. It is the first thing dropped on a narrow terminal, before any data, and is never cut. The width helpers (`visible_len` and the monitor's width functions) ignore OSC 8. The plain view has no link bytes; its `--expand` frame, printed whole (not height-bounded), ends with a plain `Guide: <url>` line. New page `docs/monitor.md` explains the whole screen; the README and `peerhub explain monitor-view` point at it.
- Model refresh 2026-11-20 for claude 2.1.329, codex 0.171.0 and agy 1.5.13: observed versions and profile sources updated; one profile added. agy lists the new `gemini-4-neon-{low,medium,high,xhigh}` and `gemini-pro-orchestrator-neon`; their pools (G-5H, G-7D) are recorded as unverified in `[exact_model_pools]`, new profile `ag.neon` (gemini-4-neon-high). Hard benchmark (one run each): neon medium 98, high 100, xhigh 100 (383 s); `cx.effort` (sol 6.2 high) 100 in 48 s and `cx.astra` 100 in 37 s after the sanitizer fix.
- `peerhub guide` (0.25.0 plan D5): now at most 1600 bytes of decisions only: which peer, which tier, the stream reuse rule, fresh votes, the batch cap, the timeout, how to treat an uncertain result, and one pointer line to `peerhub profile list` and `peerhub explain <topic>`. The profile table is gone (it was `peerhub profile list` all along). The rare hazards, the store and upgrade steps, the load limits, the cost side effects, the accounts rules, the discovery commands and the issue-report steps moved to six new `explain` topics, word for word: `ask-basics`, `writes-and-uncertain`, `store-and-upgrade`, `batch-and-load`, `discovery-commands`, `report-issues`; every earlier guide fact is reachable through `peerhub explain lessons`. The batch example and every doc now say `--max-parallel 3` (it was 2), from one constant (`RECOMMENDED_MAX_PARALLEL`).
- Vote policy (0.25.0 plan D6/A5): a routine check is ONE reviewer; a consequential decision (release, schema, deletion, public API) is 3 independent peers with unanimity. Routine checks and all three votes always run fresh, even when a stream name is given; a named stream is for review rounds on one diff only. Reply template `VERDICT / BLOCKERS / NITS`, at most 300 tokens. It is text in the guide and in the existing topic `independent-peer-votes`; there is no new `vote` command (`batch run the batch response option` already runs votes).
- Profile fields (0.25.0 plan D11/A9): four optional keys, validated in every config layer: `alias_of` (a deprecated alias takes the binding of another profile of the same peer), `effort_override`, `suggest` (default `true`; `false` = never recommended automatically) and `measurement` (`measured` default, or `unmeasured`). `cx.deepthink` is now an alias of `cx.effort` with effort `xhigh`: it resolves to the same model and effort as before, still works, and prints one stderr line when an ask uses it. `cc.deepthink`, `ag.effort` and `cx.deepthink` have `suggest = false`; every `ca`, `oa` and `ga` profile is `unmeasured` until it has a recorded measurement. `peerhub profile list` has a `NOTES` column (alias, not suggested, unmeasured) and `profile show` lists the four fields with their source layer; `--format json` carries them.
- Freeze rule (0.25.0 plan D12): no further monitor cosmetics and no top-tier benchmark reruns until the 0.25.0 telemetry data exists (D1-D3).

## [0.24.29] - 2026-11-20

### Changed

- `peerhub monitor` re-layout (#412), compact and `--expand`, plain and rich: the order is line 1 (`ATTN`), the title line (it carries `DB:<source>`; `--expand` prints the full path as one line near the end), `POOLS` with the `suggest:` line as its footer, `RECENT`, `RUNNING`, `ALERTS`, `LEADS`, `QUOTA`, `PEERS`, `EXECUTION`, `SESSIONS`, `USAGE`, the `CONTEXT` note; the compact frame stops after `LEADS`. `RECENT 130 (2 running)` lists finished asks only, newest first (a running ask stays in `RUNNING` and is only counted in the head). A compact row is `ok 3m cc.effort lead7 s-ab12 R u3 62k/6% c91% "reply"`: state, age since the end, profile, lead, name, `R` resume or `F` fresh, `u<uses>`, context, cache-read share and reply; a narrow terminal drops the cache share, then the lead, then the mode and uses, then the context (the name and the reply stay; text is cut by cell width). `--expand` shows the newest 8 as two lines: `ok 14:02-14:05 (3m12s) cc/opus-4 [high] lead7 s-ab12 gen2 R u3 ctx 62k/1M 6% now` and `in 41k out 2k cache r38k w3k 91% | ask "..." -> reply "..."`. The session values (mode, uses, generation, context) are those of the stream's newest session now; fresh, tombstoned and missing sessions show `-`, never 0, and `cx` and `ag` show `-` for the context. The read model joins them in the activity statement, so they do not depend on the `SESSIONS` sample and the query count is unchanged. The height bound still applies (two rows less than the terminal). Compact: rows shrink first, from the bottom up, then the lower sections go; the ATTN line, the title, the `POOLS` header and `RECENT`'s header with one row go last. `--expand`: RECENT is allocated before the sections below it (8 entries of two lines when the top with them fits, e.g. 37 rows at 118 columns; else one-line rows, then fewer rows, two at least), and those sections take what is left and go from the bottom up, with `+N rows hidden`; the ATTN line, the title, `POOLS`, the suggestion and RECENT's header with two rows are never dropped (from a height of about 20). The plain `--expand` frame no longer starts with ALERTS and a grouped ACTIVITY section: it has the rich frame's top, order and ladder (ASCII, no colour, QUOTA with the 8-cell bar), and its per-section allocation by severity is gone (the sections are cut from the bottom). JSON: ask rows gain `session` (`generation`, `execution_mode`, `uses`, `provider`, `context`; null when there is no joined session) and `tokens.cache_read` / `tokens.cache_write`; no field is removed. The old RECENT context estimate that the view joined from the `SESSIONS` sample (`ctx 2% est, 3m ago` on a row) is gone; the SESSIONS, CONTEXT and PEERS sections keep it.

## [0.24.28] - 2026-11-20

### Fixed

- `peerhub monitor` now draws on the terminal's alternate screen (like `top`) and restores the screen on exit. In the VS Code terminal the pinned command line (sticky scroll) covered the first line (`ATTN`) of the live frame; there is no command line on the alternate screen (#410).

## [0.24.27] - 2026-11-19

### Fixed

- `peerhub monitor` live and bounded frames now use two rows less than the terminal height, so the first line (`ATTN`) no longer scrolls off the top when the command line stays on screen (VS Code terminal, #408).

### Changed

- The `ag` recipe (`peerhub explain ag-recipe`) now says never to mention a shell fallback in an ag prompt: headless mode denies `command`, and a prompt that permits the fallback can end the turn with an empty reply (#406). Say "use only your file read tool; if a file cannot be read, say so".

## [0.24.26] - 2026-11-19

### Fixed

- The reply sanitizer no longer turns `token = ...`, `password: ...` and similar assignments in a model's code into `[REDACTED]` (#398). An assignment to `api_key`, `token`, `secret`, `password` or `passwd` is redacted only when the value looks like a credential: a quoted value of 6 or more characters without spaces, or an unquoted run of 6 or more characters with a digit that is not followed by `(`, `{` or `[`. Residual risk: unquoted all-letter values, quoted values with spaces and short values are not redacted, and a digit-bearing identifier such as `value2` can be. It is not a secret scanner (see [accounts](docs/accounts.md)).

### Changed

- `peerhub monitor` (#400): a pool whose state is `n/a` (the plan does not report the window, or the provider disabled it) is never a row in POOLS or QUOTA, compact or `--expand`, plain or rich; the POOLS count is the rows drawn, QUOTA names each hidden pool after its peer's row (`(C-5H n/a)`, `(X-30D n/a)`), and `--show-quota-notes`, the suggestion line, PEERS, `diag quota` and JSON are unchanged. Aged, unknown and reset pools stay visible.
- CLI audit (#401): `peerhub ask` with an unregistered peer is now a user error (`peer_not_found`, exit 1, it was `ask_unexpected_failure` with exit 2); `profile show` errors no longer begin with the Python class name; `monitor defaults show` prints a table (JSON only with `--json`); `account list` with no bindings prints `(no accounts)`; `peer get` and `stream show` print `-` for a missing value (it was `None`); every option has a help text and every `--json` says `Machine-readable JSON output`. JSON output is unchanged.

## [0.24.25] - 2026-11-18

### Changed

- Model facts re-observed on 2026-11-18 for codex-cli 0.170.0 (`codex debug models`), agy 1.5.11 and Claude Code 2.1.327 (`defaults_revision` 2026-11-18.1, #396). `cx.effort` and `cx.deepthink` now use `gpt-6.2-sol` (high and xhigh) and `cx.astra` uses `gpt-6.2-astra` (high); `cx.standard` is unchanged (`gpt-6-luna`, low). The ag and cc profile models are unchanged and `ag.deepthink` stays `claude-sonnet-5-5-high`. The tier rule for ag deepthink now says it stays until a Gemini pro model with a proven quota pool exists. Ping results (`python -m tools.model_ping`, 2026-11-18): all 13 PASS, so every CLI profile `checked` date is advanced; for cx the ping proved model and effort, for cc and ag the model only.
- Benchmark evidence (hard task, one run each, 2026-11-18): `gemini-4-hydrogen` and `gemini-pro-orchestrator-g1-pro` scored 100/100, which is single-run noise territory. Their pools stay `unverified` (`gemini-pro-orchestrator-g1-pro` is new in `exact_model_pools`, A-7D; the four `gemini-4-hydrogen-*` entries got `checked` 2026-11-18), so no profile uses them yet. The three cx profiles were run on the same task after the cx weekly reset (two runs each): the two uncorrupted replies (`gpt-6.2-sol` high, `gpt-6.2-astra` high) scored 100/100 in 67 s and 46 s; the other four replies were corrupted by the reply sanitizer, which turned `token = ...` in the model's code into `token = [REDACTED]` (scores 0 to 14; #398), so they say nothing about the models. Cards say `hard 2026-11-18: 2 of 6 valid, #398`.

## [0.24.24] - 2026-11-18

### Changed

- `peerhub monitor` (#394): a section that reads a capped sample says so (`sample N/M` in the head of EXECUTION, SESSIONS, USAGE and CONTEXT; M only when it was counted), EXECUTION labels its certainty counts "sample only" and prints the running asks from the leases, and USAGE and CONTEXT are partial when the sessions they come from are. PEERS lists up to 8 peers (all six built-in peers) and says `showing N of M peers` when capped. QUOTA lists the peers in POOLS' order. The two dates have two labels: `Model facts: profile defaults rev ... (date)` and `Facts: ... (version check <date>)`. The legend says that n/a means the plan no longer reports the window (`diag quota` may keep an older value). The cc Fable window F-7D is limited by C-7D in POOLS, QUOTA, `suggest:`, `diag quota` and `diag readiness`: with both fresh, LEFT is the lower of the two, and when C-7D is lower the reset is the nearer of the two and PACE and state are C-7D's (the worse state; a fresh exhausted C-7D is `blocked`); F-7D's own value stays in the POOLS note. JSON gains only optional fields (`sample_total`, `peers_total`, `sample_size` and `truncated` in usage and context, `effective` in `diag quota`, `limited_by` and `own_remaining` in `diag readiness` pools).
- `peerhub session list` prints LAST_SEEN as UTC time (`2026-11-18 04:25:31Z`) instead of epoch seconds; `--json` is unchanged.

## [0.24.23] - 2026-11-17

### Changed

- `peerhub explain ask_denied_empty` and the `denied_empty` row of `docs/guidance-reference.md` say what `denied_actions` holds (#391). For ag it reports only the tool names, for example `command` or `read_file`: the path or command of a denied action is intentionally not read, because a command line can hold secrets, so PeerHub cannot show it. For cc each entry is `Tool: detail`, or just `Tool` when the detail is absent; secrets are redacted before the detail is cut to 120 characters, and `...[truncated]` is appended when it is cut. The old text promised "names or commands" for every peer. The text now points to the order of causes in `peerhub explain ag-recipe`. Only guidance output changes; stored data and JSON fields are unchanged.
- Lesson `ag-recipe` (#391): a prompt path is not glob-expanded, and an attempt to read a literal `*` path can be denied; the order of causes now has allow-list scope (agy's `permissions.allow` read roots and shell rules: reads outside the `-w` root, `grep`/`cat` and unlisted CLIs are denied headless) in place of "a shell command not allow-listed"; without matching rules ag cannot run commands and cannot read outside its workspace, so give it inline text and take its text answer.
- Lesson `cx-sandbox-and-prompt-hygiene` (#391): cx sandbox lanes cannot open the peerhub store, so reader asks must be launched by the orchestrator; for long cx asks use checkpoint receipts and a silence timeout, because `runtime_error` can leave partial edits.
- `CONTRIBUTING.md` release steps (#390): a full-matrix job (seen on Windows with Python 3.11) can reach the 60 minute limit and is cancelled, which fails `ci-pass`; `gh run rerun <RUN-ID> --failed` repeats only the failed and cancelled jobs. The release target is the 40-character commit id.
- Not built (#391): a check of agy's settings by PeerHub. PeerHub does not own that settings schema.

## [0.24.22] - 2026-11-17

### Fixed

- Live monitor frames anchor each logical line to its screen row. On a terminal that draws rich glyphs wider than expected, wrapping no longer accumulates from one row to the next and pushes the first `ATTN` line off the screen. Shorter redraws still erase old rows. Simulated wide-glyph terminals cover this failure; this is not a measurement of a particular Windows console.
- The compact and rich expanded `POOLS` views show configured weekly pool dependencies, including `cc F-7D` under `cc C-7D`. A fresh exhausted parent marks a usable child `blocked`, while preserving the child's measured remainder, reset and pace. The parent reason stays visible, and the rich expanded `QUOTA` state agrees with `POOLS`. Stale, unknown, reset or ambiguous parent evidence is not reported as a current block. Quota collection, profile eligibility and JSON evidence are unchanged.

### Changed

- Quota notes such as `not reported by plan pro` and `disabled by provider` are hidden by default in compact and expanded output. The `n/a` state and family stay visible. Add `--show-quota-notes` to display those explanations; this does not hide actionable dependency blocks or collection errors.
- The `LEADS` header names its list entries and found sessions separately, for example `LEADS 2 entries | 1 session found`. Expanded output retains earlier caller entries with no session; compact output retains entries with a session or running ask. The first-line lead count still means distinct callers attached to open asks. A found session is not necessarily confirmed alive. Collection, stored data and JSON counts are unchanged.

### Added

- `peerhub monitor --compact` explicitly selects the existing default layout. It is mutually exclusive with `--expand`. Both layout flags and `--show-quota-notes` apply to human output and reject `--json`.

## [0.24.21] - 2026-11-17

### Added

- `docs/api-credits.md` (#386): where to read the balance of each API by hand, why PeerHub cannot, and what the account-side answers (402 or 429 with `RESOURCE_EXHAUSTED`) mean; measured, reported and vendor statements are kept apart.

### Changed

- `peerhub monitor --expand` in the rich view (#388) looks like the compact frame, with the quota on top. Before, it was a third layout: plain pipes on line 1, a `PeerHub Monitor | <status> | <time>` title, ALERTS and ACTIVITY first, and the QUOTA table (8-cell bars, `THREAT`/`ON_PACE` words) only after them, at line 208 of 558 on a store measured with `--snapshot --view rich --expand`.
  - The frame starts exactly as the compact frame does: the pill line, the header line, `POOLS` and the `suggest:` line. `POOLS` lists every pool: there is no cap and no `+N pools` line, and a 5-hour row that does not bind is listed under its 7-day pool too. The suggestion wraps without a cap. The header no longer says `Fields hidden · --expand`.
  - One line with the store follows (`DB:env (<path>)`; it wraps on a narrow terminal and is never cut), then the detail sections in one order: ALERTS, RUNNING, LEADS, QUOTA, PEERS, EXECUTION, SESSIONS, USAGE, CONTEXT, any other selected group, and RECENT last. The legend and the coverage footer end the frame as before. The frame's own title line is gone.
  - QUOTA details: the STATE column is the state of the POOLS row (the same glyph, word and colour), a new FORECAST column carries the projection (`threat`, `on_pace`, `safe`, `insuff`), and the 8-cell bar column is gone. The legend line is `FORECAST: insuff=insufficient projection data; threat=exhausts before reset` (it was `STATE: INSUFF=...`), and the legend's `BAR` line no longer has the even-burn sentence. An evidence state that the state word does not name has a note (`cc F-7D evidence UNKNOWN; next: peerhub observation refresh --peers cc`). ACCOUNTS, the reset credits and the notes are kept.
  - Every section head is a rule (`── RUNNING 4 · ag 1 cc 2 cx 1 ───`, `── QUOTA [OK] · measured remaining ───`), and the entries have the compact markers with every field kept: a RUNNING entry starts with `►`, `!`, `×` or `?`, a RECENT entry with its state dot, and a lead's `ctx` has its meter. The rows of a section join their fields with ` · `, not ` | `.
  - One width rule: every line of `--expand` uses the terminal width less one column (the compact frame still stops at 100 columns). Very narrow terminals get fitted lines instead of `Narrow; use >=20 columns`.
  - `NO_COLOR` keeps this layout without colour (the pill line no longer depends on colour), and output that cannot show Unicode gets the same layout with ASCII glyphs. One palette: the old SGR codes `31`, `32`, `33`, `1;31` and `2` are no longer printed.
  - On a terminal of bounded height the frame keeps its own top and ends with `+N rows hidden` and the `peerhub monitor --snapshot --group all --expand | more` command (then the coverage line when there is room); a section head never stands alone before that line. A group that failed starts with the class of its error in the unbounded frame too.
  - Unchanged: the compact frame, `--json`, and `--view plain --expand`, which is byte for byte the 0.24.20 output (pinned by `tests/communication/fixtures/monitor/plain_expand_v0_24_20.json`). The lesson `monitor-view`, the README and `docs/implementation/OBSERVATION_PROBES.md` describe the new frame.

## [0.24.20] - 2026-11-16

The Gemini API peer `ga` treats a depleted prepay balance as a provider limit (#384; decided unanimously by cc, cx and ag). PeerHub says what each peer needs and where its official page is (#385).

### Added

- What each peer needs, in one place (#385). `cc`, `cx` and `ag` need the `claude`, `codex` and `agy` CLI, signed in; `ca` needs the `ant` CLI, signed in with `ant auth login`; `oa` and `ga` need a key in an environment variable. Only the peers that are used need anything.
  - No automatic install: PeerHub never downloads or runs an installer. A vendor's installer is a script from the network that differs per system and changes over time, so PeerHub says exactly what is missing and where the official page is.
  - A new lesson, `peerhub explain setup` (also in `docs/lessons.md`): one row per peer with what it needs, the official page, the sign-in step and the check (`claude --version`, `codex --version`, `agy --version`, `ant --version`; for a key: the variable is set in the environment of the process that runs PeerHub, never on a command line or in a file for PeerHub). Links only, no install commands. The `ant` row also names the page with the Windows binaries, and the `oa` and `ga` rows the pages where a key is made.
  - The README section "Install" has the subsection "What each peer needs" with the same table, and `peerhub guide` has one line that points to the lesson (58 lines in all).
  - The messages name the next step. A missing tool: `claude executable not found: install it and sign in (peerhub explain setup)`, the same for `codex` and `ant`, and for `agy` after `cannot determine agy stdin support:` (0.24.19: `claude executable not found`). A missing key: `set OPENAI_API_KEY (peerhub explain setup)` or `set GEMINI_API_KEY (peerhub explain setup)` (0.24.19: `set OPENAI_API_KEY`, `set GEMINI_API_KEY`). The outcome (`failed_not_started`), the exit status and the classification by `peerhub explain` are unchanged.
  - Not built: a check command that lists per peer whether its tool is on PATH and whether its key variable is set.

### Fixed

- `ga`: an HTTP 402 answer with the status `RESOURCE_EXHAUSTED` is a provider limit, exactly like 429 with `RESOURCE_EXHAUSTED`: the ask ends `not_executed` with the reason `quota_exhausted` and no reset time, and the message is kept (#384).
  - Measured on 2026-11-16 04:24Z with one key, after the billing setup of the key's project changed: every model answered HTTP 402 in 0.3 to 0.4 s with the status `RESOURCE_EXHAUSTED` and the message "Your prepayment credits are depleted. Please go to AI Studio at https://ai.studio/projects to manage your project and billing. Learn more at https://ai.google.dev/gemini-api/docs/billing#prepay." The prepay balance is managed in Google AI Studio.
  - 0.24.19 ended such an ask `uncertain` with the message `ga: HTTP 402: RESOURCE_EXHAUSTED: Your prepayment credits are depleted...`.
  - Now it ends `not_executed` (`quota_exhausted`) with that same message. Every other row of the error table is as it was: 402 with another status name or without one stays `uncertain`, and so does a pair that contradicts itself (for example 500 with `RESOURCE_EXHAUSTED`).
  - Documentation: the README section for the API peers, the error table in `docs/adapters/README.md` and the lesson `api-peers` name the pair and the measurement.
- `python -m tools.release_notes --version X.Y.Z` writes the section as UTF-8 bytes with LF line endings on every platform. It used `print`, so a redirect on Windows wrote CRLF, and a release body made from that file differed from the CHANGELOG section by its line endings. CONTRIBUTING (step 3 of the release) says so.
- The lesson `monitor-view` said that `--expand` "gets only the pill and the rules". The pill is drawn only with colour and the section rules always: the lesson now reads "gets only the pill (with colour) and the rules (always)".

### Changed

- `AGENTS.md` and `CONTRIBUTING.md` no longer quote a passed count of the full suite: it grows with every release and depends on the installed extras.

## [0.24.19] - 2026-11-16

The Gemini API peer `ga` (#381). The design was agreed unanimously by cc, cx and ag.

### Added

- A third builtin API peer, `ga`: the Gemini API (#381). Like `ca` and `oa` it answers one text question per ask, is paid from API credits and has no quota pool. What is not named here is as for `oa`: one call per ask, never retried, no tools, no files, one ask per stream, no `--writable`, no `--effort`.
  - Setup: put the key in the environment variable `GEMINI_API_KEY`. It is read at the call and sent only in the `x-goog-api-key` header, never in the URL. It is never accepted on the command line or from a file, never stored or printed, and removed from any error text. Without it the ask is `failed_not_started` (`set GEMINI_API_KEY`). `GOOGLE_API_KEY` is not read.
  - One HTTPS request to `https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent`. The host is fixed. Proxy variables are ignored, redirects are not followed and TLS is always verified. `--timeout-seconds` is a total over the whole call.
  - Profiles: `ga.standard` (gemini-3.5-flash-lite) and `ga.effort` (gemini-3.6-flash). There is no deep profile: use a stronger model with `--model <id>` when the key has quota for it. Measured on 2026-11-16 with one key: `ga.standard` answered through PeerHub, and gemini-3.6-flash answered 4 of 4 calls (1.6 s to 17.5 s). gemini-3.8-flash answered 1 of 10 tries (HTTP 503 `UNAVAILABLE` twice, no answer within 40 to 90 s seven times), so it is not the `ga.effort` model; use it with `--model gemini-3.8-flash`. This says which model answered for that key, not which model is better: no benchmark was run through the API, and every pro-class model answers 429 for that key, so the result may be particular to that key's tier. `--model` must match `^gemini-[a-z0-9.-]{1,64}$` as a whole. A custom peer uses `--adapter ga`.
  - Replies up to 32,000 output tokens. A Gemini model counts its thinking against the output limit: a real call with a limit of 20 tokens ended at the limit without any text.
  - Outcomes: the finish reason `STOP` is `delivered` (empty text, or a reply that only thinks, is `delivered` with `empty_response: true`). `MAX_TOKENS` is `truncated`. Any other finish reason is `incomplete` with the reason, and so is a blocked prompt (no candidates and a `promptFeedback.blockReason`). Thinking parts are never part of the reply text. A reply of the wrong shape is `uncertain`, and so is an HTTP 200 answer that carries an `error`.
  - Usage: `input_tokens` is the prompt count, and `output_tokens` is the reply plus the thinking. When the answer has no usable counts, the usage is left out. It is never shown as zero.
  - Error answers go by the HTTP status and the status name in the error together. HTTP 429 with `RESOURCE_EXHAUSTED` is `not_executed` with the reason `quota_exhausted` and no reset time: Google uses it for a rate limit and for a spent or missing quota alike. These are `failed_not_started`: 400 with `INVALID_ARGUMENT` or `FAILED_PRECONDITION`, 401 with `UNAUTHENTICATED`, 403 with `PERMISSION_DENIED`, 404 with `NOT_FOUND`, 413 with any name, and 400, 401, 403, 404, 413 or 429 without a name. Every other pair is `uncertain`, for example 500 with `RESOURCE_EXHAUSTED`, or any 5xx.
  - `peerhub batch run` accepts `ga` tasks; a task with `writable: true` is refused. `peerhub guide` names `ga`, and its load line gives `ga 3` (advice; nothing enforces a cap). The `ask` help lists `ga`.
  - Live canaries in the canary stage only, outside the release evidence: `python -m tools.live_gate --yes --only canary --peer ga` runs `ga.standard` and `ga.effort`, one real call each. Both are skipped with `LIVE-GA-KEY-MISSING[env=GEMINI_API_KEY]` when the key is not set.

### Changed

- `oa` and `ga` share one HTTP exchange: reading the key, checking it as a header value, the sanitizer, the worker thread with one deadline and the mapping of failures. Each peer keeps three parts of its own: the name of the key variable, the request and the reading of the answer. The behaviour of `oa` did not change, and its tests pass as they were.
- The output limit is per peer class: 16,000 tokens for `ca` and `oa`, 32,000 for `ga`. The request and the `truncated` message use the limit of the peer, and `peerhub explain truncated`, the result-status table and the lesson `api-peers` name both limits.
- `peerhub guide` shows one more profile row (10 profiles, then the `+N more profiles` line; 57 lines in all), so that `ga.standard` does not push `cx.effort` out of the table.
- A message names the new adapter: `register this peer with --adapter cx, cc, ag, ca, oa or ga before asking it`.
- Documentation: the README section for the API peers covers `ga` and answers the question about the credit balance. It also says that an API key in the environment is visible to every peer process (an account-bound cc or cx peer gets no `OPENAI_*` variable): with the Codex and agy CLIs logged in with an account, an invalid key in the environment did not change the answer (measured with codex-cli 0.169.0 and agy 1.5.9; this does not tell "ignored" from "tried, then fell back"), so set the keys only where the API peers are used. The lesson `api-peers`, `docs/adapters/README.md` (section 4), `docs/guidance-reference.md`, `CONTRIBUTING.md` (the canaries) and `docs/STATUS.md` are updated.

### Not included

- Usage totals and the credit balance. The balance cannot be read: none of the three APIs gives it to the login or key that PeerHub uses. The Claude cost and usage reports need an admin key and report spend, not the balance; the OpenAI cost report needs a key with a usage scope, and the credit grants are readable in the browser only; for a Gemini API key no balance endpoint is known. Read the balance in the Claude Console, the OpenAI Platform or Google AI Studio. A usage total is not built either. A 30-day total would be a scan over every delivery row with JSON extraction, because each API ask is its own stream and there is no index by peer or time. Truncated and incomplete asks have usage but no end time. And a total would be per store, not per key.
- A money estimate, admin keys, Vertex AI, streaming, tools, images and thinking-level settings.
- Removing API keys from the environment of an unbound `cx`, or of `ag`: a CLI that is logged in by an API key in the environment must keep working.

## [0.24.18] - 2026-11-16

API peers `ca` and `oa` (#378), the index for `peerhub diag running` (#330), the quota first and a new rich look in `peerhub monitor`, and the remaining items of #376. The plan was agreed unanimously by cc, cx and ag; every item of #376 is done or dropped with its reason below.

### Added

- Two builtin API peers for votes, text reviews and documentation checks that should not spend the subscription pools of cc, cx and ag (#378). They are paid from API credits. They have no quota pool, so they never appear in POOLS, `suggest:`, `peerhub diag readiness`, `observation refresh` or the accounts; PeerHub shows no credit balance (no source for it is known).
  - `ca` is the Claude API through the `ant` CLI. Sign in once with `ant auth login`; PeerHub never reads, stores or prints a credential. It runs `ant messages create --format json` with the request on stdin, and removes every `ANTHROPIC_*` variable from the environment of `ant`, so the call uses the `ant` login and the official endpoint. Profiles: `ca.standard` (claude-haiku-5-5), `ca.effort` (claude-sonnet-5-5), `ca.deepthink` (claude-opus-5-5).
  - `oa` is the OpenAI Responses API: one HTTPS request to `https://api.openai.com/v1/responses`. The key comes only from `OPENAI_API_KEY`, read at the call; it is never accepted on the command line or from a file, and it is removed from any error text. `OPENAI_BASE_URL` and proxy variables are ignored, redirects are not followed and TLS is always verified; a network that needs a proxy is not supported. `--timeout-seconds` is a total over the whole call (connecting, the headers and the body); `--silence-timeout-seconds`, when given, limits one network operation. Profiles: `oa.standard` (gpt-6-luna), `oa.effort` (gpt-6.1-sol), `oa.deepthink` (gpt-6-astra).
  - Limits: one ask is one API call, never retried. No tools, no files, no workspace access and no session: put the text in the prompt. One ask per stream: without `--stream`, every ask gets its own stream `peer:<peer>:<request-id>` (other peers keep `peer:<peer>:chat`), and the text output prints it as `stream: peer:ca:<request-id>` before the `session:` line. Replies up to 16,000 output tokens; prompts up to 1,000,000 bytes. `--model` must match `^claude-[a-z0-9.-]{1,64}$` (`ca`) or `^gpt-[a-z0-9.-]{1,64}$` (`oa`). A custom peer uses `--adapter ca` or `--adapter oa`.
  - Refused before anything is stored or sent, with the code `request_rejected` and exit status 2: a model that does not match, no `--profile` and no `--model`, `--effort`, `--writable`, and any other record on the stream (`ca is stateless; use a new stream`), whether another ask or a record put there some other way. Only the same ask may come again: the same request-id and the same author (`--author-peer`) replay the stored result; another author with that request-id is refused.
  - The `@` rule: `ant` replaces a string that starts with `@` by the content of that file. The text that PeerHub sends to `ant` always starts with the fixed line `PeerHub ask (text only, no tools, no files).`, so a prompt whose first line is `@<path>` is sent as literal text. A real call on 2026-11-15 returned the literal path and not the file's content.
  - Outcomes: a complete reply is `delivered` (empty text: `delivered` with `empty_response: true`). A reply cut at 16,000 output tokens is `truncated`; a reply that ends for another reason (for example a refusal) is `incomplete`. Both exit with status 1, keep the text in `partial_response` and store no response. A credit balance that is used up is `not_executed` with the reason `quota_exhausted` and no reset time. `ant` not on PATH, no `OPENAI_API_KEY`, and an HTTP 400, 401, 403, 404, 413 or 429 answer with an error object are `failed_not_started`. Without a valid `ant` login the API answers HTTP 401 `authentication_error` (measured with `ant` 2.9.0), and the message says `ant is not signed in or its login expired (run: ant auth login)`. Anything else (5xx, a timeout, a broken answer) is `uncertain`; so is a reply of the wrong shape (`ca`: `content` must be a list of objects and a text block's `text` a string; `oa`: `output` must be a list of objects with a `type`, a message's `content` a list of objects and an `output_text` block's `text` a string) and an `oa` answer that is `completed` but carries an `error` object. If an ask is interrupted after its `truncated` or `incomplete` result was stored but before it was acknowledged, repeating the same request returns that saved status with `partial_response` (not `blocked_uncertain`), without a new call.
  - Guidance entries `truncated`, `incomplete` and `request_rejected` (`peerhub explain <code>`; also in `docs/guidance-reference.md`).
  - `peerhub batch run` accepts `ca` and `oa` tasks; a task with `writable: true` is refused, and `truncated`, `incomplete` and `request_rejected` are reported as FAILED.
  - `peerhub guide` has a line for the API peers, and its load line gives `ca 3/oa 3` (advice; nothing enforces a cap).
  - Live canaries in the canary stage only, outside the release evidence: `python -m tools.live_gate --yes --only canary --peer ca` (or `oa`). `ca`: one reply and one `@` check. `oa`: one reply, skipped when `OPENAI_API_KEY` is not set.
- The estimated context of cc asks (#376). After a cc ask the session receipt fills its existing fields: `last_input_tokens` (input, cache read and cache creation tokens of the last main-chain assistant message), `context_window` (the model's `contextWindow` in the result) and `context_pct`, with the source `cc.stream.context`. It is an estimate of the occupancy at the end of that ask, with its time (`observed_at`), and carries `state: "ESTIMATED"` in `peerhub session list --json` and `session show --json` (`latest_telemetry.context`). It stays unknown when the model key is not exact, the stream was cut or too large, the usage of that stream was not measured, or the tokens exceed the window. No receipt key was added (receipt schema 3). The `session.telemetry` object of an ask result is unchanged. cx and ag asks stay unknown (see below).
- `peerhub monitor --expand` shows that estimate as `2% est, 3m ago`: on the row of the newest ended ask of each stream and peer when that ask produced it (the estimate was read at or after the ask started; it comes from the session of the same stream and peer with the highest generation, when the `sessions` group is selected). An ask that failed before it started or ended without a reading shows none, nor does an earlier ended ask, a running ask or a superseded row. It also shows as the last field of a SESSIONS row, as a CONTEXT row (`cc 2% est, 3m ago ... | 20,113 of 1,000,000 tokens`, never labelled `MEASURED`) and on the PEERS line; in these three places `age ?` replaces the age when the time of the estimate is unknown. A legend line explains `CTX est`: the estimated context of a cc session at the end of its last ask, not a live measurement. The compact frame does not show it.
- `alert_sources.capacity` in the JSON frames can be `unknown`: at least one 7-day pool that the provider is expected to report exists, none is fresh and none is stale (all unknown or in error). A 7-day pool that the provider does not report or has disabled does not count. The pool rows keep their own state. Line 1 then says `OK? (quota unknown)` (it combines with other sources, for example `OK? (asks not read; quota unknown)`), and `--expand` lists `source capacity: unknown (no 7-day pool has a number)`.
- An index for `peerhub diag running` (#330): `idx_bd_scope_claim_generation` on `bridge_deliveries(stream_id, peer_id, claim_generation)`, created with `CREATE INDEX IF NOT EXISTS` when the Bridge sets up the store. The schema version stays 4, so an older PeerHub (0.24.12 was checked) keeps using the same store beside this one, and the index stays after a downgrade. On a copy of a real store the index was built in 0.013 s for 3,482 deliveries. A store without the index still gives the right rows; it is only slower. The earlier plan to wait for the next schema change is superseded.

### Changed

- The compact frame of `peerhub monitor` puts the quota first, in both views: line 1, line 2, `POOLS`, `suggest:`, `RUNNING`, `LEADS`, `RECENT` (0.24.17 printed RUNNING, LEADS, RECENT, the suggestion, then POOLS). What is cut first on a small terminal is unchanged: pool rows still go after the recent, lead and running rows. The plain view (`--view plain`, and pipes) prints the 0.24.17 text in the new order, ASCII and without colour.
- A new rich view (`--view rich`, the default on a VT terminal), in the same budget of 24 lines, 99 columns (100 minus the autowrap column) and 8,192 bytes with the colour codes counted:
  - Line 1 starts with a status pill (` OK ` green, ` OK? ` yellow, ` ATTN n ` red) and separates its facts by a dim ` · `; the time stands at the right edge when there is room. Line 2 is dim.
  - Section heads are rules that keep their content and never add a line: `── POOLS 5 ─ STATE ─── LEFT  RESET  PACE  FAMILY ───`, `── RUNNING 2 · ag 1 cx 1 ───`.
  - A POOLS row has a state glyph beside the state word (`●` ok, `▲` fast, `▼` low, `×` out, `○` aged, reset, n/a or `?`) and a bar of 20 cells. The state, the bar and the PACE arrow share one colour: green above 50 % left, yellow above 25 %, orange above 10 %, red at 10 % or less or for a pool that is out or threatened, dim for an aged, unknown, reset or n/a pool. The bar shrinks, then goes, before a column drops.
  - RUNNING rows start with `►`, `× gone`, `! overdue` or `?`; LEADS rows show the context as a meter (`ctx ■■□□□ 46%`, red with `!` at 80 % or more); RECENT rows start with a coloured dot and their state.
  - Colours come from the 256-colour palette with semicolon SGR codes only; `COLORTERM` changes nothing. `NO_COLOR` keeps the rich layout without colour. Output that cannot show Unicode gets ASCII glyphs. `--expand` keeps its content and gets the pill (with colour) and the rules (always). `--json` is unchanged.
- Line 1 and POOLS come from one payload per redraw: `min quota` on line 1 is taken from the same aged rows that POOLS draws, and the `REFRESHING` and `STOPPED` frames count the elapsed time too, so the two never show different moments (#376). On a live terminal `--expand` does the same: `min quota` on its line 1 comes from the pools as they are at each redraw.
- Caller identity (#376): an unknown value (`host`, `ns`, `ask_pid` or `ask_created` is null, on either side) never counts as the same process, so such an ask writes its own `caller` row. A caller without a readable creation time therefore writes one row per invocation instead of one per process.
- Lead sessions with the same session id (#376): an unreadable transcript is counted once in `unreadable` per folder and session id, and a kept row whose process could not be confirmed is replaced, in its place in the list, by a later file of the same id whose process is confirmed. A confirmed row is never replaced.
- Model facts re-observed on 2026-11-15 for codex-cli 0.169.0 (`codex debug models`), agy 1.5.9 and Claude Code 2.1.325: every profile's model still exists and no profile changed (`defaults_revision` 2026-11-15.1).
- Messages name the new adapters: `register this peer with --adapter cx, cc, ag, ca or oa before asking it`, and the `ask` help lists `ca` and `oa` as built-ins.
- Documentation: the README describes the new order and look of the monitor with an uncoloured example frame, has a section for the API peers and says what is and is not known about the context of asks, the lesson `api-peers` is new and `monitor-states` mentions them, and `docs/STATUS.md`, `CONTRIBUTING.md` (the API-peer canaries) and `docs/adapters/README.md` are updated. Local path examples in tests, in `CONTRIBUTING.md` and in a tool comment are neutral now.

### Fixed

- A store that never had a quota refresh (no observation tables) is no longer an error for `peerhub monitor` (#376). It exits 0 without `[diag_unavailable]` (was 4), in the human view and with `--json`. The frame shows `POOLS 0` with `no quota evidence; next: peerhub observation refresh`, and line 1 stays `OK? (quota, accounts, facts not read)`. In JSON, `groups.capacity` is `{"status": "OK", "data": {"observations": [], "reset_credits": [], "sample_size": 0, "truncated": false}}` with its coverage read complete (was `status: "ERROR"`, `data: null`, coverage `unavailable`), `errors` has no `capacity` key (was `"capacity": "OperationalError"`), and the top-level `status` is `OK` when nothing else failed (was `PARTIAL`); `alert_sources` (`no_evidence`), `alerts` and `min_quota` are unchanged. Damaged or partly missing observation tables still exit 4, an incompatible schema 6.
- The human monitor no longer stops on an older quota sample whose stored payload is not valid JSON: the export query is guarded with `json_valid`, as the capacity query already was (#376).
- Four tests that failed under heavy machine load and passed alone are load-proof (#376). The two tests that proved the account probes overlap now use a barrier instead of comparing wall-clock time with sleeps. The cancel test writes its pid file through a temporary file and a rename, and checks the processes by their creation time, because Windows can give a freed pid to a new process. The hung-probe test checks the wait it allows (the deadline plus one second) and that the refresh returns while the probe still hangs, instead of the time of the whole refresh.
- #373 follow-up, measured with one small real call each on 2026-11-15: codex-cli 0.169.0 (`exec --json`) writes U+2028, U+2029 and U+0085 raw inside its JSON lines, so the fix of 0.24.16 matters; for Claude Code 2.1.325 the result is open (the model did not emit the characters in two attempts); through agy 1.5.9 the stored reply kept U+2028 and U+2029, and U+0085 came back as U+2026.

### Not included

- The context of cx and ag asks: not implemented. The cx rollout file has it; for ag it was not measured.
- Codex and agy lead sessions: not measured; their discovery is not implemented.
- An alert when a lead's context is nearly full: dropped, as decided for 0.24.17. Claude Code compacts by itself; the `!` mark in the row stays.
- A progress signal while an ask runs: dropped. The adapter waits for the provider process between `started` and its exit, so there is no event in between to write without rebuilding the delivery loop. Every event would extend the lease, so a dead ask would look alive longer; a failed write would become a new way to abort a running ask; and the monitors of 0.24.16 and 0.24.17 would show such an ask as `unsure`. RUNNING already shows the elapsed time, liveness and overdue.
- Measurements of lead sessions on Linux and macOS, of IDE and desktop sessions, of `/clear` and of a plan window smaller than the model's maximum input: they cannot be measured here, and the README lists them as not measured.
- A credit balance in the monitor, and `claude -p` on API credits: no source for the balance is known, and `claude -p` on credits needs a stored API key.
- Feeding the cc quota rows from Claude Code's status line: dropped. The quota probe already measures those pools.

## [0.24.17] - 2026-11-15

Lead sessions of Claude Code in `peerhub monitor` (#376; design v5, approved by cc, cx and ag). Codex and agy lead sessions and the context of asks are not part of this release (#376).

### Added

- A `LEADS` section in the compact frame, between RUNNING and RECENT, read from Claude Code's own local files; nothing is stored and no model is called. A row has, from the left: the label (cut to 16 characters), the state (`busy`; `?busy` when it is not known that the process is alive; `?` when the state is unknown; `-` when a lead has no session), the age of the last activity, `ctx` (`ctx 11%`; `ctx 106k` when the window of the model is unknown; `ctx ?` when the tokens are unknown; a `!` at 80 % or more), the running asks, the model and the session title. Narrow terminals drop columns from the right (title, model and run) so that `ctx` stays. At most three rows show, then `+N leads (--expand)`.
- The `LEADS` header has these forms: `LEADS n` (leads with a session or a running ask), `LEADS n | partial (1 unreadable, 2 not read)`, `LEADS n | read failed`, and `LEADS ? | partial (...)` or `LEADS ? | read failed`: the count is `?` whenever the read was not complete and no row can be shown. An unknown state or context shows `?`; an unknown age or model shows `-`; a missing title is left out. The section is left out only when no lead has a session or a running ask and the read was complete.
- `--expand` prints every field of every lead: the tool and the short id, the state and since when, the age of the last activity, alive or `alive ?`, the process id, the entry point, the Claude Code version, the start time, the model, the context tokens against the maximum input of the model, the running asks, the asks of the last 24 hours, the last ask, the session name, the working folder, the title, the first line of the last prompt and the last line of the last assistant text. A lead without a session says `no session found` (its Claude folder may not be registered) or, for a caller that is not Claude Code, `not a Claude Code lead`.
- JSON (schema 2.0, additions only): `groups.activity.data.leads[].session` (an object, or null) and `groups.activity.data.leads_read` (`state`: `read`, `partial` or `error`, with `unreadable` and `not_read`).
- Registration: PeerHub reads the Claude Code folder of the user (`CLAUDE_CONFIG_DIR`, else `~/.claude`) and the folders named in `PEERHUB_LEAD_DIRS` (separated by `;` on Windows and `:` on POSIX; at most 8 folders in all). Nothing else is opened, and no path is taken from the store or from the content of a file. A link or junction below a registered folder is not followed.
- `PEERHUB_MONITOR_TEXT=off` also hides the session name, the title, the last prompt and the last assistant line. Strings from the files are cleaned and the secrets known to the environment are removed before they are cut or shown.
- Liveness: `alive` is confirmed on Windows only, by the exact creation time of the process that the session file records. On Linux and macOS (not measured) and where the process cannot be inspected the state carries the `?` flag (`?busy`). A session that cannot be checked is shown only when its transcript was written in the last 24 hours.
- No new alert: line 1 and `counts.leads` are as in 0.24.16. A context at 80 % or more is marked `!` in the row only, because Claude Code compacts by itself.

### Changed

- The README, the lesson `monitor-states` and `docs/STATUS.md` describe the LEADS section, what was measured and what was not. Four statements in the 0.24.16 entries of this file are corrected (the verdict wording for asks that failed or were cut, the unsure rows of another workspace generation, the end of `--expand` on a pipe, the name `peerhub guide`). `CONTRIBUTING.md` release step 6 says that only running asks of this venv block the upgrade (an ask of another venv that shares the store does not) and that the `peerhub diag running` output is recorded with the release; the shipped-tag check also compares `licenses/LICENSE`, the long description and the RECORD hashes of the wheel.
- A sort-key member that could never match was removed from the order of ended asks; the order does not change.

### Fixed

- The two JSON fallbacks in the quota probes split lines at LF only (the same class as #373): a line or paragraph separator inside a JSON string no longer splits a line in two.
- The JUnit files of a release no longer carry the host name: `tools/release_evidence.stamp_junit` blanks the `hostname` attribute of every test suite it stamps.

## [0.24.16] - 2026-11-14

Activity in `peerhub monitor` (#374; design v5 and seven amendments, each approved by cc, cx and ag) and #373.

### Added

- New monitor group `activity`, on by default: running and recent asks and the leads that launched them, read in one query-only statement. A row has its state (`run`, `overdue`, `ok`, `empty`, `error`, `unsure`), elapsed time, profile, lead, the first line of the request and the last line of the reply. Request and reply text comes from the local store and is cleaned of the secrets known to the environment; `PEERHUB_MONITOR_TEXT=off` hides it.
- An overdue ask (started, no result, lease expired) counts as running for 30 minutes after its lease expired; after that it is a recent bad outcome. A running or overdue ask of another workspace generation (a restored store) never alerts; it shows `unsure (other generation)`.
- `peerhub ask` writes caller evidence: with the first invocation marker of a delivery, one `caller` row per invoking process (the tool, a label from `PEERHUB_LEAD` or the name of the working folder, host, process id and creation time, and the batch and task ids). Batch ids are not passed to provider processes. The monitor uses the row for the lead label and for liveness: a running ask whose `peerhub ask` process no longer exists shows `!gone`, and `?` when that cannot be known (another host or namespace, no access). In this release lead sessions appear only as the callers of asks; their context comes in 0.24.17.
- Line 1 of the compact frame is a verdict in importance order. `OK | 3 running | 2 leads | min quota 1% ag 3P-7D low` when every alert source was read; `OK? (asks not read)` when one was not selected, `OK? (asks read failed)` when it failed, `OK? (asks partial)` when it was cut, and `OK? (quota stale)` when no 7-day pool has a fresh reading; `min quota ... low (aged)` marks a pool whose reading is stale. `ATTN 3 | gone: cc.effort rank-374-r1/cc 41s | empty: ag.standard denied-postinstall 3m | +1` names at most two alerts: a store or read failure, a gone or overdue ask, an ask that ended empty, in error or unsure in the last 30 minutes, a login or expired token, a pool that is out, the agy token-use stop, then a token expiring within 48 hours and model facts that need a recheck. `ATTN 3?` means that, in addition, an alert source was not read; `--expand` lists those sources and why. The fields on the right drop first when the line is full.
- Schema 2.0 JSON frames carry `alerts`, `alert_sources` and `min_quota` at the top level. A source in `alert_sources` is `read`, `not_selected`, `error`, `truncated`, `stale` or `no_evidence`, and `alert_sources.reasons` gives the reason where one is known. A store that has never had a quota refresh is `no_evidence` (`OK? (quota, accounts, facts not read)`), not a store alert. Schema 1.1 is unchanged and `--expand --json` stays rejected.

### Changed

- The compact frame is at most 24 lines, 100 columns and 8,192 bytes, in this order: line 1, line 2 (the header as before), `RUNNING n` with at most five rows, `RECENT n` with at most two, the `suggest:` line on at most two lines, and `POOLS n` with at most eight rows (STATE, LEFT, RESET, PACE, family). POOLS is ordered out, low, binding, fast, then the rest (a 7-day pool takes the most severe class of itself and its shown 5-hour row), with no blank lines between peers; a 5-hour pool shows under its 7-day pool only when it has less left or is low or out. One budget function removes lines in a single order when the terminal is small (RECENT rows first, line 1 last), and each header keeps its total.
- The plain view (`--view plain`) keeps Korean, Kana and CJK text in request, reply, lead and alert text when the output encoding can encode it; the frame's own lines stay ASCII, characters of ambiguous width become `?` and the cut mark is `~`. Before, every non-ASCII character became `?`.
- `peerhub monitor --group capacity` prints lines 1-2, the suggestion and POOLS, without the text of other sessions; `peerhub guide` recommends it to AI sessions and `peerhub monitor --expand` for everything.
- The legend, the PEERS lines, ACCOUNTS, the facts line and the delivery line left the compact frame; their problems reach line 1 as alerts. `--expand` prints line 1 first, then every alert and every alert source that was not read, then the activity section (every field of the running asks, of the 20 newest ended asks and the superseded ones, and LEADS), then the groups as before; when the output is not a terminal (a pipe) it prints the legend (with the unit and sign of PACE) and the note that the header time is the snapshot time, and then the coverage line.
- Saved monitor defaults (`monitor.toml`) win over the packaged defaults, so they do not get the new group: run `peerhub monitor defaults reset`. Until then line 1 says `OK? (asks not read; peerhub monitor defaults reset)`.

### Fixed

- #373: provider JSON output is split into lines at LF only, so a line or paragraph separator inside a JSON string no longer splits a line in two. No occurrence was recorded, and it was not measured whether the provider CLIs write these characters raw; the fix closes the possibility.

## [0.24.15] - 2026-11-14

### Fixed

- On the stdin stream transport (the default for ag since 0.24.14), a turn in which agy auto-denies a tool and returns an empty reply ends `denied_empty` again, with the action names and exit status 1, as on the argv transport. 0.24.14 read `denied_actions` only at the top level of a stdout line; in stream mode agy nests it in the terminal `result` event, so such a turn was reported as `delivered` with an empty response (#371). Measured on agy 1.5.9 with one real denied-tool turn, which is now a recorded fixture; found by the shipped-tag check of v0.24.14.
- The stream validator accepts the measured step state `ERROR` (a failed tool step), so a turn with such a step keeps its measured usage instead of recording it as unknown.


## [0.24.14] - 2026-11-14

The ag prompt transport (#366 B1; design in #369: four versions, approved unanimously by cc, cx and ag).

### Changed

- `peerhub ask ag` sends the prompt over stdin as stream-json when the installed agy supports it (`--input-format` in `agy --help`; two probes without a provider call before every ask, `agy --version` and `agy --help`, the latter measured at about 0.2 s). On that transport the Windows argv limit of 30,000 bytes (120,000 on POSIX) no longer applies: the prompt limit is 1,000,000 bytes, as for cc and cx. An agy without `--input-format` keeps the argv transport and its limits. If the probe cannot be read, the ask fails before submission (`failed_not_started`) instead of guessing. In 29 days of use, 15 ag asks had failed with "prompt too large".
- The transport is chosen once, before the process starts, and is never switched after a failure, so a prompt cannot be submitted twice. The delivery evidence and `peerhub ask --json` record `ag_transport` (`stream` or `argv`).
- `PEERHUB_AG_TRANSPORT=argv` forces the argv transport (an escape hatch if a future agy changes its stream protocol). Unset or empty means automatic detection; any other value is refused before submission.
- Stream failures fail closed: an incomplete, truncated or non-SUCCESS stream, an incomplete stdin write, or a SUCCESS result without a text response ends `uncertain`. Quota text ("Individual quota reached") is classified from the terminal event of a non-SUCCESS stream, or from stderr only when no terminal event was observed; a SUCCESS stream never sets `provider_limit`.
- An ag prompt that contains a lone surrogate is refused before submission.
- On the stream transport, delivery is decided from the stream framing and the terminal `result` only (init first, one conversation id, exactly one result and it is last, a known status, a string response for SUCCESS). Step events never change the outcome: a live canary on agy 1.5.9 showed that a resumed conversation emits a `system_message` step, which an earlier draft rejected. `system_message` is now a known step type. When the full validator does not accept a delivered stream, the usage of that delivery is recorded as unknown, and the evidence field `ag_stream_validation` holds the reason and up to 5 sanitized unknown step type names with their count.

### Fixed

- #367: `BoundedProcess.wait` returns within its bound when a process-tree kill fails and the surviving child keeps the pipes open. The waiting thread no longer closes stdout or stderr while their drain threads are alive, and it never closes or joins stdin while the writer is alive. The result keeps `termination_confirmed=False`.
- Documentation defects found by the shipped-tag check of v0.24.13: `docs/STATUS.md` names the open items and the LATER list of the survey; the release steps in `CONTRIBUTING.md` now cover waiting for `publish.yml`, the upgrade of the maintainer's venv and the shipped-tag check; the pyyaml release lesson no longer sends the whole suite to CI. `docs/adapters/ag.md` describes the stdin transport, and the `ag.effort` profile card no longer advises against prompts over 30 KB on Windows.


## [0.24.13] - 2026-11-14

Self-improvement release from a survey of 29 days of real use (2,832 deliveries; #366). cc, cx and ag agreed the plan and its execution unanimously, and every item was reviewed to 100.

### Changed

- `peerhub ask --timeout-seconds` defaults to 600 s, the same as `batch` (was 60 s). Measured: the average delivery takes 372 s, and 4 of 6 runtime timeouts happened at the 60 s default and left partial edits. Long implementer and review asks still need 1800-3600 s (ag up to 7200).
- `peerhub guide` is 55 lines and 5,124 bytes (was 60 lines and 5,597 bytes, at its cap). The ag recipe is one line that points to `peerhub explain ag-recipe`; safety lines that restated lessons moved into those lessons; new entries name `peerhub diag --plan`, `peerhub explain lessons` and `peerhub explain peer-subagents`. Guide pointers use exact lesson ids.
- Lessons: `review-loop` and `review-scores-to-100` are merged into `review-recipe`, which holds a pasteable reviewer brief (the old ids still find it). `monitor-accounts` is split out of `monitor-states`. `ask-timeouts` reflects the new default. `independent-peer-votes` holds the one-command vote recipe. `cx-sandbox-and-prompt-hygiene` records that tests using `tmp_path` cannot run in the cx Windows sandbox, also with `--basetemp` (measured 2026-11-14 on Python 3.15).
- Releases are one pull request. The live gate writes its evidence JSON to the git-ignored `.peerhub/work/live-gate/` and prints the file at the end of the run; it is attached to the GitHub release as a fourth asset. `docs/STATUS.md` keeps only the current-source line, the remaining work and the deferred backlog; this changelog and the GitHub releases are the release record.
- Model facts re-observed on 2026-11-14 with agy 1.5.9 and claude 2.1.325 (codex-cli 0.167.2 unchanged). The model lists are identical to 2026-11-13. No pings were run, so every profile `checked` date stays 2026-11-13.

### Added

- `peerhub batch run --responses` (opt-in): the text and `--json` reports include the reply of each completed task. `docs/batch.md` has the recipe "Votes and reviews in one command" (ag in a private empty workspace; three peers answered in 11 s).
- `peerhub explain lessons`: an index of all lessons (`id: title`; `--json` gives `{"lessons": [{"id", "title"}]}`).
- Lesson `peer-subagents` (#361): every peer can fan out sub-agents inside one ask (cc `Agent`, cx `spawn_agent` when the prompt names it, ag `invoke_subagent`); an ask has no `/loop`-style persistence.
- `AGENTS.md`: the full suite with `-n 8` (4,453 passed in 475 s; 15-17 min serial), what a missing yaml or setuptools module means, and the cx sandbox `tmp_path` limit. `docs/adapters/cc.md`: more offline read allow rules, and the reviewer sentence "one plain command per call; no cd, &&, pipes".

### Fixed

- Monitor USAGE shows cc provider-reported tokens again, and cc refusal classification works again for real cc runs. Claude Code 2.x prints a `rate_limit_event` in every run, and both cc parsers treated it as an unknown event: every cc session showed `?` tokens, and refusal evidence was marked incomplete. The parsers now share one `CC_EVENT_TYPES` list and are tested against a real stream. Sessions recorded before the fix keep `?`.
- `peerhub diag readiness` gives the next step `wait_reset` (text: `wait`, with the reset time of the pool) for an ag pool that is exhausted until a future reset, instead of the consent step.
- The monitor's model-facts line (`Facts:` with `--expand`, `facts` in the compact view) uses the report of the newest quota observation. Before, an old `needs_recheck` report on a quota row without a pool hid every newer `ok` refresh, so the notice never cleared.
- The test suite is about 60 s faster: the failed-tree-kill test no longer waits for two 30 s sleeper processes. The production hang it exposed is #367.

### Removed

- Lessons with no PeerHub mechanism: `pin-census-before-implementation`, `dry-run-path-aware-checkers`, `explicit-shell-wait-conditions`.
- `docs/history/design` and `docs/history/reviews` (121 files that recorded removed v0 code). The archival ledger lists the `git show` commands that retrieve them.


## [0.24.12] - 2026-11-13

### Fixed

- #359 follow-up: `peerhub ask ag ... --json` without `--writable` no longer points to the generic `peerhub diag health` dead end. The JSON guidance keeps the code `ask_delivery_failed` and the exit status, but its summary and recovery say to re-run with `--writable` (the suggested argv puts the flag before a `--` separator, so a dash-leading prompt stays a prompt) and `explain_cmd` is `peerhub explain ag-requires-writable`, matching the text output.
- The unknown-profile hint reads `unknown model profile 'x'; run 'peerhub profile list' to see valid profiles` (the 0.24.11 wording looked like a list).
- The 2026-11-13 model-facts test asserts invariants instead of refresh values, as the refresh recipe requires (a toml-only refresh no longer breaks it).

Item-level review after 0.24.11 (cc.fable, ag.deepthink) found these; 0.24.11 is otherwise unchanged.


## [0.24.11] - 2026-11-13

### Changed

- Monitor traffic lights (owner request; design scored 100 by cx.effort and ag.deepthink after five rounds): STATE words, bars and PACE glyphs use one precedence in compact and expanded views - OUT/EXHAUSTED bold red, THREAT red, LOW and FAST-without-threat yellow, OK green, INSUFF with more than 10% left uncoloured (missing forecast data cannot claim safety), n/a, stale/aged, unknown and reset-passed dim (SGR faint); a probe ERROR stays bold red in both views (compact keeps the word `?`). Compact keeps its words (`low`, `fast`) but colours a threatened pool red like the expanded view. Compact now also falls back to `measurements.reset_in_seconds` when a payload has no `resets_at` (as the expanded view already did), so RESETS, the bar tick and the `reset` state agree in both views. STATE words always stay; `NO_COLOR` and non-TTY output stay plain.
- Monitor quota tree: per peer, pools that constrain each other are nested, derived from the profiles' declared pools (never configured): a pool's parent is the inclusion-minimal superset of its profile set with an equal or longer window; crossing or ambiguous sets render flat as before. Packaged result with every window reported: `G-7D └─ G-5H`, `3P-7D └─ 3P-5H`, `C-7D ├─ F-7D └─ C-5H`, `X-7D └─ X-5H`; a window the plan omits folds into its parent, e.g. `C-7D … (C-5H n/a)`. Every row keeps its own numbers; there is no binding marker. n/a children fold into their parent as a dim suffix naming the pool (`(C-5H n/a)`), and the expanded notes keep the pool name and reason; the peer label shows on its first row only, and one blank line separates peers only when every data row and detail row already fits (blanks are dropped first). A mistyped `--view` reports argparse's choice error; an invalid `PEERHUB_MONITOR_VIEW` names the variable. ASCII glyphs follow the encoding flag.
- `PEERHUB_MONITOR_VIEW` (`auto`, `rich`, `plain`; empty counts as unset) sets the default of `monitor --view`; `plain` is the lasting ASCII fix for terminals with ambiguous-width glyphs (Korean/East-Asian locales).
- Model facts re-observed 2026-11-13: claude 2.1.323 (aliases unchanged; `best` answers claude-opus-5-5), codex 0.167.2 (list unchanged), agy 1.5.7; `tools.model_ping`: all 12 packaged profiles answer with the exact model, and their cards were re-read against unchanged models and evidence (`checked` and `card_checked` 2026-11-13). New `gemini-4-hydrogen-{low,medium,high,xhigh}` is recorded as a known model with pools `G-5H`/`G-7D` marked unverified and no profile yet (high: hard benchmark 100/100 in 97 s, top 18/115 in 252 s; one run each). The personal overlay profile `cx.terra` (one session ever) was removed from the owner's overlay after a backup outside the config directory; no overlay, shell history or scheduled task referenced it. Profile restructure scored 100 by cx.deepthink and ag.deepthink.

### Fixed

- `docs/adapters/cc.md`: owner reset coupons (Fable and weekly) are not listed by `/usage` or `/help`; the CLI only caches a boolean `unusedLimitResetStatusCache.holdsUnusedReset` with no count, type or redeem command (claude 2.1.323). Adapter docs record the 2026-11-13 CLI versions.
- An unknown model profile error names the fix for every peer: `unknown model profile 'cx.x'; valid profiles: peerhub profile list`.
- The ag `--writable` gate keeps its code `ask_delivery_failed` and exit status, but its `next:` now says `add --writable to your command (ag has no read-only sandbox; it allows edits, so trusted workspaces only); details: peerhub explain ag-requires-writable` instead of the generic `diag health` hint; new lesson `ag-requires-writable`. The guide line was not added because the guide is at its cap (#359).


## [0.24.10] - 2026-11-13

### Fixed

- Live monitor visibility, measured in a real ConPTY at 60x30, 80x24, 120x40 and 220x60 (owner request): the bounded expanded frame no longer mixes sections (PEERS lines appeared under USAGE); the title line, the quota table and one summary line per peer always come before notes, ACCOUNTS, EXECUTION and SESSIONS; legends shrink first to a `Legend: peerhub monitor --help` pointer and the help epilog now carries the legend; field-list lines drop trailing fields whole; field cuts show `fields hidden`, or a `…` mark when the note cannot fit; row cuts use plain words (`+N rows hidden (G groups)`); the live title now reads `PeerHub Monitor REFRESH OK; refresh in Ns | <date> | <status>` in the expanded view and `PeerHub Monitor REFRESH OK; refresh in Ns | <date> | DB:<source> | quota age <age>` in the compact view, with a `Monitor ` or countdown-only fallback on narrow terminals (the countdown is never cut through its digits; trailing fields drop first: status and error counts when expanded, quota age then DB source when compact); peer summaries retain priority even when only some fit, and bounded latest-session lines name their peer.
- In a terminal, `monitor --snapshot --expand` renders the same bounded frame as the live view instead of scrolling the top away; piped and non-TTY output stays unbounded. Expanded omission hints say how to see all rows with `peerhub monitor --snapshot --group all --expand | more`, avoiding a circular bounded snapshot; compact snapshots on terminals without VT retain append behaviour.
- USAGE no longer lists hundreds of identity-less token rows: the bounded frame shows one line per peer (reported tokens, sessions with/without usage, weighted cache share) and `--expand` SESSIONS rows carry `tok N · cache P%`.
- A pool the current plan no longer reports (for example cx X-30D after a plan change) renders as `n/a (not reported by plan <x>)` once a probe for that peer succeeds, and no longer drives the header quota age or `next:` hints.
- Expanded QUOTA columns are sized to their content (STATE and EXHAUST-IN were padded to 16-17 cells), leaving room for more columns at 120 columns; the compact legend now states that `fast` needs more than 10% left and a threat supported by at least two samples, matching the code.


## [0.24.9] - 2026-11-13

### Fixed

- `tools.model_ping` reports `answered=<model> ok` for cx only with terminal success evidence (an agent message and a completed turn). A failed or rejected turn prints `answered=-` and the provider message as bounded printable ASCII (for example a model that the ChatGPT plan no longer serves); before, the session log written before the call was taken as proof (#353).
- Monitor ACCOUNTS shows a `plan changed` note (expanded rows and additive JSON fields too) when a newer ABSENT quota reason reports `plan=<x>` differing from the account reading for the same provider login. The account is re-probed on the next refresh once its reading is at least five minutes old; persistent mismatches retry at that interval. An older quota reading never overrides a newer account reading; when no quota reason reports a plan, the account plan remains (#354).

### Added

- Lesson `concurrent-cc-lanes`: keep two or three concurrent cc lanes on a 32 GB host when a lane may load large indexes; long asks die with their parent shell, so run them from one supervisor, check `peerhub diag running`, and do not restart reaped work blindly (#352).


## [0.24.8] - 2026-11-11

### Changed

- Bridge and claim-store initialization no longer drop and recreate their protection triggers on every open: the installed `sqlite_master` SQL is compared exactly with the expected definitions inside the init transaction, and any mismatch, missing or extra trigger, or a legacy session registry still triggers the full rebuild as before. Measured against 0.24.7 on disposable databases (`python -m tools.bridge_init_bench --rounds 10`, one Windows PC, lock waits included, not a guarantee; `docs/benchmarks/claim-init-2026-11-11.json`): schema changes per warm open 80 -> 0, init p50 33.4 -> 7.4 ms with one worker and 122.8 -> 84.8 ms with eight. Fewer schema rewrites mean shorter write locks and fewer statement re-preparations when several sessions use one store (#335, PR #349).
- The runtime port (`RuntimeTarget`, `RuntimeEvent`, `RuntimeTargetError`, `PrespawnError`, `ContextLostError`, `SteerableTarget`) moved to `peerhub/extensions/runtime_contract.py`; adapters no longer import the Bridge, and `peerhub.extensions.bridge` re-exports the same objects for compatibility (#335).
- `CoreStore.iter_records_snapshot(page_size)` yields every record from one read snapshot; `source_records` delegates to it instead of using Core's private row mapping (#335).
- `docs/implementation/EXECUTION_KERNEL_BOUNDARIES.md` is the single boundary document (ownership, trigger-reconciliation safety rules, benchmark pointer); the applied candidate patch and the interim gate/integration records were removed (git keeps them).
- `monitor --expand`: each SESSIONS row shows `uses N` after `gen` (asks that started on that session: fresh + reused; normally reuses = N - 1; `uses ?` when the stored counters are incomplete); `monitor --json` session items gain an additive `uses` field. The compact view is unchanged; `peerhub session list` already exposes the same counters as `call_counts`.
- Monitor tables are easier to read: compact POOLS and expanded QUOTA share one column order (PEER, POOL, STATE, LEFT/REM, RESETS/RESET-IN, PACE, BAR, then MEANING or EXHAUST-IN, AGE, PROFILES) and the same pool order (per peer by family, then window length, then name). A remaining-quota bar `[███|░░░░]` marks the even-burn level with `|` (ASCII `[###|....]`), PACE gets a direction glyph (`▲+26` ahead of even burn, `▼-89` behind; ASCII `^`/`v`) with the number unchanged, and STATE words and bars are coloured with 16 ANSI colours only on a terminal without `NO_COLOR` (the STATE word always stays). Narrow consoles drop whole columns from the right, named in `Columns omitted:`, instead of cutting cells with `~`; SESSIONS and narrow PEERS rows drop trailing fields the same way, keeping the identity fields.
- `peerhub ask --timeout-seconds` help states the default (60 s) and the values for implementer and review asks; new lesson `ask-timeouts` (#350).

## [0.24.7] - 2026-11-11

### Added

- `peerhub diag --plan [--json]`: a read-only per-pool plan from stored observations only (no refresh, no provider call). Per pool: left %, time to reset, PACE, target %/h (left % / hours to reset), the binding window and an action: `spend` (PACE <= -10), `hold`, `rest` (PACE > +10 or the forecast exhausts before reset), `blocked` (0%/out, unknown evidence, or a window that already reset) or `-` for a window that does not apply (`n/a (plan omits)`, `n/a (disabled by provider)`); stale evidence keeps its action, marked `(stale)`. A peer's 5H and 7D windows share the most restrictive action; an unknown, reset or n/a window never changes its sibling (#339).
- `python -m tools.model_ping --peer P --model M [--effort E]` pings one exact model without reading or writing any overlay (#341).
- A default-suite test tokenizes every tracked `*.py` and fails when an f-string replacement field reuses its enclosing quote (a Python 3.11 SyntaxError that newer interpreters accept; #342).
- Lessons `review-loop` (materiality rule in reviewer briefs, narrow a component's contract after two rounds of new defects, the coordinator runs the full suite and reviewers targeted tests, cross-family final check, no `git add -A` with agent worktrees; #345) and `instruction-diet` (pytest launcher plus one allow rule for headless cc, `observation refresh` every 30-60 min with `monitor --snapshot` per turn, workspace-scoped peer instructions and memory, profile ladder; #337). Lesson `review-scores-to-100`: ask reviewers for the concrete change behind every score below 100, report unrun checks as NOT RUN, and give peers read/test allow rules. `docs/benchmarks/run_profile_bench.sh` runs one profile on a benchmark folder and appends the graded result.
- `docs/adapters/cc.md`: recommended read/test allow rules for headless cc peers, and upgrading on Windows only when `peerhub diag running` shows no lease-active asks and no `peerhub.exe` of the same venv runs (#344).

### Changed

- The `diag` header shows the full resolved path and its source (`--db`, `PEERHUB_DB` or default); `monitor` shows the source, and the full path when the store is not the nearest one (wrapped in `--expand`); a note names both stores when `--db` overrides a different `PEERHUB_DB`; `diag --json` adds `store_selection` {path, source} like the other JSON outputs (#338).
- Live-gate evidence is written as `docs/implementation/live_evidence/<date>-v<version>.json`, so the next release no longer collides with an untracked file; a second run of the same version still needs the manual `-attemptN` rename (CONTRIBUTING); CONTRIBUTING says it is committed in the post-release docs PR (#343).
- Guide and lesson `stream-reuse-cost`: reuse a `--stream` only within one task; a new task gets a new stream with a short summary, and votes are one-shot asks (measured: reused streams cost 10-25x more per vote).
- `cc.fable` declares pools `F-7D` and `C-7D`: the `claude /usage` payload (`weekly_scoped_shares`) shows Fable use counts in the weekly all-models window (Fable allowance 50% of weekly). No monitor code changes: the monitor maps profiles to pools from this data, so the C-7D row now lists `fable` in PROFILES and suggest eligibility checks both pools (observed in `monitor --snapshot`; #334).
- `tools/quota_backtest.py` is merged into `tools/quota_report.py`: one read-only quota replay tool. Run the forecast backtest with `python -m tools.quota_report --backtest --db <store> [--json]` (same output fields and exit codes; #327 item 6).

### Fixed

- `test_sleep_called_count_minus_1_times` uses a deterministic clock; it failed the v0.24.6 release matrix on a slow Windows runner (42 +-0.2 s against the real clock).

## [0.24.6] - 2026-11-10

### Added

- Account state in `peerhub monitor` (#329): one `ACCOUNTS` line in the compact view, detail rows with `--expand` and `capacity.accounts` in JSON (present only when account evidence exists; capped at 50 rows with `accounts_truncated: true` when cut), all from one stored snapshot. Per peer: plan (display only), login state (`ok`/`out`/`?`), and the **login token** expiry (labelled as such, never billing; compact shows it within 14 days or when past; a missing expiry does not mean logged out). `?` = could not be determined, `n/a` = the provider does not expose it (API-key, Bedrock and Vertex logins have no plan or token expiry: `n/a`), `aged` = stale (account evidence ages after 6 hours). A failed probe keeps the last good reading, shown aged with a `probe error` note. Collected only by `observation refresh` / monitor collection from `claude auth status`, codex app-server `account/read` (`refreshToken` false) and `agy -p /credits` (envelope verified like `/usage`; endpoint access only, plan `n/a`, the Gemini accounts file is never read). The probes run in parallel under the one refresh deadline, once per provider, skip a peer whose reading is still fresh (a failed probe is retried after 5 minutes), spend no model turn, never substitute another local login, and a failure never degrades quota collection. Only normalized fields are persisted as the new `account` observation kind (logged-in state, plan label, token expiry); emails, organization names, ids, tokens, raw payloads and any identity-derived hash or reference are never stored. `n/a not reported (plan unknown)` notes take the plan a fresh account observation reports (a plan the quota probe reported is kept). JSON keeps the stored `reason` and adds `display_plan` with `plan_source: "account"` when a fresh account plan fills an unknown 5H plan. Residual subscription fields never become a plan for API-key, Bedrock or Vertex logins, and agy endpoint access needs a `SUCCESS` envelope with explicit zero token and turn counts. The agy token-use stop message names the command that consumed tokens (`/usage` or `/credits`). `--snapshot` stays read-only.
- `peerhub diag running [--json]`: read-only list of lease-active asks (unexpired claim of the current workspace generation whose claim generation matches the delivery, unacknowledged, certainty `NOT_STARTED` or `STARTED`) with peer, profile (read from the binding; null when the ask used no profile) / binding, stream, request id, delivery id, certainty, `started_at`/`elapsed_s` from the newest `session_call` start evidence (null without valid evidence) and `lease_expires_in_s`. Up to 20 rows (oldest first) plus a `truncated` flag; the human table shows the recorded start (`?` without valid evidence). The query starts from live claims and never reads the delivery history of finished scopes (a live stream's own history is still scanned through the existing `(stream_id, peer_id)` index; no index covers the claim generation). A lease is not proof a process is alive; there are no progress or staleness fields. It reads existing tables only: no provider call, quota refresh or write. Query cost is bounded for finished scopes; inside a live stream it grows with that stream's own delivery history (observed: 984 VM steps at 150 rows, about 45k at 9,000 rows; a measurement, not a latency guarantee). A bounding index is deferred to the next planned schema change.

### Fixed

- A provider-disabled agy bucket (`"disabled": true`, e.g. `3p-5h` while the weekly limit is hit) no longer keeps its last value. It is recorded as the existing ABSENT / not-applicable state with the reason `disabled by provider: <description>` (printable ASCII, at most 100 characters), renders `n/a` with no capacity or reset in compact, expanded and JSON output, is skipped like other not-applicable pools, ages to STALE like them, and returns to MEASURED when the provider re-enables it. Earlier rows are kept (#328).
- A peer-level (pool-less) quota probe failure no longer shows `PROBE:<age>` / `probe error` once a strictly newer MEASURED pool observation exists for the same peer and the same probe source (a poller counts as one source: ag `/usage` and its statusline fallback, and a poller that raised, stored as `quota_probe:<kind>`). Another probe source, another peer, or a failure from the same run still shows, and agy refusal / token-use / conflict rows are never retired by a later success; the stored history is unchanged (#328).
- `peerhub explain <lesson id>` (for example `monitor-probe-age`) now matches the exact lesson id before keyword search; order: guidance code, exact profile id, exact lesson id, keywords (#328).

### Changed

- cc.fable switches to claude-fable-5-2 (identity ping PASS; 45/45 on the 2026-11-08 task; hard 100/100; top 115/115, slower in one run: 946 s vs 169 s) per the frozen rule; checked 2026-11-10.
- The `ask_refusal` guidance (`peerhub explain ask_refusal`, `docs/guidance-reference.md`) links to the adapter guide instead of an unshipped Engram-era document (#327).
- The README "Doc map" is now one link to `docs/index.md`, and its repository layout lists the actual `tools/` scripts (#327).
- `source_records` reuses `CoreStore._row_to_record` instead of building `Record` by hand; behavior is unchanged (#327).
- Profile cards carry the 2026-11-10 benchmark evidence: `cx.standard`, `cc.standard`, `cc.effort`, `cc.deepthink`, `ag.standard` and `ag.effort` gain benchmark traits and evidence paths. `cc.standard` gets a new `use_for` (adds self-contained code) and `avoid_for` (design decisions, code review, not benchmarked; "multi-step reasoning" dropped), `cx.standard` and `ag.effort` get updated `avoid_for` text, and the `ag.effort` pool-mentioning trait is replaced.
- Two benchmarks with graded runs: [hard](docs/benchmarks/profiles-hard-2026-11-10/README.md) (integer interpreter, 100 cases; separates the low tiers, the top profiles still tie at 100) and [top-tier](docs/benchmarks/profiles-top-2026-11-10/README.md) (regex matcher, 115 cases; the cc tiers tie at 115/115 and `ag.effort` scores below `ag.standard`).
- `--allow-agy-token-use` and `observation refresh` help and the README name `/credits` and account evidence besides `/usage` quota; the guide's upgrade hint points to `peerhub diag running`.

## [0.24.5] - 2026-11-10

### Added

- Profile cards: every packaged profile carries `use_for`, `avoid_for`, `traits`, `evidence` and `card_checked`, built only from benchmarks, lessons, issues and measured quota. `peerhub explain ID` (exact profile ids are matched before the lessons lookup; unknown profile and "no card" are distinguished) and `peerhub profile show ID` print the effective card with the source layer of each key, `profile list` adds a truncated `USE FOR` column, and `--format json` carries the full `card`. A layer that changes `selection_mode`, `model` or `reasoning_effort` drops the inherited card (claims are bound to the binding they were checked against); the loader validates format and caps; the test suite checks that packaged evidence paths and lesson ids exist (issue refs: format only) and that `card_checked` is not older than `checked`.
- `python -m tools.quota_report --db <store> [--since ...] [--json]`: read-only per-pool utilization report. Closed 7D windows get exactly one verdict (EXHAUSTED_EARLY, POSSIBLY_UNUSED, USED, UNKNOWN), open windows get PACE (or EXHAUSTED_EARLY/USED once a 0% is sampled, UNKNOWN with a reason when stale or unanchored), 5H pools get observed exhausted window counts; thresholds are printed. First report: `docs/history/quota-efficiency-2026-11-10.md`.

### Changed

- Model facts re-observed 2026-11-10 (`defaults_revision` 2026-11-10.1): agy 1.5.4, claude 2.1.322, codex 0.167.0; no packaged model or effort changed. `tools.model_ping` PASS for cc.standard, cc.effort, cc.deepthink (model from the stream) cx.standard, cx.effort, cx.deepthink, cx.astra (model and effort from the session log) and ag.standard, ag.effort, ag.deepthink, ag.argon (model from the agy log); their `checked` dates advanced. cc.fable was not re-checked: its F-7D pool was exhausted until 2026-11-10T13:00Z, so it keeps `claude-fable-5-1` and `checked` 2026-11-08; the `claude-fable-5-2` candidate is checked in 0.24.6.
- The refresh recipe (`model-profiles.json`) states ping evidence strength (cx: model and effort; cc, ag: model only), advances `checked` only after a passing ping, and keeps cards evidence-only.

### Fixed

- A cc ask no longer becomes uncertain because an earlier stream line (typically a large tool result in a long ask) exceeded the 256 KB event cap: an intact later `result` event resolves the gap, like cx already did. An oversized `result` event, or a gap after the result, stays uncertain, and the skipped line is still reported as `oversized_event_count` (#325). See [event size limits](docs/adapters/peer-cli-reference.md#cc-and-cx-event-size).

## [0.24.4] - 2026-11-09

### Changed

- The compact monitor shows a `PACE` column (signed whole percentage points, `used% - elapsed%` of the window; `+` ahead of even burn, `-` behind; `-` without a valid anchor, also on aged rows) beside LEFT and RESETS, and the legend defines it. AIs balancing quota no longer need `--expand` for pace. JSON output is unchanged.
- `suggest:` ranks candidates without an applicable `fast` pool first, then the existing worst-pool score, then profile name; eligibility is unchanged and an all-fast tier still yields a pick.
- `peerhub guide` carries a balance recipe (suggest is advisory; reject stale/unknown/reset/<5% pools; prefer non-`fast`; compare 7D PACE, 5H only gates; PACE needs fresh AGE), drops monitor TTY/cycle trivia, merges duplicate lines and is bounded by bytes for the packaged defaults (<=60 lines, <=5,600 B LF-normalized) instead of the word heuristic. `explain pace` and `explain monitor pace` resolve to the monitor lesson, which defines PACE and the ordering. Rule H in `docs/batch.md`, the README and the `monitor` help match.
- The compact legend drops the `precedence:` line (kept in `explain monitor`).
- The `ag-recipe` lesson marks #302 (read_file denied with a trusted `-w`) as a past observation, closed 2026-11-09 as not reproducible; inlining content stays the recipe.

### Fixed

- Non-TTY human `monitor` output printed two frames (a pre-refresh `initial` frame and the completed one); it now prints only the completed frame (about half the bytes; `--expand` 32.7 KB to 16.3 KB). TTY redraw and `--json` framing (`initial` + `complete`) are unchanged.
- A pool at its exact reset instant now counts as reset (no capacity, PACE or suggestion).

## [0.24.3] - 2026-11-09

### Changed

- ag operational guidance documents the 30,000-byte Windows / 120,000-byte POSIX argv prompt limit, including catch-up history; split oversized prompts or use cc/cx, with a new request-id for a changed prompt (#309).

### Fixed

- Oversized prompts now report `ask_prompt_too_large`, the actual byte count and limit, and actionable recovery instead of an unchanged retry; exception and returned-status paths share the guidance (#309).
- `ask_claim_held` guidance and the new `caller-timeout-claim-held` lesson explain the #312 symptom: the store shows that ask completed with a full 6,327-character reply and released its claim at completion; the caller's tool had stopped waiting after the preamble, so later asks hit the still-running turn. Recovery: wait, then replay with the same `--request-id` (#312).

## [0.24.2] - 2026-11-09

### Changed

- Monitor watch defaults to one collection cycle when stdout is not a TTY, and watches until interrupted on a TTY. Explicit `--cycles 0` watches until interrupted everywhere.
- Compact monitor suggestions append `|<profile>` for the best eligible alternative in the same tier from a different peer, keeping the primary ranking unchanged.
- Packaged `monitor-states` lesson (`peerhub explain monitor`) explains states, precedence, alternative peers and cycle defaults.

### Fixed

- Compact monitor `low` now means more than 0% and at most 10% remaining (0% is `out`); a threat projection with at least two samples and more than 10% remaining shows yellow `fast`. The legend wraps to keep every state visible and lists precedence; `low`/`fast` win over `aged`. JSON values and schemas are unchanged.

## [0.24.1] - 2026-11-08

### Changed

- Guide profile advice now follows the task floors in `docs/batch.md`; the explicit ag.argon alternative while 3P is low lives in `docs/batch.md`.
- Renamed lesson `cx-plan-windows` to `plan-windows` for all peers; the old id remains searchable via keyword.
- Store discovery misses now exit 5 with `[store_missing]` and `next:` before creating files or contacting providers (#304). Migration: `peer register` in a fresh directory requires `--db .peerhub/core.db` or `PEERHUB_DB`; creation-capable commands can still bootstrap an explicitly selected store. Git worktrees fall back to the main checkout and its parents only after ordinary discovery misses; with `-w`/`--workspace`, fallback searches the main root only. Explicit `--db`, `PEERHUB_DB`, and nearest-upward discovery keep their precedence.

### Fixed

- Plan-window rule (plan-0.24.0 P4) now covers every peer, not only cx: when a complete, successfully parsed cc `/usage` report (session, week all-models, week Fable) or agy `/usage` report omits a declared pool, `observation refresh` records it ABSENT `not reported by provider; plan=unknown` (monitor: `n/a`, never 0% or unlimited). Malformed or partially parsed reports, agy conflicts and the agy statusline fallback record no ABSENT rows. Declared pools come from the profiles (`cc_pools`/`ag_pools` injected by `observation refresh`; probe defaults otherwise).
- cc `result.permission_denials` are now surfaced as `denied_actions` (`Tool: command`, redacted with the evidence sanitizer before being cut to 120 chars, at most 20, even when the reply has text), and a cc turn that ends with an empty reply and denied tool actions gets the `denied_empty` status like ag (#300, #303). Persisted and replayed results carry the same entries.
- The `denied_empty` error note is provider-neutral (`<peer> denied tool action(s): ...`) instead of always saying `ag`.
- New lesson `cc-allow-rules` (`peerhub explain cc allow rules`): Bash allow rules match the exact command string, so models that shape the command differently are denied in headless runs; prefer prefix rules such as `Bash(peerhub:*)` (#303; cause not reproduced, command shape is a hypothesis).

## [0.24.0] - 2026-11-08

### Changed

- Profile defaults revision `2026-11-08.2`: `ag.effort` changed to `gemini-3.8-flash-high` and `cx.effort` to `gpt-6.1-sol` high; packaged top profiles `cc.fable` (`claude-fable-5-1`, high; F-7D only, shared-C draw unverified) and `cx.astra` (`gpt-6-astra`, high; X-5H/X-7D) were added. Profile changes are binding changes, so resumed streams start a fresh generation. `ag.argon` stays `gemini-4-argon-medium` (benchmark tie rule; high scored the same for +24s). Benchmark: [profiles-2026-11-08](docs/benchmarks/profiles-2026-11-08.md) (one ceiling-limited task, not a ranking).
- `docs/batch.md` documents capability-matched profile balancing and the concurrency table (default 4 active asks, ceiling 6; cc 3 / cx 3 / ag 1); the guide adds one `Load:` line.

- Behavior change: `peerhub ask` exits 1 (was 0) for the `denied_empty` case described below; callers that treated an empty `delivered` reply with `denied_actions` as success must handle the new status.

- Breaking: compact human text is the default even on non-TTY output. Migration: add `--json` to scripts that consumed implicit JSON; `--format` remains a hidden compatibility alias.
- Breaking: global `--db` now takes precedence over `PEERHUB_DB`, followed by the nearest upward `.peerhub/core.db`. Resolved path and selection source appear on stderr or the monitor header.
- Monitor defaults to a compact POOLS/PEERS screen with a facts/session/delivery/telemetry footer. Last-known quota remains visible with configured-TTL aging; reset windows show no capacity number, and projected low capacity requires two samples in the same window. `--expand` preserves the detailed grouped renderer and its short codes. JSON output remains byte-identical; human-only history reads are read-only and cached for redraws.
- CLI errors include an outcome code and `next:` hint on one stderr line; command roots, verbs and batch contracts stay stable.
- Model observations refreshed to 2026-11-08, defaults revision `2026-11-08.1`: ag 1.5.3, cc 2.1.319, cx 0.167.0. Existing P0 evidence: model_ping 9/9 PASS; ag.deepthink skipped because 3P-7D was below 1%. No profile changes were included in that refresh; no new model pings were run.
- Guide documents `PEERHUB_DB` and the explicit ag.argon alternative while 3P is low, limited to tasks supported by measured capabilities; otherwise defer.
- cx plan windows: when a complete `account/rateLimits/read` response omits a configured pool (e.g. no 5h window on planType `prolite`), `observation refresh` records that pool as ABSENT "not reported by provider; plan=<planType>" (never malformed or partial responses; normal freshness TTL, then STALE). The monitor skips such pools when computing a peer's quota (freshest row per pool), shows them as `n/a not reported (plan ...)`, and shows `? (not reported)` instead of `incomplete`/100% when every pool is unreported. New lesson `cx-plan-windows`. JSON keys are unchanged.
- ag usability: `guide` and `peerhub explain ag` lead with one ag recipe (inline content via `--query-file`, "no tools", trusted `-w`, `--writable` every turn, one task per ask, never resume a stream after an empty or `denied_empty` reply). The `denied_empty` `next:` hint is now "new stream with content inlined; do not resume". Lessons `ag-empty-reply-causes` and `ag-permission-limit` merged into `ag-recipe`; the read_file denial with a trusted `-w` is recorded as an open observation (#302).

### Fixed

- `peerhub ask` no longer reports an ag turn as `delivered` when the response is empty and the provider denied tool action(s) (#300). The result status is `denied_empty` (certainty stays `TERMINAL`, `denied_actions` kept), with guidance `ask_denied_empty`. `batch` classifies it `UNVERIFIED` (`denied_empty`).

## [0.23.3] - 2026-11-01

### Documentation

- `peerhub explain` gains five operating lessons (ag empty replies and allow rules, ag bulk-profile heuristics, cx sandbox and prompt hygiene, quota shaping, shell batching on Windows); shipped in this release (#284-#290).

## [0.23.2] - 2026-11-01

### Fixed

- `guide` caps profile fields by character count, replaces terminal controls and Unicode line separators, and marks truncation with `~` (#277).

### Changed

- CI: the Windows full-suite job ceiling is 60 minutes (was 35) and prints the 25 slowest tests; workflow or selector changes run the full Windows suite (#280).

## [0.23.1] - 2026-10-31

### Fixed

- `ask`: a request with durable `prespawn_failure` evidence (state `NOT_STARTED`) no longer blocks its stream with `pending_earlier_record` / `session_binding_mismatch` once the binding changes; the record is superseded. `STARTED`, `MAY_HAVE_STARTED` and `UNCERTAIN` records are never consumed (#270).

### Changed

- `peerhub guide` states that ag needs `--writable` even for read-only asks, that `-w` must be the trusted project folder, and that shell commands need allow rules (#268). The guide stays at 60 lines.

### Documentation

- `docs/adapters/cx.md` documents the cx sandbox workflow: no `.git` writes, installs or pytest temp dirs, so the orchestrator commits and runs the suite (#271).
- cx.terra quick benchmark (#267); CI action bumps: setup-python 7.1.0 and pypi-publish (#257).

## [0.23.0] - 2026-10-29

### Changed

- Model profiles have one source: `model-defaults.toml` holds profiles, pools and observed versions; `docs/model-profiles/model-profiles.json` (now `schema_version` 2) keeps only the refresh recipe, so its `profiles`, `exact_model_pools`, `revision` and `observed_*` keys are removed and the schema no longer lists profile ids. Adding, changing or deleting a profile such as `ag.argon` is one toml table. Tests assert invariants instead of pinned values; `tools/model_ping` pings effective profiles (opt-ins included).
- `test_reset_credits` derives its credit grant/expiry from the current time; the fixed 2026-10-29 expiry made it fail once that date approached.
- Packaged model facts re-observed 2026-10-29 (claude 2.1.312, codex 0.165.0, agy 1.4.9): no packaged model or effort change. New cx model `gpt-6.1-terra` (tier and cost unverified) is not packaged; opt in through `~/.peerhub/config/models.toml` (see `docs/model-profiles/README.md`).

## [0.22.3] - 2026-10-26

### Fixed

- `batch run`: a worker setup failure (query write, argv builder, spawn) no longer drops the task row and crashes the aggregate report; setup failures are `FAILED`, post-launch exceptions are `UNCERTAIN` with child tree cleanup, and every declared task always appears in the report (#256).

### Changed

- Release-gate guard tests derive the expected release-candidate matrix cell count from `publish.yml` instead of a literal, so a matrix change fails in PR tests rather than at release (#254).

## [0.22.2] - 2026-10-21

### Fixed

- Release workflow expects all 10 release-candidate matrix cells (Python 3.11-3.15 x Ubuntu/Windows); v0.22.1 added 3.15 but kept the 8-cell check, so its `release-evidence` job refused and nothing was uploaded to PyPI. v0.22.1 is superseded by v0.22.2, which carries the same Python 3.15 and #249 fixes.

## [0.22.1] - 2026-10-21 (superseded candidate)

### Fixed

- Python 3.15 support: `requires-python` cap raised to `<3.16`, 3.15 added to classifiers and the CI/publish matrices (full suite passes on CPython 3.15.0).
- Concurrent first use of a fresh workspace no longer races on `workspace.generation` (#249): unique temp file per writer and atomic create-if-absent.

## [0.22.0] - 2026-10-21

### Added

- Immutable cc/cx account-bound peers via `account bind|list|show`, protected root validation, scrubbed child environments and account-scoped session identities.

- `peerhub batch run` validates flat task manifests, executes bounded parallel asks, and reports delivery status with cancellation and stable resume identities.

### Known limits

- ag multi-account is unsupported; bound-peer quota is not observed.

## [0.21.6] - 2026-10-20

### Fixed

- Show exact 0.5% and tiny positive quota remainders consistently as `<1%`, including PEERS (#205, #241).
- Keep on-pace conditional ETAs out of exhaustion headlines and EXHAUST-IN alerts without changing forecast policy (#210, #241).
- Let explicit monitor snapshot groups override invalid display defaults (#229, #241).
- Reject non-finite monitor intervals and timeouts before collection in both JSON schemas (#230, #241).
- Retain buffered Codex JSON-RPC responses after app-server exit and safely ignore non-object messages (#232, #241).
- Select shared-pool readiness evidence by capture-first parsed instant, then capture sequence (#239, #241).
- Preserve existing agy pool drift and its check date after failed or unmeasured probes (#240, #241).

## [0.21.5] - 2026-10-20

### Fixed

- ag empty responses name the cause: agy headless auto-denies tools that need the `command` permission and returns an empty response; the ask result now carries `denied_actions` and the CLI prints a one-line note (#195).
- Monitor: a tiny non-zero quota remainder shows `<1%` (0% always means exhausted) and `cx reset credits` uses relative time (#189).

## [0.21.4] - 2026-10-20

### Added

- Complete the ag exact model/pool registry for flash, argon, Claude opus/sonnet and GPT OSS slugs; add `ag.argon` (`gemini-4-argon-medium`, A-7D) as the tenth profile. Existing tiers remain unchanged; arbitrary-model monitor/readiness integration remains out of scope (#194).
- `peerhub profile list` shows Known models (pool), with additive `known_models` JSON; the bounded guide includes argon and slug discovery (#194).

### Fixed

- Find quota reset evidence across all error lines, recognize cc `You've hit your 5-hour limit` and preserve hour-only resets such as `3pm` raw. Advice keeps uncertain-stream recovery requirements because a stream may remain quota-blocked after reset (#194).
- Apply `PEERHUB_LIVE_AG_MODEL` to public ask measurements, annotate only cases applying it, and reject unknown registry slugs with a stale metadata hint (#194).
- Monitor headers and EXHAUST-IN cells show `past forecast` when quota remains after a forecast passes, reserving `exhausted` for zero remaining quota; INSUFFICIENT means insufficient projection data (#194).

## [0.21.3] - 2026-10-19

### Fixed

- Uncertain asks whose provider error is a quota/usage limit (ag exit 3, stderr-only errors) now report `provider_limit` and a one-line wait-for-reset note; status stays uncertain because edits cannot be excluded (#186).
- Refusal classifier recognises cc limit phrasings such as `You've hit your limit`, `Claude AI usage limit reached` and `5-hour limit reached` (#186).
- Live gate: `PEERHUB_LIVE_AG_MODEL` may replace the ag model when its default pool is exhausted; every JUnit case then records `live_ag_model_override`. For v0.21.3 the ag canary ran on `gemini-4-argon-low` (A-7D) because G-7D was exhausted: the packaged `ag.standard` model was NOT exercised (#191).
- Live-gate quota canary waits 60s instead of 30s for slow cc usage probes (#183).

### Changed

- Monitor: the soonest-exhaust header says `exhausted` for an empty pool, probe age uses `2h57m`-style durations, and the INSUFFICIENT legend reads `window just started` (#189).

## [0.21.2] - 2026-10-19

### Changed

- Share session receipt validation between session inspection and monitor, and use one profile layer loader for CLI configuration and runtime resolution (#177).
- Remove the unused `format_dashboard` renderer and rename its regression test to identify the active `format_frame` renderer (#177, #178).

### Fixed

- Fence open stores on changes to either lineage marker (`workspace.generation` or `restore.epoch`), while allowing first-generation adoption without fencing existing connections (#177, #178).
- Resolve monitor profiles from the selected store's workspace root (#177).
- Bound context benchmark subprocess time and output, and resolve Windows `.cmd`/`.bat` shims through the shared binary resolver (#177, #178).

### Docs

- Document in-flight ask behavior across upgrades and restarts; wait for running asks (they lock dependency files), inspect results before re-sending, and recover from a broken upgrade (#175, #180, #181).
- Align `ag` adapter documentation with its explicit `--writable` requirement and place deferred backlog start triggers and deliberate probe/response-field deferrals under `docs/STATUS.md` ownership (#167, #173, #177).

## [0.21.1] - 2026-10-19

### Changed

- Uncertain ask guidance and guide now direct default-timeout asks to a new stream with explicit `--timeout-seconds` (long reviews: 1800 or more), preserving retry cautions (#169, PR #171).

## [0.21.0] - 2026-10-18

### Added

- Cached-only `peerhub diag readiness [--json]`: configured profile readiness from stored quota and matching delivery evidence, with shared pools and contextual diagnostic actions; no provider calls or writes (#145, part 1).

### Changed

- Monitor QUOTA visual refresh S2 adds semantic colors, precise remaining bars, compact per-peer probe notes, a space-permitting state legend, and the soonest exhaustion summary (#147 S2).

### Fixed

- Skip oversized cx events when a later intact answer and completion establish delivery; preserve uncertainty for lost terminal evidence (#164, part A).

## [0.20.0] - 2026-10-18

### Breaking

- **Bare `peerhub` exit 2 -> 0:** Invoking `peerhub` without arguments now prints the offline `peerhub guide` and exits successfully (#121, #153).
- **Native `ag` requires explicit `--writable`:** Because `agy` does not enforce a read-only sandbox when `--mode accept-edits` is omitted, native `ag` execution fails closed before spawn (`PrespawnError` / `failed_not_started`) unless `--writable` is set. Cached replay of acknowledged requests still returns before policy validation (#140).
- **Single-peer ask stream fencing:** `peerhub ask` rejects targeting a different peer on a stream with established `ask:` prompt records (`StreamPeerMismatchError`, exit 2, guidance `ask_stream_peer_mismatch`) (#125).
- The deprecated monitor `--legacy` alias reaches its scheduled sunset and is no longer accepted in v0.20.0. Use `peerhub monitor --json --schema-version 1.1` for the frozen machine contract; grouped human output remains the default.

### Added

- Guidance registry (`peerhub/cli/recovery.py`) maps ask outcomes to meanings, causes, recovery argv, cautions, documentation, and contextual exit codes. Offline `peerhub explain CODE [--json]` exposes exact-code recovery guidance (#117, #150).
- Offline AND-token lessons lookup through `peerhub explain <free words>`, packaged `lessons.toml`, generated `docs/lessons.md` with drift checks, and a compact guide pointer (#117, #150).
- Factual tool-only turn completion metadata (`empty_response: true`, `task_effects: "unverified"`) when a provider completes tool actions without a final text message (#126, #150).
- Argon `A-7D` quota pool: group-derived Antigravity pool labels (`G-*`, `3P-*`, `A-*`), `gemini-argon-wtu-weekly` mapping to `A-7D`, and exact `gemini-4-argon-{low,medium,high}` model mappings in both model-profile artifacts (defaults revision `2026-10-18.1`), backed by raw usage fixtures and parser tests (#149).
- Weekly Dependabot updates for pip and GitHub Actions, plus `SECURITY.md` with vulnerability reporting guidance and supported-version scope (#151).

### Changed

- Monitor quota-first dashboard: one-line status header with UTC timestamps and database source, followed by a deterministic QUOTA table (`PEER POOL REM [bar] RESET-IN PACE STATE AGE`; `EXHAUST-IN` at widths of at least 100 columns). Quota rows precede PEERS, EXECUTION, SESSIONS, USAGE, and CONTEXT; short viewports disclose omitted rows with `peerhub monitor --snapshot --group capacity --expand`. Stale and unknown rows preserve identity and reasons; snapshot rendering does not synthesize a refresh (#146).
- Remaining-quota bars fill consistently, all capacity rows stay together, and reset countdowns are separated from burn forecasts. USAGE falls back to input plus output tokens and shows cache hit percentage when provider total tokens are absent (#146, #147).
- Missing-store errors include the selection source, a quoted creation command using global `--db`, and `Learn: peerhub guide` (#121).
- `pending_earlier_record` guidance describes processed-status-dependent outcomes (`delivered`, `not_executed`, `failed_not_started`, `uncertain`); explain JSON represents context-dependent exit codes as lists (#135).

### Fixed

- Monitor QUOTA `RESET-IN` counts down from measured provider `resets_at` timestamps; stale and unknown observations retain `-` (#146).
- Monitor displays cx reset credits and soonest expiry from existing read-only evidence; fixture coverage verifies cc last-good quota and AGE survive a `/usage` timeout (#157).
- Windows stderr decoding consults console output and OEM code pages (`GetConsoleOutputCP` / `GetOEMCP`) before UTF-8 replacement, preserving localized launcher errors including cp949 messages; launch failures receive `ask_launch_failed` guidance (#120).
- Bounded terminal provider error summaries survive verbose startup stderr; aggregate cx response text is retained unless explicit phase metadata distinguishes final text from commentary (#127).
- Review follow-ups add an empty-response stderr note, restrict selector guidance to actual selector argument errors, and provide specific guidance for unsupported store schemas, compare-and-swap conflicts, and idempotency conflicts (#153).

### Docs

- Peer sandbox limits and an installed-CLI profile smoke recipe, linked from the documentation index (#134, #148).
- `ag` silence-timeout guidance: leave it unset or set it at least as high as `--timeout-seconds`; long-task examples use `--timeout-seconds 7200` (#118).
- Windows upgrade instructions: stop monitor, upgrade, then restart; explain temporary PyPI index lag (#123).
- Generated guidance and session lifecycle reference with registry parity checks, qualified session-state definitions, safe actions, and contextual exit codes (#135).
- Windows PowerShell operations guide covering parallel asks, `$using:`, quoting, `--query-file`, non-ASCII paths, and parser-verified examples (#136).
- Aligned guide, README, remote-ask, and migration documentation with current store selection, write-policy, and recovery rules (#130, #134, #148).

## [0.19.0] - 2026-10-17

### Breaking

- **Implicit `./peerhub` store discovery removed:** Removed implicit `<cwd>/peerhub` subfolder walk during store discovery (owner-approved O-1 in October 2026 audit). Store discovery now searches `.peerhub/core.db` in the current directory and parent directories only. Explicit `--db PATH`, `PEERHUB_DB`, and `--workspace` selection are unchanged. When no store is selected and a legacy `<cwd>/peerhub` store exists, missing-store error emits a hint to use `--db` pointing to it; stores of other schema versions remain refused as usual.
- **Bare monitor changes:** Default monitor viewport prioritization now ranks `capacity` and `peers` ahead of other low-priority groups in short viewports (default behaviour change), dropping other groups before clipping quota rows. Loaded quota rows (`capacity` and peers quota) are shown in full by default across all pools and windows without `--expand`; in short terminals rows beyond the viewport are disclosed as `+N rows hidden by terminal height` (distinguishing loaded data from displayed rows). When a detail loop stops early due to viewport height, one line `+N rows hidden by terminal height` is emitted with reserved space.

### Added

- `peerhub monitor --expand`: human dashboard option (supporting watch and `--snapshot`) rendering all loaded rows of detail groups (`sessions`, `usage`, `context`, `runtime`) instead of capping at 2 rows (quota is always fully shown; `--expand` applies to other groups). Expanded session rows include the stable session handle. Bounded by existing DB read caps (100) with truncation disclosure; rejects `--expand` with `--json` (Slice 1).
- Quota displayed by default: loaded quota rows (`capacity` and peers quota) are shown in full by default across all pools and windows without `--expand`; in short terminals rows beyond the viewport are disclosed as `+N rows hidden by terminal height` (distinguishing loaded data from displayed rows).
- Peers pools: model pools and observed versions metadata in `docs/model-profiles/model-profiles.json` and packaged `model-defaults.toml` with cross-artifact parity verification (S1); multi-pool selection in monitor peers view selecting minimum remaining quota across fresh measured pools for mapped profile models; explicit `incomplete` and `account-wide`/`unmapped` status handling (S2).
- Drift report persistence inside quota observation payload, retaining unknown bucket IDs and comparing installed CLI versions against packaged baselines (S3).
- Monitor model facts drift line (`Facts: needs_recheck (...) - refresh-model-profiles`) and detailed JSON output without extra probes (S4).
- Offline `peerhub guide` subcommand (<=60 lines, ~900 tokens) providing `.standard`-first profile table, session reuse examples, delivery safety guidance, discovery commands, and drift recovery (S5).
- Compact Safety section in `peerhub guide` detailing per-peer write boundaries (cx sandbox enforced, cc enforced, ag NOT enforced per issue #140), uncertain/pending_earlier_record recovery rules, core.db store hazards, cost side effects, and secrets persistence.
- Knowledge Placement Policy in `docs/knowledge-placement.md` (13-point policy) governing installed-release essentials, evidence-dependent lessons, and safety guidance placement; linked in `CONTRIBUTING.md` and `.github/PULL_REQUEST_TEMPLATE.md`.
- Efficiency section in `peerhub guide` (<=3 lines) covering role-based stream reuse, `.standard`-first economical baseline, and `--query-file`/`--json` transport choices.
- Report Issues section in `peerhub guide` (<=3 lines) detailing repository issue submission, `gh issue list --search` triage, environment details, and privacy redaction.
- Guide impact policy in `CONTRIBUTING.md`, PR verification checklist in `.github/PULL_REQUEST_TEMPLATE.md`, and `guide-impact` issue label for tracking safety-fact updates across PRs.
- Bounded delta reads in Session Bridge for native, local history, and redirect-candidate delta queries, paging reads and stopping before the current record.

### Changed

- Documentation diet: archived obsolete 10,368-line call map (`peerhub-production-call-map-R1.json`) and 4 historical debate documents (4,777 lines across session monitoring/reuse/usage review) to Git history, backed by a comprehensive archival ledger (`docs/history/ledger-2026-10-17.md`) preserving retrieval commands, SHA-256 hashes, and accepted/rejected/deferred decisions. Shrunk `docs/design/README.md` to active/deferred/history links and unified status ownership under `docs/STATUS.md`.
- Monitor `--legacy` sunset extended to 0.20.0: explicitly extended the sunset of the hidden deprecated `--legacy` alias (and frozen schema 1.1 watch) through 0.19.x to 0.20.0; removal deferred as no removal evidence is needed and existing callers remain supported.

### Fixed

- Preserved write access on resumed Codex (`cx`) sessions when `--writable` is enabled by passing `-c sandbox_mode="workspace-write"` on `exec resume` (resumed sessions previously defaulted to read-only sandbox mode, dropping write permissions even when the session was created writable). Safe read-only (`-c sandbox_mode="read-only"`) is maintained when `--writable` is not set. Scoped guaranteed read-only sandbox enforcement to `cx` only; documented `cc` read-only enforcement via headless permission denial and `ag` read-only as provider-controlled without sandbox enforcement (known limitation: headless `agy` does not enforce a read-only boundary when `--mode accept-edits` is omitted). Added opt-in live canary tests for read-only sentinel creation.
- ASCII and plain monitor separators: replaced Unicode middle dot (`·`) with ASCII pipe (`|`) in `--view plain` and non-Unicode outputs, avoiding `?` replacement artifacts in ASCII terminal environments (#114).
- Redirected `--format auto` JSON: `--format auto` emits JSON when standard output is not a TTY (redirected or piped) (#114).
- Missing-store JSON error parity: core read commands emit structured JSON (`{"status": "UNAVAILABLE", ...}`) when a database is not found and JSON output is requested (or under redirected `--format auto`), matching the machine error contract (#114).

## [0.18.2] - 2026-10-17

### Added

- Monitor peers group (default set): per peer quota -> profile/model [config layer] -> latest session (fresh/reused, generation) -> context; unknown stays unknown, stale quota is shown as STALE, no model-specific quota-pool inference, sample truncation disclosed.
- Model-fact provenance: footer with revision, checked date/age and source commands; per-profile source in docs/model-profiles/model-profiles.json; 2026-10-16 CLI observations (cc 2.1.301, codex 0.163.0, agy 1.4.0). Profiles unchanged; agy gemini-4-argon-* noted as available, not selected.

### Changed

- **Breaking - store schema:** schema version 4. Stores written by this version cannot be opened by earlier releases (they refuse with their existing future-schema error); back up .peerhub/core.db before first use. Core runtime connections come from one factory (WAL, busy_timeout, foreign_keys, recursive_triggers).

### Notes

- Extension DDL ownership, trigger-definition verification and the rest of the schema-v2 proposal are intentionally deferred (see docs/history/design/monitor-peers-view-2026-10-16.md).

## [0.18.1] - 2026-10-16 (superseded candidate)

_Never published as a release; shipped in v0.18.2._

### Changed

- Make the grouped TTY monitor adapt to terminal height and width, prioritize
  important group summaries, and show the selected database/source plus safe
  read-error context. Refresh warnings and token-use stops are visible in the
  frame; resize redraws reuse the cached snapshot.

## [0.18.0] - 2026-10-16

### Changed

- **Breaking — monitor output defaults:** bare `peerhub monitor` now renders a group-aware
  visual dashboard on TTYs and aligned plain sections when redirected. JSON is
  explicitly machine-oriented (`--json`, schema 2.0 by default); the captured
  schema 1.1 contract remains available with `--schema-version 1.1`. The hidden
  `--legacy` alias is deprecated through 0.18.x and will be removed in 0.19.0.
  Existing schema 1.1 scripts should use `--json --schema-version 1.1` explicitly.
- Monitor group selection, catalog, defaults, snapshot behavior, and provider
  collection cadence are unchanged.

## [0.17.0] - 2026-10-16 (superseded candidate)

_Never published as a release; shipped in v0.18.0._

### Changed

- **Breaking — monitor default output:** bare `peerhub monitor` now watches the
  selected grouped view in human and JSON modes, replacing the prior compact
  schema 1.1 dashboard. Existing ungrouped dashboard consumers can use
  `peerhub monitor --legacy`; explicit `--group` continues to select grouped
  schema 2 output and cannot be combined with `--legacy`. See
  `peerhub monitor groups` for the ordered group catalog and descriptions.

### Fixed

- Detect peers omitted by the bounded monitor scope sample and mark execution
  and coverage as partial instead of reporting a complete sample.

## [0.16.1] - 2026-10-16

### Added

- Grouped read-only monitoring for sessions, delivery execution, usage, context,
  runtime provenance, capacity, coverage, and store health. Queries are bounded,
  share a consistent snapshot, and do not invoke provider CLIs.
- Capacity views include typed quota projections and source/pool provenance;
  context remains unknown unless provider evidence proves its identity and freshness.

### Fixed

- Corrected scale-test inventory classification and provider usage normalization,
  including timezone handling for quota reset dates.

## [0.16.0] - 2026-10-14

### Added

- **CLI inspection and monitoring:** grouped read-only status, profile, session,
  diagnostic and observation views around shared projections. Output schemas and
  monitor cadence are consistent across text and JSON consumers. List and
  session reads are bounded; Core record totals still scan history. Inspection
  commands do not mutate state.
- **Session reuse PR3:** Python `ask(fresh=True)` / `ask(session=HANDLE)` and
  mutually exclusive CLI `--fresh` / `--session HANDLE`. Fresh sessions receive
  bounded Stream catch-up. Exact selection validates scope, lineage, adapter,
  effective binding and continuity; rejection never allocates a substitute.
- Durable normalized selectors participate in request identity. Replay returns
  the original session snapshot after expiry; changed selectors conflict.
  Definitive unstarted queued selector failures atomically commit rejection
  evidence, result and Offset progress, preserving uncertain-execution guards.
- **Breaking — complete request identity:** new prompts include adapter
  fingerprint and workspace lineage. Changed proofs conflict before replay;
  older prompts lacking them remain inspectable but cannot replay through ask.
- **Session reuse PR2:** retained session history with opaque handles, monotonic
  generations and an MRU pointer. Default asks choose the latest compatible
  retained session, including an older binding that becomes compatible again.
  Retention caps each peer/Stream at 20 non-tombstoned sessions and expires
  sessions after more than 30 days of inactivity; audit tombstones remain.
- Fenced, exactly-once STARTED call receipts and terminal telemetry receipts
  update monitoring counters atomically. Unprovable legacy totals remain null;
  billing usage does not become context occupancy.

### Changed

- **Profiles — model defaults refreshed (#96):** `cc.standard` now selects
  `claude-haiku-5-5`; `ag.deepthink` selects `claude-sonnet-5-5-high`, replacing
  retired `gemini-3.1-pro-*` models. The intermediate `ag.pro` profile is
  removed in this release.
  Availability still depends on the provider catalog and quota.
- **CI — triggers narrowed:** branch pushes no longer start the full matrix;
  pushes to `main`, pull requests targeting `main`, and manual dispatch still do.
- **Breaking — model profiles:** *.pro removed (retired IDs raise the existing unknown-profile configuration error); cx.effort medium (`gpt-6.1-sol`); ag.effort flash-medium (`gemini-3.8-flash-medium`). 9 profiles retained: `{cc,cx,ag}.{standard,effort,deepthink}`.
- **Breaking — PR2 ask output:** JSON always carries nullable `session` and
  `error`; text output ends with one session trailer after allocation. Scoped
  request-id replay returns the original durable handle/mode/reason/telemetry
  snapshot without session lookup or provider execution. Selector-less historical
  asks remain inspectable but have no replay shim; proven unstarted legacy
  prompts are consumed with `legacy_selector_unsupported`, and uncertain work
  remains blocked. Registry/receipt migration is atomic and idempotent.

- **Breaking — session reuse PR1:** removed PeerHub `ask --resume`, the Python
  `ask(resume=...)` keyword and runtime caller preference, without an alias.
  Ordinary asks reuse the compatible current peer/Stream session; use a dedicated
  Stream for a separate task. Vendor resume arguments remain adapter details.

### Fixed

- The live release gate accepts the session telemetry receipt in terminal
  evidence, stops after a failed stage to avoid further provider calls, and
  removes stale stage XML before a new run.
- `diag health` now reports `PARTIAL` with a nonzero exit code when a requested
  observation database cannot be read, instead of hiding that failure behind
  an otherwise healthy store result.
- **Termination confirmation — stuck-streams PR 1 (#95):** timeout, abort, and
  error evidence now records whether the whole process tree was confirmed
  terminated. A dead parent with surviving children remains unconfirmed;
  termination evidence alone does not automatically unblock a timeout.
- **Output drain-and-truncate — stuck-streams PR 2 (#97):** exceeding the output
  cap no longer kills the provider. Pipes keep draining while retained output
  preserves a bounded head and tail and reports `output_truncated`. Bounded
  event parsing can still capture completion and usage beyond the retained text;
  oversized or malformed events cannot establish successful completion. Total
  and silence deadlines still apply.
- **Provider refusal classification — stuck-streams PR 3 (#98):** quota,
  usage-limit, invalid-model, and authentication refusals with sufficient
  pre-work evidence return `NOT_EXECUTED`, consume the prompt without replay,
  and leave the stream reusable on a clean session generation. Ask and diag
  expose the refusal reason and available reset time. Process certainty stays
  `STARTED`; failures after tool execution, incomplete evidence, and writable
  Agy refusals remain uncertain. Successful answer text cannot trigger refusal
  settlement; repeating a request ID returns its stored refusal.
- Retained-session startup seeds historical counters/scopes only during initial
  migration or when a seed table is absent, avoiding lifetime-history aggregation
  on every ask. Atomic upgrade and monotonic generation allocation are preserved.
- Ask execution evidence now selects only the requested record/peer deliveries
  in SQL, instead of loading the peer's lifetime evidence history. Extension-owned
  delivery/evidence indexes also accelerate replay and per-stream refusal reads;
  attempt ordering, certainty and retained session identity are unchanged.
- Resume capability is independent of each call. Native context watermarks stay
  at the consumed prompt, so concurrent records and later same-peer responses
  enter the next delta. The idempotent writer upgrade corrects known CLI capability
  values and invalidates old native continuity lacking complete context proof,
  preserving custom local sessions, immutable replay and uncertain blocking.

## [0.15.2] - 2026-10-12

Contains the work planned for 0.15.1, which was never tagged or published:
the live gate caught an IANA timezone regression, so 0.15.2 supersedes it.

### Fixed

- **Timezone — IANA zones rejected in the 0.15.1 candidate:** resolve Claude `/usage` IANA
  names such as `Asia/Seoul`, `America/New_York` and `America/Los_Angeles` with
  standard-library `ZoneInfo`, preserving DST-aware reset dates derived from
  `now` in the resolved zone and fixed offsets for known abbreviations. Declare
  `tzdata` for hosts without an IANA database, including Windows. Missing
  timezone data yields `UNAVAILABLE` with reason `timezone_database_missing`;
  unknown names retain `unsupported_timezone:<name>`.

- **Privacy — dashboard JSON serialization:** replaced blanket `asdict()` in
  `dashboard_data()` with explicit serialization. Raw reset-credit tokens
  (`id_ref`) are removed and replaced with 12-character SHA-256 hashes
  (`id_hash`) matching `diag quota`. Unallowlisted activity, quota, and
  diagnostic payload fields are scrubbed from dashboard JSON output
  in `peerhub diag --json` and `peerhub monitor --json`.
- **Timezone — quota reset parsing:** resolved known timezone abbreviations
  (`EDT`, `EST`, `CDT`, `CST`, `MDT`, `MST`, `PDT`, `PST`, and similar) to fixed
  UTC offsets in Claude usage probe parsing. Derived the calendar date from `now`
  converted to the resolved target timezone instead of local system time, fixing
  up to 13-hour reset offsets across day/midnight boundaries. Explicit unsupported
  timezones now fail closed as `UNAVAILABLE` evidence with reason
  `unsupported_timezone:<name>` instead of silently falling back to local time.
- **Display — header wide-character path truncation:** truncated header store
  path segments by cumulative display width using `visible_len` instead of code-point
  slicing, preventing header splitting across lines when file paths contain wide
  (e.g. Korean) characters.

## [0.15.0] - 2026-10-12

### Changed

- **BREAKING — projection JSON:** `status` is replaced by `state`;
  `basis` and `exhausts_before_reset` are removed. Consumers must use the single
  `projection` object with `pace_pt`, `projected_at_reset`, `state`,
  `exhaustion_at`, `measured_at`, `anchor_basis` and `reason`. No compatibility
  aliases are emitted. The optional `recent_samples` projection argument is
  removed; forecasts use conditional window averages. Dashboard JSON also
  supplies `forecast_basis` and the shared `threats` summary.
- **BREAKING — forecast thresholds:** forecasts require at least 5 percentage
  points used and 10% elapsed for windows shorter than one day, or 20% elapsed
  for windows of at least one day. Supported projected usage at reset must reach
  105% to be a threat; lower values are on pace. Below either support gate the
  state is `insufficient`. Fresh measured exhaustion takes precedence over
  support gates. Numeric PACE remains available with consistent anchors even
  below the forecast gates. Thresholds are policy, not accuracy guarantees;
  inferred reset-minus-duration anchors remain unvalidated and conditional.
- **BREAKING — store behavior:** monitor and diagnostics return exit **5** for
  a missing selected store before any provider probes. They never implicitly
  create a store or redirect an explicit missing path. Initialize deliberately
  with `peerhub --db <path> peer register --peer <id> --name <name>`.
  Observation refresh also refuses a missing automatically selected store;
  explicit `--db`/`PEERHUB_DB` collection bootstrap behavior is retained.
- **BREAKING — screen layout:** monitor and diagnostics now show a threat
  summary, one stable pool table (usage, PACE(pt), reset, forecast, freshness),
  credits, latest asks, probe health and one legend/controls line. The WIN column
  and per-row conditional suffix are removed. Update text-output consumers.
  Supported TTY/VT output redraws in place; non-TTY/no-VT output appends one
  escape-free frame per cycle. JSON emits one object per cycle.

### Added

- Read-only `python -m tools.quota_backtest --db <store> [--json]` replays the
  shared engine and reports completed-window threat/exhausted, false alarm,
  missed and quiet/ok classes. Open windows are not scored. Zero completed
  exhausted windows means accuracy is **not demonstrated**.
- CHANGELOG-derived release bodies via
  `python -m tools.release_notes --version X.Y.Z`; supplying the extracted section
  is a manual draft-release step.

### Fixed

- Singular threat wording and a terminal-width legend/controls line.
- TTY cursor restoration, shrinking frames, resize handling and bounded redraw
  cadence; countdown redraws do not collect extra observations.
- Documentation removes unsupported recent-rate and everyday-test timing claims
  and aligns opt-in xdist and disposable-venv guidance.

## [0.14.0]

### Added

- Quota exhaustion projections and a refreshed monitor dashboard; `monitor
  --system-dir` and store path display (#80).
- Untested remote-ask SSH recipe and A2A inbound-server design record (#79).

### Fixed

- ACL-safe writable canary workspaces, clearer unconfirmed Windows kill errors
  and neutral native-resume prompts (#76).
- Store-selection guidance for monitor/refresh and maintainer handoff docs
  (#74, #77, #78). Version prepared in #81.

## [0.13.0]

### Added

- Opt-in real-provider canaries for usage, native resume, writable asks and
  cancellation (#72).
- Maintainer release/evidence guidance, Core recipe, AGENTS.md and platform
  limitations (#68, #70).

### Changed

- Requirement-to-test links derive from the catalog SSOT; M2/M3 dimension
  checks close catalog gaps (#71).
- Current spec and documentation are English (#67).

### Fixed

- Quota validity, explicit binary override, shared process-tree kill,
  console warnings and diagnostic tool errors (#69). Version prepared in #73.

## [0.12.6]

Explicit native resume for cc/cx/ag.

## [0.12.5]

Per-ask usage telemetry, bounded catch-up and native process-tree cancellation.

## [0.12.4]

Candidate-bound M2/M3 catalog release evidence.

## [0.12.3]

Unified verification, tested distribution bytes and enforced slow/E2E live gates.

## [0.12.2]

Writable asks, A2A 1.0 wire and retirement of the v0 runtime surface.

## [0.12.1]

Windows process-tree cancellation confirmation.

## [0.12.0]

Extension-first public CLI cutover and package support matrix.

## [0.11.0]

M1 Core, first-party extensions, real adapters and release gates.

## [0.10.1]

Packaged provider model-profile refresh.

## [0.10.0]

Smart lifecycle parity: backup, restore and workspace reset.

## [0.9.1]

Release: prepare v0.9.1 patch release and decouple live gate (historical tag).

## [0.9.0]

Ci(publish): decouple PyPI publish from the self-hosted live gate (historical tag).

## [0.8.0]

Release: prepare v0.8.0 profile and CLI audit (historical tag).

## [0.7.0]

Chore(release): bump version to 0.7.0 (historical tag).

## [0.6.0]

Chore(release): bump version to 0.6.0 (historical tag).

## [0.5.0]

Chore(release): bump 0.4.0 -> 0.5.0 -- R4/P4b governance gateway convergence + quality audit (historical tag).

## [0.4.0]

Chore(release): bump 0.3.0 -> 0.4.0 -- R0-R5 roadmap + D-CTX Increment 1 complete (historical tag).

## [0.3.0]

Chore(release): bump 0.2.0 -> 0.3.0 -- dotdir consolidation backlog complete (historical tag).

## [0.2.0]

Docs+chore(release): reflect completed AI-collaboration integration fixes, bump 0.1.16 -> 0.2.0 (historical tag).

## [0.1.16]

Docs: reflect completed LegacyTranslator retirement across README and design docs (historical tag).

## [0.1.15]

Feat(adapters): add cx.effort and cx.deepthink profile tiers with reasoning-effort support (historical tag).

## [0.1.14]

Feat(config): layered model and profile configuration with workspace/global/default precedence (historical tag).

## [0.1.13]

Chore(release): bump version 0.1.12 -> 0.1.13 (historical tag).

## [0.1.12]

Chore(release): bump version 0.1.11 -> 0.1.12 (historical tag).

## [0.1.11]

Chore(release): bump version 0.1.10 -> 0.1.11 (historical tag).

## [0.1.10]

Chore(release): bump version 0.1.9 -> 0.1.10 (historical tag).

## [0.1.9]

Chore(release): bump version 0.1.8 -> 0.1.9 (historical tag).

## [0.1.8]

Docs(readme): fix pip install version pin and entrypoint claim (historical tag).

## [0.1.7]

Fix(telemetry): use dynamic version in dashboard header (historical tag).

## [0.1.6]

Feat(telemetry): user-friendly dashboard UI, intuitive header badges, and visual failover routing indicators (historical tag).

## [0.1.5]

Feat(telemetry): dynamic viewport height budgeting, guaranteed SUMMARY visibility, and fixed column alignment (historical tag).

## [0.1.4]

Feat(telemetry): pure Python statusline command, CC source_msg countdown parser, and adaptive SUMMARY layout (historical tag).

## [0.1.3]

Feat(telemetry): calibrated live telemetry collector to match P: ground truth (historical tag).

## [0.1.2]

Feat(diag): dynamic quota/context refresh, countdown engine, ESC exit, and responsive TUI (historical tag).

## [0.1.1]

Fix(broadcast): use PipeRunnerConfig to probe target peer versions (historical tag).

## [0.1.0]

Fix(cli): use dynamic workspace_home_id detection to prevent identity mismatch (historical tag).
