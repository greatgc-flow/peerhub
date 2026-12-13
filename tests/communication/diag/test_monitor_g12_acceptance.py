"""A1 terminal oracle and disposable omission harness for Lane 1's pins.

Use TerminalCapture around the normal application entry point. Keep the
synthetic stores, virtual scheduler, and read/state probes in the Lane 1 pins.
For the omission run, bind each name in OMISSIONS to its pin and a one-site
SourceOmission in the corrected monitor implementation. Use an equally sized
set of source lines (for example, replace a standalone call with pass).
"""
from __future__ import annotations

import ast
import io
import os
import re
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import CodeType, FunctionType, ModuleType

import pytest

from peerhub import _console

ENTER = "\x1b[?1049h"
LEAVE = "\x1b[?1049l"
STOP = "AGY STOP"
GEOMETRIES = [(32, 2), (32, 5), (8, 2), (9, 2), (10, 2), (9, 1)]
CSI = re.compile(r"\x1b\[([0-?]*)([@-~])")
OSC_END = re.compile(r"\x07|\x1b\\")
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


@dataclass
class Screen:
    rows: list[list[str]]
    x: int = 0
    y: int = 0
    pending_wrap: bool = False


class Terminal:
    """Decode monitor's VT subset with a distinct saved primary screen.

    Resize crops/pads cells. The monitor clears on resize, so no model of
    host-specific resize reflow is needed for the asserted frames.
    """

    def __init__(self, width: int, height: int):
        assert width > 0 and height > 0
        self.width, self.height = width, height
        self.primary = Screen([self.blank() for _ in range(height)])
        self.alternate: Screen | None = None
        self.wrap = self.cursor_visible = True
        self.pending = ""

    def blank(self) -> list[str]:
        return [" "] * self.width

    @property
    def screen(self) -> Screen:
        return self.alternate if self.alternate is not None else self.primary

    def resize(self, width: int, height: int) -> None:
        if (width, height) == (self.width, self.height):
            return
        assert width > 0 and height > 0
        self.width, self.height = width, height
        for screen in (self.primary, self.alternate):
            if screen is None:
                continue
            screen.rows = [row[:width] + [" "] * max(0, width - len(row)) for row in screen.rows[:height]]
            screen.rows.extend(self.blank() for _ in range(height - len(screen.rows)))
            screen.x, screen.y = min(screen.x, width - 1), min(screen.y, height - 1)
            screen.pending_wrap = False

    def _linefeed(self) -> None:
        screen = self.screen
        screen.pending_wrap = False
        if screen.y == self.height - 1:
            screen.rows.pop(0)
            screen.rows.append(self.blank())
        else:
            screen.y += 1

    def _put(self, char: str) -> None:
        screen = self.screen
        if unicodedata.combining(char):
            x = screen.x if screen.pending_wrap else screen.x - 1
            if x >= 0:
                screen.rows[screen.y][x] += char
            return
        cells = 2 if unicodedata.east_asian_width(char) in ("W", "F") and self.width > 1 else 1
        if self.wrap and (screen.pending_wrap or screen.x + cells > self.width):
            screen.x = 0
            self._linefeed()
        if screen.x + cells > self.width:
            return
        screen.rows[screen.y][screen.x:screen.x + cells] = [char] + [""] * (cells - 1)
        end = screen.x + cells
        screen.x = min(self.width - 1, end)
        screen.pending_wrap = self.wrap and end == self.width

    def feed(self, data: str) -> None:
        data = self.pending + data
        self.pending = ""
        i = 0
        while i < len(data):
            char = data[i]
            screen = self.screen
            if char == "\x1b":
                end = self._escape(data, i)
                if end is None:
                    self.pending = data[i:]
                    return
                i = end
                continue
            if char == "\r":
                screen.x = 0
                screen.pending_wrap = False
            elif char == "\n":
                self._linefeed()
            elif char == "\b":
                screen.x = max(0, screen.x - 1)
                screen.pending_wrap = False
            elif not CONTROL.fullmatch(char):
                self._put(char)
            else:
                raise AssertionError(f"unexpected terminal control {char!r}")
            i += 1

    def _escape(self, data: str, start: int) -> int | None:
        prefix = data[start:start + 2]
        if prefix == "\x1b[":
            match = CSI.match(data, start)
            if match is None:
                return None
            self._csi(*match.groups())
            return match.end()
        if prefix == "\x1b]":
            # OSC links and titles occupy no cells.
            terminator = OSC_END.search(data, start + 2)
            return terminator.end() if terminator else None
        if prefix == "\x1b":
            return None
        raise AssertionError(f"unexpected terminal escape {prefix!r}")

    def _csi(self, params: str, final: str) -> None:
        if final in "hl":
            enabled = final == "h"
            if params == "?1049":
                if enabled and self.alternate is None:
                    self.alternate = Screen([self.blank() for _ in range(self.height)])
                elif not enabled:
                    self.alternate = None
            elif params == "?7":
                self.wrap = enabled
                self.screen.pending_wrap = False
            elif params == "?25":
                self.cursor_visible = enabled
            else:
                raise AssertionError(f"unexpected terminal mode {params!r}")
            return
        if final == "m":
            return
        screen = self.screen
        mode, *rest = [int(value or 0) for value in params.split(";")]
        count = mode or 1
        if final in "Hf":
            screen.y = min(self.height - 1, count - 1)
            screen.x = min(self.width - 1, (rest[0] or 1) - 1) if rest else 0
        elif final == "A":
            screen.y = max(0, screen.y - count)
        elif final == "B":
            screen.y = min(self.height - 1, screen.y + count)
        elif final == "C":
            screen.x = min(self.width - 1, screen.x + count)
        elif final == "D":
            screen.x = max(0, screen.x - count)
        elif final == "K":
            assert mode in (0, 1, 2)
            start = screen.x if mode == 0 else 0
            end = screen.x + 1 if mode == 1 else self.width
            screen.rows[screen.y][start:end] = [" "] * (end - start)
        elif final == "J":
            assert mode in (0, 1, 2)
            if mode == 0:
                screen.rows[screen.y][screen.x:] = [" "] * (self.width - screen.x)
                screen.rows[screen.y + 1:] = [self.blank() for _ in range(self.height - screen.y - 1)]
            elif mode == 1:
                screen.rows[:screen.y] = [self.blank() for _ in range(screen.y)]
                screen.rows[screen.y][:screen.x + 1] = [" "] * (screen.x + 1)
            else:
                screen.rows = [self.blank() for _ in range(self.height)]
        else:
            raise AssertionError(f"unexpected terminal CSI {params}{final}")
        screen.pending_wrap = False

    def visible(self) -> tuple[str, ...]:
        return tuple("".join(row).rstrip(" ") for row in self.screen.rows)


