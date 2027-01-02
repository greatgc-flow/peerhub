# Release workflow

<a id="2-tiers"></a>

After the [PR gates](../CONTRIBUTING.md#releasing) pass, run from clean, merged `main`.

```powershell
python -m tools.release_flow run --version X.Y.Z
```

When the cut needs preparation, the command opens or resumes a protected
release PR, waits for it to merge and advances the local checkout. It then
waits up to 30 minutes for a pending exact-SHA main CI run, checks the CLI
snapshot (`python -m tools.cli_snapshot --check`), creates or reuses the draft,
stages the receipt, and waits for the hosted dry run. After it passes, the
command prints the candidate HEAD and SHA-256 of the staged receipt. Create
the signed report for those values, then rerun
with `--publish --checklist FILE` (the signed
[pre-release review](#pre-release-review-checklist)) to publish by release ID and wait for the PyPI workflow,
including verification of the shipped artifacts.
Complete evidence from hosted main CI or a verified same-tree PR run is used
before considering a candidate dispatch.

After PyPI verification, `--publish` upgrades the host virtual environment
that supplies `peerhub` on PATH. If PATH points to a shim or the desired venv
is off PATH, pass `--host-python` with that venv's Python executable. The flow
checks `peerhub --version` in the selected venv and skips the install if it
already reports the published version.

Before each install attempt, the flow runs the host's `peerhub diag running --json`
from the release checkout. It uses the checkout's selected store, which you
can set with `PEERHUB_DB`. An unavailable lease report stops the upgrade.
The flow checks each lease-active ask by its `caller.ask_pid`. An executable
or command line that resolves inside the selected host venv, or a PID in the
host installation's blocking process list, blocks the upgrade. The flow requires
both a readable executable path and a readable command line before it can identify
an ask as belonging to another installation. It ignores those asks and prints a
count. The same rule applies on non-Windows hosts when process information is available.

A host ask, unknown installation (for example, a missing, exited or unreadable
PID), truncated report or failed installation process scan exits 3 with
`host upgrade pending`, the reason, the resume command and the exact pip command.
Once the blockers clear, rerun the publish command to recheck leases and resume
the upgrade without publishing again.
The upgrade is also gated by the UTC blackout `08:35-09:30` (start inclusive,
end exclusive). Override it with `PEERHUB_HOST_UPGRADE_BLACKOUT=HH:MM-HH:MM`
in UTC, or set it to an empty string to disable it. Invalid values refuse the
upgrade. A wrap-around window, where start is later than end, is invalid and
refuses the upgrade. The gate refuses when the interval from now through the
first 30-second lease check plus 300-second pip attempt, or the remaining retry budget on later attempts,
overlaps the blackout. When the lease gate clears and the blackout gate
passes, send the NW session this live checklist:

1. Check `peerhub --version`.
2. Read `peerhub diag --plan` text and JSON.
3. Run one tool-using smoke per family: `python -m tools.event_shape_probe --yes`
   (a tool-free ask does not exercise tool events). Run it from a repo checkout with the
   host-venv interpreter, because it calls `sys.executable -m peerhub`.
4. Capture one `peerhub monitor --snapshot` frame.

The flow runs `python -m pip install -U --no-cache-dir peerhub==X.Y.Z` in the host venv and
requires the host `peerhub --version` to report `X.Y.Z` before it succeeds.
The first pip attempt has a 300-second timeout, scrubbing `PIP_QUIET` and
`PIP_VERBOSE` overrides from the pip child environment. Allowlisted pre-mutation
pip failures (missing distribution or version satisfaction diagnostics and
transient connection, timeout or HTTP 5xx fetch errors, without pip's
`"Installing collected packages"` marker or a Windows sharing violation) start a
180-second retry budget covering backoff, version and lease checks, and
subsequent installs (#850, #968). Delays are 5, 10, 20, then 30 seconds, and
each retry prints a 20-line, 4 KiB stream-encoded tail of pip output. The flow
rechecks the installed version and leases before each retry and stops
immediately on any unallowlisted or post-mutation exit, failed or timed-out
version check, or wrong installed version. Missing-pin budget exhaustion exits 3
with a pinned resume command; other failures exit 1 with the bounded pip output
tail and resume command.

Timeouts stop the upgrade and may leave a partial
install. If the host CLI cannot report its version or leases, restore it in the
selected venv first. From the same checkout and selected store, run the printed
`python -m tools.release_flow run --version X.Y.Z --publish --host-python PATH`
command. It reuses the verified publication, rechecks the version and leases,
and reruns the pinned pip install if the upgrade is still needed.

Use the [current handoff](../NOW.md) when closing the release.

## Pre-release review checklist

Before every release, review the cut from the three angles below. The report
tool is read-only: it calls provider CLIs with `--help` and `--version` only,
runs no model prompt and spends no quota. The lead signs off every judgment
item. A finding from (a) or (b) that changes safety also needs one independent
peer review before the lead ticks its box.

1. **Write the report.** From the clean, verified candidate checkout, use the digest
   printed by the release flow and run
   `python -m tools.prerelease_check --version X.Y.Z --receipt-sha256 DIGEST --out .peerhub/work/prerelease-X.Y.Z.md`
   (add `--since vA.B.C` when the latest tag is not the last cut). Pass: exit 0
   and the report lists sections 1 to 6, the candidate HEAD, and receipt SHA-256.
   Collection requires a clean checkout at both ends and refuses to write a report
   if HEAD changes during collection.
2. **Provider versions.** Read report section 1. Pass: each of cc, cx and ag is
   `match`; a `drift` or failure row is explained in item 6. The report, CLI surface
   scan, event-shape version check and model ping give provider version and help commands
   60 seconds per attempt and retry once after a timeout. As a manual checklist
   step, a new provider CLI version should become the packaged observed version only after
   `python -m tools.event_shape_probe --yes --peer FAMILY` passes for that family on that
   version (it spends a little quota and only reports; save `--evidence DIR` on a FAIL).
   Its second, small ask resumes the session and checks that `usage` still counts one ask
   (cc) or the whole session (cx, ag); `FAIL usage_scope: ...` means that changed or could
   not be measured.
3. **Provider CLI surface.** Read report section 2, which runs
   `python -m tools.cli_surface status` (versions only) and `python -m tools.cli_surface check`
   (versions and command help) against `docs/adapters/cli-surface/{cc,cx,ag}.json` and
   lists the USED-BY impacts. Pass: both are `unchanged`, or every USED-BY
   impact is fixed or filed and `python -m tools.cli_surface update` refreshes
   the baseline in the same PR. Run `update` for a new version only after the
   event-shape probe from item 2 passes for that family on that version; this is a manual
   step that `update` does not enforce.
4. **PeerHub CLI surface.** Read report section 3 (help and explain output
   since the tag, from `tools/cli_snapshot`) and section 4 (the target version's
   prepared changelog entries and any pending `changelog.d` fragments).
   Also run `python -m tools.cli_snapshot --check`.
   Pass: snapshot check exits 0 and each changed output has an entry or fragment in section 4.
5. **Launch options.** Read report section 5. Pass: every recorded probe is
   `PASS`, or none is recorded and no launch option changed since the tag.
   Live reprobing (`peerhub probe --live --only PEER.OPTION`) spends quota and
   stays an explicit lead decision.
6. **Judgment items** (lead; plus one independent peer for a safety-changing
   (a) or (b) finding). Tick each section 6 box as `- [x]`:
   - (a) capability guidance: check `peerhub diag`, `peerhub diag --plan`,
     `peerhub diag readiness`, `peerhub profile show PROFILE`, lane briefs and
     TOOLS lines, `docs/adapters/*.md` and the
     [Choosing profiles](batch.md#choosing-profiles-and-concurrency-manual) section. Pass: they guide users to web,
     writable, effort levels, top tier, structured output, subagents, long
     context and the newest models for each peer.
   - (b) provider changes: read the upstream changelogs for `claude`, `codex`
     and `agy` since the last cut. Pass: each changed, removed or deprecated
     flag or default the adapters use, and each new model, has an action or
     "none" (for example codex `sandbox -c` deprecation in 0.177.x, the
     `web_search` default, the Claude Code mv rule in 2.1.340 and model
     fallback in 2.1.345).
   - (c) PeerHub CLI: pass when every changed help, usage, explain and guide
     output matches a prepared changelog entry or pending fragment in section 4
     and nothing unusual remains unfiled.
7. **Publish with the signed report.** Run
   `python -m tools.release_flow run --version X.Y.Z --publish --checklist .peerhub/work/prerelease-X.Y.Z.md`.
   Immediately before publication, the flow requires one version, one HEAD
   and one receipt SHA-256 in the signed report. They must match the verified
   candidate and staged receipt, and every judgment box must be ticked. If the
   candidate or receipt changes, generate a new report and review it again.

## Lanes and waivers

A lane is a bounded work unit with its own owner, file scope and acceptance checks. A release cut binds lane B from completed ingests plus the waiver file. Waivers are tracked in [#877](https://github.com/greatgc-flow/peerhub/issues/877) and retire at the next cut whose binding has no waived rows.

Accepted dispositions are owner decisions that a row shows intended behavior. They are neither defects nor waivers.
Put this list in every lane B reader brief. A reader returns pass for these cases while the output matches the
disposition, and reports a defect only when the output departs from it:

- `B:explain:cx-plan-windows`: the alias opens `monitor-states`, which holds the plan-windows content after the
  rename to `plan-windows` and the merge into `monitor-states`.
- `B:explain:review-scores-to-100`: the alias opens `independent-peer-votes`, which holds the review recipe that
  absorbed `review-scores-to-100`.

Both were accepted by the owner on 2026-12-18 ([#877](https://github.com/greatgc-flow/peerhub/issues/877), after the
won't-fix in [#1061](https://github.com/greatgc-flow/peerhub/issues/1061)). `tests/communication/e2e/test_cli_lessons.py`
pins both alias targets.

## Prepare the release notes

Keep `## [Unreleased]` empty in `CHANGELOG.md`. Put pending notes in
nonempty `changelog.d/*.md` fragments with one `- ` bullet per line. The
preparation PR sets the package version and the STATUS source heading, folds
the fragments into the new version section in lexical filename order, and
deletes the folded files. Fragments merged while that PR is open go into the
next cut. The release-notes tests use the package version to select the section.

You can also prepare the version in the change PR. In that PR, update the
package version and `docs/STATUS.md` source heading, fold the release's notes
into the new version section of `CHANGELOG.md`, and remove the folded fragments.
This uses one PR and one candidate CI run when its verified same-tree evidence
is reused after merge. Review the prepared version's entries alongside any
pending fragments in section 4 of the pre-release report.

If a change on main conflicts with the open preparation PR, close the PR, delete
its `rel/VERSION-prepare` branch and rerun with `--abandon-stale`.

### Lesson release marks

When you add or change a lesson, set `updated = "unreleased"` on its own line in
`lessons.toml` and regenerate `docs/lessons.md`; `explain lessons --since` then
lists it for every version. The mark is for readers of an unreleased checkout:
release preparation does not depend on it, because it stamps every lesson that
is marked, new, or different in any field except `updated` from the last release
tag. It writes the release version into `lessons.toml` and `docs/lessons.md`,
and refuses before writing anything to GitHub if it cannot read the tag's
catalog or stamp a lesson without changing other text.

Two cases still need care. `exit-codes`, `monitor-states` and `orchestrator-check` take part of their text from code:
when that code changes, set the mark, because preparation compares only `lessons.toml`. A lesson that merges while the
preparation pull request is open ships with its mark, or with its old version, and the next release does not notice an
unmarked one: wait with lesson changes until that release is out.

## Release cross-check

Dispatch one writable effort lane per SAFETY fix and attach the original review
to each lane's instruction. After each correction, send the original review and
the corrected change for independent recheck. The writable lane makes the
correction and the lead does not edit source. Resolve all SAFETY findings before
continuing the release.

## Diagnose CI evidence

Use the release SHA and the run ID and attempt shown by the flow to inspect
`ci.yml` in GitHub Actions.

- **Pending main push.** Let the flow wait. If its wait expires, resume on
  the pinned SHA once the run completes.
- **Cancelled main push.** Release heads (version-file change, or the prepare
  title) run in their own concurrency group, so later pushes do not cancel them
  and `gh run rerun RUN_ID` does not cancel newer `main` runs. Rerunning an
  ordinary `main` run rejoins the shared group and cancels the newer in-progress
  `main` run, so prefer letting the newest `main` run finish. A release head
  that does not change the version file shares the main group; rerun it once
  `main` is quiet. After a rerun, resume the flow on the pinned SHA.
- **Missing or failed main push.** If absent after discovery retries, check that
  the push workflow ran for the pinned SHA. If failed, inspect the failed jobs
  and rerun after resolving the failure. If the fix changes the tree, prepare
  the corrected SHA and collect fresh evidence. Publishing requires a
  successful exact-SHA main push.
- **Same-tree reuse rejected.** Inspect `tree-receipt.json` from the PR attempt.
  Its `base` is the tested first parent, which can differ from the event's base
  SHA. Inspect the `tested` commit's ordered parents and tree, for example with
  `git show -s --format="%H %P %T" TESTED_SHA` when the commit is available
  locally. The parents must be `[base, head]` from the receipt, and the tree must
  match the integration tree. Protected paths must match between the release
  tree and each of the tested base and the integration's first parent. On a
  reuse miss, use main CI's own coverage. If a recorded binding is rejected
  as stale or invalid, renew and reverify that evidence before continuing.
- **Green main push with missing candidate reports.** When eligible, the flow
  reuses a candidate dispatch or dispatches the full matrix on a ref pinned to
  the release SHA. A failed verification or invalid report artifact requires
  repair and re-verification.

The checks for the [tested merge parent](../tests/communication/package/test_ci_workflow.py),
[same-tree verification](../tests/communication/package/test_release_ci.py), and
[candidate selection](../tests/communication/package/test_release_flow.py) cover these paths.

## Resume a cut

Rerun from the pinned commit after an interruption to reuse the state in
`.peerhub/work/release-flow/`. The hosted dry run uses that commit even when
main advances. The pinned commit must remain on main's first-parent history.
After publication, the host-upgrade resume instructions show how to detach at
the released SHA, rerun the publish command, and return to your branch with
`git switch -`. If you are already detached at that SHA, rerun the printed
publish command directly.
On a newer checkout, the flow stops and reports the pinned SHA, recorded draft
ID, and stale files. To abandon that cut and start again from the current
commit, run `python -m tools.release_flow run --version X.Y.Z --abandon-stale`.
For a closed unmerged preparation PR, the flag permits a re-cut. Delete the old remote preparation branch before re-cutting; if the branch points to the closed PR's head, the flow refuses. If a new preparation PR already exists, rerun without `--abandon-stale` to resume it.
The flag archives the old state, live results and evidence under
`.peerhub/work/release-flow/`. It deletes a release only after verifying the
recorded ID belongs to an unpublished draft for that version at the old SHA.
If the draft has already been deleted, the flag can archive the files once
discovery confirms the release is absent and draft creation has settled.
