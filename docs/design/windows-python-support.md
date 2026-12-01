# Temporary Windows and Python support scope

Decision date: 2026-12-02

The supported runtime is Windows with Python 3.14 or 3.15. The package sets
`Requires-Python` to `>=3.14,<3.16` and advertises Windows as its supported OS.
The two supported Python minors match the source and installed-distribution
release matrices. Admit a later minor after its dependencies and both gates pass.
The pure-Python distribution remains usable for future portability work.

## Verification

Code and requirements registry changes run the full deterministic suite on Windows with Python 3.14,
including the platform-sensitive inventory and separate serial timing checks.
The Python 3.15 install smoke catches packaging and startup regressions. Weekly
source runs and release candidates exercise both Python minors. The package
gate exercises both minors against the exact built distributions. Workflows
may use a separate runner for GitHub evidence transport or PyPI publication.

This reduces each release matrix from ten jobs to two. The change keeps
candidate SHA, artifact digest, catalog coverage and live evidence checks.
Compare hosted PR and release durations after the new workflows have run.

## Restore broader support

Track the work in [issue #541](https://github.com/greatgc-flow/peerhub/issues/541).
Revisit the supported OSes and Python versions together. Run the proposed cells
against the same candidate and built distributions. Include process and terminal
behavior, SQLite durability, and installed CLI checks for the restored systems.
Then update the package classifiers and Python bounds, workflow matrices,
release evidence cell list, type-checking settings and guides in the same PR.
The archived evidence remains attached to the revisions it originally verified.
