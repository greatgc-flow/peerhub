# Peer feature matrix

What each peer supports, and where a feature still has to spread. Update it in the pull request that changes a cell.

| Cell | Meaning |
|---|---|
| `yes` | Works and is tested |
| `partial` | Works with the limit named in the last column |
| `planned #N` | Issue N will add it |
| `no` | Not supported; the last column says why or what would change it |
| `n/a` | The peer has nothing this feature could act on |

Columns are the CLI peers, then the API peers (`ca`, `oa`, `ga`) as one group.

## Declared in code

Each row is a fact on the adapter (`ProviderSpec` or the API target). `tests/communication/package/test_feature_matrix.py`
compares every cell with the code, so change the code first.

| Fact | cx | cc | ag | API | What it decides |
|---|---|---|---|---|---|
| `workspace_access` | write | write | write | none | The most the peer can do to the workspace |
| `read_only_isolation` | os_sandbox | provider_policy | provider_policy | none | What keeps a read-only ask from writing |
| `can_resume` | yes | yes | yes | no | A later ask continues the provider's own session |
| `supports_web` | yes | yes | yes | no | `--web` |
| `exclusive_root_platforms` | yes | no | no | no | `--exclusive-writable-root`: writes limited to one folder, on Windows. cc and ag need a write sandbox that denies the write itself |
| `supports_host_check` | yes | no | no | no | `--host-check` after a writable turn; needed where the sandbox cannot run a suite |
| `contains_read_only_checks` | no | yes | yes | no | Read-only asks run granted tests and Git in a prepared environment |
| `structured_option` | yes | yes | no | no | Schema-validated verdict for `vote` and `review` |
| `nonpersistent_option` | yes | yes | no | no | Votes leave no provider session behind |
| `reset_credit_rule` | yes | no | no | no | Quota views explain the provider's reset credits |

## Tracked by hand

| Feature | cx | cc | ag | API | Limit, reason or next step |
|---|---|---|---|---|---|
| Quota readings | yes | yes | yes | n/a | API peers are paid per call ([API credits](../api-credits.md)) |
| Extra folders, `--add-dir` | yes | yes | yes | n/a | API peers have no workspace |
| Report of writes outside expected paths, `--expect-paths` | yes | yes | yes | n/a | Runs after the turn and prevents nothing |
| Effort per ask, `--effort` | yes | yes | partial | no | An agy model slug carries its effort ([ag](ag.md#effort-selection)); API asks take none |
| Queued follow-ups sent by the running ask, `--deliver-followups` | yes | yes | yes | no | One batch per ask, after a successful turn. Live on Windows, the same provider session resumed, one run per peer and mode: cc writable (2026-12-23); cx (codex-cli 0.180.0) and ag (agy 1.6.3) writable and read-only (2026-12-25). The read-only follow-up was sent by a retry of a finished ask with the flag; the cx control without the flag was queued after its turn, not during it. Not run live: several entries, the time limit, kill, a failed follow-up ([#681](../design/followup-delivery-2026-12-22.md)). API peers are stateless, so the second turn is refused and the entry stays pending |
| Capability query, `--capabilities --json` | yes | yes | yes | yes | Reports whether a peer has `--exclusive-writable-root` here; a peer without it answers `false` |

## Spread a feature

1. Build it for the peer that can enforce it best, as a fact or method on `ProviderSpec` whose default is "not supported".
   Shared code asks the fact and never names a peer ([adapter interface](README.md#one-interface-r-adapter-boundary)).
2. Add one row here with a cell for every column. Blank cells are not allowed.
3. For each other peer, write `planned #N` when someone will do it, or `no` with the reason. Do not open an issue only to
   fill a cell.
4. `yes` needs a real run on that peer when the provider enforces the feature. A mocked test proves only PeerHub's side.

## Add a peer

1. State its facts on a new `ProviderSpec`, and add its column here. The test fails until every cell is filled.
2. Go down the column. Start with `workspace_access` and `read_only_isolation`; they decide which other rows are `n/a`.
3. Rows that end as `no` are that peer's backlog. Take first what a current workflow needs.
