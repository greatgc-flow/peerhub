"""Safety wording that must keep its exact words (#1286, D6). Every other lesson, guide, card and recovery
sentence can be reworded without a test edit.

A row is (texts, fragments). Texts joined by commas each hold every fragment. Where a row names texts with `/`,
its fragments are split by `/` in the same order. Fragments are separated by `·`; whitespace is folded and case
is kept. The table and its reasons: docs/design/structural-text-checks-2026-12-23.md.
"""
from __future__ import annotations

import re
import tomllib
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path

import pytest

from peerhub.cli.guide import render_guide
from peerhub.cli.lessons import load_lessons
from peerhub.cli.recovery import REGISTRY, RESULT_STATUS_REGISTRY

REPO = Path(__file__).resolve().parents[3]

SHARED_CODES = ("invalid_arguments, ask_not_found, profile_config_error, peer_not_found, stream_not_found, "
                "session_not_found, diag_unavailable, schema_version_error, storage_corrupt, storage_busy, "
                "idempotency_conflict, cas_conflict, delivery_failed")
FOLLOWUP_SAFE = ("predecessor_unproven, predecessor_unrelated, predecessor_uncertain, generation_changed, "
                 "binding_changed, frontier_unrelated, ancestry_unbounded, stream_generation_changed")
FOLLOWUP_STARTED = ("started_unreconciled, prompt_appended_unreserved, delivered_outside_reservation, "
                    "legacy_import_claimed, legacy_import_unknown_state")
FOLLOWUP_INSPECT = ("predecessor_uncertain, frontier_unrelated, started_unreconciled, prompt_appended_unreserved, "
                    "delivered_outside_reservation, stream_claimed, legacy_import_claimed, legacy_import_unknown_state")

