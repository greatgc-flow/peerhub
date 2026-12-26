"""Bounded subprocess runner (extension side). Explicit argv, never a shell; bounded time and output."""
from __future__ import annotations

import io
import ntpath
import os
import queue
import re
import select
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence, cast

from peerhub._model_config import (CONTAINED_EXIT_CONFIRMATION_SECONDS, NATIVE_DISPLAY_SECONDS, NATIVE_DRAIN_SECONDS,
                                   NATIVE_EXIT_CONFIRMATION_SECONDS, NATIVE_POLL_SECONDS, NATIVE_REAP_SECONDS, packaged_total_seconds, positive_seconds, without_batch_timeout)
from peerhub.core.helper_python import isolated_base_interpreter
from peerhub.extensions import win_job
from peerhub.extensions.adapters.structured import VERDICT_SCHEMA_JSON
from peerhub.extensions.process_tree import DeadlineSession, descendants_stopped, kill_process_tree, snapshot_descendants

DEFAULT_TIMEOUT_S = packaged_total_seconds()
DEFAULT_MAX_BYTES = 1_048_576
STDIN_CHUNK = 65_536
_ACTIVITY_SAMPLE_SECONDS = 5.0
_CMD_UNSAFE = set('&|<>^%"\r\n\0!')
_CMD_SCHEMA_CHARS = re.compile(r'[A-Za-z0-9{}\[\]",:]+')

# The pipe's write end belongs only to the ask. EOF means the ask died before approval.
_WAIT_FOR_LAUNCH = (
    "import os, sys\n"
    "gate, status = map(int, sys.argv[1:3])\n"
    "os.set_inheritable(status, False)\n"
    "allowed = os.read(gate, 1) == b'1'\n"
    "os.close(gate)\n"
    "if not allowed: sys.exit(125)\n"
    "try:\n"
    "    os.execvpe(sys.argv[3], sys.argv[3:], os.environ)\n"
    "except OSError as exc:\n"
    "    os.write(status, str(exc.strerror or exc).encode('utf-8', 'replace')[:1024])\n"
    "    sys.exit(126)\n"
)

# Keep the Linux session identity while any provider descendant remains in it.
_LINUX_WAIT_FOR_LAUNCH = (
    "import os, subprocess, sys, time\n"
    "gate, status = map(int, sys.argv[1:3])\n"
    "allowed = os.read(gate, 1) == b'1'\n"
    "os.close(gate)\n"
    "if not allowed: sys.exit(125)\n"
    "try:\n"
    "    child = subprocess.Popen(sys.argv[3:])\n"
    "except OSError as exc:\n"
    "    os.write(status, str(exc.strerror or exc).encode('utf-8', 'replace')[:1024])\n"
    "    sys.exit(126)\n"
    "os.close(status)\n"
    "code = child.wait()\n"
    "leader = os.getpid()\n"
    "def has_members():\n"
    "    for pid in os.listdir('/proc'):\n"
    "        if not pid.isdecimal() or int(pid) == leader: continue\n"
    "        try:\n"
    "            with open('/proc/' + pid + '/stat', 'rb') as stat:\n"
    "                fields = stat.read().rsplit(b')', 1)[1].split()\n"
    "            if int(fields[3]) == leader and fields[0] not in (b'Z', b'X'): return True\n"
    "        except (FileNotFoundError, ProcessLookupError, PermissionError):\n"
    "            continue\n"
    "    return False\n"
    "while has_members(): time.sleep(0.05)\n"
    "sys.exit(code)\n"
)


class SpawnFailure(OSError):
    """The OS rejected the launch, directly or through the supervised exec status pipe."""


class WorkerStartFailure(RuntimeError):
    """A process was spawned but its I/O workers could not start."""


class LaunchDeadlineExpired(TimeoutError):
    """The total deadline expired before the launch handshake completed."""