@dataclass(frozen=True)
class Write:
    stream: str
    text: str
    geometry: tuple[int, int]
    tty: bool


class CaptureStream(io.StringIO):
    def __init__(self, capture: TerminalCapture, stream: str, tty: bool):
        super().__init__()
        self.capture, self.stream, self.tty = capture, stream, tty

    def isatty(self) -> bool:
        return self.tty

    def write(self, text: str) -> int:
        self.capture.writes.append(Write(self.stream, text, self.capture.geometry, self.tty))
        return super().write(text)


class TerminalCapture:
    def __init__(self, geometry: tuple[int, int], *, stderr_tty: bool = True, stdout_tty: bool = True):
        self.initial_geometry = self.geometry = geometry
        self.writes: list[Write] = []
        self.stdout = CaptureStream(self, "stdout", stdout_tty)
        self.stderr = CaptureStream(self, "stderr", stderr_tty)

    def install(self, patch: pytest.MonkeyPatch) -> None:
        patch.setattr(sys, "stdout", self.stdout)
        patch.setattr(sys, "stderr", self.stderr)
        patch.setenv("TERM", "xterm")
        patch.setenv("NO_COLOR", "1")
        patch.setenv("PEERHUB_NO_LINKS", "1")
        patch.setattr(_console, "enable_vt", lambda: True)
        patch.setattr(_console, "_console_mode", lambda: None)
        patch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: self.geometry))
        patch.setattr(_console.shutil, "get_terminal_size", lambda *a: os.terminal_size(self.geometry))


