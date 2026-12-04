# Release workflow

<a id="2-tiers"></a>

Use the [release checklist](../CONTRIBUTING.md#releasing).

On merged `main`, `run --version X.Y.Z --g3-opt-in` finds the merged PR and
prepares the checked-out SHA using green full-suite CI and a local CLI snapshot.
If CI is still running, retry once it passes. With head-bound local test and
Pyright results, use `prepare --version X.Y.Z --evidence evidence.json`.
Pass `--pr` to prepare an open PR or select the PR explicitly.
For a frozen open PR, local evidence lets G3 start before candidate CI finishes.

If a stale cut blocks the run, verify and remove its draft by release ID and
archive the stale state file if present. Use the fresh command printed by the flow.
