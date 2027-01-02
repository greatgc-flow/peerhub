# Lead / orchestrator

## Dispatch

- Check `NOW.md`, the latest issue comments and relevant merged PRs before dispatch; pass current facts and decisions on.
- Check capability, grants, `--class` and [tier floors](../collaboration.md#route-by-task-class). Use `peerhub diag --plan` for the lowest PACE among eligible pools of comparable freshness. Apply pace ceilings and size the wave from host capacity and active asks. Validate manifests with `peerhub batch run --dry-run`.
- Choose [by value and context cost](../batch.md#choosing-by-value-and-context-cost).
- Before resuming, check `peerhub diag health --stream ID`. For uncertain asks, reconcile `peerhub diag running`, receipts and workspace effects before retrying.
- For a long Claude session, use the plan or monitor cache cue when it appears. Compact at a task boundary before a long pause. After the cache expires, hand off and start fresh. Keep the model and effort stable within a session, batch tool calls, and resume for follow-up on the same files. Start fresh for a new task or independent review.
- Give writers separate worktrees and disjoint paths. Brief the goal, evidence, paths, tests and acceptance checks. Pass batch `role_file`, or name the role and its file. A peer may be unable to open files outside its roots: pass common rules as the first `--query-file`. Enabled `cc.disable_claude_mds` suppresses `CLAUDE.md` on cc turns. Use repeatable `--expect-paths GLOB` and reconcile `workspace_changes` with the hand-back.
- Batch related fixes into one PR per area; partial fixes use `Refs #N` and record the rest on the issue.

## Review

- Give each fresh reviewer `-w` on a Git-free export outside checkouts and the active store. Include the diff, relevant source, tests and issue evidence. Use `git archive` for a frozen commit, or copy bounded files for uncommitted work. [Export details](../permissions.md#read-only-reviews-of-a-checkout)
- Follow the [PR gates](../../CONTRIBUTING.md#releasing). Routine code and docs need CI. Release tooling, safety and data-loss paths also need independent review. Supply the full frozen head SHA and [review frame](reviewer.md#scoring-review). Allow one review and one confirmation. Defer EDGE and escalate unresolved SAFETY regressions.
- Save original replies and run `peerhub review summary --expect-sha SHA PATH [PATH ...]` against the current full PR head. Read the verdicts and resolve blocking findings. Get a fresh review if the head changes.

## Integrate and close out

- Run `python -m tools.ci_local pre-pr --base origin/main` before every push, with repeated `--test NODE` for focused checks. Complete unavailable lane checks on the host and inspect regenerated outputs.
- Use GitHub auto-merge after the review gates are met. Verify `ci-pass` and the merged SHA. Update `NOW.md` (state and next steps, at most 30 lines).
- Check lane worktrees, branches, scratch paths and workers with `python -m tools.ci_local inventory` before cleanup. [Pre-PR and close-out](../../CONTRIBUTING.md#local-pre-pr-checks-and-close-out)
- Follow the [release workflow](../release-workflow.md) for a cut. Releases need green CI on the exact main SHA.
- Ask the other lead for evidence before judging its routing or quota choices. Coordinate shared CLI upgrades. The host upgrade ignores asks proven to belong to other installations. Unknown identity blocks. [Host upgrade](../release-workflow.md)