@dataclass(frozen=True)
class DecodedWatch:
    live: tuple[str, ...] | None
    replay: str
    restored_stderr: str
    early_stderr: str
    final: tuple[str, ...]
    restored: bool


def decode_watch(capture: TerminalCapture, *, primary: str = "") -> DecodedWatch:
    terminal = Terminal(*capture.initial_geometry)
    terminal.feed(primary)
    live = None
    replay: list[str] = []
    early_stderr: list[str] = []
    restored_stderr: list[str] = []
    saw_stderr = False
    for event in capture.writes:
        terminal.resize(*event.geometry)
        data = event.text
        if event.stream == "stdout" and LEAVE in data:
            assert live is None, "multiple alternate-screen returns"
            before, _, data = data.partition(LEAVE)
            terminal.feed(before.replace("\n", "\r\n"))
            assert terminal.alternate is not None
            live = terminal.visible()
            terminal.feed(LEAVE)
        if event.stream == "stderr" and data:
            if live is None:
                early_stderr.append(data)
            else:
                saw_stderr = True
                restored_stderr.append(data)
        elif event.stream == "stdout" and live is not None and data:
            assert not saw_stderr, "stdout replay followed durable stderr"
            replay.append(data)
        if event.tty:
            # The shared TTY applies CR before LF. Raw LF semantics can be
            # exercised directly via Terminal.feed.
            terminal.feed(data.replace("\n", "\r\n"))
    assert not terminal.pending, f"incomplete terminal sequence {terminal.pending!r}"
    replay_text = "".join(replay)
    replay_text = replay_text.removeprefix(_console.AUTOWRAP).removeprefix("\x1b[0m").removeprefix("\x1b[?25h")
    return DecodedWatch(live, replay_text, "".join(restored_stderr), "".join(early_stderr),
                        terminal.visible(), terminal.alternate is None and terminal.wrap and terminal.cursor_visible)


class OmissionDetected(AssertionError):
    """A designated invariant failed after its positive preconditions held."""

    def __init__(self, invariant: str, detail: str):
        super().__init__(f"{invariant}: {detail}")
        self.invariant = invariant


def require(condition: bool, invariant: str, detail: str) -> None:
    if not condition:
        raise OmissionDetected(invariant, detail)


def assert_rejection(text: str, *, selected: Path, ignored: Path | None, schema: str, source: str = "explicit") -> None:
    """Check the durable report against the original exact path spellings."""
    text = text.replace("\r\n", "\n")
    require(not CONTROL.search(text), "durable_reporting", "embedded terminal control in diagnostic")
    require(str(selected) in text and schema in text and source in text.replace(str(selected), ""),
            "durable_reporting", "selected source, path or schema missing")
    if ignored is not None:
        assert selected != ignored
        require(str(ignored) in text and "ignored" in text.replace(str(ignored), "").lower(),
                "durable_reporting", "ignored path missing")
    else:
        require("ignored" not in text.replace(str(selected), "").lower(),
                "durable_reporting", "spurious ignored-environment warning")