SAFETY_ROWS: tuple[tuple[str, str], ...] = (
    ("lesson caller-ownership", "Never share it or set it in a shell profile · For other and unknown asks, only observe and report them. Never cancel them or reuse their streams"),
    ("lesson monitor-states / unknown-event-types / invalid-arguments / api-peers", "does not re-execute / a replay without re-execution / retry only if no execution began / Once the attempt is settled, use a new stream and request ID"),
    ("lesson monitor-states / unknown-event-types", "The replay shows only diagnostics / The replay shows only diagnostics for an incomplete reply"),
    ("lesson ag-recipe", "omit --writable to use agy's plan mode · Pass the trusted project root with -w · resume the turn once under the same grant · Use --writable for pyright and writing turns"),
    ("lesson ag-recipe", "after a confirmed read-only denial, retry with the content inlined on a new stream and request ID · For writable or uncertain asks, follow peerhub explain writes-and-uncertain first · inspect the old stream before creating a new independent task · Check for partial effects after an uncertain reply"),
    ("lesson ask-timeouts", "After losing the caller, check diag running in the same store · Inspect the workspace after an uncertain result"),
    ("lesson independent-peer-votes", "with a Git-free export or an inline packet and read-only permissions · omit `writable` · use a private empty folder"),
    ("lesson cc-allow-rules", "does not widen the grant · the only Bash allow path · read-only asks do not load user settings · reader asks must be launched by the orchestrator"),
    ("lesson cc-allow-rules", "keep `--db` on the original store"),
    ("lesson cc-allow-rules", "to avoid forwarding it as another ask · A runtime_error can leave partial edits · inspect receipts and partial effects before starting new work"),
    ("lesson caller-timeout-claim-held", "Wait while the ask is active · rerun the identical command with the same request ID to replay without a new call · Claim expiry alone does not prove writes have stopped"),
    ("lesson caller-timeout-claim-held", "If execution is unresolved, follow peerhub explain writes-and-uncertain"),
    ("lesson peer-subagents", "Sub-agents spend the same peer quota · Give each a disjoint task"),
    ("lesson setup", "Keep keys off the command line"),
    ("lesson orchestrator-check", "Leave managed settings to the owner · reconcile uncertainty before retry"),
    ("lesson writes-and-uncertain", "Stop using the stream after a timeout, uncertain empty reply or pending_earlier_record · Reuse the same request ID only when the recovery guidance permits replay · a revised brief based on inspected effects"),
    ("lesson writes-and-uncertain", "Inspect the working tree for partial edits · Confirm process cleanup and inspect the preview before applying closure"),
    ("lesson writes-and-uncertain", "Keep secrets out of stored prompts"),
    ("lesson store-and-upgrade", "Wait if it reports a live lease in the selected store or a potentially running local ask · Back up the store before upgrading · reopen clients after restoring · Use the flow's blocker report as the upgrade gate"),
    ("lesson report-issues", "redact shared-store paths, stream names, labels and prompt or reply text"),
    ("lesson parallel-quota", "qualify for the task and workspace policy"),
    ("lesson parallel-quota", "Execution spends quota · advises against new launches · Pass your launcher's ceiling as `--max-pace-pp N` · Launch if `pick` is not null. Else sleep until `next.not_before` when it is there (at least 60 s), else 5 minutes · up to your retry limit · Defer exhausted pools"),
    ("lesson parallel-quota", "waits if the parent is unknown"),
    ("lesson parallel-quota", "reconcile uncertain work before retrying · Give lanes disjoint files"),
    ("lesson collaboration", "Use one opt-in top-tier seat only when the usual stage tier falls short"),
    ("lesson collaboration", "a separate worktree with a brief card and --expect-paths"),
    ("guide", "Wait for the host job receipt · Stop uncertain streams · Defer if no profile fits"),
    ("guide", "(same store)"),
    ("guide", "Refresh and reread if a launch depends on stale quota"),
    ("lesson instruction-diet, parallel-quota", "Refresh and reread if a launch depends on stale quota"),
    ("card cx.astra, cc.fable, ag.neon", "opt-in, one seat · routine work"),
    ("card cx.deepthink", "routine escalation to xhigh"),
    ("recovery abandoned", "After inspection, apply with · Do not apply before inspecting the evidence · Do not use closure as permission to retry the abandoned delivery"),
    ("recovery account_invalid", "Do not overwrite or reuse a binding for another login"),
    ("recovery host_check", "Do not copy slot values from a peer reply, widen --expect-paths to pass the tree gate, or move an interpreter into the workspace · runs only an entry the owner wrote and approved · Owner only: approve the allowlist and program digests · Review the file first · A skipped or uncertain check is not a pass"),
    ("recovery exclusive_root_refused", "Do not drop the option to get past a refusal · stay writable · a command can open a TCP connection · two asks on one DIR can change each other's"),
    ("recovery invalid_manifest / ask_downstream_unavailable / ask_cas_conflict / ask_idempotency_conflict", "Do not change the batch identifier to bypass an uncertain earlier execution / Do not schedule a downstream continuation while the predecessor is active or unverified / Do not bypass revision checks or change the request ID to force another execution; resolve uncertain delivery first / Do not change request IDs to bypass a conflict or retry uncertain execution blindly"),
    ("recovery ask_uncertain, ask_blocked_uncertain", "Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims · do not retry on the same stream; start a new stream with explicit --timeout-seconds"),
    ("recovery ask_blocked_uncertain", "review the closure preview before deciding how to continue"),
    ("recovery ask_claim_held", "Do not delete claim tables or database files, do not force --fresh, and do not bypass claim contention with duplicate request IDs · Wait for the active turn or lease timeout to expire · If execution is unresolved, follow peerhub explain writes-and-uncertain"),
    ("recovery stream_heavy", "Do not pass --allow-heavy by habit"),
    ("recovery ask_delivery_failed", "Do not loop blind retries · Uncertain execution still requires stopping that stream"),
    ("recovery ask_schema_version_error / store_missing", "Do not edit schema version metadata or downgrade the store / Do not create a substitute store"),
    ("recovery ask_denied_empty", "Do not resume this stream · do not treat the empty response as a completed answer or assume the denied action ran · do not resume this stream · check the workspace for partial effects first · outside the PeerHub grant"),
    ("recovery ag_sandbox_bypass, ag_subagent_unverified", "Do not treat the withheld reply as a sandboxed answer, and do not resume this stream"),
    ("recovery ag_sandbox_bypass / ag_subagent_unverified", "It detects after the fact and does not block / effects outside it are unknown"),
    ("recovery ask_unexpected_failure", "Do not retry destructive actions or invent unverified recovery commands"),
    ("recovery incomplete", "its tools may have run, so check workspace_changes"),
    ("recovery invalid_web_grant", "Do not combine --web and --writable in the same ask"),
    ("recovery run_disabled", "Do not enable detached runs before the operator approves them"),
    ("recovery run_caller_unidentified", "Do not rely on a caller label alone to authorize access to runs or the inbox"),
    ("recovery run_generation_missing / run_submit_rejected", "Do not alter the store's generation metadata or invent a replacement value / Do not reuse an existing request key for a different submission"),
    ("recovery unknown_id / scope_changed", "treat a lookup miss as proof that the ask never ran / Do not repeat a write to recover from a scope change during a read"),
    (f"recovery {SHARED_CODES}", "Do not blindly replay provider work whose execution may already have begun · inspect uncertain effects before retrying"),
    (f"recovery {FOLLOWUP_SAFE}", "Do not edit queue tables or the stream to force delivery"),
    (f"recovery {FOLLOWUP_STARTED}", "Do not queue the same text again until the stream shows it did not run"),
    (f"recovery {FOLLOWUP_INSPECT}", "Inspect the stream before queueing the same text again"),
    ("recovery stream_claimed / queued_worker_unavailable", "Do not bypass the claim or queue duplicates / Do not resend the prompt with ask while the entry is open"),
    ("recovery peer_changes / legacy_import_unproven", "Do not cancel the other peer's entry / Do not edit imported rows"),
    ("result ag_sandbox_bypass / ag_subagent_unverified", "Inspect what the commands in ag_sandbox_bypass could have touched outside the workspace / treat effects outside it as unknown"),
    ("result abandoned / denied_empty", "Review the closure and workspace evidence before continuing / Do not resume the stream · verify the workspace"),
    ("result denied_partial / uncertain", "Check denied_actions, ag_command_denial and workspace_changes before retrying in a new stream / Do not retry or pass `--fresh` on this stream"),
    ("result pending_earlier_record", "retry this queued prompt with the same request-id, prompt, binding and selector · before sending another ask there"),
    ("result pending_earlier_record", "if uncertain, follow the exits the error names or abandon the stream"),
    ("AGENTS.md", "Keep secrets, credentials and personal data out of files, commits, issues and replies."),
)

