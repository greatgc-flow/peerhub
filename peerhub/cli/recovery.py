"""Guidance and recovery registry for PeerHub CLI outcomes (S2-A).

Maps non-success outcome codes to structured guidance and recovery advice:
- meaning: plain English explanation of what happened
- why: why the outcome occurred
- recover: list of recovery actions with argv arrays and purpose/prereqs
  (shell-rendered for human output; never interpolated with provider text)
- avoid: explicit advice on what NOT to do, beginning with "Do not "
- docs: documentation reference pointer
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub._reply_completeness import (
    REPLY_ISSUE_MESSAGES, REPLY_TEXT_NOT_FOUND, REPLY_TEXT_UNAVAILABLE, REPLY_TEXT_WITHHELD,
)


@dataclass(frozen=True)
class GuidanceEntry:
    code: str
    meaning: str
    why: str
    recover: list[dict[str, Any]]
    avoid: str
    docs: str
    exits: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    scope_to_db: bool = True

    @property
    def exit_code(self) -> int | None:
        """Scalar exit code if entry has exactly one exit code; None if context-dependent."""
        distinct_codes = {int(e["code"]) for e in self.exits}
        return next(iter(distinct_codes)) if len(distinct_codes) == 1 else None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "code": self.code,
            "meaning": self.meaning,
            "why": self.why,
            "recover": self.recover,
            "avoid": self.avoid,
            "docs": self.docs,
            "exits": self.exits,
        }
        if self.exit_code is not None:
            data["exit_code"] = self.exit_code
        return data


@dataclass(frozen=True)
class ResultStatusEntry:
    status: str
    exit_code: int
    guidance_code: str
    meaning: str
    safe_action: str
    processed_status_cases: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "status": self.status,
            "exit_code": self.exit_code,
            "guidance_code": self.guidance_code,
            "meaning": self.meaning,
            "safe_action": self.safe_action,
        }
        if self.processed_status_cases:
            data["processed_status_cases"] = self.processed_status_cases
        return data


# What a caller puts in a brief to get a list `peerhub download` can read; docs/permissions.md has the same text.
DOWNLOAD_REQUEST = (
    "End with one block that starts with the line ```peerhub-download and holds only a JSON list of "
    '{"url": "https://...", "name": "short-name.pdf"} (ASCII letters, digits, Hangul, space and ._()&,\'- only in '
    "names): direct links to files, at most 20. Do not download them yourself.")

RESULT_STATUS_REGISTRY: dict[str, ResultStatusEntry] = {
    "workspace_changed": ResultStatusEntry(
        status="workspace_changed",
        exit_code=1,
        guidance_code="ask_reply_withheld",
        meaning="The workspace changed during a read-only ask and PeerHub withheld the reply.",
        safe_action="Check the changed paths and keep logs and reply files outside the workspace and added roots.",
    ),
    "workspace_check_unavailable": ResultStatusEntry(
        status="workspace_check_unavailable",
        exit_code=1,
        guidance_code="ask_reply_withheld",
        meaning="PeerHub could not verify the workspace after a read-only ask and withheld the reply.",
        safe_action="Review the workspace check and keep logs and reply files outside the workspace and added roots.",
    ),
    "ag_sandbox_bypass": ResultStatusEntry(
        status="ag_sandbox_bypass",
        exit_code=1,
        guidance_code="ag_sandbox_bypass",
        meaning="A read-only ag ask ran a command outside agy's sandbox (BypassSandbox); the reply is withheld.",
        safe_action="Inspect what the commands in ag_sandbox_bypass could have touched outside the workspace, use workspace_changes for the workspace, then rerun in a new stream.",
    ),
    "ag_subagent_unverified": ResultStatusEntry(
        status="ag_subagent_unverified",
        exit_code=1,
        guidance_code="ag_subagent_unverified",
        meaning="A read-only ag ask under --sandbox is in a conversation that ran a subagent (in this ask or an earlier one) whose commands PeerHub cannot check for a sandbox bypass; the reply is withheld.",
        safe_action="Use workspace_changes for the workspace, treat effects outside it as unknown, then rerun in a new stream with a prompt that does not delegate.",
    ),
    "abandoned": ResultStatusEntry("abandoned", 1, "abandoned", "An operator closed a STARTED ask with a recorded cause.",
                                   "Review the closure and workspace evidence before continuing."),
    "cancelled": ResultStatusEntry("cancelled", 1, "abandoned (operator closure)", "The queued prompt was cancelled before invocation.",
                                   "Review the queue decision recorded against the abandoned ask."),
    "blocked_uncertain": ResultStatusEntry(
        status="blocked_uncertain",
        exit_code=1,
        guidance_code="ask_blocked_uncertain",
        meaning="New request on this stream is blocked because an earlier record on the stream ended in an uncertain state.",
        safe_action="Run `peerhub diag health --stream STREAM_ID` for the scoped preview of a stranded STARTED ask.",
    ),
    "delivered": ResultStatusEntry(
        status="delivered",
        exit_code=0,
        guidance_code="(none)",
        meaning="Request executed successfully and terminal response was committed to the stream.",
        safe_action="None required. Continue subsequent turns on the same stream to reuse the active session.",
    ),
    "denied_empty": ResultStatusEntry(
        status="denied_empty",
        exit_code=1,
        guidance_code="ask_denied_empty",
        meaning="Turn ended (certainty TERMINAL) with an empty response after the provider denied tool action(s); not a usable answer and task effects are unverified.",
        safe_action="Treat the reply as unusable. For ag, check denied_actions and ag_command_denial for the tool and any available command details (causes: `peerhub explain ag-recipe`). Do not resume the stream: start a new stream with the needed content inlined via --query-file, and verify the workspace.",
    ),
    "denied_partial": ResultStatusEntry(
        status="denied_partial",
        exit_code=1,
        guidance_code="ask_denied_empty",
        meaning="The ag ask ended with a tool denial and no reply.",
        safe_action="Check denied_actions, ag_command_denial and workspace_changes before retrying in a new stream.",
    ),
    "failed_not_started": ResultStatusEntry(
        status="failed_not_started",
        exit_code=1,
        guidance_code="ask_read_only_refused / ask_prompt_too_large / ask_launch_failed / ask_delivery_failed",
        meaning="Provider execution failed before starting (prompt limit, missing executable, OS spawn rejection or pre-spawn policy check).",
        safe_action="For ask_read_only_refused, review a copy of the needed files outside any Git repository. For ask_prompt_too_large, split the prompt under the limit, or for an ag argv limit (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) use cc/cx on a separate stream, with a new request-id. For launch and delivery failures, inspect peer adapter availability and PATH configuration via `peerhub diag health`. A later ask on the stream closes a prompt that never started; follow what that error says: a queued follow-up batch or a detached run's prompt is not sent again as a new ask.",
    ),
    "not_executed": ResultStatusEntry(
        status="not_executed",
        exit_code=1,
        guidance_code="ask_refusal",
        meaning="Provider explicitly refused execution before performing tool calls (e.g. quota exhausted, auth failure, invalid model).",
        safe_action="Inspect quota pools and reset times via `peerhub diag quota` or verify profile configuration via `peerhub profile list`.",
    ),
    "pending_earlier_record": ResultStatusEntry(
        status="pending_earlier_record",
        exit_code=1,
        guidance_code="context-dependent",
        meaning="Cycle processed an earlier record on the stream rather than this prompt. Meaning and guidance depend on processed_status (earlier may have delivered, refused, failed, or ended uncertain).",
        safe_action="Inspect processed_status: if earlier delivered, retry this queued prompt with the same request-id, prompt, binding and selector; check quota/health if refused/failed; if uncertain, follow the exits the error names or abandon the stream. A queued prompt is kept only until another ask arrives on the stream.",
        processed_status_cases=[
            {
                "processed_status": "delivered / recovered_terminal",
                "guidance_code": "(none)",
                "meaning": "Earlier record delivered successfully; prompt was queued behind it and remains unexecuted in this cycle.",
                "safe_action": "Retry peerhub ask on the same stream with the same request-id, prompt, binding and selector before sending another ask there (that ask would close this unstarted prompt); compatible retained sessions can be reused.",
            },
            {
                "processed_status": "truncated / incomplete",
                "guidance_code": "(none)",
                "meaning": "Earlier record was settled without a complete reply; this prompt did not run.",
                "safe_action": "The earlier turn is settled without a complete reply. Send the same request ID again before any other ask on this stream.",
            },
            {
                "processed_status": "paused / cancelled / would_run_earlier",
                "guidance_code": "(none) / ask_blocked_uncertain",
                "meaning": "The stream is paused, the earlier record was cancelled, or (dry run only) the ask would settle or run a record without an ask key first.",
                "safe_action": "Follow the error message; resume a paused stream, then send the same request ID again before any other ask on this stream. A pause behind a turn that may have run keeps ask_blocked_uncertain; inspect the workspace before resuming.",
            },
            {
                "processed_status": "not_executed",
                "guidance_code": "ask_refusal",
                "meaning": "Earlier record was refused by the provider (quota, auth, invalid model).",
                "safe_action": "Inspect quota via peerhub diag quota or verify profile configuration.",
            },
            {
                "processed_status": "failed_not_started",
                "guidance_code": "ask_read_only_refused / ask_prompt_too_large / ask_launch_failed / ask_delivery_failed",
                "meaning": "Earlier record failed before execution started (prompt limit, missing executable or pre-spawn policy check).",
                "safe_action": "For ask_read_only_refused, review a copy of the needed files outside any Git repository. For ask_prompt_too_large, split the prompt under the limit, or for an ag argv limit (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) use cc/cx on a separate stream, with a new request-id. For launch and delivery failures, inspect provider binary and PATH configuration via peerhub diag health.",
            },
            {
                "processed_status": "workspace_changed / workspace_check_unavailable",
                "guidance_code": "ask_reply_withheld",
                "meaning": "The provider ran for the earlier record. PeerHub withheld its reply after the workspace check.",
                "safe_action": "Check the changed paths and keep logs and reply files outside the workspace and added roots before asking again.",
            },
            {
                "processed_status": "uncertain / blocked_uncertain",
                "guidance_code": "ask_blocked_uncertain",
                "meaning": "Earlier record ended in an uncertain state, blocking further progress on this stream; a new request's prompt is normally not stored (prompt_stored: false). Behind a retry of an uncertain ask that failed or has not started, the error says the prompt is queued.",
                "safe_action": "Follow the exits the error names (a retry of that request ID, or a new stream; a control.cancel does not release it); otherwise inspect the earlier ask via peerhub diag health --stream STREAM_ID and review its recovery action.",
            },
        ],
    ),
    "recovered_terminal": ResultStatusEntry(
        status="recovered_terminal",
        exit_code=0,
        guidance_code="(none)",
        meaning="Prior idempotent execution or replayed terminal response recovered.",
        safe_action="None required. Prior committed result recovered.",
    ),
    "session_unavailable": ResultStatusEntry(
        status="session_unavailable",
        exit_code=2,
        guidance_code="ask_selector_error",
        meaning="Session selector or handle validation failed before invocation could begin.",
        safe_action="List valid sessions via `peerhub session list` or pass `--fresh` to allocate a fresh session, with a new request-id: a later ask on the stream closes this unstarted prompt. Only the unchanged request can reuse the request-id, before another ask arrives.",
    ),
    "truncated": ResultStatusEntry(
        status="truncated",
        exit_code=1,
        guidance_code="truncated",
        meaning="An API peer (ca, oa, ga) reply was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered, and the partial text is in partial_response.",
        safe_action="Ask again on a new stream with a narrower question or a request for a shorter answer; a ca, oa or ga stream takes one ask only.",
    ),
    "incomplete": ResultStatusEntry(
        status="incomplete",
        exit_code=1,
        guidance_code="incomplete",
        meaning="An API peer (ca, oa, ga) reply ended for a reason other than the token limit (for example a refusal), a provider usage limit ended an ag turn after tool steps (refusal_reason names the limit), or Codex repeatedly failed to start sandboxed commands during a verified read-only ask; the ask is not delivered, and any text is in partial_response.",
        safe_action="Read the reason in the error message; for cx_sandbox_start_failed follow its advice, the stream stays usable; otherwise rephrase, or use another profile or peer, on a new stream. Do not count the partial text as a reply.",
    ),
    "uncertain": ResultStatusEntry(
        status="uncertain",
        exit_code=1,
        guidance_code="ask_uncertain",
        meaning="Request started execution but ended without terminal certainty (timeout or abort).",
        safe_action="Inspect stream health via `peerhub diag health --stream STREAM_ID`. Do not retry or pass `--fresh` on this stream; abandon stream.",
    ),
}




UNKNOWN_ID_CALLER_NOTE = "An ask from another caller or an earlier session is one possible reason."


REGISTRY: dict[str, GuidanceEntry] = {
    "abandoned": GuidanceEntry(
        code="abandoned", meaning="An operator closed the stranded ask and recorded the queue decision.",
        why="Execution started and its effects can be incomplete. The closure preserves that certainty and its cause.",
        recover=[{"argv": ["peerhub", "monitor", "abandon", "--stream", "STREAM_ID", "--ask", "RECORD_ID"],
                  "purpose": "Read the workspace evidence, queued prompts and any recorded closure",
                  "prereqs": "Use the prompt record ID from stream health. After inspection, apply with "
                             "--apply --cause TEXT and either --queue keep or --queue cancel."}],
        avoid="Do not apply before inspecting the evidence. Do not use closure as permission to retry the abandoned delivery.",
        docs="docs/remote-ask.md", exits=[{"code": 1, "context": "Reading an operator-closed ask."}]),
    "account_invalid": GuidanceEntry(
        code="account_invalid",
        meaning="Account binding or launch validation failed before provider execution.",
        why="The peer identity, immutable registry entry or protected root boundary is invalid.",
        recover=[{"argv": ["peerhub", "account", "show", "--peer", "PEER_ID", "--show-root"],
                  "purpose": "Inspect the binding and correct the reported validation problem",
                  "prereqs": "Use the intended peer and selected store."}],
        avoid="Do not overwrite or reuse a binding for another login; bind a new peer and root.",
        docs="docs/accounts.md",
        exits=[{"code": 1, "context": "Account registration or launch validation failed."}],
    ),
    "host_check": GuidanceEntry(
        code="host_check",
        meaning="A host check (`peerhub ask cx --writable --host-check ID`, Windows) was refused before the ask, or "
                "after the cx turn it was skipped, refused, failed or uncertain (ask JSON host_check). Refusals: "
                "unsupported_platform, not_cx, not_writable, expect_paths_required, single_ask_only, allowlist_missing, "
                "allowlist_invalid, allowlist_unsafe, not_approved, allowlist_changed, unknown_check, repo_mismatch, "
                "program_unsafe, program_in_writable_root, git_dir_writable, add_dir_contains_workspace, slot_invalid, "
                "base_unverified, host_check_running, lock_unavailable. "
                "Skips: peer_not_delivered, peer_tree_not_exited, host_check_busy, cx_ask_live, lock_unavailable, tree_unverified, "
                "tree_link, exec_config_changed, tree_changed_outside_expected, untracked_outside_expected, "
                "scratch_unsafe, spawn_failed, deadline, replay.",
        why="A host check runs peer-written code outside the Codex sandbox, so it runs only an entry the owner wrote "
            "and approved, at Low integrity in a contained job, on a tree that differs from the launch HEAD only "
            "inside --expect-paths, while no other writable cx ask is live. A delivered reply keeps exit 0; read "
            "host_check.status (pass, fail, skipped, refused, uncertain) before using the result.",
        recover=[{"argv": ["peerhub", "host-check", "verify", "ID", "-w", "WORKSPACE", "--host-check-arg", "NAME=VALUE"],
                  "purpose": "Run every static check of the entry for the workspace without running it",
                  "prereqs": "The owner's host-checks.toml in the user config folder."},
                 {"argv": ["peerhub", "host-check", "approve"],
                  "purpose": "Owner only: approve the allowlist and program digests after reviewing an edit",
                  "prereqs": "Review the file first; allowlist_changed follows every edit until it is approved."}],
        avoid="Do not copy slot values from a peer reply, widen --expect-paths to pass the tree gate, or move an "
              "interpreter into the workspace. A skipped or uncertain check is not a pass.",
        docs="docs/adapters/cx.md",
        exits=[{"code": 2, "context": "The ask was refused before the prompt was stored."},
               {"code": 0, "context": "The reply was delivered; host_check carries the check outcome."}]),
    "exclusive_root_refused": GuidanceEntry(
        code="exclusive_root_refused",
        meaning="An ask with --exclusive-writable-root DIR could not promise that the peer writes only in DIR. Reasons: "
                "unsupported_peer (only Windows cx), not_writable, workspace_differs, add_dir, keep_rules "
                "(PEERHUB_CX_KEEP_RULES=1), checks_unavailable (--expect-paths, --host-check), path (not a folder on a "
                "local drive with access control lists, a drive root, holds the temp folder, or has a link), git (DIR "
                "is a checkout or inside one), protected_path (the store, config, peer home, PeerHub or peer program), "
                "local_settings (DIR/.peerhub or DIR/.codex), system_config (ProgramData/OpenAI/Codex), hard_link, "
                "scan, and at delivery proof_failed. A clone made with git clone --local can share object files "
                "through hard links. For a clone inside DIR, use git clone --shared SOURCE DIR/REPO. The clone "
                "reads objects from SOURCE, which must stay readable and keep the objects the clone uses.",
        why="Stated limits of a turn that is accepted: a folder that grants Everyone write access, and likely a volume "
            "without ACLs, stay writable; the peer writes its own state in its home; there is no workspace_changes "
            "report; your config.toml does not apply (only the login), so choose -p, --model or --effort and no custom "
            "provider, and instructions in the peer home are expected to load still (not measured); a command can open "
            "a TCP connection; two asks on one DIR can change each other's "
            "files.",
        recover=[{"argv": ["peerhub", "ask", "cx", "--writable", "--exclusive-writable-root", "DIR", "--dry-run",
                           "--stream", "NEW_STREAM_ID", "--query-file", "BRIEF.md"],
                  "purpose": "Fix what the message names, then run every static check without starting anything",
                  "prereqs": "DIR is an existing folder outside Git checkouts, not an owner-only one. A new stream keeps "
                             "earlier work on the default stream out of the preview."},
                 {"argv": ["peerhub", "ask", "cx", "--capabilities", "--json"],
                  "purpose": "Read whether a peer has the option on this platform",
                  "prereqs": "Use the intended peer and selected store."}],
        avoid="Do not drop the option to get past a refusal when the caller relies on the single writable folder.",
        docs="docs/adapters/cx.md",
        exits=[{"code": 2, "context": "The ask was refused before the prompt was stored."},
               {"code": 1, "context": "A refusal found at delivery ended the ask failed_not_started with its reason."}]),
    "read_dir_refused": GuidanceEntry(
        code="read_dir_refused",
        meaning="An ask with --read-dir DIR was refused before a peer started. Reasons: unsupported_peer (only cc, on "
                "Windows), not_writable (a read-only ask uses --add-dir), path (not an existing, readable folder in "
                "the plain form below), overlap (DIR contains or lies in the workspace, an --add-dir folder, or a "
                "temp, store or settings folder), version (a Claude Code version below 2.1.357, including "
                "prereleases of 2.1.357, or an unknown version; found at delivery only).",
        why="An accepted ask gives Claude Code two rules for DIR: Read, Grep and Glob are allowed, and Edit, Write "
            "and NotebookEdit are refused. Use DIR's full path. The file-tool guarantee excludes 8.3 aliases. Other "
            "user or managed rules can block the reads, and managed rules can switch both off. It is not a sandbox: "
            "scripts and tests can still read and change DIR, and PeerHub does not report that.",
        recover=[{"argv": ["peerhub", "ask", "cc", "--writable", "--read-dir", "DIR", "--dry-run", "--query-file",
                           "BRIEF.md"],
                  "purpose": "Fix what the message names, then check the options without starting anything; the "
                             "Claude Code version is checked at delivery",
                  "prereqs": "Claude Code 2.1.357 or later. DIR is a full local path without links, at most 247 "
                             "UTF-16 code units, with ASCII letters and digits, precomposed Hangul syllables, spaces "
                             "and . _ - ( ) & , ' only (NFC), not below a case-sensitive folder."},
                 {"argv": ["peerhub", "ask", "cc", "--add-dir", "DIR", "--query-file", "BRIEF.md"],
                  "purpose": "Read the folder in a read-only ask, where --add-dir gives no edits",
                  "prereqs": "A read-only ask."}],
        avoid="Do not switch to --add-dir under --writable to get past a refusal: it also opens DIR to edits.",
        docs="docs/adapters/cc.md",
        exits=[{"code": 2, "context": "The ask was refused before the prompt was stored."},
               {"code": 1, "context": "A refusal found at delivery ended the ask failed_not_started with its reason."}]),
    "probe_unavailable": GuidanceEntry(
        code="probe_unavailable",
        meaning="PeerHub could not load its launch probe extension. No provider CLI was started.",
        why="The extensions may be disabled, or the PeerHub installation may be incomplete.",
        recover=[{"argv": ["peerhub", "probe", "--live", "--only", "ag.read_only_tools"],
                  "purpose": "Retry the read-only ag check. For a different check, use its name from peerhub probe --help.",
                  "prereqs": "Restore a PeerHub installation with extensions enabled. The check can use provider quota."}],
        avoid="Do not treat a prior saved result as evidence that the requested check would pass now.",
        docs="docs/commands.md#launch-option-checks",
        scope_to_db=False,
        exits=[{"code": 5, "context": "The extension could not load, so there is no saved result from this run."}]),
    "download_refused": GuidanceEntry(
        code="download_refused",
        meaning="peerhub download refused before it contacted a server, or a file in its result failed. Refusals: "
                "unsupported_platform (saving works on Windows only), roots (download-roots.toml in the PeerHub "
                "config folder is missing, unsafe or invalid. The owner writes version = 1 and roots = ['D:\\Refs'] in "
                "it. When other accounts can change it or a folder above it, the message lists up to three paths and "
                "three accounts per path, with separate counts for any omitted accounts and paths. Remove that right, "
                "or set PEERHUB_CONFIG_HOME to a folder that no other account can change), folder "
                "(DIR exists, is not a plain local path, is not below a listed root, or is in a Git checkout, the store "
                "or the config folder), request (the reply has no list in the right form), host (the list needs a host "
                "that --host does not name). Reasons of a file: address (no public address), connect, tls, status (the "
                "HTTP status is not 200), redirect (to a host that --host does not name, or more than 5), too_large "
                "(100 MiB per file, 500 MiB together, counting body bytes after transfer decoding), timeout "
                "(5 minutes per file, 15 together, 30 s without data), incomplete, encoding, html (an HTML signature "
                "in the first 1 KiB of a file whose name does not end in .html), write.",
        why="A model that read the web wrote the list. PeerHub saves only from hosts the caller named, into a new folder "
            "below a root the owner listed.",
        recover=[{"argv": ["peerhub", "download", "ID"],
                  "purpose": "Read the full URLs, including any signed queries",
                  "prereqs": "The ask's prompt or reply ID, in the original store and as the original caller."},
                 {"argv": ["peerhub", "download", "ID", "--to", "NEW_DIR", "--host", "HOST"],
                  "purpose": "Try again, with a redirect's host if you trust it",
                  "prereqs": "NEW_DIR is a full path that does not exist yet, below a folder the owner listed."},
                 {"argv": ["peerhub", "ask", "PEER_ID", "--web", "--query-file", "BRIEF.md"],
                  "purpose": "Get a list in the right form",
                  "prereqs": f"The brief contains this text: {DOWNLOAD_REQUEST}"}],
        avoid="Do not name a host only because the list has it, and do not run a saved file.",
        docs="docs/permissions.md",
        exits=[{"code": 2, "context": "No server was contacted and nothing was saved."},
               {"code": 1, "context": "A file or the receipt could not be saved; the result names each reason."}]),
    "invalid_manifest": GuidanceEntry(
        code="invalid_manifest",
        meaning="Batch validation failed before any worker was launched.",
        why="The manifest, peer resolution, workspace boundaries or batch options are invalid.",
        recover=[{"argv": ["peerhub", "batch", "run", "tasks.json", "--batch-id", "BATCH_ID",
                           "--max-parallel", "1", "--dry-run"],
                  "purpose": "Correct the reported validation error and validate the manifest",
                  "prereqs": "Use the intended manifest and batch identifier."}],
        avoid="Do not change the batch identifier to bypass an uncertain earlier execution.",
        docs="docs/batch.md",
        exits=[{"code": 1, "context": "Batch manifest or option validation failed."}],
    ),
    "ask_uncertain": GuidanceEntry(
        code="ask_uncertain",
        meaning="Request started execution on the peer adapter but ended without terminal certainty (e.g. timeout or abort).",
        why="The provider or process exceeded timeout or was interrupted before producing terminal truth. Execution state remains uncertain.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health", "--stream", "STREAM_ID"],
                "purpose": "Inspect stream health and check for uncommitted or partial activity",
                "prereqs": "Provide the affected stream identifier.",
            },
            {
                "argv": ["peerhub", "diag", "health"],
                "purpose": "Check overall store and peer health",
                "prereqs": "None.",
            },
        ],
        avoid="Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. Continuing work on this stream is blocked to prevent split-brain execution; start a new stream for subsequent work. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds (long reviews: 1800 or more).",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 1, "context": "Execution timed out or aborted without terminal certainty (uncertain result status)."}
        ],
    ),
    "ask_blocked_uncertain": GuidanceEntry(
        code="ask_blocked_uncertain",
        meaning="New request on this stream is blocked because an earlier record on the stream ended in an uncertain state.",
        why="Stream ordering requires resolving or abandoning uncertain prior work before appending new turns on the stream. Inspect stream health and uncommitted evidence before deciding whether to retry or start a new stream.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health", "--stream", "STREAM_ID"],
                "purpose": "Inspect the blocked stream and review uncommitted evidence",
                "prereqs": "Provide the affected stream identifier.",
            },
            {"argv": ["peerhub", "monitor", "abandon", "--stream", "STREAM_ID", "--ask", "RECORD_ID"],
             "purpose": "Preview the stranded STARTED ask and queued prompts",
             "prereqs": "Use the record ID from stream health. Applying requires --apply, --cause TEXT and --queue keep or cancel."},
        ],
        avoid="Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. "
              "For the stranded STARTED ask, review the closure preview before deciding how to continue. "
              "If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds for new work (long reviews: 1800 or more).",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 1, "context": "Stream has an earlier record in an uncertain state, blocking subsequent turns (blocked_uncertain result status)."}
        ],
    ),
    "ask_claim_held": GuidanceEntry(
        code="ask_claim_held",
        meaning="A concurrent ask operation or active lease currently holds the delivery claim for this peer and stream.",
        why="Only one caller can execute an ask turn per peer and stream at a time to prevent concurrent dispatch races. Wait for the active turn to finish, or use a distinct --stream for genuinely separate parallel work. If your earlier ask looked cut off, check diag running and diag health --stream ID --peer PEER in the same store. An identical command with the same --request-id replays a settled reply. If execution is unresolved, follow peerhub explain writes-and-uncertain. See peerhub explain caller-timeout-claim-held.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health", "--stream", "STREAM_ID"],
                "purpose": "Inspect store connectivity and stream activity (note: diag health checks store and stream records, not active in-memory leases or claims)",
                "prereqs": "Wait for the active turn or lease timeout to expire.",
            },
        ],
        avoid="Do not delete claim tables or database files, do not force --fresh, and do not bypass claim contention with duplicate request IDs.",
        docs="docs/design/a2a-inbound-server.md",
        exits=[
            {"code": 1, "context": "Concurrent ask operation or active lease currently holds the delivery claim (ClaimHeldError)."}
        ],
    ),
    "ask_selector_error": GuidanceEntry(
        code="ask_selector_error",
        meaning="Session selector or handle validation failed before invocation could begin.",
        why="The specified session handle is invalid, tombstoned, incompatible with the runtime binding, or flags like --fresh and --session conflict.",
        recover=[
            {
                "argv": ["peerhub", "session", "list"],
                "purpose": "List available valid sessions and check session handles",
                "prereqs": "None.",
            },
        ],
        avoid="Do not invent session handles, do not combine --fresh with --session, and do not retry without correcting the session selector.",
        docs="docs/implementation/RETAINED_SESSIONS.md",
        exits=[
            {"code": 1, "context": "Session lost error (SessionLostError) when retained session continuity is broken."},
            {"code": 2, "context": "Selector syntax error, unsupported selector, conflicting flags, or session handle not found (session_unavailable status or invalid_arguments)."},
        ],
    ),
    "quota_blocked": GuidanceEntry(
        code="quota_blocked",
        meaning="The provider refused this profile's quota pool and its reset has not passed, so the ask was refused before any provider call.",
        why="A provider quota refusal (`Individual quota reached (Resets in 50m)`) is recorded as a zero-remaining reading of the pool until its reset; every ask sent there before the reset would be refused again. Nothing was stored or started.",
        recover=[
            {
                "argv": ["peerhub", "diag", "--plan"],
                "purpose": "Pick a profile on a pool that is not blocked, or read when this one resets",
                "prereqs": "None.",
            },
            {
                "argv": ["peerhub", "observation", "refresh", "--peers", "PEER"],
                "purpose": "Read the pool again; a newer probe reading replaces the refusal",
                "prereqs": "The provider's quota probe works for the peer.",
            },
        ],
        avoid="Do not retry the same profile before the reset; it spends nothing but delays the work.",
        docs="docs/commands.md#ask",
        exits=[
            {"code": 2, "context": "A profile whose quota pool the provider refused, before its reset (quota_blocked), refused before any provider call."},
        ],
    ),
    "quota_exhausted": GuidanceEntry(
        code="quota_exhausted",
        meaning="The provider reported that the ask's quota or credits were exhausted.",
        why="The account reached a usage or spending limit. The provider's message may identify the limit or its reset time.",
        recover=[{
            "argv": ["peerhub", "diag", "quota"],
            "purpose": "Check recorded quota and resets. For API peers, check credits and spending limits in the provider account.",
            "prereqs": "Read the provider's message from the failed ask. Wait for quota or credits before retrying against the same limit.",
        }],
        avoid="Do not resubmit against the same limit while quota or credits are exhausted.",
        docs="docs/api-credits.md",
        exits=[{"code": 1, "context": "Ask refused or left incomplete with a provider quota exhaustion reason."}],
    ),
    "stream_heavy": GuidanceEntry(
        code="stream_heavy",
        meaning="The ask would resume a session at or above its resumed-turn budget, so it was refused before any provider call.",
        why="Every resume replays the session's history; past the budget ([stream_budget] resumed_turns, default 12) a fresh session with a short handoff costs less. Nothing was stored or started.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health", "--stream", "STREAM"],
                "purpose": "Read the session's verdict, resumed turns and drift",
                "prereqs": "None.",
            },
            {
                "argv": ["peerhub", "ask", "PEER", "--fresh", "--stream", "NEW_STREAM", "--query-file", "HANDOFF.md"],
                "purpose": "Start fresh with a handoff: goal, state, done, open, next (at most 2 KB)",
                "prereqs": "A handoff file.",
            },
        ],
        avoid="Do not pass --allow-heavy by habit; it is for a short final follow-up on the same diff, and it is recorded.",
        docs="docs/commands.md#ask",
        exits=[
            {"code": 2, "context": "A resume of a session at or above its resumed-turn budget (stream_heavy), refused before any provider call."},
        ],
    ),
    "ask_refusal": GuidanceEntry(
        code="ask_refusal",
        meaning="The provider explicitly refused execution before performing any tool calls (task outcome NOT_EXECUTED).",
        why="The provider reported quota exhaustion, invalid model selection, authentication failure, or another refusal before start.",
        recover=[
            {
                "argv": ["peerhub", "diag", "quota"],
                "purpose": "Inspect provider quota pools and reset times",
                "prereqs": "None.",
            },
            {
                "argv": ["peerhub", "profile", "list"],
                "purpose": "Review available model profiles and configured bindings",
                "prereqs": "None.",
            },
        ],
        avoid="Do not blindly retry the prompt with a new request ID without resolving the quota, auth, or model configuration issue.",
        docs="docs/adapters/README.md",
        exits=[
            {"code": 1, "context": "Provider refused execution before starting (quota exhaustion, invalid model, auth failure; not_executed status)."}
        ],
    ),
    "ask_prompt_too_large": GuidanceEntry(
        code="ask_prompt_too_large",
        meaning="The prompt exceeds the provider inline byte limit; no provider process started.",
        why="Every provider has a 1,000,000-byte inline maximum and receives the prompt on stdin. Only ag on the argv transport (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) has a lower limit: 28,000 bytes on Windows, 120,000 bytes on POSIX. The byte count includes injected catch-up history.",
        recover=[{
            "argv": ["peerhub", "ask", "PEER_ID", "--query-file", "CONTENT_FILE", "--stream", "NEW_STREAM_ID", "--request-id", "NEW_REQUEST_ID"],
            "purpose": "split the prompt into parts under the limit (one ask each); for an ag argv limit (old agy or PEERHUB_AG_TRANSPORT=argv), send it to a stdin peer permitted by this workspace instead (1,000,000-byte maximum) on a separate stream, since a stream belongs to one peer; if the prompt itself is under the limit, catch-up history pushed it over, so start a new --stream; a changed prompt needs a new request-id",
            "prereqs": "Use the byte count and limit in the error detail; switching providers does not help above the shared 1,000,000-byte maximum.",
        }],
        avoid="Do not retry an unchanged over-limit prompt or reuse its request-id for a changed prompt.",
        docs="docs/adapters/ag.md",
        exits=[{"code": 1, "context": "Prompt exceeds the provider inline limit before spawn (PrespawnError or failed_not_started status)."}],
    ),
    "ask_launch_failed": GuidanceEntry(
        code="ask_launch_failed",
        meaning="Provider CLI executable could not be found or failed to spawn before execution started.",
        why="The configured provider binary (codex, claude, or agy) is missing from PATH or the OS rejected process creation before any turn started.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health"],
                "purpose": "Inspect peer adapter availability and PATH configuration",
                "prereqs": "Ensure the provider CLI is installed and on PATH.",
            },
        ],
        avoid="Do not loop retries or pass --fresh until the provider CLI executable is installed and reachable on PATH.",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 1, "context": "Provider CLI binary missing from PATH or process spawn rejected by OS (failed_not_started status or PrespawnError)."}
        ],
    ),
    "ask_stream_peer_mismatch": GuidanceEntry(
        code="ask_stream_peer_mismatch",
        meaning="The target stream is already bound to a different ask target peer.",
        why="Each ask stream maintains ordered single-peer session continuity and cannot be retargeted to another peer mid-stream.",
        recover=[
            {
                "argv": ["peerhub", "stream", "list"],
                "purpose": "Inspect existing streams and select or create a stream for this peer",
                "prereqs": "Use a distinct --stream per target peer.",
            },
        ],
        avoid="Do not mix multiple target peers on the same ask stream or force --fresh to override stream peer binding.",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 2, "context": "Target stream is already bound to a different peer (StreamPeerMismatchError)."}
        ],
    ),
    "ask_downstream_unavailable": GuidanceEntry(
        code="ask_downstream_unavailable",
        meaning="The requested downstream stream is unavailable for this ask.",
        why="The predecessor lacks a stopped, blocked or tainted invocation, or the child name is occupied or reserved.",
        recover=[{"argv": ["peerhub", "diag", "health", "--stream", "STREAM_ID"],
                  "purpose": "Inspect the predecessor and its suggested downstream stream",
                  "prereqs": "Use the same store and name the predecessor. Wait for an active or unverified "
                             "predecessor to settle before scheduling a continuation."}],
        avoid="Do not schedule a downstream continuation while the predecessor is active or unverified.",
        docs="docs/commands.md#ask",
        exits=[{"code": INVALID_ARGUMENTS_EXIT, "context": "An ask cannot use the requested downstream stream."}],
    ),
    "ask_delivery_failed": GuidanceEntry(
        code="ask_delivery_failed",
        meaning="Adapter invocation failed before execution started or failed critically during delivery.",
        why="The adapter failed pre-spawn validation or encountered a storage/delivery error.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health"],
                "purpose": "Inspect peer adapter status and diagnostic health",
                "prereqs": "None.",
            },
        ],
        avoid="Do not loop blind retries or pass --fresh without verifying adapter flags and availability. After a proven pre-spawn failure, retry the unchanged request with the same request-id before another ask arrives on the stream; any later ask closes a prompt that never started, so a corrected prompt or binding takes a new request-id. Uncertain execution still requires stopping that stream.",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 1, "context": "Adapter invocation failure, rejected pre-spawn execution policy, or general execution error (failed_not_started status or adapter exception)."},
            {"code": 4, "context": "Storage layer failure (StorageReadOnlyError, StorageFullError, StorageCorruptError)."},
        ],
    ),
    "ask_read_only_refused": GuidanceEntry(
        code="ask_read_only_refused",
        meaning="The read-only ask was refused before the provider ran.",
        why="PeerHub could not complete the baseline check for the files the peer could read.",
        recover=[{
            "argv": ["peerhub", "ask", "PEER", "-w", "COPY", "--query-file", "BRIEF.md"],
            "purpose": "Review a copy of the needed files in a folder outside any Git repository",
            "prereqs": "Copy the files needed for the review into COPY.",
        }],
        avoid="Do not include unrelated files in the review copy.",
        docs="docs/permissions.md",
        exits=[{"code": 1, "context": "Read-only baseline refusal before provider execution."}],
        scope_to_db=False,
    ),
    "ask_reply_withheld": GuidanceEntry(
        code="ask_reply_withheld",
        meaning="PeerHub withheld the reply because the read-only workspace changed or could not be verified.",
        why="PeerHub cannot tell whether the peer or another process wrote the changes. The provider ran and used quota.",
        recover=[{
            "argv": ["peerhub", "ask", "PEER", "-w", "COPY", "--query-file", "BRIEF.md"],
            "purpose": "Check the changed paths; keep logs and reply files outside -w and every --add-dir, then ask again",
            "prereqs": "Check the listed paths and stop other processes from writing to the workspace before asking again.",
        }],
        avoid="Do not let other processes write to the workspace during the read-only ask.",
        docs="docs/permissions.md",
        exits=[{"code": 1, "context": "Reply withheld after a read-only workspace check."}],
        scope_to_db=False,
    ),
    "response_output_failed": GuidanceEntry(
        code="response_output_failed",
        meaning="PeerHub could not deliver the requested output.",
        why="The requested output needs a verified reply for the requested record and, for file output, a writable destination.",
        recover=[{
            "argv": ["peerhub", "explain", "reply_incomplete"],
            "purpose": "Check the cause before sending another ask. For cause=reply_incomplete, read the reply proof diagnostics.",
            "prereqs": "For a file-write failure with a verified reply, replay with the same request ID and a writable destination.",
        }],
        avoid="Do not send another ask before identifying why output failed.",
        docs="docs/commands.md",
        exits=[{"code": 1, "context": "Requested reply output failed."}],
        scope_to_db=False,
    ),
    "reply_incomplete": GuidanceEntry(
        code="reply_incomplete",
        meaning="PeerHub could not verify the completeness of the reply and withheld it.",
        why=("The reply_issue codes identify the proof gap. " + " ".join(f"{code}. {message}" for code, message in REPLY_ISSUE_MESSAGES.items())
             + f" The stored text finding is one of these sentences. {REPLY_TEXT_NOT_FOUND} {REPLY_TEXT_WITHHELD} {REPLY_TEXT_UNAVAILABLE}"),
        recover=[
            {
                "argv": ["peerhub", "result", "PROMPT_ID"],
                "purpose": "Inspect with peerhub result PROMPT_ID or replay the original request with --json in the original scope. Neither returns the withheld text.",
                "prereqs": "For non_json_output, fix the stdout wrapper before asking again. For unsupported_event, check the provider CLI version first.",
            },
            {
                "argv": ["peerhub", "monitor", "open", "PROMPT_ID"],
                "purpose": "Use evidence_ref as PROMPT_ID to inspect the retained prompt and recorded unknown names",
                "prereqs": "To ask about prior work, send a report-only prompt as a new turn on the retained stream with its own new request ID.",
            },
        ],
        avoid="Do not use replay to try to retrieve the withheld reply.",
        docs="docs/commands.md",
        exits=[{"code": 1, "context": "Reply proof could not verify the requested reply."}],
    ),
    "cx_sandbox_start_failed": GuidanceEntry(
        code="cx_sandbox_start_failed",
        meaning="Codex repeatedly failed to start sandboxed commands near the end of a Windows ask.",
        why="A verified read-only workspace permits settlement as incomplete with a partial reply. A writable ask holds its stream.",
        recover=[{
            "argv": ["peerhub", "diag", "health", "--stream", "STREAM_ID"],
            "purpose": "Inspect the affected stream and check for a hold. Follow the cause-specific advice in the ask error.",
            "prereqs": "Provide the affected stream identifier.",
        }],
        avoid="Do not treat the partial reply as a delivered answer, retry during a Win32 1909 lockout, "
              "or resubmit writable work before checking the workspace.",
        docs="docs/adapters/cx.md",
        exits=[{"code": 1, "context": "Codex sandbox startup failures recurred after the last launch."}],
    ),
    "ask_schema_version_error": GuidanceEntry(
        code="ask_schema_version_error",
        meaning="The selected store uses an unsupported schema version.",
        why="This PeerHub version cannot read the selected store schema.",
        recover=[{
            "argv": ["peerhub", "--version"],
            "purpose": "Check the installed version and use a PeerHub version compatible with this store",
            "prereqs": "Verify the selected --db path is the intended store.",
        }],
        avoid="Do not edit schema version metadata or downgrade the store to bypass this check.",
        docs="docs/migrations.md",
        exits=[{"code": 6, "context": "Unsupported store schema version (SchemaVersionError)."}],
    ),
    "ask_cas_conflict": GuidanceEntry(
        code="ask_cas_conflict",
        meaning="A compare-and-swap revision check failed.",
        why="The stored revision changed before the guarded update could commit.",
        recover=[{
            "argv": ["peerhub", "diag", "health", "--stream", "STREAM_ID"],
            "purpose": "Inspect current stream state before retrying the original request",
            "prereqs": "Provide the affected stream identifier.",
        }],
        avoid="Do not bypass revision checks or change the request ID to force another execution; resolve uncertain delivery first.",
        docs="docs/remote-ask.md",
        exits=[{"code": 3, "context": "Compare-and-swap revision conflict (CasMismatchError)."}],
    ),
    "ask_denied_empty": GuidanceEntry(
        code="ask_denied_empty",
        meaning="The turn ended with an empty response after the provider denied tool action(s); this is not a usable answer.",
        why=("In headless mode, a tool denial can end the turn with no reply. Task effects are unverified. "
             "For ag, denied_actions reports tool names. When a stream identifies a denied command, "
             "ag_command_denial shows the redacted command (up to 200 characters). "
             "It also says whether the command falls outside the PeerHub grant. "
             "For other causes, check the user's deny rules or `peerhub explain ag-recipe`. "
             "For cc, each entry is `Tool: detail`, or just `Tool` when the detail is absent. "
             "Secrets are redacted before the detail is cut to 120 characters with a truncation marker appended."),
        recover=[
            {
                "argv": ["peerhub", "ask", "PEER_ID", "--query-file", "CONTENT_FILE", "--stream", "NEW_STREAM_ID"],
                "purpose": "Start a new stream and inline the needed content via --query-file (say \"no tools\"); do not resume this stream",
                "prereqs": "Put the content the task needs into the query file; one task per ask; check the workspace for partial effects first.",
            },
        ],
        avoid="Do not resume this stream (a resumed turn may fabricate paths), and do not treat the empty response as a completed answer or assume the denied action ran.",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 1, "context": "Empty response with denied tool action(s) (denied_empty result status)."}
        ],
    ),
    "ag_sandbox_bypass": GuidanceEntry(
        code="ag_sandbox_bypass",
        meaning="agy ran a granted command outside its sandbox (BypassSandbox) during a read-only ask; the reply is withheld.",
        why=("Under --sandbox (ag.sandbox_read_only, ag.sandbox_writable) an agy model can set the run_command argument "
             "BypassSandbox, and agy runs that granted command outside the sandbox without approval, with the caller's "
             "environment and network. PeerHub reads agy's own conversation record after the ask and names each such "
             "command in ag_sandbox_bypass (redacted, up to 200 characters). It detects after the fact and does not block. "
             "A writable ask keeps its reply and reports the same evidence. ag_bypass_check states whether the check "
             "could read agy's record. An unverified check alone never withholds a reply, but a bypass it still found "
             "does, and so does a subagent (ag_subagent_unverified)."),
        recover=[{
            "argv": ["peerhub", "ask", "PEER_ID", "--query-file", "CONTENT_FILE", "--stream", "NEW_STREAM_ID"],
            "purpose": "Rerun the question on a new stream after checking what the named commands could have touched outside the workspace",
            "prereqs": "Inspect ag_sandbox_bypass; for the workspace itself, use workspace_changes from this ask.",
        }],
        avoid="Do not treat the withheld reply as a sandboxed answer, and do not resume this stream.",
        docs="docs/permissions.md#ag-sandbox-bypass-gap",
        exits=[{"code": 1, "context": "Read-only ag reply withheld after a BypassSandbox run (ag_sandbox_bypass result status)."}],
    ),
    "ag_subagent_unverified": GuidanceEntry(
        code="ag_subagent_unverified",
        meaning="agy ran a subagent in a read-only ask's conversation under --sandbox (in this ask or an earlier one); PeerHub cannot check its commands for a sandbox bypass, so the reply is withheld.",
        why=("agy's subagent tools (invoke_subagent, browser_subagent, manage_subagents, run_workflow, send_message, "
             "swarm) run another agent in its own conversation. That agent's run_command calls, a BypassSandbox run included, are "
             "recorded only in its own conversation database, not in the asking conversation or its stream, so the "
             "bypass check would see none of them. A stream step or a conversation record that names another "
             "conversation counts as a subagent whatever the tool is called (linked_conversation). A read-only ask withholds its reply instead of reporting a clean "
             "check; a writable ask keeps its reply with ag_bypass_check unverified and the subagents named. The subagent "
             "still obeys the ask's per-ask settings (measured on agy 1.6.0). An earlier subagent may still run, so "
             "every later read-only turn of a conversation that delegated is withheld too. PeerHub remembers each "
             "ask's delegation signals in its stored result, so a delegation an earlier ask saw only in its stream "
             "counts as well; an earlier ask of the conversation without that record counts as a subagent "
             "(earlier_turns_unknown)."),
        recover=[{
            "argv": ["peerhub", "ask", "PEER_ID", "--query-file", "CONTENT_FILE", "--stream", "NEW_STREAM_ID"],
            "purpose": "Rerun the question on a new stream with a prompt that asks agy to work without subagents",
            "prereqs": "Use workspace_changes from this ask for the workspace; effects outside it are unknown.",
        }],
        avoid="Do not treat the withheld reply as a sandboxed answer, and do not resume this stream.",
        docs="docs/permissions.md#ag-sandbox-bypass-gap",
        exits=[{"code": 1, "context": "Read-only ag reply withheld after a subagent ran under --sandbox (ag_subagent_unverified result status)."}],
    ),
    "ask_idempotency_conflict": GuidanceEntry(
        code="ask_idempotency_conflict",
        meaning="An idempotency key was reused with conflicting request data.",
        why="The stored request identity differs from the request supplied with the same key.",
        recover=[{
            "argv": ["peerhub", "record", "read", "--stream", "STREAM_ID"],
            "purpose": "Inspect the original request and reuse its prompt, binding, and session selector for a retry",
            "prereqs": "Provide the affected stream identifier.",
        }],
        avoid="Do not change request IDs to bypass a conflict or retry uncertain execution blindly.",
        docs="docs/remote-ask.md",
        exits=[{"code": 2, "context": "Conflicting data for an existing idempotency key (IdempotencyConflictError)."}],
    ),
    "ask_unexpected_failure": GuidanceEntry(
        code="ask_unexpected_failure",
        meaning="An unclassified or unexpected error occurred during ask dispatch.",
        why="An unhandled exception or internal error interrupted the ask command.",
        recover=[
            {
                "argv": ["peerhub", "diag", "health"],
                "purpose": "Inspect diagnostic evidence and stream state",
                "prereqs": "None.",
            },
        ],
        avoid="Do not retry destructive actions or invent unverified recovery commands.",
        docs="docs/remote-ask.md",
        exits=[
            {"code": 1, "context": "Unhandled exception or unexpected runtime error during ask dispatch."},
        ],
    ),
    # API peers ca, oa and ga (#378, #381): one API call per ask, no tools, no session.
    "truncated": GuidanceEntry(
        code="truncated",
        meaning="The reply of an API peer (ca, oa, ga) was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered.",
        why="The provider stopped at the output limit (ca stop_reason max_tokens; oa status incomplete with reason max_output_tokens; ga finishReason MAX_TOKENS, where thinking counts against the limit, so the cut text can be empty). The call may have incurred a charge. The cut text is kept in partial_response (--json).",
        recover=[{
            "argv": ["peerhub", "ask", "PEER_ID", "--query-file", "CONTENT_FILE", "--stream", "NEW_STREAM_ID", "--profile", "PROFILE"],
            "purpose": "Ask again on a new stream with a narrower question or a request for a shorter answer, the text inlined",
            "prereqs": "A ca, oa or ga stream takes one ask only; read partial_response first to see where the reply stopped.",
        }],
        avoid="Do not treat the cut text as a complete reply, and do not ask again on the same stream (it is refused: one ask per stream).",
        docs="docs/api-credits.md",
        exits=[{"code": 1, "context": "API peer reply cut at the output token limit (truncated result status)."}],
    ),
    "incomplete": GuidanceEntry(
        code="incomplete",
        meaning="The reply of an API peer (ca, oa, ga) ended for a reason other than the token limit, or a provider usage limit ended an ag turn after tool steps; the ask is not delivered.",
        why="The provider ended the reply without completing it (for example ca stop_reason refusal, an oa status other than completed, or a ga finishReason other than STOP or a blocked prompt). The call may have incurred a charge. The error names the reason, and any text is kept in partial_response (--json). For ag, refusal_reason and reset_time name the limit: its tools may have run, so check workspace_changes, and later asks on that quota pool are refused until the reset (#1226).",
        recover=[{
            "argv": ["peerhub", "ask", "PEER_ID", "--query-file", "CONTENT_FILE", "--stream", "NEW_STREAM_ID", "--profile", "PROFILE"],
            "purpose": "Read the reason, then rephrase or use another profile or peer on a new stream",
            "prereqs": "A ca, oa or ga stream takes one ask only. For a writable ag ask, inspect the workspace before starting a new stream.",
        }],
        avoid="Do not count the partial text as a reply (for example as a vote), and do not ask again on the same stream.",
        docs="docs/api-credits.md",
        exits=[{"code": 1, "context": "API peer reply ended without completing (incomplete result status)."}],
    ),
    "invalid_web_grant": GuidanceEntry(
        code="invalid_web_grant",
        meaning="The requested web grant was refused before launch.",
        why="Web tools are available only for read-only asks to CLI peers that support the grant.",
        recover=[{
            "argv": ["peerhub", "explain", "invalid_web_grant"],
            "purpose": "Omit --web for edits or API asks. For research, use --web without --writable on cx, cc or ag.",
            "prereqs": "None.",
        }],
        avoid="Do not combine --web and --writable in the same ask.",
        docs="docs/permissions.md",
        exits=[{"code": 2, "context": "Ask requested --web with incompatible options or an unsupported peer."}],
    ),
    "read_only_workspace_contains_store": GuidanceEntry(
        code="read_only_workspace_contains_store",
        meaning="A read-only ask was refused because its workspace contains the active PeerHub store.",
        why="The active store changes during an ask, so a read-only workspace baseline comparison can never pass when the store lives inside -w or --add-dir.",
        recover=[
            {
                "argv": ["peerhub", "--db", "OUTSIDE_STORE", "ask", "PEER_ID", "-w", "WORKSPACE", "--query-file", "BRIEF.md"],
                "purpose": "Select a store outside the workspace with global --db / PEERHUB_DB",
                "prereqs": "The resolved workspace roots (-w, default current directory, and --add-dir) must not contain or sit inside the store's paths (database dir/.peerhub, scratch, quota lock) or Git metadata.",
            },
            {
                "argv": ["peerhub", "--db", "ORIGINAL_DB", "ask", "PEER_ID", "-w", "EXPORT_DIR", "--query-file", "BRIEF.md"],
                "purpose": "Or pass a workspace (for example a Git-free export of the files under review) outside the store, keeping --db ORIGINAL_DB (the database the failed ask used)",
                "prereqs": "The resolved workspace roots (-w, default current directory, and --add-dir) and their Git worktree/metadata must not contain or sit inside the store's paths (database dir/.peerhub, scratch, quota lock).",
            },
        ],
        avoid="Do not run a read-only ask with the active store inside its workspace.",
        docs="docs/config-hierarchy.md#store",
        exits=[{"code": INVALID_ARGUMENTS_EXIT, "context": "Read-only ask workspace contains the active PeerHub store."}],
    ),
    "request_rejected": GuidanceEntry(
        code="request_rejected",
        meaning="An ask to an API peer (ca, oa, ga) was refused before anything was stored or sent.",
        why="ca, oa and ga take a model that matches their pattern (from --profile or --model), no --effort and no --writable, and one ask per stream; this request broke one of those rules. The message names the rule.",
        recover=[{
            "argv": ["peerhub", "explain", "PROFILE"],
            "purpose": "Correct the command named in the message: a ca/oa/ga profile or a valid --model, no --effort, no --writable, a new stream for a new ask",
            "prereqs": "PROFILE is ca.standard, ca.effort, ca.deepthink, oa.standard, oa.effort, oa.deepthink, ga.standard or ga.effort.",
        }],
        avoid="Do not retry the same command unchanged; nothing was sent, so no provider work needs recovery.",
        docs="docs/adapters/README.md",
        exits=[{"code": 2, "context": "API peer request refused before anything was stored or sent (RequestRejected)."}],
    ),
    "run_unavailable": GuidanceEntry(
        code="run_unavailable",
        meaning="The detached run command could not load its required extensions.",
        why="The caller or run worker extension failed to import.",
        recover=[{
            "argv": ["peerhub", "--version"],
            "purpose": "Identify the active installation and use one with the caller and run worker extensions.",
            "prereqs": "Use the same shell that reported the error.",
        }],
        avoid="Do not change the run worker switch to try to fix a missing extension.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 5, "context": "A required detached run extension could not be imported."}],
    ),
    "run_disabled": GuidanceEntry(
        code="run_disabled",
        meaning="Detached run commands are disabled in this process.",
        why="PEERHUB_RUN_WORKER is off by default and must equal 1 to enable run commands.",
        recover=[{
            "argv": ["peerhub", "run", "inbox", "--json"],
            "purpose": "Check the inbox after enabling the run worker.",
            "prereqs": "After the operator approves detached runs, set PEERHUB_RUN_WORKER=1 and use the intended caller and store.",
        }],
        avoid="Do not enable detached runs before the operator approves them.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 2, "context": "A run command was invoked with detached runs disabled."}],
    ),
    "run_caller_unidentified": GuidanceEntry(
        code="run_caller_unidentified",
        meaning="PeerHub could not identify the caller for a detached run command.",
        why="Caller detection returned neither a session nor an owner token.",
        recover=[{
            "argv": ["peerhub", "explain", "caller-ownership"],
            "purpose": "Use a detectable session or owner identity and keep it consistent across run commands.",
            "prereqs": "Use the identity that owns the work.",
        }],
        avoid="Do not rely on a caller label alone to authorize access to runs or the inbox.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 2, "context": "A run command had no caller session or owner token."}],
    ),
    "run_generation_missing": GuidanceEntry(
        code="run_generation_missing",
        meaning="PeerHub could not read a nonempty workspace generation for the selected store.",
        why="The workspace.generation file beside the database is missing, empty or unreadable.",
        recover=[{
            "argv": ["peerhub", "--db", "PATH", "diag", "health"],
            "purpose": "Verify the selected store and ask its operator to check the generation file if the path is correct.",
            "prereqs": "PATH is the intended database.",
        }],
        avoid="Do not alter the store's generation metadata or invent a replacement value.",
        docs="docs/config-hierarchy.md#store",
        exits=[{"code": 2, "context": "A run command could not resolve the workspace generation."}],
    ),
    "run_submit_rejected": GuidanceEntry(
        code="run_submit_rejected",
        meaning="The run submission was rejected before a run ID was returned.",
        why="The ask JSON was invalid or the request key already binds a different stream or ask snapshot.",
        recover=[{
            "argv": ["peerhub", "run", "submit", "STREAM", "--request-key", "KEY", "--ask-json", "ASK_JSON"],
            "purpose": "Correct the JSON before submitting. For a committed submission, use its original stream, snapshot and key.",
            "prereqs": "ASK_JSON is a JSON object. Check the original submission if KEY is already bound.",
        }],
        avoid="Do not reuse an existing request key for a different submission.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 2, "context": "Run submission raised a validation error."}],
    ),
    "run_ack_rejected": GuidanceEntry(
        code="run_ack_rejected",
        meaning="The run inbox acknowledgement was rejected.",
        why="The cursor did not resolve to a settled inbox row for this caller and workspace generation.",
        recover=[{
            "argv": ["peerhub", "run", "inbox", "--json"],
            "purpose": "Read the inbox and use a cursor from a settled row you have processed.",
            "prereqs": "Use the same caller and store for the read and acknowledgement.",
        }],
        avoid="Do not acknowledge a cursor that does not come from a settled inbox row.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 2, "context": "Run acknowledgement raised a validation error."}],
    ),
    "run_await_rejected": GuidanceEntry(
        code="run_await_rejected",
        meaning="The run completion wait was rejected.",
        why="The wait can fail validation for an invalid timeout or a cursor outside the current settled inbox scope.",
        recover=[{
            "argv": ["peerhub", "run", "inbox", "--json"],
            "purpose": "Read the current inbox. Use a timeout from 0 to 30 seconds and a cursor from this scope, or omit --after.",
            "prereqs": "Use the same caller and store.",
        }],
        avoid="Do not reuse cursors from another caller or store generation.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 2, "context": "Run await raised a validation error."}],
    ),
    "run_inbox_rejected": GuidanceEntry(
        code="run_inbox_rejected",
        meaning="The run inbox command failed validation while reading or acknowledging rows.",
        why="The inbox reader or the automatic acknowledgement requested by --ack rejected the operation.",
        recover=[{
            "argv": ["peerhub", "run", "inbox", "--json"],
            "purpose": "Read the inbox without automatic acknowledgement and check the original error message. "
                       "Confirm that acknowledgement succeeded before marking rows as acknowledged.",
            "prereqs": "Use the same caller and store.",
        }],
        avoid="Do not treat rows as acknowledged before acknowledgement succeeds.",
        docs="docs/commands.md#detached-runs",
        exits=[{"code": 2, "context": "Run inbox or its automatic acknowledgement raised a validation error."}],
    ),
    "followup_unavailable": GuidanceEntry(
        code="followup_unavailable",
        meaning="The follow-up command could not load the queue extension.",
        why="The follow-up queue extension failed to import.",
        recover=[{
            "argv": ["peerhub", "--version"],
            "purpose": "Identify the active installation and use one with the follow-up queue extension.",
            "prereqs": "Use the same shell that reported the error.",
        }],
        avoid="Do not change the run worker switch to try to fix a missing queue extension.",
        docs="docs/commands.md#follow-up-queue",
        exits=[{"code": 5, "context": "The follow-up queue extension could not be imported."}],
    ),
    "invalid_session_cursor": GuidanceEntry(
        code="invalid_session_cursor",
        meaning="Monitor could not read the requested session page in the selected scope.",
        why="The session scope is unavailable or changed, the cursor does not match the store or session scope, or an older version wrote it.",
        recover=[{
            "argv": ["peerhub", "monitor", "--snapshot", "--json"],
            "purpose": "Get a fresh snapshot without a page cursor and use a cursor from that snapshot if available.",
            "prereqs": "Keep the same store and the context group when requesting another page.",
        }],
        avoid="Do not reuse a cursor after the store, the session scope or the PeerHub version changes.",
        docs="docs/monitor.md#commands-and-output",
        exits=[{"code": 2, "context": "Monitor rejected the requested session page."}],
    ),
    "unknown_id": GuidanceEntry(
        code="unknown_id",
        meaning="The selected scope returned no ask evidence for this ID.",
        why=("The ID did not match readable evidence in the selected store and workspace generation. "
             f"{UNKNOWN_ID_CALLER_NOTE} "
             "Show ask exits 3 for an eligible held prompt."),
        recover=[{
            "argv": ["peerhub", "result", "ID"],
            "purpose": "Check the ID against the original receipt and verify the selected store. Use the prompt ID for show ask.",
            "prereqs": "Use the original caller identity when looking up a run ID.",
        }],
        avoid="Do not guess IDs or treat a lookup miss as proof that the ask never ran.",
        docs="docs/commands.md#ask",
        exits=[{"code": 1, "context": "Result or show ask returned no matching evidence."}],
    ),
    "scope_changed": GuidanceEntry(
        code="scope_changed",
        meaning="The workspace generation changed during a result read.",
        why="PeerHub discarded the read because the generation at the end differed from the one at the start.",
        recover=[{
            "argv": ["peerhub", "--db", "PATH", "diag", "health"],
            "purpose": "Verify the intended store and repeat the read once its workspace generation is stable.",
            "prereqs": "PATH is the intended database.",
        }],
        avoid="Do not repeat a write to recover from a scope change during a read.",
        docs="docs/config-hierarchy.md#store",
        exits=[{"code": 1, "context": "Result or show ask discarded a read after the workspace generation changed."}],
    ),
}

# The store-missing lesson owns the detailed store-selection recovery recipe.
REGISTRY["store_missing"] = GuidanceEntry(
    code="store_missing",
    meaning="The selected database does not exist.",
    why="A Git worktree may have no local store while the database lives in the main checkout; see lesson store-missing.",
    recover=[{
        "argv": ["peerhub", "explain", "store-missing"],
        "purpose": "Pass --db PATH, set PEERHUB_DB, or run from the main checkout; see the store-missing lesson for the recipe",
        "prereqs": "Identify the intended store before selecting it or explicitly creating a new one.",
    }],
    avoid="Do not create a substitute store when you intend to use existing data.",
    docs="docs/config-hierarchy.md#store",
    exits=[{"code": 5, "context": "The selected database does not exist."}],
)

# Shared CLI errors; ask-specific guidance retains its more precise recovery policy.
for _code, _exit, _meaning, _argv in (
    ("invalid_arguments", INVALID_ARGUMENTS_EXIT, "The command arguments were rejected.", ["peerhub", "guide"]),
    ("ask_not_found", 1, "The ask ID does not exist in the selected store.", ["peerhub", "monitor", "--snapshot"]),
    ("profile_config_error", 1, "The model profile configuration contains invalid TOML. Correct the models.toml syntax and retry.", ["peerhub", "profile", "list"]),
    ("peer_not_found", 1, "The selected peer does not exist in this store, or ask was given a peer with no adapter (register it with --adapter).", ["peerhub", "peer", "list"]),
    ("stream_not_found", 1, "The selected stream does not exist in this store.", ["peerhub", "stream", "list"]),
    ("session_not_found", 1, "The selected retained session does not exist.", ["peerhub", "session", "list"]),
    ("diag_unavailable", 5, "Diagnostic evidence is unavailable or incomplete.", ["peerhub", "diag", "health"]),
    ("schema_version_error", 6, "The selected store uses an unsupported schema version.", ["peerhub", "guide"]),
    ("storage_corrupt", 4, "The selected store could not complete a storage operation.", ["peerhub", "diag", "integrity"]),
    ("storage_busy", 4, "A locked or changing store stopped the command: any command without its own per-row or in-report status, except store retarget (store_retarget_failed). Retry after the lock clears; inspect the stream before replaying provider work.", ["peerhub", "diag", "health"]),
    ("idempotency_conflict", 2, "The request conflicts with an existing idempotency key.", ["peerhub", "diag", "health"]),
    ("cas_conflict", 3, "The offset revision changed before the update.", ["peerhub", "offset", "get", "--peer", "PEER", "--stream", "STREAM"]),
    ("delivery_failed", 1, "The command failed before returning a usable result.", ["peerhub", "diag", "health"]),
):
    REGISTRY[_code] = GuidanceEntry(
        code=_code, meaning=_meaning,
        why="The selected store, command arguments or persisted state did not satisfy the operation's requirements.",
        recover=[{"argv": _argv, "purpose": "Inspect the reported state and correct the command or store selection", "prereqs": "Use the intended store and inspect uncertain effects before retrying."}],
        avoid="Do not blindly replay provider work whose execution may already have begun.",
        docs="docs/config-hierarchy.md", exits=[
            {"code": 4, "context": "A storage or read fault prevented a complete diagnostic result."},
            {"code": 5, "context": "The requested store is unavailable."},
        ] if _code == "diag_unavailable" else [{"code": _exit, "context": _meaning}],
    )

REGISTRY["store_unsettled"] = GuidanceEntry(
    code="store_unsettled",
    meaning="Store sidecar files did not settle: a program may be using the store, or a crash left them.",
    why="`update --plan` and `diag --stale-roots` do not read a store beside -wal, -shm or -journal files that they cannot read safely.",
    recover=[{"argv": ["peerhub", "update", "--plan"], "purpose": "List the PeerHub processes, also when the store read fails",
              "prereqs": "Select the same store with --db if you named it."}],
    avoid="Do not delete -wal or -journal files; they can hold committed data.",
    docs="docs/config-hierarchy.md#store",
    exits=[{"code": 4, "context": "Store sidecar files stayed beside the store."}],
)

REGISTRY["monitor_efficiency_unavailable"] = GuidanceEntry(
    code="monitor_efficiency_unavailable",
    meaning="The actor reference could not be resolved in the current monitor sample.",
    why="The reference may be invalid or stale, or the selected snapshot may lack actor evidence.",
    recover=[{"argv": ["peerhub", "monitor", "--snapshot", "--expand"],
              "purpose": "Copy the actor reference from the expanded snapshot for monitor inspect-efficiency",
              "prereqs": "Use the same store for the snapshot and the inspection."}],
    avoid="Do not reuse a reference from a different store or an older snapshot.",
    docs="docs/monitor.md",
    exits=[{"code": 1, "context": "The actor reference could not be resolved in the current monitor sample."}],
)

REGISTRY["review_sha_unverified"] = GuidanceEntry(
    code="review_sha_unverified",
    meaning="A scoring review lacks a Reviewed-SHA line that matches the expected head.",
    why="The review frame omits the Reviewed-SHA line or names a different commit.",
    recover=[{"argv": ["peerhub", "review", "summary", "--expect-sha", "SHA", "PATH"],
              "purpose": "Verify a saved review against the current PR head",
              "prereqs": "Get a review of the current PR head, then rerun with its full 40-digit SHA and the saved review file path."}],
    avoid="Do not reuse a prior review after the PR head changes.",
    docs="docs/commands.md#ask",
    exits=[{"code": 2, "context": "A review's Reviewed-SHA is missing or differs from --expect-sha."}],
)

REGISTRY["dispatch_excluded"] = GuidanceEntry(
    code="dispatch_excluded",
    meaning="Owner policy excluded the resolved adapter kind before dispatch.",
    why="A models.toml named in the error lists this adapter kind under dispatch.exclude_peers.",
    recover=[{"argv": ["peerhub", "diag", "--plan"], "purpose": "Choose an eligible peer",
              "prereqs": "Use the calling workspace and the intended store."}],
    avoid="Do not switch profiles of the same peer to try to bypass its dispatch exclusion.",
    docs="docs/config-hierarchy.md#dispatch-exclusions",
    exits=[{"code": 2, "context": "An ask or a batch task targets an excluded adapter kind."}],
)

REGISTRY["profile_check_failed"] = GuidanceEntry(
    code="profile_check_failed",
    meaning="A model, effort, fallback or installed CLI version disagrees with the profile configuration.",
    why="The effective binding or the packaged observed version disagrees with the check's evidence.",
    recover=[{"argv": ["peerhub", "profile", "check", "--json"], "purpose": "Read the failing profile and evidence",
              "prereqs": "Run from the workspace whose profile configuration you want to check."}],
    avoid="Do not change the observed version or card evidence without a fresh check.",
    docs="docs/model-profiles/README.md#profile-change-checklist",
    exits=[{"code": 1, "context": "At least one confirmed finding."}],
)

# Follow-up queue holds and busy reasons (`followup show`, `followup list`, `run work`). A hold keeps the text.
_FOLLOWUP_SHOW = {"argv": ["peerhub", "followup", "show", "QUEUE_ID", "--full"],
                  "purpose": "Read the entry's anchor, revision, hold reason and prompt",
                  "prereqs": "Run as the caller that queued it, in the same workspace generation."}
_FOLLOWUP_REQUEUE = {"argv": ["peerhub", "followup", "cancel", "QUEUE_ID", "--expected-revision", "N"],
                     "purpose": "Cancel the held entry at its shown revision, then queue its text as a new follow-up "
                                "behind the newest turn",
                     "prereqs": "N is the revision followup show reports; read the newest turn first."}
_FOLLOWUP_STREAM = {"argv": ["peerhub", "diag", "health", "--stream", "STREAM"],
                    "purpose": "Check whether the stream's newest turn already carries the batch prompt or reply",
                    "prereqs": "Inspect the stream before queueing the same text again."}
_FOLLOWUP_DRAIN = {"argv": ["peerhub", "run", "work"],
                   "purpose": "Deliver in the foreground once the stream is free, with the default model, read-only, "
                              "in the current directory",
                   "prereqs": "Set PEERHUB_RUN_WORKER=1; the drain starts providers for eligible entries only."}
_FOLLOWUP_SAFE = "Do not edit queue tables or the stream to force delivery. This hold started no provider work."
_FOLLOWUP_STARTED = ("Do not queue the same text again until the stream shows it did not run. The batch may have "
                     "reached the provider and is never replayed automatically.")
_FOLLOWUP_EXIT = [{"code": 0, "context": "Reported as a follow-up hold or busy reason; the command itself succeeded."}]
for _code, _meaning, _why, _recover, _avoid in (
    ("predecessor_unproven", "A queued follow-up holds: no recorded turn lineage links its anchor to the newest turn.",
     "The newest turn has no verified predecessor link, or the stream gained turns after the entry anchored an empty stream.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), _FOLLOWUP_SAFE),
    ("predecessor_unrelated", "A queued follow-up holds: its anchor is not an ancestor of the newest turn.",
     "The recorded lineage from the newest turn ends without reaching the turn the entry was queued behind.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), _FOLLOWUP_SAFE),
    ("predecessor_uncertain", "A queued follow-up holds because a turn on the stream ended uncertain or unclean.",
     "Dispatching after a turn that may still be running or failed could answer the wrong context.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_SAFE),
    ("generation_changed", "A queued follow-up holds: a turn since its anchor ran in another workspace generation.",
     "The workspace was restored or replaced, so the recorded lineage crosses a generation boundary.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), _FOLLOWUP_SAFE),
    ("binding_changed", "A queued follow-up holds: a turn since its anchor ran under another peer binding.",
     "The session, model or account binding changed on the stream after the entry was queued.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), _FOLLOWUP_SAFE),
    ("frontier_unrelated", "The queue's dispatch frontier is not an ancestor of the newest turn, so the stream holds.",
     "A turn outside the verified chain replaced the turn the previous batch was delivered after.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_SAFE),
    ("ancestry_unbounded", "A queued follow-up holds: more than 64 turns separate its anchor from the newest turn.",
     "The ancestry walk is bounded, so an older anchor cannot be proven without a newer verified frontier.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), _FOLLOWUP_SAFE),
    ("stream_generation_changed", "Queued follow-ups hold because their stream was deleted and created again.",
     "Each entry records the stream's creation time; a recreated stream is a different conversation.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), _FOLLOWUP_SAFE),
    ("prompt_too_large", "A queued follow-up holds because its prompt exceeds the 65,536-byte batch limit.",
     "Imported or older entries can predate the limit; later entries wait behind the held head.",
     (_FOLLOWUP_SHOW, {**_FOLLOWUP_REQUEUE, "purpose": "Cancel the held entry at its shown revision, then split "
                                                     "its text into smaller follow-ups behind the newest turn"}),
     "Do not raise the follow-up batch limit locally."),
    ("started_unreconciled", "A claimed follow-up batch holds: its invocation was reserved but no verified reply exists.",
     "The worker exited or the ask ended without a clean terminal receipt, so the provider may have run.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_STARTED),
    ("prompt_appended_unreserved", "A claimed follow-up batch holds: its prompt was stored but no invocation was reserved.",
     "The worker stopped between storing the batch prompt and reserving the invocation; a later ask may deliver it.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_STARTED),
    ("delivered_outside_reservation", "Another ask delivered a batch prompt outside the batch's own invocation.",
     "The stored batch prompt was an earlier pending record when another ask ran, so its invocation was adopted.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_STARTED),
    ("stream_claimed", "Queued follow-ups wait because a running ask holds the stream claim.",
     "A live claim means the newest turn is still running; it is not treated as a failed predecessor.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_DRAIN), "Do not bypass the claim or queue duplicates; run the drain after the turn ends."),
    ("peer_changes", "Queued follow-ups for this peer wait behind an earlier entry queued for another peer.",
     "FIFO order is per stream, so a batch stops at an entry for a different peer; that peer's drain delivers it first.",
     (_FOLLOWUP_DRAIN, _FOLLOWUP_SHOW), "Do not cancel the other peer's entry to jump the queue; run the drain again."),
    ("queued_worker_unavailable", "The follow-up is durably queued and has not been delivered.",
     "No detached worker runs. An ask with --deliver-followups on the same stream, or a foreground drain, delivers it.",
     (_FOLLOWUP_DRAIN, _FOLLOWUP_SHOW), "Do not resend the prompt with ask while the entry is open; cancel it first."),
    ("legacy_import_unproven", "An imported legacy follow-up holds: the old store recorded no caller, binding or anchor proof.",
     "The legacy queue predates these facts, and import never fills missing history from today's defaults.",
     (_FOLLOWUP_SHOW, _FOLLOWUP_REQUEUE), "Do not edit imported rows; owner reconciliation keeps the original auditable."),
    ("legacy_import_claimed", "An imported legacy follow-up holds: the old store had already claimed it.",
     "A legacy claim may have started a provider, and import has no proof that it did not.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_STARTED),
    ("legacy_import_unknown_state", "An imported legacy follow-up holds: the old store recorded an unknown state.",
     "Import keeps unknown states held rather than guessing whether the entry ran.",
     (_FOLLOWUP_STREAM, _FOLLOWUP_SHOW), _FOLLOWUP_STARTED),
):
    REGISTRY[_code] = GuidanceEntry(code=_code, meaning=_meaning, why=_why, recover=list(_recover), avoid=_avoid,
                                    docs="docs/commands.md", exits=_FOLLOWUP_EXIT)