def assert_stop(capture: TerminalCapture, *, detail: str, selected: Path, ignored: Path, schema: str) -> None:
    """Check live cells, replay bounds, raw stderr and shared final cells."""
    decoded = decode_watch(capture)
    width, height = capture.geometry
    usable = width >= len(STOP) + 1 and height >= 2
    expected = (STOP,) if usable else ()
    assert decoded.restored, "alternate screen, wrap or cursor not restored"
    assert decoded.live is not None, "no alternate-screen capture"
    if width == len(STOP) and height >= 2:
        require(not any(decoded.live) and not decoded.replay.strip(), "reserve_column", "paint or replay at exact width")
    require(decoded.live == expected + ("",) * (height - len(expected)), "priority_paint",
            f"unexpected live rows {decoded.live!r}")
    require(decoded.replay.strip("\r\n") == (STOP if usable else ""), "priority_paint",
            f"unbounded replay {decoded.replay!r}")
    assert detail and schema
    require(schema not in decoded.early_stderr and str(ignored) not in decoded.early_stderr,
            "durable_reporting", "schema or conflict reported before restoration")
    require(detail in decoded.restored_stderr and detail not in decoded.early_stderr,
            "agy_detail", "detailed AGY report missing after restoration")
    assert_rejection(decoded.restored_stderr, selected=selected, ignored=ignored, schema=schema)
    require(decoded.restored_stderr.splitlines()[-1:] == [STOP], "final_summary", "missing standalone last line")
    if usable and capture.stderr.tty:
        require(decoded.final.count(STOP) == 1, "final_summary", f"stop missing or duplicated in {decoded.final!r}")


OMISSIONS = (
    "dismiss_pane",       # Case 7: scrolled TOKENS must close and reset.
    "clear_retained",     # Case 7: real loaded page must be discarded.
    "reset_boundaries",   # Case 7: nonempty _asked must be reset independently.
    "suppress_warning",   # Case 8: proven visible failed-job warning must disappear.
    "durable_reporting",  # Case 7: compact-hidden ordinary conflict must be reported.
    "priority_paint",     # Cases 9–20: ordinary layout must yield to the stop row.
    "agy_detail",         # Cases 9–20: full policy diagnostic must follow restoration.
    "final_summary",      # Cases 9–20: long diagnostics must scroll out earlier replay.
    "reserve_column",     # Cases 9–20: eight columns must suppress live row and replay.
    "scheduler_guard",    # Cases 22–25: independently due peer must not start on rejection.
)


@dataclass(frozen=True)
class SourceOmission:
    """One unique, literal edit inside the named top-level implementation."""

    function: str
    before: str
    after: str

    def code(self, module: ModuleType) -> tuple[FunctionType, CodeType]:
        function = getattr(module, self.function)
        assert isinstance(function, FunctionType) and function.__module__ == module.__name__
        source = Path(function.__code__.co_filename)
        original = source.read_text(encoding="utf-8")
        assert self.before and self.before != self.after and original.count(self.before) == 1, self
        start = original.index(self.before)
        changed = original.replace(self.before, self.after, 1)

        # Literal omissions retain line count, keeping unrelated code objects
        # and traceback positions stable.
        assert self.before.count("\n") == self.after.count("\n"), self

        def top_level(text: str) -> dict[str, CodeType]:
            return {code.co_name: code for code in compile(text, str(source), "exec", dont_inherit=True).co_consts
                    if isinstance(code, CodeType)}

        old, new = top_level(original), top_level(changed)
        baseline, mutant = old.pop(self.function), new.pop(self.function)
        assert old == new, "omission changed another top-level function"
        assert baseline != mutant, "omission did not change target code"
        # Nested helpers are part of the enclosing watch implementation.
        definition = next(node for node in ast.parse(original).body
                          if isinstance(node, ast.FunctionDef) and node.name == self.function)
        first_line = original.count("\n", 0, start) + 1
        end_line = first_line + self.before.rstrip("\n").count("\n")
        assert definition.end_lineno is not None and definition.lineno <= first_line <= end_line <= definition.end_lineno
        return function, mutant


@dataclass(frozen=True)
class OmissionCase:
    edit: SourceOmission
    pin: Callable[[], None]


def qualify_omissions(module: ModuleType, cases: dict[str, OmissionCase], patch: pytest.MonkeyPatch) -> None:
    """Run clean pins first, then require the designated failure per variant.

    Each pin creates fresh fixture state, establishes its positive
    preconditions with plain assertions, then uses require for the invariant
    under test. The edit takes effect in memory, including for existing imports.
    """
    assert set(cases) == set(OMISSIONS)
    for name in OMISSIONS:
        cases[name].pin()
    for name in OMISSIONS:
        case = cases[name]
        function, code = case.edit.code(module)
        with patch.context() as variant:
            variant.setattr(function, "__code__", code)
            with pytest.raises(OmissionDetected) as failure:
                case.pin()
            assert failure.value.invariant == name