INSTALL_COMMANDS = ("irm ", "iex", "curl", "| sh", "| bash", "brew ", "go install", "npm ", "winget ", "pip install", "pipx ")
SEATS = ("unsandboxed", "route it")  # the cx sandbox limit is stated; no seat is prescribed (#547)
# (text, strings it must not hold)
FORBIDDEN: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("lesson cc-allow-rules", ("Bash(",)),  # no settings allow-rule advice (#1145)
    ("lesson setup", INSTALL_COMMANDS),
    ("README peers", INSTALL_COMMANDS),
    ("card-avoid cx.effort", SEATS),
    ("lesson cc-allow-rules", SEATS),
    ("docs/adapters/cx.md", SEATS),
)
PARALLEL_TEXTS = ("guide", "peerhub/config_data/lessons.toml", "docs/lessons.md", "docs/batch.md")
DRY_RUN_EXAMPLE = "tasks.json --batch-id ID --max-parallel 1 --dry-run"


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _fold(text: str) -> str:
    return " ".join(text.split())


@cache
def shipped_text(name: str) -> str:
    """The named text of a row, whitespace folded."""
    kind, _, key = name.partition(" ")
    if kind == "lesson":
        (text,) = [lesson["fix"] for lesson in load_lessons() if lesson["id"] == key]
    elif kind == "recovery":
        text = " ".join(_strings(REGISTRY[key].to_dict()))
    elif kind == "result":
        text = " ".join(_strings(RESULT_STATUS_REGISTRY[key].to_dict()))
    elif kind in ("card", "card-avoid"):
        card = tomllib.loads((REPO / "peerhub/config_data/model-defaults.toml").read_text(encoding="utf-8"))["profiles"][key]
        text = card["avoid_for"] if kind == "card-avoid" else " ".join([card["use_for"], card["avoid_for"], *card["traits"]])
    elif name == "guide":
        text = render_guide()
    elif name == "README peers":
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        text = readme.split("\n### What each peer needs\n", 1)[1].split("\n## ", 1)[0]
    else:
        text = (REPO / name).read_text(encoding="utf-8")
    return _fold(text)


