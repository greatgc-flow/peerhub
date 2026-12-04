# Release workflow

<a id="2-tiers"></a>

Follow the [release checklist](../CONTRIBUTING.md#releasing) and run from
clean, merged `main`:

```powershell
python -m tools.release_flow run --version X.Y.Z
```

When the cut needs preparation, the command opens or resumes a protected
release PR, waits for it to merge and advances the local checkout. It then
waits up to 30 minutes for exact-SHA main CI, checks the CLI
snapshot, creates or reuses the draft, stages the receipt, and waits for the
hosted dry run. After it passes, rerun with `--publish` to publish by release
ID and wait for the PyPI workflow. You can supply `--publish` on the first run.
Complete evidence from hosted main CI or a verified same-tree PR run is used
before considering a candidate dispatch.

Rerun from the pinned commit after an interruption to reuse the state in
`.peerhub/work/release-flow/`. The hosted dry run uses that commit even when
main advances. The pinned commit must remain on main's first-parent history.
On a newer checkout, the flow archives older state when release discovery is
empty and draft creation is settled. When a draft exists, resume from its
target commit.