SYNTHETIC_ROOT = Path(Path(__file__).anchor) / "synthetic"
SELECTED = SYNTHETIC_ROOT / "Team  A/selected workspace with a long identity/.peerhub/core.db"
IGNORED = SYNTHETIC_ROOT / "Team  B/ignored workspace with a distinct identity/.peerhub/core.db"
SCHEMA = "Unsupported database schema"
DETAIL = "AGY account observation consumed tokens despite policy"
CONFLICT = f"{SCHEMA}\nselected explicit: {SELECTED}\nignored environment: {IGNORED}\n"


def assert_restored_rejection(
    capture: TerminalCapture, *, selected: Path, ignored: Path | None, schema: str, trace_prefix: str = ""
) -> None:
    """Check ordinary watch reporting after replay and optional trace drainage."""
    decoded = decode_watch(capture)
    assert decoded.restored and decoded.live is not None
    require(schema not in decoded.early_stderr, "durable_reporting", "schema was emitted before restoration")
    text = decoded.restored_stderr
    if trace_prefix:
        assert text.startswith(trace_prefix), "trace was not drained before rejection reporting"
        text = text.removeprefix(trace_prefix)
    assert_rejection(text, selected=selected, ignored=ignored, schema=schema)


def test_decoder_handles_clamping_wrap_and_exact_width_erase():
    terminal = Terminal(9, 2)
    terminal.feed("123456789\x1b[K")
    assert terminal.visible() == ("12345678", "")
    assert (terminal.screen.x, terminal.screen.y) == (8, 0)
    terminal.feed("\x1b[99;99H!")
    assert terminal.visible() == ("12345678", "        !")
    terminal.feed("X")
    assert terminal.visible() == ("        !", "X")
    terminal.feed("\nY")
    assert terminal.visible() == ("X", " Y")
    terminal.feed("\rZ")
    assert terminal.visible() == ("X", "ZY")


def test_decoder_restores_primary_cursor_and_hides_split_osc():
    terminal = Terminal(20, 3)
    terminal.feed("primary\x1b[2;4H\x1b[?10")
    terminal.feed("49h\x1b[?7l\x1b]8;;https://fixture.invalid\x1b")
    terminal.feed("\\HISTORY\x1b]8;;\x07")
    assert terminal.visible() == ("HISTORY", "", "")
    terminal.feed(LEAVE + _console.AUTOWRAP + "replay")
    assert terminal.visible() == ("primary", "   replay", "")


def assert_short_repaint(terminal: Terminal) -> None:
    assert terminal.visible() == ("short", "unchanged"), f"stale cells survived: {terminal.visible()!r}"


def test_decoder_detects_omitted_erase():
    terminal = Terminal(24, 2)
    terminal.feed(ENTER + _console.NO_AUTOWRAP + "historical marker\x1b[2;1Hunchanged")
    assert terminal.visible() == ("historical marker", "unchanged")
    terminal.feed("\x1b[1;1Hshort")
    with pytest.raises(AssertionError, match="shortrical marker"):
        assert_short_repaint(terminal)
    terminal.feed("\x1b[K")
    assert_short_repaint(terminal)


def test_real_writer_repaints_only_changed_row_and_clears_tail(monkeypatch):
    capture = TerminalCapture((24, 3))
    capture.install(monkeypatch)
    output = _console.FrameOutput(anchor_rows=True)
    assert output.write("historical marker\nunchanged\nold tail")
    assert output.write("short\nunchanged\nold tail")
    assert capture.writes[-1].text == "\x1b[1;1Hshort\x1b[K"
    assert output.write("short\nunchanged")
    output.close()
    decoded = decode_watch(capture, primary="prompt\r\n")
    assert decoded.live == ("short", "unchanged", "")
    assert decoded.replay == "short\nunchanged"
    assert decoded.final == ("prompt", "short", "unchanged")
    assert decoded.restored


