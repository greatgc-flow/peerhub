"""Claude Code CLI arguments and terminal output."""
from __future__ import annotations

from typing import Any, cast

from peerhub.extensions.adapters.common import ProviderSpec, consistent_session_id, json_lines, usage_fields
from peerhub.extensions.adapters.process import ProcessResult


# #545: CLAUDE_CODE_DISABLE_BACKGROUND_TASKS removes run_in_background from Bash (Claude Code 2.1.334).
# Keep the foreground reminder and background-request detection as backstops because nothing wakes an ended headless turn.
HEADLESS_NOTE = ("This is a headless run: nothing wakes you after your turn ends. Run every command in the foreground, "
                 "never use run_in_background or wait for a background-task notification, and finish the work in this turn. "
                 "The working directory is already the workspace: start no command with `cd`, because the allow rules "
                 "deny a compound command.")
BACKGROUND_CAUSE = "the run requested a background task (it may have been denied), and a headless turn cannot wait for one"
_BACKGROUND_TOOLS = ("Monitor",)  # tools that only wait for a background task


def requests_background_task(event: dict[str, Any]) -> bool:
    """True when an assistant message of the stream requests a tool in the background (`run_in_background: true`).
    The request is the evidence: the stream does not say whether the tool was allowed to start it."""
    message = event.get("message")
    content: Any = cast("dict[str, Any]", message).get("content") if event.get("type") == "assistant" and isinstance(message, dict) else None
    for block in cast("list[Any]", content) if isinstance(content, list) else []:
        if isinstance(block, dict) and cast("dict[str, Any]", block).get("type") == "tool_use":
            tool_input: Any = cast("dict[str, Any]", block).get("input")
            if cast("dict[str, Any]", block).get("name") in _BACKGROUND_TOOLS or (
                    isinstance(tool_input, dict) and cast("dict[str, Any]", tool_input).get("run_in_background") is True):
                return True
    return False


