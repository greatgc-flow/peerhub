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

Rerun the same command after an interruption to reuse the checkout's state
in `.peerhub/work/release-flow/`. If a draft targets a different SHA, inspect
the reported release ID before removing the abandoned draft or archiving
state for a different cut.