def stop_fixture(patch: pytest.MonkeyPatch, geometry: tuple[int, int], *, stderr_tty: bool = True,
                 omit: str = "", ordinary_footer: bool = False) -> TerminalCapture:
    capture = TerminalCapture((120, 20), stderr_tty=stderr_tty)
    capture.install(patch)
    output = _console.FrameOutput(anchor_rows=True)
    output.write("historical marker\nold footer")
    active = Terminal(*capture.initial_geometry)
    active.feed(capture.stdout.getvalue())
    assert active.visible()[:2] == ("historical marker", "old footer")
    capture.geometry = geometry
    width, height = geometry
    min_width = 8 if omit == "reserve_column" else 9
    live = STOP if width >= min_width and height >= 2 else ""
    output.write(f"› {live}" if omit == "priority_paint" else live)
    if ordinary_footer:
        output.last_frame += "\nordinary footer"
    output.close()
    if omit != "agy_detail":
        print(DETAIL, file=sys.stderr)
    print(CONFLICT, end="", file=sys.stderr)
    if omit != "final_summary":
        print(STOP, file=sys.stderr)
    return capture


@pytest.mark.parametrize("geometry", GEOMETRIES)
@pytest.mark.parametrize("stderr_tty", [True, False], ids=["shared", "redirected"])
def test_stop_oracle_at_all_a1_geometries(monkeypatch, geometry, stderr_tty):
    capture = stop_fixture(monkeypatch, geometry, stderr_tty=stderr_tty)
    assert_stop(capture, detail=DETAIL, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)
    assert capture.stderr.getvalue() == f"{DETAIL}\n{CONFLICT}{STOP}\n"


def test_long_transcript_scrolls_out_replayed_stop_without_summary(monkeypatch):
    capture = stop_fixture(monkeypatch, (9, 2), omit="final_summary", ordinary_footer=True)
    decoded = decode_watch(capture)
    assert decoded.live == (STOP, "")
    assert decoded.replay == f"{STOP}\nordinary footer"
    assert STOP not in decoded.final
    assert_rejection(decoded.restored_stderr, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)
    with pytest.raises(OmissionDetected, match="priority_paint"):
        assert_stop(capture, detail=DETAIL, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)
    with monkeypatch.context() as patch:
        capture = stop_fixture(patch, (9, 2), omit="final_summary")
    assert decode_watch(capture).replay == STOP and STOP not in decode_watch(capture).final
    with pytest.raises(OmissionDetected, match="final_summary"):
        assert_stop(capture, detail=DETAIL, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)


@pytest.mark.parametrize(("omit", "geometry"), [
    ("priority_paint", (32, 2)), ("agy_detail", (9, 2)), ("reserve_column", (8, 2)),
])
def test_stop_oracle_rejects_independent_terminal_omissions(monkeypatch, omit, geometry):
    capture = stop_fixture(monkeypatch, geometry, omit=omit)
    with pytest.raises(OmissionDetected, match=omit):
        assert_stop(capture, detail=DETAIL, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)


def test_ordinary_restored_report_requires_full_path_and_clean_controls(monkeypatch):
    capture = TerminalCapture((32, 2))
    capture.install(monkeypatch)
    output = _console.FrameOutput(anchor_rows=True)
    output.write("DB Team A\ncompact footer")
    output.close()
    trace = '{"event":"test trace"}\n'
    print(trace + CONFLICT, end="", file=sys.stderr)
    decoded = decode_watch(capture)
    assert decoded.live == ("DB Team A", "compact footer")
    assert str(SELECTED) not in decoded.replay and str(IGNORED) not in decoded.replay
    assert_restored_rejection(capture, selected=SELECTED, ignored=IGNORED, schema=SCHEMA, trace_prefix=trace)
    for defective in (CONFLICT.replace("Team  B", "Team B"), CONFLICT + "\x1b[0m"):
        with pytest.raises(OmissionDetected, match="durable_reporting"):
            assert_rejection(defective, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)
    with pytest.raises(OmissionDetected, match="durable_reporting"):
        assert_rejection(trace, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)
    assert_rejection(CONFLICT.split("ignored environment:")[0], selected=SELECTED, ignored=None, schema=SCHEMA)
    with pytest.raises(OmissionDetected, match="spurious ignored-environment warning"):
        assert_rejection(CONFLICT, selected=SELECTED, ignored=None, schema=SCHEMA)