@dataclass(frozen=True)
class ProcessResult:
    pid: int
    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    output_exceeded: bool
    duration_s: float
    silence_timed_out: bool = False
    aborted: bool = False
    termination_confirmed: bool | None = None
    output_truncated: bool = False
    stdout_truncated: bool = False
    drain_timed_out: bool = False
    display_truncated: bool = False
    parser_failed: bool = False
    stdin_state: str = "none"  # none | pending | complete | short | broken | error | withheld
    stdin_bytes_written: int = 0
    stdout_eof: bool = True
    stderr_eof: bool = True
    tree_exited: bool = False


def _write_some(stdin: Any, view: memoryview) -> int | None:
    """The one stdin write seam: an unbuffered write that may accept fewer bytes than offered."""
    return stdin.raw.write(view)


class FirstLineGate:
    """Hold the stdin payload until the child's first stdout line passes `check` (#1043).

    A line that fails, stdout ending before a full line, or a first line over `max_bytes` withholds the payload."""

    def __init__(self, check: Callable[[bytes], bool], max_bytes: int = 1_048_576) -> None:
        self._check, self._max_bytes = check, max_bytes
        self._head = bytearray()
        self.allowed = False
        self.decided = threading.Event()

    def feed(self, chunk: bytes) -> None:
        if self.decided.is_set():
            return
        self._head += chunk
        line, newline, _ = bytes(self._head).partition(b"\n")
        # The cap bounds the first line itself: later lines in the same chunk must not void
        # a valid init, and a first line still missing its newline fails once it is over the cap.
        if len(line) > self._max_bytes:
            self.allowed = False
            self.decided.set()
            return
        if newline:
            try:
                self.allowed = self._check(line)
            except Exception:
                self.allowed = False
            self.decided.set()

    def close(self) -> None:
        self.decided.set()