class CcSpec(ProviderSpec):
    brief_tools = "Use tools named in your grant."
    kind, binary, resume_flag, stdin_prompt = "cc", "claude", "--resume", True
    can_resume = True
    workspace_access, read_only_isolation = "write", "provider_policy"  # headless deny-by-default permissions: a policy, not a sandbox
    win_names, session_source = ("claude.cmd", "claude.exe"), "cc.result.session_id"
    launch_env = {"DISABLE_AUTOUPDATER": "1"}  # R-cli-no-self-update (Claude Code env docs)
    turn_env = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    turn_args = ("--strict-mcp-config", "--disable-slash-commands")
    nonpersistent_option = "no_session_persistence"
    option_turn_args = {
        "no_chrome": ("--no-chrome",),
        "setting_sources": ("--setting-sources", "project,local"),
        "restricted": ("--restricted",),
        nonpersistent_option: ("--no-session-persistence",),
    }
    option_turn_env = {"disable_claude_mds": {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}}
    ping_option_names = frozenset({"no_chrome"})

    background_cause = BACKGROUND_CAUSE

    def applicable_options(self, options: frozenset[str], *, writable: bool, task_class: str | None,
                           file_only: bool = False) -> frozenset[str]:
        options = super().applicable_options(options, writable=writable, task_class=task_class, file_only=file_only)
        if writable or not (task_class == "vote" or (task_class == "review" and file_only)):
            return options - {"restricted"}
        # Restricted mode ignores project/local settings, so record only the switch that takes effect.
        return options - {"setting_sources"} if "restricted" in options else options

    def supported_profile_efforts(self, model: str) -> frozenset[str] | None:
        # The 2026-12-01 live check records flag acceptance on these models. The CLI does
        # not attest to the actual budget used by a turn.
        if model in {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"}:
            return frozenset({"low", "medium", "high", "xhigh", "max"})
        return None

    def requests_background_task(self, event: dict[str, Any]) -> bool:
        return requests_background_task(event)

    def exit_excerpt_source(self, res: ProcessResult) -> bytes:
        source = super().exit_excerpt_source(res)
        first, _, rest = source.lstrip().partition(b"\n")
        events = json_lines(first.decode("utf-8", "replace"))
        if events and events[0].get("type") == "system" and events[0].get("subtype") == "init":
            return rest.lstrip()
        return source

    def argv(self, model: str | None, effort: str | None, prompt: str, writable: bool = False,
             vendor_session_id: str | None = None, *, options: frozenset[str] = frozenset(),
             add_dirs: tuple[str, ...] = ()) -> list[str]:
        a = ["-p", "-", "--output-format", "stream-json", "--verbose", *self.model_turn_args(options)]
        if vendor_session_id is not None:
            a += ["--resume", vendor_session_id]
        if model:
            a += ["--model", model]
        if effort:
            a += ["--effort", effort]
        if writable:
            a += ["--permission-mode", "acceptEdits"]
        for directory in add_dirs:
            a += ["--add-dir", directory]
        return [*a, "--append-system-prompt", HEADLESS_NOTE]

    def parse(self, stdout: str) -> str:
        results = [e for e in json_lines(stdout) if e.get("type") == "result"]
        if not results:
            raise ValueError("no result record in cc output")
        r = results[-1]
        if r.get("is_error") is not False:  # explicit completion needs an explicit is_error=false (absent/true/other = not success)
            raise ValueError("cc result is not explicitly is_error=false")
        if r.get("subtype", "success") != "success":
            raise ValueError(f"cc result subtype {r.get('subtype')!r} is not success")
        if not isinstance(r.get("result"), str):
            raise ValueError("cc result is not text")
        return cast(str, r["result"])

    def parse_session_id(self, stdout: str) -> str | None:
        events = json_lines(stdout)
        results = [e for e in events if e.get("type") == "result"]
        successful = [e for e in results if e.get("is_error") is False and e.get("subtype", "success") == "success"]
        return consistent_session_id(events, "session_id", successful[-1].get("session_id") if successful else None)

    def parse_usage(self, stdout: str) -> dict[str, int] | None:
        results = [e for e in json_lines(stdout) if e.get("type") == "result"]
        usage = results[-1].get("usage") if results else None
        counters = usage_fields(usage, {"input_tokens": "input_tokens", "cached_input_tokens": "cache_read_input_tokens",
                                         "cache_write_tokens": "cache_creation_input_tokens", "output_tokens": "output_tokens"})
        if counters is not None:
            # Claude reports uncached input separately; all three counters are needed for total input.
            if all(key in counters for key in ("input_tokens", "cached_input_tokens", "cache_write_tokens")):
                counters["input_tokens"] += counters["cached_input_tokens"] + counters["cache_write_tokens"]
            else:
                counters.pop("input_tokens", None)
        return counters or None


_CC_DENIAL_DETAIL_KEYS = ("command", "file_path", "path", "pattern", "url")
MAX_CC_DENIALS = 20
CC_DENIAL_CHARS = 120


def cc_permission_denials(stdout: str) -> list[str]:
    """`cc_result_denials` of the final result event in `stdout`."""
    results = [e for e in json_lines(stdout) if e.get("type") == "result"]
    return cc_result_denials(results[-1] if results else None)


def cc_result_denials(result: dict[str, Any] | None) -> list[str]:
    """`Tool: detail` strings for the tool calls cc auto-denied (`result.permission_denials`), order-preserving, de-duplicated (#303).

    Strings are raw: the caller must redact (Sanitizer.clean) BEFORE truncating to CC_DENIAL_CHARS.
    """
    denials: Any = result.get("permission_denials") if result else None
    out: list[str] = []
    for item in cast("list[Any]", denials) if isinstance(denials, list) else []:
        if not isinstance(item, dict):
            continue
        entry = cast("dict[str, Any]", item)
        tool: Any = entry.get("tool_name")
        if not isinstance(tool, str) or not tool:
            continue
        tool_input: Any = entry.get("tool_input")
        detail = ""
        if isinstance(tool_input, dict):
            for key in _CC_DENIAL_DETAIL_KEYS:
                value: Any = cast("dict[str, Any]", tool_input).get(key)
                if isinstance(value, str) and value:
                    detail = value
                    break
        text = f"{tool}: {detail}" if detail else tool
        if text not in out:
            out.append(text)
        if len(out) >= MAX_CC_DENIALS:
            break
    return out