def test_shared_stderr_written_before_restore_cannot_count_as_durable(monkeypatch):
    capture = TerminalCapture((32, 2))
    capture.install(monkeypatch)
    output = _console.FrameOutput(anchor_rows=True)
    output.write("DB Team A")
    print(CONFLICT, end="", file=sys.stderr)
    output.close()
    assert capture.stderr.getvalue() == CONFLICT
    decoded = decode_watch(capture)
    assert decoded.early_stderr == CONFLICT and not decoded.restored_stderr
    with pytest.raises(OmissionDetected, match="durable_reporting"):
        assert_restored_rejection(capture, selected=SELECTED, ignored=IGNORED, schema=SCHEMA)


def omission_subject() -> dict[str, bool]:
    # Distinct edit sites exercise single-function mutation and independence.
    return {
        "dismiss_pane": True,
        "clear_retained": True,
        "reset_boundaries": True,
        "suppress_warning": True,
        "durable_reporting": True,
        "priority_paint": True,
        "agy_detail": True,
        "final_summary": True,
        "reserve_column": True,
        "scheduler_guard": True,
    }


def test_omission_harness_runs_clean_pins_then_ten_independent_variants(monkeypatch):
    runs = []

    def pin(name: str) -> None:
        result = omission_subject()
        runs.append(name)
        assert all(value for key, value in result.items() if key != name)
        require(result[name], name, "target behavior omitted")

    cases = {
        name: OmissionCase(
            SourceOmission("omission_subject", f'        "{name}": True,', f'        "{name}": False,'),
            lambda name=name: pin(name),
        )
        for name in OMISSIONS
    }
    qualify_omissions(sys.modules[__name__], cases, monkeypatch)
    assert runs == list(OMISSIONS) * 2
    assert all(omission_subject().values())


@pytest.mark.parametrize("failure", ["setup", "wrong invariant", "survived"])
def test_omission_harness_rejects_unqualified_results(monkeypatch, failure):
    name = OMISSIONS[0]

    def pin() -> None:
        if not omission_subject()[name]:
            if failure == "setup":
                raise AssertionError("precondition")
            if failure == "wrong invariant":
                require(False, OMISSIONS[1], "wrong assertion")

    cases = {
        invariant: OmissionCase(SourceOmission(
            "omission_subject", f'        "{invariant}": True,', f'        "{invariant}": False,'
        ), pin)
        for invariant in OMISSIONS
    }
    if failure == "survived":
        with pytest.raises(pytest.fail.Exception, match="DID NOT RAISE"):
            qualify_omissions(sys.modules[__name__], cases, monkeypatch)
    else:
        with pytest.raises(AssertionError, match="precondition" if failure == "setup" else name):
            qualify_omissions(sys.modules[__name__], cases, monkeypatch)
    assert all(omission_subject().values())


def terminal_pilot() -> None:
    """Attended synthetic check of the host's live cells and restoration."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("Run the terminal pilot with a live stdin and stdout")
    output = _console.FrameOutput(anchor_rows=True)
    if not output.live:
        raise SystemExit("The terminal pilot requires VT output")
    try:
        output.write("historical marker\nordinary footer")
        input()  # The operator resizes before the stop paint.
        width, height = output.geometry()
        output.write(STOP if width >= 9 and height >= 2 else "")
        input()  # Observe the live row or cleared screen before restoration.
    finally:
        output.close()
    print(f"\n{DETAIL}\n{CONFLICT}{STOP}", file=sys.stderr, flush=True)
    input()  # Observe the shared terminal before a shell prompt can scroll it.
