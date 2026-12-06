"""Score a frozen PeerHub snapshot and retained Claude JSONL tool results offline.

An intervening native use of the same session is invisible to the cumulative meter reader.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from peerhub._reply_completeness import linked_reply_proof_sql
from peerhub.core.load_limits import MINE
from peerhub.extensions.ask import open_ask_snapshot
from peerhub.extensions.ask_budgets import ASK_RECORD, cohort_delivery_delta
from peerhub.extensions.caller import caller_facts, caller_relation
from peerhub.extensions.delivery_reads import invocation_marker_join, invocation_process_fields
from peerhub.extensions.session_receipts import json_object, valid_observed_at


_ASK_COMMAND = re.compile(
    r"(?:^|[;\n]|&&|\|\|)\s*(?:&\s*)?(?:peerhub(?:\.exe)?|python(?:\.exe)?\s+-m\s+peerhub)\s+"
    r"""(?:--db(?:\s+|=)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s;&|]+)\s+)?ask(?=\s|$)""",
    re.IGNORECASE,
)
_RESULT_LINE = re.compile(r"^ASK-RESULT[ \t]+(.+)$", re.MULTILINE)
_RESULT_ID = re.compile(r"(?:^|[ \t])(?:ask|id)=([A-Za-z0-9][A-Za-z0-9._:-]*)(?=\s|$)")
_TASK = re.compile(r"task:([0-9]+)")
_ISSUE = re.compile(r"\(#([0-9]+)\)")


@dataclass(frozen=True)
class Prompt:
    stream: str
    epoch: str | None
    at: float
    task_class: str
    mark: str | None


def _time(value: str) -> float:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamps require an explicit UTC offset")
    return parsed.timestamp()


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def first_parent_history(repo: Path, revision: str) -> tuple[str, list[tuple[int, str]]]:
    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", revision):
        raise ValueError("--revision requires a pinned commit hash")
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", revision + "^{commit}"], cwd=repo, text=True).strip()
    history = subprocess.check_output(
        ["git", "log", "--no-notes", "--no-show-signature", "--first-parent",
         "--encoding=UTF-8", "--format=%ct %s", commit, "--"], cwd=repo, encoding="utf-8")
    commits: list[tuple[int, str]] = []
    for line in history.splitlines():
        stamp, _, subject = line.partition(" ")
        commits.append((int(stamp), subject))
    return commit, commits


def _prompts(conn: sqlite3.Connection, cutoff: float) -> dict[str, Prompt]:
    has_marks = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bridge_ask_outcomes'").fetchone()
    marks: dict[str, str] = {}
    if has_marks:
        for record_id, outcome, marked_at in conn.execute(
            "SELECT record_id,outcome,marked_at FROM bridge_ask_outcomes ORDER BY seq"
        ):
            if _time(marked_at) <= cutoff:
                marks[record_id] = outcome
    prompts: dict[str, Prompt] = {}
    for identity, stream, created, appended, raw in conn.execute(
        "SELECT r.record_id,r.stream_id,r.created_at,r.appended_at,r.metadata_json FROM records r "
        f"WHERE CASE WHEN json_valid(r.metadata_json) THEN ({ASK_RECORD}) ELSE 0 END"
    ):
        if _time(appended) <= cutoff:
            meta = json_object(raw)
            epoch = meta.get("workspace_generation")
            task_class = meta.get("task_class")
            prompts[identity] = Prompt(stream, epoch if isinstance(epoch, str) and epoch else None, _time(created),
                                       task_class if isinstance(task_class, str) else "unclassified", marks.get(identity))
    return prompts


def _result_text(content: object) -> tuple[str, ...] | None:
    if isinstance(content, str):
        return (content,)
    if isinstance(content, list):
        blocks = cast(list[object], content)
        text: list[str] = []
        for raw in blocks:
            if isinstance(raw, dict):
                block = cast(dict[str, Any], raw)
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    text.append(block["text"])
        return tuple(text) if text else None
    return None


def _tool_calls(lines: Iterable[str]) -> Iterable[tuple[str, tuple[str, ...] | None, str | None]]:
    commands: dict[tuple[str, str], set[str]] = defaultdict(set)
    results: dict[tuple[str, str], set[tuple[str, ...]]] = defaultdict(set)
    for line in lines:
        item = json_object(line)
        session = item.get("sessionId")
        message = item.get("message")
        if not isinstance(session, str) or not session or not isinstance(message, dict):
            continue
        blocks = message.get("content")
        if not isinstance(blocks, list):
            continue
        for raw in cast(list[object], blocks):
            if not isinstance(raw, dict):
                continue
            block = cast(dict[str, Any], raw)
            if block.get("type") == "tool_use":
                command = block.get("input")
                if (block.get("name") in ("Bash", "PowerShell") and isinstance(block.get("id"), str)
                        and isinstance(command, dict) and isinstance(command.get("command"), str)):
                    commands[session, block["id"]].add(command["command"])
            elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                value = _result_text(block.get("content"))
                if value is not None:
                    results[session, block["tool_use_id"]].add(value)
    for key, commands_for_id in commands.items():
        matches = [len(_ASK_COMMAND.findall(command)) for command in commands_for_id]
        if not any(matches):
            continue
        outputs = results.get(key, set())
        if matches != [1] or len(outputs) > 1:
            yield key[0], None, "ambiguous_join"
        elif not outputs:
            yield key[0], None, "missing_result"
        else:
            yield key[0], next(iter(outputs)), None


def _started_deliveries(conn: sqlite3.Connection, prompt_id: str, stream: str) -> list[sqlite3.Row]:
    return conn.execute(
        f"SELECT d.delivery_id,d.acked,{linked_reply_proof_sql('d', 'rr')} AS linked,"
        + invocation_process_fields("d.delivery_id")
        + "FROM bridge_deliveries d LEFT JOIN records rr ON rr.record_id=d.response_record_id "
        + invocation_marker_join("d.delivery_id")
        + "WHERE d.record_id=? AND d.stream_id=? AND EXISTS (SELECT 1 FROM bridge_evidence e "
        "WHERE e.delivery_id=d.delivery_id AND e.stream_id=d.stream_id AND e.peer_id=d.peer_id "
        "AND e.kind IN ('started','session_call') AND e.certainty='STARTED' AND (m.seq IS NULL OR e.seq>m.seq))",
        (prompt_id, stream),
    ).fetchall()


def _lead_cost(
    conn: sqlite3.Connection, prompts: dict[str, Prompt], transcripts: Iterable[Iterable[str]],
    generation: str | None, owner: str | None,
) -> dict[str, Any]:
    excluded: Counter[str] = Counter()
    candidates: dict[str, list[tuple[int, bool, bool]]] = defaultdict(list)
    for transcript in transcripts:
        for session, output, reason in _tool_calls(transcript):
            if output is None:
                excluded[reason or "missing_result"] += 1
                continue
            ids = {pid for block in output for line in _RESULT_LINE.findall(block) for pid in _RESULT_ID.findall(line)}
            if len(ids) != 1:
                excluded["ambiguous_join" if ids else "missing_prompt"] += 1
                continue
            prompt_id = next(iter(ids))
            prompt = prompts.get(prompt_id)
            if prompt is None or not generation or prompt.epoch != generation:
                excluded["unknown_prompt_or_generation"] += 1
                continue
            caller = {"session": session, "owner": owner}
            deliveries = [row for row in _started_deliveries(conn, prompt_id, prompt.stream)
                          if caller_relation(caller, caller_facts(row["caller_detail"]) or {})[0] == MINE]
            if len(deliveries) != 1:
                excluded["ambiguous_join" if deliveries else "no_owned_start"] += 1
                continue
            delivery = deliveries[0]
            candidates[delivery["delivery_id"]].append(
                (sum(len(block.encode("utf-8")) for block in output),
                 bool(delivery["acked"] and delivery["linked"] == "complete"),
                 prompt.mark == "accepted")
            )
    attributed = joined = verified = accepted = 0
    for matches in candidates.values():
        if len(matches) != 1:
            excluded["ambiguous_join"] += len(matches)
            continue
        size, proved, marked = matches[0]
        attributed += size
        joined += 1
        verified += proved
        accepted += marked
    total = joined + sum(excluded.values())
    acceptance_reason = None
    if not accepted:
        acceptance_reason = ("no_joined_acceptance" if any(p.mark == "accepted" for p in prompts.values())
                             else "no_accepted_marks")
    return dict(joined=joined, verified_replies=verified, attributed_bytes=attributed,
                join_coverage=dict(joined=joined, total=total), join_excluded=dict(excluded),
                calls_per_dispatch=_rate(joined, joined), bytes_per_dispatch=_rate(attributed, joined),
                calls_per_verified_reply=_rate(joined, verified), bytes_per_verified_reply=_rate(attributed, verified),
                calls_per_accepted=_rate(joined, accepted), bytes_per_accepted=_rate(attributed, accepted),
                per_acceptance=_rate(attributed, accepted), acceptance_reason=acceptance_reason)


def _merged_streams(
    prompts: dict[str, Prompt], history: Iterable[tuple[int, str]], cutoff: float,
) -> tuple[dict[tuple[str, str], float], Counter[str], list[dict[str, Any]]]:
    streams: dict[str, dict[str | None, Prompt]] = defaultdict(dict)
    for prompt in prompts.values():
        if _TASK.fullmatch(prompt.stream):
            earliest = streams[prompt.stream].get(prompt.epoch)
            if earliest is None or prompt.at < earliest.at:
                streams[prompt.stream][prompt.epoch] = prompt
    merges: dict[str, list[int]] = defaultdict(list)
    for at, subject in history:
        if at <= cutoff:
            for issue in set(_ISSUE.findall(subject)):
                stream = f"task:{issue}"
                if stream in streams:
                    merges[stream].append(at)

    retained: dict[tuple[str, str], float] = {}
    excluded: Counter[str] = Counter()
    details: list[dict[str, Any]] = []
    for stream, lineages in sorted(streams.items()):
        matched = merges.get(stream, [])
        if not matched:
            excluded["excluded_no_match"] += 1
        elif len(matched) > 1:
            excluded["excluded_multiple_matches"] += 1
        else:
            at = matched[0]
            eligible = [prompt for prompt in lineages.values() if prompt.at <= at]
            if not eligible:
                excluded["excluded_predated"] += 1
            elif len(eligible) != 1 or eligible[0].epoch is None:
                excluded["excluded_restore"] += 1
            else:
                first = eligible[0]
                assert first.epoch is not None
                retained[stream, first.epoch] = at
                details.append(dict(stream=stream, task_class=first.task_class, brief_to_merge_s=at - first.at,
                                    deliveries=0, post_merge_deliveries=0))
    return retained, excluded, details


def _cohort_cost(
    conn: sqlite3.Connection, merges: dict[tuple[str, str], float], details: list[dict[str, Any]], cutoff: float,
) -> dict[str, Any]:
    details_by_stream = {row["stream"]: row for row in details}
    reasons: Counter[str] = Counter()
    classes: Counter[str] = Counter()
    modes: dict[tuple[str, str, str], dict[str, list[tuple[int, int]]]] = defaultdict(lambda: defaultdict(list))
    total = covered = input_sum = output_sum = 0
    columns = {row[1] for row in conn.execute("PRAGMA table_info(bridge_deliveries)")}
    mode = ("json_extract(CASE WHEN json_valid(d.session_snapshot_json) THEN d.session_snapshot_json END,'$.mode')"
            if "session_snapshot_json" in columns else "NULL")
    rows = conn.execute(
        f"SELECT d.delivery_id,d.stream_id,d.peer_id,{mode},r.appended_at,r.metadata_json,"
        "json_extract(CASE WHEN json_valid(m.detail) THEN m.detail END,'$.quota_invoked_at') "
        "FROM bridge_deliveries d JOIN records r ON r.record_id=d.record_id AND r.stream_id=d.stream_id "
        + invocation_marker_join("d.delivery_id") + "WHERE r.kind='prompt'"
    )
    for delivery_id, stream, peer, session_mode, appended, raw, invoked_at in rows:
        if stream not in details_by_stream:
            continue
        appended_at = _time(appended)
        if appended_at > cutoff:
            continue
        meta = json_object(raw)
        epoch = meta.get("workspace_generation")
        if not isinstance(epoch, str):
            continue
        merged_at = merges.get((stream, epoch))
        if merged_at is None:
            continue
        total += 1
        task_class = meta.get("task_class")
        task_class = task_class if isinstance(task_class, str) and task_class else "unclassified"
        classes[task_class] += 1
        detail = details_by_stream[stream]
        detail["deliveries"] += 1
        if appended_at > merged_at or (valid_observed_at(invoked_at) and invoked_at > merged_at):
            detail["post_merge_deliveries"] += 1
        input_tokens, output_tokens, reason = cohort_delivery_delta(conn, delivery_id, epoch)
        if input_tokens is None or output_tokens is None:
            reasons[reason or "meter_gap"] += 1
            continue
        input_sum += input_tokens
        output_sum += output_tokens
        covered += 1
        if session_mode in ("fresh", "resumed"):
            binding = meta.get("binding")
            binding = binding if isinstance(binding, str) and binding else "unclassified"
            modes[peer, binding, task_class][session_mode].append((input_tokens, output_tokens))
    comparisons = [
        dict(peer=peer, binding=binding, task_class=task_class,
             modes={name: dict(deliveries=len(pairs), input=sum(i for i, _ in pairs) / len(pairs),
                               output=sum(o for _, o in pairs) / len(pairs)) for name, pairs in by_mode.items()})
        for (peer, binding, task_class), by_mode in sorted(modes.items()) if len(by_mode) == 2
    ]
    return dict(deliveries_per_merged_stream=_rate(total, len(merges)), covered_input=input_sum, covered_output=output_sum,
                peer_input_per_merged_stream=_rate(input_sum, len(merges)) if covered == total else None,
                peer_output_per_merged_stream=_rate(output_sum, len(merges)) if covered == total else None,
                meter_coverage=dict(covered=covered, total=total), meter_excluded=dict(reasons),
                deliveries_by_class=dict(classes), fresh_resume_observations=comparisons)


def _read_transcripts(paths: Iterable[Path]) -> Iterable[Iterable[str]]:
    for path in paths:
        with path.open(encoding="utf-8") as source:
            yield source


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Frozen SQLite snapshot taken at the cutoff")
    parser.add_argument("--cutoff", required=True, help="Snapshot horizon as an ISO 8601 timestamp with UTC offset")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git worktree containing the pinned revision")
    parser.add_argument("--revision", required=True, help="Pinned commit hash for first-parent history")
    parser.add_argument("--transcript", type=Path, action="append", default=[], help="Retained Claude JSONL transcript")
    parser.add_argument("--generation", help="Recorded workspace generation for the supplied transcripts")
    parser.add_argument("--owner", help="Recorded caller owner for the supplied transcripts, if available")
    args = parser.parse_args(argv)
    if args.transcript and not args.generation:
        parser.error("--transcript requires its recorded --generation")
    try:
        cutoff = _time(args.cutoff)
        revision, history = first_parent_history(args.repo, args.revision)
        with closing(open_ask_snapshot(args.db.resolve())) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            prompts = _prompts(conn, cutoff)
            marks = Counter(prompt.mark or "unmarked" for prompt in prompts.values())
            merges, excluded, details = _merged_streams(prompts, history, cutoff)
            lead = _lead_cost(conn, prompts, _read_transcripts(args.transcript), args.generation, args.owner)
            cohort = _cohort_cost(conn, merges, details, cutoff)
    except (OSError, ValueError, OverflowError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"collaboration_score: {exc}\n")

    print(json.dumps(dict(
        cutoff=datetime.fromtimestamp(cutoff, UTC).isoformat(), revision=revision, streams=details,
        matched=len(merges), merged_streams=len(merges),
        mark_coverage=dict(covered=len(prompts) - marks["unmarked"], total=len(prompts)),
        **{mark: marks[mark] for mark in ("accepted", "rejected", "retried", "unmarked")},
        **{reason: excluded[reason] for reason in
           ("excluded_no_match", "excluded_multiple_matches", "excluded_predated", "excluded_restore")},
        **lead, **cohort,
    ), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
