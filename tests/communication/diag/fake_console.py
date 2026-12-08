"""An independent Win32 console fixture with the native INPUT_RECORD byte layout."""

from __future__ import annotations

import ctypes
import struct
from collections import deque
from collections.abc import Callable, Iterable


def key(vk: int = 0, char: str = "\0", *, repeat: int = 1, down: bool = True, state: int = 0) -> bytes:
    return struct.pack("<H2xiHHHHI", 1, down, repeat, vk, 0, ord(char), state)


def mouse(x: int, y: int, *, flags: int = 0) -> bytes:
    return struct.pack("<H2xhhIII", 2, x, y, 1, 0, flags)


class _Call:
    def __init__(self, function: Callable[..., int]) -> None:
        self._function = function
        self.argtypes: list[type] | None = None
        self.restype: type | None = None

    def __call__(self, *args) -> int:
        return self._function(*args)


class FakeKernel32:
    """Script key batches and faults. Record every call made by the production reader."""

    def __init__(self, *batches: Iterable[bytes], mode: int = 0x0207, stuck_vt: bool = False,
                 fail_at: dict[str, int] | None = None, waits: Iterable[int] = (),
                 ignore_set: Iterable[int] = ()) -> None:
        self.mode = mode
        self.stuck_vt = stuck_vt
        self.fail_at = fail_at or {}
        self.batches = deque(deque(batch) for batch in batches)
        self.waits = deque(waits)
        self.ignore_set = frozenset(ignore_set)
        self.set_count = 0
        self.calls: list[tuple[str, int]] = []
        self.handle = 0x123456780
        self.GetStdHandle = _Call(self._get_handle)
        self.GetConsoleMode = _Call(self._get_mode)
        self.SetConsoleMode = _Call(self._set_mode)
        self.WaitForSingleObject = _Call(self._wait)
        self.GetNumberOfConsoleInputEvents = _Call(self._count)
        self.ReadConsoleInputW = _Call(self._read)

    def _failed(self, name: str, arg: int = 0) -> bool:
        self.calls.append((name, arg))
        return sum(called == name for called, _ in self.calls) == self.fail_at.get(name)

    def _get_handle(self, stream_id: int) -> int:
        assert stream_id & 0xFFFFFFFF == 0xFFFFFFF6
        return 0 if self._failed("handle") else self.handle

    def _get_mode(self, handle: int, mode: object) -> int:
        assert handle == self.handle
        if self._failed("get", self.mode):
            return 0
        ctypes.cast(mode, ctypes.POINTER(ctypes.c_uint32))[0] = self.mode
        return 1

    def _set_mode(self, handle: int, mode: int) -> int:
        assert handle == self.handle
        self.set_count += 1
        if self.set_count not in self.ignore_set:
            self.mode = mode | (0x0200 if self.stuck_vt else 0)
        return int(not self._failed("set", mode))

    def _wait(self, handle: int, milliseconds: int) -> int:
        assert handle == self.handle
        if self._failed("wait", milliseconds):
            return 0xFFFFFFFF
        if self.waits:
            return self.waits.popleft()
        return 0 if self.batches else 258

    def _count(self, handle: int, count: object) -> int:
        assert handle == self.handle
        if self._failed("count"):
            return 0
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = len(self.batches[0])
        return 1

    def _read(self, handle: int, records: ctypes.Array, limit: int, count: object) -> int:
        assert handle == self.handle
        assert 0 < limit <= 64 and ctypes.sizeof(records) == limit * 20
        if self._failed("read", limit):
            return 0
        batch = self.batches[0]
        size = min(len(batch), limit)
        raw = b"".join(batch.popleft() for _ in range(size))
        ctypes.memmove(records, raw, len(raw))
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = size
        if not batch:
            self.batches.popleft()
        return 1
