"""Codex CLI arguments and terminal output."""
from __future__ import annotations

import json
import re
from typing import Any, cast

from peerhub.extensions.adapters.common import ProviderSpec, catalog_slug, consistent_session_id, json_lines, usage_fields
from peerhub.extensions.adapters.process import ProcessResult, decode_stderr

# codex retries a broken stream and says so in an `error` event: `Reconnecting... 2/5 (<the failure>)`. That is a progress
# notice, not the end: the turn may still complete, and when it does not the failure inside is the cause.
_RECONNECT = re.compile(r"Reconnecting\.\.\.\s+(\d+)\s*/\s*(\d+)(?:\s+\((.*?)\)?)?\s*$", re.DOTALL)
_CONNECTION_BREAK = re.compile(r"stream\s+disconnected|connection\s+(?:reset|closed|lost)|error\s+sending\s+request", re.IGNORECASE)
_CONTENT_FILTER_PREFIX = "This content was flagged for possible cybersecurity risk."
_CONTENT_FILTER_CAUSE = "the provider's content filter blocked the request"


def _error_message(event: dict[str, Any]) -> str | None:
    msg: Any = event.get("message")
    if not msg and isinstance(event.get("error"), dict):
        msg = cast("dict[str, Any]", event["error"]).get("message")
    return msg if isinstance(msg, str) else None


