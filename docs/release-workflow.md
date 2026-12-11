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
stages the receipt, and waits for the hosted dry run. After it passes, rerun
with `--publish` to publish by release ID and wait for the PyPI workflow,
including verification of the shipped artifacts. You can supply `--publish`
on the first run.
Complete evidence from hosted main CI or a verified same-tree PR run is used
before considering a candidate dispatch.

After PyPI verification, `--publish` upgrades the host virtual environment
that supplies `peerhub` on PATH. If PATH points to a shim or the desired venv
is off PATH, pass `--host-python` with that venv's Python executable. The flow
checks `peerhub --version` in the selected venv and skips the install if it
already reports the published version.

Before each install attempt, the flow runs the host's `peerhub diag running --json`
from the release checkout. It uses the checkout's selected store, which you
can set with `PEERHUB_DB`. An unavailable lease report stops the upgrade. If
the report shows lease-active asks, the flow exits 3 with `host upgrade pending`
and prints the exact pip command. After the asks finish, rerun the same
`--publish` command to recheck leases and resume without publishing again.
The upgrade is also gated by the UTC blackout `08:35-09:30` (start inclusive,
end exclusive). Override it with `PEERHUB_HOST_UPGRADE_BLACKOUT=HH:MM-HH:MM`
in UTC, or set it to an empty string to disable it. Invalid values refuse the
upgrade. A wrap-around window, where start is later than end, is invalid and
refuses the upgrade. The gate refuses when the interval from now through the
first 30-second lease check plus 300-second pip attempt, or the remaining retry budget on later attempts,
overlaps the blackout. When the lease report is clear and the blackout gate
passes, send the NW session this live checklist:

1. Check `peerhub --version`.
2. Read `peerhub diag --plan` text and JSON.
3. Run one `peerhub ask` smoke per family.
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

## Lanes and waivers

A lane is a bounded work unit with its own owner, file scope and acceptance checks. A release cut binds lane B from completed ingests plus the waiver file. Waivers are tracked in [#877](https://github.com/greatgc-flow/peerhub/issues/877) and retire at the next cut whose binding has no waived rows.

## Prepare the release notes

Keep `## [Unreleased]` empty in `CHANGELOG.md`. Put pending notes in
nonempty `changelog.d/*.md` fragments with one `- ` bullet per line. The
preparation PR sets the package version and the STATUS source heading, folds
the fragments into the new version section in lexical filename order, and
deletes the folded files. Fragments merged while that PR is open go into the
next cut. The release-notes tests use the package version to select the section.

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
On a newer checkout, the flow stops and reports the pinned SHA, recorded draft
ID, and stale files. To abandon that cut and start again from the current
commit, run `python -m tools.release_flow run --version X.Y.Z --abandon-stale`.
For a closed unmerged preparation PR, the flag permits a re-cut. Delete the old remote preparation branch before re-cutting; if the branch points to the closed PR's head, the flow refuses. If a new preparation PR already exists, rerun without `--abandon-stale` to resume it.
The flag archives the old state, live results and evidence under
`.peerhub/work/release-flow/`. It deletes a release only after verifying the
recorded ID belongs to an unpublished draft for that version at the old SHA.
If the draft has already been deleted, the flag can archive the files once
discovery confirms the release is absent and draft creation has settled.
