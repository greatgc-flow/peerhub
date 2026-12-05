# ag worker receipts in 0.30.4 (#537)

An ag worker can return a useful reply even when agy denies a tool action.
PeerHub collects denials from the argv result and the stream-json terminal result
regardless of reply text. A non-empty reply keeps its delivered status and exit
0. The ask JSON includes `denied_actions` and the text receipt has one line
naming the tools. Replay preserves the reply and receipt. An empty reply with
denials still yields `denied_empty` and exit 1. Batch continues to classify
`denied_empty` as `UNVERIFIED`.

At ingestion and when reading older results, denial labels use the character
set and length bound of ag's unknown step names. A label must start with a
letter or underscore. Malformed labels become `<other>`, with first-seen order
and duplicates removed. Receipts carry tool names only.

Empty-reply guidance uses the existing `ag_command_denied` and
`ag_read_denied` variants. A command denial explains that accept-edits leaves
shell commands subject to an agy allow rule. It points to `workspace_changes`
and `scope_breach` because edits may already have landed. Its plan-mode
sentence is conditional on whether the original ask used `--writable`; the
receipt stores no new writable flag. A read denial retains the workspace and
file checks. Other names are reported with neutral guidance. This includes
plan-mode edit denials until the vendor names are known (#504/#516).

Fresh and resumed asks stay in plan mode unless the caller passes
`--writable`. A write request in the brief and `--class implement` leave
this choice to the caller. A prose refusal is a delivered reply. See the
[adapter guide](../../adapters/ag.md#empty-responses-and-denied-tools) for
writable direct asks, command rules and Windows syntax.

Fake-agy tests exercise both transports, JSON and text receipts, replay,
malformed labels, empty-reply guidance and read-only implementation asks.
[The requirements registry](../../requirements.md) pins the tests under
`R-ag-denied-action-receipt` and `R-ag-read-only-plan-mode`.
