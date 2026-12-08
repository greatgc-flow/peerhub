# Parked work

The [current intake](01-requirements.md#current-residual-intake--8-december-2026) and [plan](04-plan.md#current-delivery-order--8-december-2026) distinguish active work from the triggers below. #571 verification is closed; #681 queue product integration is active E2. The audit reviewed all 39 original appendix entries and all 11 STATUS deferred rows; reconciled/activated entries below are not silently dropped.

Each parked entry has zero immediate lane-days. Re-estimate only when its trigger is observed.

| Work | Reopen when |
|---|---|
| B01b · alternative executor | An authorized binding still fails a required operation after the direct fixes. |
| B05 · API tool turns | An applicable API transport fails a required operation and a consumer funds a supported protocol. |
| B06b · routing evidence store | An eligible qualified binding is excluded solely by family. |
| B07a1.5 · named-job containment | A recorded surviving descendant requires containment on a named deployment. |
| B07b · breakaway policy | A target-shell trace demonstrates a deployment needs a different launch policy. |
| B07c · additional exit proof | At least two distinct manual holds occur in 100 unforced invocations or caller teardown demonstrably loses the last witness on the target host. |
| B08b · oversized-record classifier | A minimized ordered wire trace loses a reply on the current parser. |
| B14b · resume dispatch reconciliation (#620 item 4) | A recorded duplicate candidate dispatch warrants reopening the lifecycle work. r10 crash-window notes (dropped from Phase D in r11; −2 in r10): key by `(candidate_sha, workflow_id, dispatch_attempt_id)`, retain unresolved marker on ambiguous visibility-window timeout, and test late-poll and same-SHA sibling cases. |
| B16 · release rehearsal (#562) | The owner authorizes a disposable-repository rehearsal for a pending release decision. |
| B19b · TB-wait-cli (#588 item 1) | A named observer lacks a completion wake and knows a launch identifier before completion. |
| B20c · brief and log bounds (#584) | Existing output causes an attributable extra read or unsafe decision. |
| B20d · local check runner in release_flow (#584 item 5) | A release cut records another false stop from a caller-side grep. |
| B21b · subscriber replay | An authorized consumer needs durable event replay. |
| B23 · extract admission from extensions/ask.py | Concurrent admission edits cause a measured conflict or repeated critical-path delay. |
| B24 · extract argv and decoding from adapters/cli_runtime.py | Concurrent native delivery edits cause a measured conflict or repeated critical-path delay. |
| B25 · extract candidate selection from tools/release_flow.py | Concurrent release edits cause a measured conflict or repeated critical-path delay. |
| B29 · extract deadline decisions from extensions/bridge_ledger.py | Concurrent settlement edits cause a measured conflict or repeated critical-path delay. |
| B34 · activity export (PR #506) | A named Engram receiver exists and names consumed fields. Then apply E20 and ACT-1–ACT-5; retain the owner-approved single-stream scope and independent exact-head review. |
| WE · scratch retention (workspace-env #25) | A scratch inventory or a disk-space stop recurs after the 4 December cleanup. |
| WE · hook output bounds (workspace-env #19) | A captured session shows a hook handler delivered twice or hook output amplifying a turn. |
| WE · second-workspace envsync entries (workspace-env #31) | That workspace's lead accepts the offered entries (row 107). |
| WE · friction slices (workspace-env #24: hooks debounce, bounded tool output, skill wrappers, intake checkouts) | A slice costs time again in a recorded session. |
| #686 3P cells (`ag.sonnet`, `ag.opus`) | `3P-7D` readmits (reset 10 Dec 09:23 KST); rerun the 7-step `B01a` probe (`05-contracts.md:13–23`) on both `ag-plan` and `ag-writable` for each 3P binding. Accepted at `ag-writable` 7/7 (`scratch` nonce write/read and `gh` rc 0) and `ag-plan` 6/7 (`gh` rc 0, `scratch` expected `child_failed` errno 2); no-transfer rule (`05-contracts.md:23`) applies per binding. |
| ag.opus and ag.sonnet PONG check | 3P-7D readmits (reset 10 Dec 09:23 KST); run under the [E13 profile measurements](06-phase-e.md#e13--matched-profile-measurements-551) as availability evidence, separate from #686 tool-probe cells. |
| #515 stage 2 · commands and test results from provider events | A pinned cx `exec --json` sample exists. |
| #516 · optional ag command probe | A named diagnostic need and redacted installed-version transcript justify a probe. Denied-command display already shipped in #753; do not rebuild it. |
| #497 item 5 · monitor `--json` | A named consumer reads monitor JSON. |
| Role-file templates | A second repository uses the role files. |
| NOW.md and lane rules in other repositories | One accurate PeerHub release ships with the current lane rules. |
| B35 · onboarding-token split (#720; E4) | A provider reports per-turn system or instruction tokens. |
| B36 · cache TTL for cx and ag (#720; E4) | cx or ag reports cache expiry or TTL in its usage events. |
| B37 · lead context for non-Claude leads (#720; E5, not yet verified whether they record a count) | A cx or ag lead writes a readable session file with a context count. |

## Reconciled or activated entries — 8 December 2026

| Earlier entry | Current disposition |
|---|---|
| B02b cc generated settings / required tools | Trigger fired again as #784; current W1a/E18 owns per-ask checks. Catalog #755 stays within its mode/network bounds; no return to ad hoc settings-only workarounds |
| B03b cx provisioning | E9 code shipped in #763. Host qualification and later #759 subprocess/tempfile case remain E19; no second scratch allocator |
| B28 handoff currency | This authorized documentation delivery corrects current entry points; future corrections retain their normal trigger |
| #722 cx/API disposition | Closed: cx readonly scratch denial and ga/oa/ca local-tool transport limitation accepted. Old cc probe scratch execution does not authorize readonly code execution |
| #723 ag plan wording | Closed via #725. Preserve the documented unavailable scratch statement |
| cc telemetry `output_incomplete` | Writer reuse has already occurred (#784). Inspect retained redacted current-version output to determine whether the specific failure recurs. No qualifying `output_incomplete` trace was established by this audit: retain that evidence gap, make no speculative parser change and do not infer authorization for a live probe. |
| #488 TUI trigger | Activated: #764 foundations shipped and design 08 owns remaining A–H work; no longer an unfunded generic TUI proposal |
| #686 four 3P cells / ag 3P PONG | Still conditional on actual readmission and the applicable live grant. Tool qualification and availability PONG remain different evidence; 10 Dec 09:23 KST was a recorded reset, not a promised future observation |

No conditional entry authorizes provider calls, user-host changes or unrelated repository work in this design session. The frozen-library reopening rule and October known-defect gates remain in [STATUS](../../STATUS.md); follow-up queue activation is the narrow named-consumer exception, not unfreezing all M2/M3 features.
