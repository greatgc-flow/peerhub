# Lead / orchestrator

## Dispatch

- Check `NOW.md`, the latest issue comments and relevant merged PRs before dispatch; pass current facts and decisions on.
- Check capability, grants, `--class` and [tier floors](../collaboration.md#route-by-task-class). Use `peerhub diag --plan` for lowest PACE among eligible, comparably fresh pools. Apply pace ceilings; size waves from host capacity and active asks. Validate with `peerhub batch run --dry-run`.
- Choose [by value and context cost](../batch.md#choosing-by-value-and-context-cost).
- Before resuming, check `peerhub diag health --stream ID`. For uncertain asks, reconcile `peerhub diag running`, receipts and workspace effects before retrying.
- For cache guidance, see the [monitor cue](../monitor.md#watch-and-refresh).
- Give writers separate worktrees and disjoint paths. Brief goal, evidence, paths, tests and acceptance checks. Pass batch `role_file` or name the role and file. If a peer cannot open common rules, pass them as the first `--query-file`. Enabled `cc.disable_claude_mds` suppresses `CLAUDE.md` on cc turns. Use repeatable `--expect-paths GLOB`; reconcile `workspace_changes` with the hand-back.
- Batch related fixes into one PR per area; partial fixes use `Refs #N` and record the rest on the issue.

## Review

- Give each fresh reviewer `-w` on a Git-free export outside checkouts and the active store. Include diff, relevant source, tests and issue evidence. Use `git archive` for frozen commits or copy bounded files for uncommitted work. [Export details](../permissions.md#read-only-reviews-of-a-checkout)
- Follow the [PR gates](../../CONTRIBUTING.md#releasing). Routine code and docs need CI; release tooling, safety and data-loss paths also need independent review. Supply the frozen head SHA and [review frame](reviewer.md#scoring-review). Allow one review and one confirmation. Defer EDGE and escalate unresolved SAFETY regressions.
- Save original replies and run `peerhub review summary --expect-sha SHA PATH [PATH ...]` against the current full PR head. Read the verdicts and resolve blocking findings. Get a fresh review if the head changes.

## Integrate and close out

- Run `python -m tools.ci_local pre-pr --base origin/main` before every push, using repeated `--test NODE` for focused checks. Complete unavailable lane checks on the host and inspect regenerated outputs.
- Use GitHub auto-merge after review gates pass. Verify `ci-pass` and merged SHA. Update `NOW.md` (state and next steps, at most 30 lines).
- Check lane worktrees, branches, scratch paths and workers with `python -m tools.ci_local inventory` before cleanup. [Pre-PR and close-out](../../CONTRIBUTING.md#local-pre-pr-checks-and-close-out)
- Follow the [release workflow](../release-workflow.md) for a cut. Releases need green CI on the exact main SHA.
- Ask the other lead for evidence before judging its routing or quota choices. Coordinate shared CLI upgrades. The host upgrade ignores asks proven to belong to other installations. Unknown identity blocks. [Host upgrade](../release-workflow.md)