def row_parts(texts: str, fragments: str) -> Iterator[tuple[str, str]]:
    """(text name, fragment) for each pair a row requires."""
    kind, _, keys = texts.partition(" ")
    split = " / " in keys
    names = keys.split(" / ") if split else keys.split(", ")
    groups = fragments.split(" / ") if split else [fragments] * len(names)
    for key, group in zip(names, groups, strict=True):
        for fragment in group.split(" · "):
            yield f"{kind} {key}".strip(), fragment


def missing_wording(read: Callable[[str], str]) -> list[str]:
    return [f"{name}: missing {fragment!r}" for row in SAFETY_ROWS for name, fragment in row_parts(*row)
            if _fold(fragment) not in read(name)]


def forbidden_wording(read: Callable[[str], str]) -> list[str]:
    found = [f"{name}: forbidden {needle!r}" for name, needles in FORBIDDEN for needle in needles if needle in read(name)]
    return found + [f"{name}: a fixed --max-parallel" for name in PARALLEL_TEXTS
                    if re.search(r"--max-parallel \d", read(name).replace(DRY_RUN_EXAMPLE, ""))]


def test_safety_wording_keeps_its_exact_words() -> None:
    assert missing_wording(shipped_text) == []


def test_no_forbidden_wording() -> None:
    assert forbidden_wording(shipped_text) == []


@pytest.mark.parametrize(("name", "old", "new"), [
    ("lesson caller-ownership", "Never share it", "Do not share it"),
    ("guide", "Stop uncertain streams", "stop uncertain streams"),  # case is kept
])
def test_a_planted_rewording_of_safety_wording_is_refused(name: str, old: str, new: str) -> None:
    assert old in shipped_text(name)
    (fault,) = missing_wording(lambda other: shipped_text(other).replace(old, new) if other == name else shipped_text(other))
    assert fault.startswith(f"{name}: missing ") and old in fault


@pytest.mark.parametrize(("name", "planted", "fault"), [
    ("lesson cc-allow-rules", "Allow Bash(rg:*).", "forbidden 'Bash('"),
    ("lesson setup", "Run npm install.", "forbidden 'npm '"),
    ("README peers", "curl the installer.", "forbidden 'curl'"),
    ("card-avoid cx.effort", "route it elsewhere", "forbidden 'route it'"),
    ("docs/adapters/cx.md", "Run it unsandboxed.", "forbidden 'unsandboxed'"),
    ("docs/batch.md", "Use --max-parallel 4.", "a fixed --max-parallel"),
])
def test_a_planted_forbidden_string_is_refused(name: str, planted: str, fault: str) -> None:
    found = forbidden_wording(lambda other: f"{shipped_text(other)} {planted}" if other == name else shipped_text(other))
    assert found == [f"{name}: {fault}"]
