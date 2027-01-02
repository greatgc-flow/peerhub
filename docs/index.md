# PeerHub documentation

## Start here

- [First use](../README.md) covers choosing a provider, installation and a smoke ask.
- AI callers start with `peerhub guide` and the [setup lesson](lessons.md#setup-and-onboarding-first-steps-peer-prerequisites-and-tool-permissions-setup).
- Checkout contributors start with [AGENTS.md](../AGENTS.md).

## Use PeerHub

- [Core recipe](commands.md#core-recipe) exercises the local store without contacting a provider.
- [Command reference](commands.md) lists the CLI commands and links to their procedures.
- [Monitor guide](monitor.md) explains the dashboard, quota fields, refresh cadence, and alerts.
- [Batch runs](batch.md) covers manifest validation, profile selection, concurrency, and recovery.
- [Remote asks](remote-ask.md) covers dispatch over SSH.
- [Windows operations](windows.md) covers quoting, Unicode paths, and PowerShell job lists.
- [Recovery and session guidance](guidance-reference.md) defines outcomes and safe recovery steps.
- [Operational lessons](lessons.md) lists searchable symptoms and fixes for `peerhub explain`.
- [Upgrade and uninstall](windows.md#upgrade) covers backups, restore and executable locks.

## Configure PeerHub

- [Configuration hierarchy](config-hierarchy.md) covers store selection and workspace, global, and packaged settings.
- [Accounts](accounts.md) covers login checks and isolated Claude Code and Codex bindings.
- [Model profiles](model-profiles/README.md) records packaged model choices and the catalog refresh procedure.
- [CLI compatibility](adapters/peer-cli-reference.md) links provider invocation, decoding and troubleshooting details.
- [CLI launch options](adapters/cli-options.md) lists named provider switches and verification procedures.
- [Collaboration playbook](collaboration.md) covers readiness gates, role briefs, cross-family review and [working folders for lanes](collaboration.md#choose-a-working-folder).
- [Usage and feedback loop](feedback-loop.md) covers policy, dispatch decisions, outcome marks and how feedback reaches a release.
- [Peer tool permissions](permissions.md) lists what PeerHub passes per peer, where each CLI keeps its rules, a safe baseline and a check.
- [API peers](api-credits.md) covers credentials, billing, and provider-specific outcomes.

## Develop and maintain

- [Contributing](../CONTRIBUTING.md) covers development setup, testing, release gates, and issue reporting.
- [Release workflow](release-workflow.md) covers preparation, verification, publication and recovery.
- [Requirements registry](requirements.md) links each durable requirement to its checks.
- [What to update together](co-change.md) maps each kind of change to the docs, settings, requirements and checks it touches.
- [Current handoff](../NOW.md) tracks active work and next steps.
- [Development status](STATUS.md) records the release source marker and deferred-work triggers.
- [Changelog](../CHANGELOG.md) records changes by release.
- [Database migrations](migrations.md) covers CoreStore schema upgrades.
- [Provider adapter interface](adapters/README.md) covers the shared dispatch contract.

### M1 and M2 contracts

- The [frozen M1 spec](m1_spec/USAGE_GUIDE.md) records Core and Bridge invariants, the M1 test catalog, and release-gate inputs. The [M1 implementation release policy](m1_impl/release-policy.json) is machine-readable.
- [M2 extension contracts and catalogs](m2/README.md) cover the extension host, artifacts, work tracking, skills, MCP, backup and recovery, and evaluation.

### M3 extension contracts

- [Search and retrieval](m3/M3_0_SEARCH_CONTRACT.md)
- [Memory](m3/M3_1_MEMORY_CONTRACT.md)
- [A2A remote adapter](m3/M3_2_A2A_CONTRACT.md)
- [Routing](m3/M3_3_ROUTING_CONTRACT.md)
- [Orchestration](m3/M3_4_ORCHESTRATION_CONTRACT.md)
- [Approval](m3/M3_5_APPROVAL_CONTRACT.md)
- [Remote runtime port](m3/M3_6_RUNTIME_PORT_CONTRACT.md)

See the [M3 requirements](m3/requirements.m3.json), [test catalog](m3/test-catalog.m3.json), [state machines](m3/STATE_MACHINES.m3.json), and [exception catalog](m3/EXCEPTION_CATALOG.m3.json). The [catalog traceability procedure](m2/README.md#catalog-traceability) covers both M2 and M3.

## Verification evidence

- [M1 implementation waves](history/m1_impl/waves.json) map catalog tests to implementation waves. The archived snapshot has [VERIFIED-LOCAL records](history/m1_impl/matrix_evidence/windows-py3.11-3.13.json), and the recorded CI head has [VERIFIED-CI records](history/m1_impl/matrix_evidence/ci-run-37189754726.json). Each applies to its recorded revision.
- The [generated command inventory](implementation/command_inventory.json) records CLI commands, aliases, and options from the parser.
- The [model profile live-check table](model-profiles/README.md#current-live-check) links packaged probe evidence and dated observations.
- [Benchmark records](benchmarks/) hold performance and model comparisons. The [benchmark suite](benchmarks/suite-v1/README.md) documents how to run and grade its fixtures.
- [Archived live canary receipts](history/live_evidence/README.md) cover releases through 0.24.12. See [GitHub releases](https://github.com/greatgc-flow/peerhub/releases) for later assets.

## Background

- [Design records](design/README.md) collect proposals and design decisions.
- The [Blocked Streams Plan](history/design/plan-stuck-streams-2026-10-12.md) records deferred PRs 4–6 and automated timeout settlement. See [deferred backlog triggers](STATUS.md#deferred-backlog-start-triggers).
- [Execution kernel boundaries](implementation/EXECUTION_KERNEL_BOUNDARIES.md) records the separation of Bridge, the runtime port, and adapters.
- [Retained session implementation](implementation/RETAINED_SESSIONS.md) records registry migration, replay, and receipts.
- [Observation probe implementation](implementation/OBSERVATION_PROBES.md) records provider probe behavior and usage costs.
- [Monitor implementation](implementation/MONITOR_READ_MODEL.md) maps the snapshot and rendering modules.
- [History](history/) holds work logs, audits, and the [archival ledger](history/ledger-2026-10-17.md).
- [2026-11-26 work log](history/work-log-2026-11-26.md) records the requirements audit and follow-ups.
- [Compatibility archive](history/compatibility/README.md) points to historical store and CLI observations.
- [Legacy v0 migrations](history/legacy-v0-migrations.md) records the retired store workflow.
- [Lesson observations](history/observations.md) record the dated measurements behind operational guidance.
- [Archived M1 skill examples](history/m1_spec/05_SKILLS/) preserve the original skill catalog examples.
- [Design audits and shipped monitor designs](history/design/) record release and design provenance.