class _HeadTailBuffer:
    """Bounded byte buffer implementing a head + tail retention policy.

    If total bytes received <= max_bytes, all bytes are preserved.
    If total bytes received > max_bytes, at most max_bytes are retained:
    the head retains the first (max_bytes // 2) bytes, and the tail retains
    the most recent (max_bytes - max_bytes // 2) bytes. Middle bytes are discarded.
    Memory is bounded at all times by (max_bytes + chunk_size).
    """

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self.head_limit = max(0, max_bytes // 2)
        self.tail_limit = max(0, max_bytes - self.head_limit)
        self.head = bytearray()
        self.tail = bytearray()
        self.total_bytes = 0

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.total_bytes += len(chunk)
        if len(self.head) < self.head_limit:
            room = self.head_limit - len(self.head)
            self.head.extend(chunk[:room])
            tail_chunk = chunk[room:]
        else:
            tail_chunk = chunk
        if tail_chunk and self.tail_limit > 0:
            self.tail.extend(tail_chunk)
            if len(self.tail) > self.tail_limit:
                del self.tail[:-self.tail_limit]

    def get_bytes(self) -> bytes:
        return bytes(self.head) + bytes(self.tail)

    @property
    def truncated(self) -> bool:
        return self.total_bytes > self.max_bytes


def check_argv(argv: Sequence[Any]) -> None:
    """Reject argv that cannot be passed safely (checked BEFORE any spawn; raises ValueError)."""
    if not argv or not all(isinstance(a, str) and a and "\0" not in a for a in argv):
        raise ValueError("argv must be a non-empty list of non-empty strings without NUL")
    if sys.platform == "win32" and os.path.splitext(argv[0])[1].lower() in (".cmd", ".bat"):
        args = argv[1:]
        # list2cmdline escapes the JSON quotes for the native CLI. The npm shim
        # forwards them via %*, and the fixed schema has no shell metacharacters
        # apart from the balanced quotes, no backslashes and no whitespace.
        if (ntpath.basename(argv[0]).lower() == "claude.cmd" and len(args) >= 2
                and args[-2] == "--json-schema" and args[-1] == VERDICT_SCHEMA_JSON
                and _CMD_SCHEMA_CHARS.fullmatch(args[-1])):
            args = args[:-1]
        if any(_CMD_UNSAFE & set(a) for a in args):
            raise ValueError("argument contains characters unsafe for a .cmd wrapper")


def decode_stderr(raw: bytes, *, fallback_encoding: str | None = None) -> str:
    """Decode subprocess stderr using evidenced encoding (Windows: OEM code page via GetOEMCP/GetConsoleOutputCP, fall back UTF-8 with replacement)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        candidates: list[str] = []
        if fallback_encoding:
            candidates.append(fallback_encoding)
        if sys.platform == "win32":
            try:
                import ctypes
                k32 = getattr(ctypes, "windll", None) and getattr(ctypes.windll, "kernel32", None)
                if k32:
                    for fn in ("GetConsoleOutputCP", "GetOEMCP"):
                        func = getattr(k32, fn, None)
                        if func:
                            cp = func()
                            if cp:
                                name = f"cp{cp}"
                                if name not in candidates:
                                    candidates.append(name)
            except Exception:
                pass
            try:
                import locale
                pref = locale.getpreferredencoding(False)
                if pref and pref.lower().replace("-", "") != "utf8" and pref not in candidates:
                    candidates.append(pref)
            except Exception:
                pass
        for enc in candidates:
            try:
                return raw.decode(enc)
            except (LookupError, UnicodeDecodeError):
                pass
        return raw.decode("utf-8", "replace")


class BoundedProcess:
    """Bound provider execution and collect its result.

    start() raises SpawnFailure only when no process was created. wait() never
    raises for post-spawn failures. A parent's exit alone cannot confirm process
    tree termination because a child may survive.
    """

    def __init__(self, argv: Sequence[str], *, stdin: bytes | None, cwd: str, env: Mapping[str, str],
                 timeout_s: float = DEFAULT_TIMEOUT_S, max_bytes: int = DEFAULT_MAX_BYTES,
                 silence_timeout_s: float | None = None,
                 on_stdout: Callable[[bytes], None] | None = None,
                 on_display: Callable[[bytes], None] | None = None,
                 stdin_gate: FirstLineGate | None = None) -> None:
        self._argv, self._stdin, self._cwd, self._env = list(argv), stdin, cwd, without_batch_timeout(env)
        self._stdin_gate = stdin_gate
        self._timeout_s, self._max_bytes = positive_seconds(timeout_s, "timeout_s"), max_bytes
        self._silence_timeout_s = None if silence_timeout_s is None else positive_seconds(silence_timeout_s, "silence_timeout_s")
        self._activity_lock = threading.Lock()
        self._last_output = 0.0
        self._on_stdout = on_stdout
        self._on_display = on_display
        self._proc: subprocess.Popen[bytes] | None = None
        self._launch_gate: int | None = None
        self._launch_prepared = False
        self._launch_status: int | None = None
        self._child_exit_reader: int | None = None
        self._child_exited = threading.Event()
        self._job: win_job.Job | None = None
        self._containment_job: win_job.Job | None = None
        self._gated = False
        self._gate_job_handle: int | None = None
        self._low_integrity = False
        self.integrity: str | None = None  # "low" once the launch gate confirmed the child token (#1213)
        self.job_name: str | None = None
        self._t0 = 0.0
        self._bufs: dict[str, _HeadTailBuffer] = {"out": _HeadTailBuffer(max_bytes), "err": _HeadTailBuffer(max_bytes)}
        self._aborted = threading.Event()
        self._kill_lock = threading.Lock()
        self._termination_confirmed: bool | None = None
        self._drain_threads: list[threading.Thread] = []
        self._display_queue: queue.Queue[bytes | None] = queue.Queue()
        self._display_thread: threading.Thread | None = None
        self._display_truncated = False
        self._display_bytes = 0
        self._display_lock = threading.Lock()
        self._display_max_bytes = max(0, max_bytes)
        self._parser_failed = False
        self._pipe_eof: set[str] = set()
        self._kill_descendants: dict[int, float] | None = None
        self._stdin_state = "pending"
        self._stdin_written = 0
        self._stdin_done = threading.Event()

    @property
    def pid(self) -> int:
        assert self._proc is not None
        return self._proc.pid

    @property
    def termination_confirmed(self) -> bool | None:
        return self._termination_confirmed

    @property
    def display_truncated(self) -> bool:
        return self._display_truncated

    def mark_display_truncated(self) -> None:
        self._display_truncated = True

    @property
    def parser_failed(self) -> bool:
        return self._parser_failed

    @property
    def deadline(self) -> float:
        return self._t0 + self._timeout_s

    def _start_gated(self, gate: int, status: int) -> subprocess.Popen[bytes]:
        if sys.platform == "win32":
            import msvcrt

            # Use the actual interpreter so the Job handle belongs to the gate,
            # even when the caller's python.exe is a virtualenv redirector. #1188: when the base's ._pth forces
            # `site`, a venv copy with its own DLL (not a redirector) that is not forced runs the gate instead.
            interpreter = isolated_base_interpreter()
            self._child_exit_reader, write_exit = os.pipe()
            try:
                handles = [msvcrt.get_osfhandle(fd) for fd in (gate, status, write_exit)]
                startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
                try:
                    for handle in handles:
                        os.set_handle_inheritable(handle, True)
                    return subprocess.Popen([interpreter, "-I", "-S", str(win_job.__file__),
                                             *map(str, handles), *self._argv],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            cwd=self._cwd, env=self._env, startupinfo=startup, close_fds=True,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
                finally:
                    for handle in handles:
                        os.set_handle_inheritable(handle, False)
            finally:
                os.close(write_exit)
        gate_program = _LINUX_WAIT_FOR_LAUNCH if sys.platform.startswith("linux") else _WAIT_FOR_LAUNCH
        return subprocess.Popen([sys.executable, "-I", "-S", "-c", gate_program,
                                 str(gate), str(status), *self._argv],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=self._cwd, env=self._env, start_new_session=True, pass_fds=(gate, status))

    def start(self, *, suspended: bool = False, contain_tree: bool = False, low_integrity: bool = False) -> "BoundedProcess":
        """`low_integrity` (#1213, Windows): the gate creates the child from a duplicate of this user's token lowered to
        Low mandatory integrity, inside the contained job; it needs `suspended`, `contain_tree` and an absolute program."""
        check_argv(self._argv)
        if contain_tree and (not suspended or sys.platform != "win32"):
            raise SpawnFailure("read-only process containment is unavailable")
        if low_integrity and (not contain_tree or not ntpath.isabs(self._argv[0])):
            raise SpawnFailure("a Low-integrity launch needs a contained job and an absolute program path")
        self._low_integrity = low_integrity
        self._t0 = time.monotonic()
        self._last_output = self._t0
        try:
            if suspended:
                read_gate, self._launch_gate = os.pipe()
                try:
                    self._launch_status, write_status = os.pipe()
                    try:
                        self._proc = self._start_gated(read_gate, write_status)
                        self._gated = True
                    finally:
                        os.close(write_status)
                finally:
                    os.close(read_gate)
            else:
                self._proc = subprocess.Popen(self._argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                              cwd=self._cwd, env=self._env, shell=False,
                                              start_new_session=sys.platform != "win32")
        except (OSError, ValueError) as e:
            self.cancel_launch()
            raise SpawnFailure(f"{type(e).__name__}: {getattr(e, 'strerror', None) or e}") from e
        p = self._proc
        workers: list[threading.Thread] = []
        try:
            if suspended and sys.platform == "win32":
                self.job_name = f"Local\\PeerHubAsk-{uuid.uuid4().hex}"
                handle = int(getattr(p, "_handle"))
                self._job = win_job.Job(handle, name=self.job_name)
                if contain_tree:
                    # A separate unnamed job disallows breakaway and kills on close.
                    # Keep its handle private. The gate receives only the named monitoring job.
                    self._containment_job = win_job.Job(handle)
                self._gate_job_handle = self._job.duplicate_into(handle)
            if self._child_exit_reader is not None:
                # The reader owns the fd once started. Cancellation or job teardown wakes it via EOF.
                exit_thread = threading.Thread(target=self._watch_child_exit, args=(self._child_exit_reader,), daemon=True)
                exit_thread.start()
                self._child_exit_reader = None
            # default bufsize=-1 => the pipes are io.BufferedReader (read1 available)
            out, err = cast(io.BufferedReader, p.stdout), cast(io.BufferedReader, p.stderr)
            out_thread = threading.Thread(target=self._pump, args=(out, "out"), daemon=True)
            err_thread = threading.Thread(target=self._pump, args=(err, "err"), daemon=True)
            feed_thread = threading.Thread(target=self._feed, args=(p,), daemon=True)
            self._drain_threads = [out_thread, err_thread]
            workers = [out_thread, err_thread, feed_thread]
            if self._on_display is not None:
                self._display_thread = threading.Thread(target=self._drain_display, daemon=True)
                self._display_thread.start()
            for worker in workers:
                worker.start()
        except Exception as e:
            self.cancel_launch()
            self._termination_confirmed = False
            killed = p.poll() is None and self._kill(p)
            if not killed and p.poll() is None:
                try:
                    p.kill()
                except OSError:
                    pass
            try:
                p.wait(timeout=10)
                self._termination_confirmed = self._confirmed_exit(p, killed)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self._on_display = None
            self._display_queue.put_nowait(None)
            self._close_job()
            for index, pipe in enumerate((p.stdout, p.stderr, p.stdin)):
                if pipe is not None and (index >= len(workers) or not workers[index].is_alive()):
                    try:
                        pipe.close()
                    except (OSError, ValueError):
                        pass
            raise WorkerStartFailure(f"could not start process workers: {e}") from e
        return self

    def prepare_launch(self) -> None:
        """Create a suspended Windows provider before Bridge records its start."""
        assert self._gate_job_handle is not None and not self._launch_prepared
        prefix = b"l" if self._low_integrity else b"s"
        self._approve_launch(prefix + str(self._gate_job_handle).encode("ascii"), prepare=True)
        self._launch_prepared = True
        if self._low_integrity:
            self.integrity = "low"

    def release_launch(self) -> None:
        if self._low_integrity and not self._launch_prepared:
            self.prepare_launch()
        approval = b"1" if self._launch_prepared or self._gate_job_handle is None else str(self._gate_job_handle).encode("ascii")
        try:
            self._approve_launch(approval)
        finally:
            self.cancel_launch()

    def _approve_launch(self, approval: bytes, *, prepare: bool = False) -> None:
        gate, status = self._launch_gate, self._launch_status
        assert gate is not None and status is not None
        try:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise LaunchDeadlineExpired("total deadline expired before launch approval")
            os.write(gate, approval)
            seconds = min(5.0, remaining)
            if sys.platform == "win32":
                # Windows select only accepts sockets. The reader owns its duplicated pipe.
                result: queue.Queue[bytes | OSError] = queue.Queue()
                reader = os.dup(status)

                def read_status() -> None:
                    try:
                        result.put(os.read(reader, 1024))
                    except OSError as exc:
                        result.put(exc)
                    finally:
                        os.close(reader)

                thread = threading.Thread(target=read_status, daemon=True)
                try:
                    thread.start()
                except BaseException:
                    os.close(reader)
                    raise
                try:
                    error = result.get(timeout=seconds)
                except queue.Empty as exc:
                    if time.monotonic() >= self.deadline:
                        raise LaunchDeadlineExpired("total deadline expired during launch approval") from exc
                    raise TimeoutError("supervised launch did not confirm exec") from exc
                if isinstance(error, OSError):
                    raise error
            else:
                ready, _, _ = select.select([status], [], [], seconds)
                if not ready:
                    if time.monotonic() >= self.deadline:
                        raise LaunchDeadlineExpired("total deadline expired during launch approval")
                    raise TimeoutError("supervised launch did not confirm exec")
                error = os.read(status, 1024)
            if prepare and error == (b"ready low" if self._low_integrity else b"ready"):
                return
            if error or prepare:
                raise SpawnFailure(error.decode("utf-8", "replace") or "provider launch gate closed before readiness")
        except BaseException:
            self.cancel_launch()
            raise

    def cancel_launch(self) -> None:
        gate, status = self._launch_gate, self._launch_status
        self._launch_gate = self._launch_status = None
        reader, self._child_exit_reader = self._child_exit_reader, None
        if gate is not None:
            os.close(gate)
        if status is not None:
            os.close(status)
        if reader is not None:
            os.close(reader)

    def _watch_child_exit(self, reader: int) -> None:
        # A marker means the provider exited. EOF or a read failure also closes the stdin gate.
        try:
            os.read(reader, 1)
        except OSError:
            pass
        finally:
            self._child_exited.set()
            os.close(reader)

    def _close_job(self) -> None:
        if self._containment_job is not None:
            self._containment_job.close()
            self._containment_job = None
        if self._job is not None:
            self._job.close()
            self._job = None

    def _kill(self, process: subprocess.Popen[bytes]) -> bool:
        if (job := self._containment_job or self._job) is not None:
            return job.terminate()
        self._kill_descendants = snapshot_descendants(process.pid)
        return kill_process_tree(process)

    def _confirmed_exit(self, process: subprocess.Popen[bytes], signalled: bool) -> bool:
        if not signalled or process.poll() is None:
            return False
        try:
            if (job := self._containment_job or self._job) is not None:
                return not job.active()
            observed = self._kill_descendants
            if observed is None:
                return False
            grace = NATIVE_EXIT_CONFIRMATION_SECONDS if sys.platform.startswith("linux") else 0
            deadline = time.monotonic() + grace
            # Linux may reap the session leader before its killed descendants
            # disappear. Require the same absence proof on every observation.
            while not descendants_stopped(process.pid, observed):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(NATIVE_POLL_SECONDS, remaining))
            return True
        except OSError:
            return False

    def _drain_display(self) -> None:
        while True:
            chunk = self._display_queue.get()
            if chunk is None:
                break
            with self._display_lock:
                self._display_bytes = max(0, self._display_bytes - len(chunk))
            if self._on_display is not None:
                try:
                    self._on_display(chunk)
                except Exception:
                    self._on_display = None
                    self._display_truncated = True


    def _pump(self, stream: io.BufferedReader, key: str) -> None:
        buf = self._bufs[key]
        try:
            while True:
                chunk = stream.read1(65536)
                if not chunk:
                    self._pipe_eof.add(key)
                    return
                with self._activity_lock:
                    self._last_output = time.monotonic()
                buf.feed(chunk)
                if key == "out":
                    if self._stdin_gate is not None:
                        self._stdin_gate.feed(chunk)
                    if self._on_stdout is not None:
                        try:
                            self._on_stdout(chunk)
                        except Exception:
                            self._parser_failed = True
                            self._on_stdout = None
                    if self._on_display is not None:
                        with self._display_lock:
                            room = max(0, self._display_max_bytes - self._display_bytes)
                            if room > 0:
                                kept = chunk[:room]
                                self._display_queue.put_nowait(kept)
                                self._display_bytes += len(kept)
                                if len(chunk) > room:
                                    self._display_truncated = True
                            else:
                                self._display_truncated = True
        except (OSError, ValueError):
            return
        finally:
            if key == "out":
                if self._stdin_gate is not None:
                    self._stdin_gate.close()
                self._display_queue.put_nowait(None)

    def _feed(self, p: "subprocess.Popen[bytes]") -> None:
        """Write the payload in bounded chunks and record how far it got; `complete` needs every byte and a clean close."""
        stdin = p.stdin
        try:
            if stdin is None or self._stdin is None:
                if stdin is not None:
                    try:
                        stdin.close()
                    except (OSError, ValueError):
                        pass
                self._stdin_state = "none"
                return
            gate = self._stdin_gate
            if gate is not None:
                while (not gate.decided.wait(0.05) and p.poll() is None and not self._child_exited.is_set()
                       and not self._aborted.is_set() and time.monotonic() < self.deadline):
                    pass
            if gate is not None and (not gate.decided.is_set() or not gate.allowed
                                     or p.poll() is not None or self._child_exited.is_set() or self._aborted.is_set()
                                     or time.monotonic() >= self.deadline):
                # never send the prompt; EOF lets the child end without a turn
                try:
                    stdin.close()
                except (OSError, ValueError):
                    pass
                self._stdin_state = "withheld"
                return
            payload = memoryview(self._stdin)
            state = "complete"
            try:
                while self._stdin_written < len(payload):
                    if gate is not None and (p.poll() is not None or self._child_exited.is_set() or self._aborted.is_set()
                                             or time.monotonic() >= self.deadline):
                        state = "short"
                        break
                    n = _write_some(stdin, payload[self._stdin_written:self._stdin_written + STDIN_CHUNK])
                    if not n:
                        state = "short"
                        break
                    self._stdin_written += n
            except OSError:
                state = "broken"
            except Exception:
                state = "error"
            try:
                stdin.close()
            except OSError:
                state = "broken" if state == "complete" else state
            except Exception:
                state = "error" if state == "complete" else state
            self._stdin_state = state
        finally:
            self._stdin_done.set()

    def terminate(self) -> None:
        """Kill the tree and observe exit without consuming delivery output on this thread."""
        with self._kill_lock:
            p = self._proc
            if p is None or p.poll() is not None:
                self._termination_confirmed = False
                raise OSError("nothing running")
            # Even a racing zero exit must not become a successful delivery after cancellation.
            self._aborted.set()
            killed = self._kill(p)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired as e:
                self._termination_confirmed = False
                raise OSError("process exit could not be confirmed") from e
            if not self._confirmed_exit(p, killed):
                self._termination_confirmed = False
                if sys.platform == "win32":
                    raise OSError("process-tree termination could not be confirmed "
                                  "(taskkill reported an unkillable child; the main process exited)")
                raise OSError("process-tree termination could not be confirmed")
            self._termination_confirmed = True

    def abort(self) -> ProcessResult:
        """Kill and reap the process, returning the captured result."""
        with self._kill_lock:
            self._aborted.set()
            p = self._proc
            if p is not None and self._termination_confirmed is None:
                if p.poll() is not None:
                    self._termination_confirmed = False
                else:
                    killed = self._kill(p)
                    try:
                        p.wait(timeout=10)
                        self._termination_confirmed = self._confirmed_exit(p, killed)
                    except subprocess.TimeoutExpired:
                        self._termination_confirmed = False
        return self.wait()

    def wait(self, *, checkpoint: tuple[float, Callable[[float], None]] | None = None,
             on_activity: Callable[[float], None] | None = None) -> ProcessResult:
        p = self._proc
        assert p is not None
        timed_out = False
        silence_timed_out = False
        deadline = self._t0 + self._timeout_s
        published = self._t0
        report_after = self._t0
        while not self._aborted.is_set():
            if p.poll() is not None:
                break
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                break
            with self._activity_lock:
                last_output = self._last_output
            if self._silence_timeout_s is not None and now - last_output >= self._silence_timeout_s:
                silence_timed_out = True
                break
            if on_activity is not None and last_output > published and now >= report_after:
                on_activity(last_output)
                published, report_after = last_output, now + _ACTIVITY_SAMPLE_SECONDS
            if checkpoint is not None and deadline - now <= checkpoint[0]:
                try:
                    checkpoint[1](deadline - now)
                except OSError:
                    pass  # A closed diagnostics stream cannot interrupt delivery.
                checkpoint = None
            remaining = deadline - now
            try:
                p.wait(timeout=min(NATIVE_POLL_SECONDS, remaining))
                break
            except subprocess.TimeoutExpired:
                if remaining <= NATIVE_POLL_SECONDS:
                    timed_out = True
                    break
        with self._kill_lock:
            needed = timed_out or silence_timed_out or self._aborted.is_set()
            if needed and self._termination_confirmed is None:
                if p.poll() is not None:
                    self._termination_confirmed = False
                else:
                    killed = self._kill(p)
                    wait_timeout = NATIVE_REAP_SECONDS if killed else 0.2
                    try:
                        p.wait(timeout=wait_timeout)
                        self._termination_confirmed = self._confirmed_exit(p, killed)
                    except subprocess.TimeoutExpired:
                        self._termination_confirmed = False
            elif not needed:
                try:
                    p.wait(timeout=NATIVE_REAP_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
        contained = self._containment_job
        tree_exited = False
        if contained is not None:
            try:
                if not contained.active() or contained.terminate():
                    until = time.monotonic() + CONTAINED_EXIT_CONFIRMATION_SECONDS
                    while contained.active() and time.monotonic() < until:
                        time.sleep(NATIVE_POLL_SECONDS)
                    tree_exited = not contained.active()
            except OSError:
                pass  # Closing the strict job still kills its members. Exit remains unproven.
        # One deadline bounds pipe draining and stdin completion after reaping and exit verification (#367).
        alive = p.poll() is None
        deadline = time.monotonic() + (0.2 if alive else NATIVE_DRAIN_SECONDS)
        drain_timed_out = alive
        if not alive:
            for t in self._drain_threads:
                t.join(timeout=max(0.0, deadline - time.monotonic()))
                if t.is_alive():
                    drain_timed_out = True
        self._stdin_done.wait(timeout=max(0.0, deadline - time.monotonic()))
        if self._display_thread is not None:
            self._display_thread.join(timeout=NATIVE_DISPLAY_SECONDS)
            if self._display_thread.is_alive():
                self._display_truncated = True
                self._on_display = None

        # Never close a pipe whose drain thread is alive (its blocked read holds the stream lock) nor stdin (the writer owns it).
        for t, s in zip(self._drain_threads, (p.stdout, p.stderr)):
            try:
                if s is not None and not t.is_alive():
                    s.close()
            except OSError:
                pass
        out_bytes = self._bufs["out"].get_bytes()
        err_bytes = self._bufs["err"].get_bytes()
        stdout_truncated = self._bufs["out"].truncated
        stderr_truncated = self._bufs["err"].truncated
        truncated = stdout_truncated or stderr_truncated
        with self._activity_lock:
            last_output = self._last_output
        if on_activity is not None and last_output > published:
            on_activity(last_output)
        if contained is None and on_activity is not None and p.poll() is not None:
            try:
                if self._job is not None:
                    # Windows can signal the root before job accounting records its exit.
                    until = time.monotonic() + NATIVE_EXIT_CONFIRMATION_SECONDS
                    while self._job.active():
                        remaining = until - time.monotonic()
                        if remaining <= 0:
                            break
                        time.sleep(min(NATIVE_POLL_SECONDS, remaining))
                    else:
                        tree_exited = True
                elif self._gated and sys.platform.startswith("linux"):
                    tree_exited = not DeadlineSession(p.pid, None, None).active()
            except OSError:
                pass  # A reaped root by itself is insufficient.
        self._close_job()
        return ProcessResult(pid=p.pid, returncode=p.returncode, stdout=out_bytes, stderr=err_bytes,
                             timed_out=timed_out, output_exceeded=truncated, output_truncated=truncated,
                             stdout_truncated=stdout_truncated,
                             duration_s=time.monotonic() - self._t0, silence_timed_out=silence_timed_out,
                             aborted=self._aborted.is_set(), termination_confirmed=self._termination_confirmed,
                             drain_timed_out=drain_timed_out,
                             display_truncated=self._display_truncated,
                             parser_failed=self._parser_failed,
                             stdout_eof="out" in self._pipe_eof, stderr_eof="err" in self._pipe_eof,
                             tree_exited=tree_exited,
                             stdin_state=self._stdin_state if self._stdin_done.is_set() else "pending",
                             stdin_bytes_written=self._stdin_written)


def run_bounded(argv: Sequence[str], *, stdin: bytes | None, cwd: str, env: Mapping[str, str],
                timeout_s: float = DEFAULT_TIMEOUT_S, max_bytes: int = DEFAULT_MAX_BYTES,
                silence_timeout_s: float | None = None,
                on_stdout: Callable[[bytes], None] | None = None,
                on_display: Callable[[bytes], None] | None = None) -> ProcessResult:
    return BoundedProcess(argv, stdin=stdin, cwd=cwd, env=env, timeout_s=timeout_s, max_bytes=max_bytes,
                          silence_timeout_s=silence_timeout_s,
                          on_stdout=on_stdout, on_display=on_display).start().wait()