class CxSpec(ProviderSpec):
    brief_tools = "Use granted shell reads and named tests only."
    kind, binary, resume_flag, stdin_prompt = "cx", "codex", "resume", True
    can_resume = True
    workspace_access, read_only_isolation = "write", "os_sandbox"  # `-s read-only` is a Codex OS sandbox
    win_names, session_source = ("codex.cmd", "codex.exe"), "cx.thread.started"
    catalog_args = ("debug", "models")
    # R-cli-no-self-update: the startup update check is a config key; `-c` overrides it for this launch only.
    launch_args = ("-c", "check_for_update_on_startup=false")
    option_launch_args = {"disable_analytics": ("-c", "analytics.enabled=false")}
    nonpersistent_option = "ephemeral"
    option_turn_args = {
        "disable_workspace_network": ("-c", "sandbox_workspace_write.network_access=false"),
        nonpersistent_option: ("--ephemeral",),
        "bounded_retries": ("--disable", "unbounded_connection_retries"),
    }
    add_dir_needs_write = True
    turn_args = (
        "--disable", "apps",
        "--disable", "plugins",
        "--disable", "browser_use",
        "--disable", "computer_use",
        "--disable", "image_generation",
        "--disable", "tool_suggest",
    )
    reset_credit_rule = ("Codex reset credit: a used credit restarts the window at use; "
                         "next reset = use time + window length (X-7D, 2026-12-01 capture, #546).")

    def parse_model_catalog(self, stdout: str, stderr: str) -> dict[str, frozenset[str] | None]:
        payload: object = json.JSONDecoder().raw_decode(stdout.lstrip())[0] if stdout.strip() else {}
        entries = cast(dict[str, object], payload).get("models") if isinstance(payload, dict) else None
        models: dict[str, frozenset[str] | None] = {}
        for entry in cast(list[object], entries) if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            row = cast(dict[str, object], entry)
            slug = catalog_slug(row.get("slug"))
            if slug is None or row.get("visibility") == "hide":
                continue
            levels = row.get("supported_reasoning_levels")
            efforts: set[str] = set()
            for level in cast(list[object], levels) if isinstance(levels, list) else []:
                if isinstance(level, dict) and isinstance(effort := cast(dict[str, object], level).get("effort"), str):
                    efforts.add(effort)
            models[slug] = frozenset(efforts) if efforts else None
        return models

    def applicable_options(self, options: frozenset[str], *, writable: bool, task_class: str | None,
                           file_only: bool = False) -> frozenset[str]:
        options = super().applicable_options(options, writable=writable, task_class=task_class, file_only=file_only)
        return options if writable else options - {"disable_workspace_network"}

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = ()) -> list[str]:
        if vendor_session_id is not None:
            # exec resume does not accept -s; sandbox is configured via -c sandbox_mode=...
            sandbox = "workspace-write" if writable else "read-only"
            a = ["exec", "resume", vendor_session_id, "--skip-git-repo-check", "-c", f'sandbox_mode="{sandbox}"']
        else:
            a = ["exec", "--skip-git-repo-check", "-s", "workspace-write" if writable else "read-only"]
        if model:
            a += ["-m", model]
        if effort:
            a += ["-c", f"model_reasoning_effort={effort}"]
        if add_dirs:
            if vendor_session_id is not None:
                a += ["-c", "sandbox_workspace_write.writable_roots=" + json.dumps(list(add_dirs))]
            else:
                for directory in add_dirs:
                    a += ["--add-dir", directory]
        return [*a, *self.model_turn_args(options), "--json", "-"]

    def enforces_read_only(self, argv: list[str]) -> bool:
        return (argv[:4] == ["exec", "--skip-git-repo-check", "-s", "read-only"]
                and argv.count("-s") == 1
                and not any(arg.startswith(("--sandbox", "--add-dir", "--yolo", "--full-auto", "--dangerously",
                                            "sandbox_mode=", "sandbox_workspace_write.")) for arg in argv))

    def refusal_before_work(self, res: ProcessResult, model: str | None) -> dict[str, Any] | None:
        if res.returncode is None or res.returncode <= 0 or res.output_truncated or res.stdout_truncated:
            return None
        if not decode_stderr(res.stderr).lstrip().startswith(_CONTENT_FILTER_PREFIX):
            return None
        try:
            stdout = res.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None
        events = json_lines(stdout)
        # A thread announcement only sets up the session. Any other or unreadable output leaves work uncertain.
        if len(events) != sum(bool(line.strip()) for line in stdout.split("\n")) or any(
                event.get("type") != "thread.started" for event in events):
            return None
        return {"reason": "content_filter", "reset_time": None, "message": _CONTENT_FILTER_CAUSE}

    def retry_notice(self, message: str) -> str | None:
        found = _RECONNECT.match(message.strip())
        return None if found is None else (found.group(3) or "").strip()

    def stop_cause(self, text: str) -> str | None:
        if text.lstrip().startswith(_CONTENT_FILTER_PREFIX):
            return _CONTENT_FILTER_CAUSE
        found = _RECONNECT.match(text.strip())
        if found is not None:
            return f"the provider connection broke and cx was still reconnecting at attempt {found.group(1)} of {found.group(2)}"
        return "the provider connection broke before the reply completed" if _CONNECTION_BREAK.search(text) else None

    def parse(self, stdout: str) -> str:
        events = json_lines(stdout)
        for e in events:
            if e.get("type") in ("turn.failed", "error"):
                message = _error_message(e)
                if e.get("type") == "error" and message is not None and self.retry_notice(message) is not None:
                    continue  # a retry notice: only what follows decides
                raise ValueError(f"cx reported {e.get('type')}")
        activity_indices = [
            i for i, e in enumerate(events)
            if e.get("type") in ("turn.started", "item.started", "item.updated", "item.completed")
        ]
        if not activity_indices:
            raise ValueError("no agent_message in cx output")
        latest_activity = max(activity_indices)
        if not any(e.get("type") == "turn.completed" for e in events[latest_activity + 1:]):
            raise ValueError("cx output has no turn.completed after the latest activity (incomplete)")

        msgs = [e["item"]["text"] for e in events if e.get("type") == "item.completed" and isinstance(e.get("item"), dict)
                and e["item"].get("type") == "agent_message" and isinstance(e["item"].get("text"), str)]
        if not msgs:
            return ""
        phase_msgs = [e["item"]["text"] for e in events if e.get("type") == "item.completed" and isinstance(e.get("item"), dict)
                      and e["item"].get("type") == "agent_message" and e["item"].get("phase") == "final" and isinstance(e["item"].get("text"), str)]
        if phase_msgs:
            return "\n".join(phase_msgs)
        return "\n".join(msgs)

    def parse_session_id(self, stdout: str) -> str | None:
        events = json_lines(stdout)
        started = [e for e in events if e.get("type") == "thread.started"]
        return consistent_session_id(events, "thread_id", started[-1].get("thread_id") if started else None)

    def parse_usage(self, stdout: str) -> dict[str, int] | None:
        # On resumed threads these are raw cumulative counters; the Bridge will store baselines.
        results = [e for e in json_lines(stdout) if e.get("type") == "turn.completed"]
        return usage_fields(results[-1].get("usage") if results else None,
                             {"input_tokens": "input_tokens", "cached_input_tokens": "cached_input_tokens",
                              "cache_write_tokens": "cache_write_input_tokens", "output_tokens": "output_tokens"})
