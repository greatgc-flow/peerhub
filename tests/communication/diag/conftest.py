import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def _isolate_read_only_alerts(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.cli import diag_cmd

    monkeypatch.setattr(diag_cmd, "_read_only_check_alerts", lambda: [])


def forbid_host_probes(patch: pytest.MonkeyPatch) -> list[str]:
    """Make every real host probe raise and record it in the returned list."""
    from peerhub.extensions import monitor_system

    calls: list[str] = []

    def reject(name: str):
        def probe(*args: object, **kwargs: object) -> None:
            calls.append(name)
            raise AssertionError(f"real host probe: {name}")

        return probe

    popen = subprocess.Popen

    def guarded_popen(args: Any, *other: Any, **kwargs: Any) -> Any:
        executable = args[0] if isinstance(args, (list, tuple)) and args else args
        if isinstance(executable, (str, Path)) and Path(executable).stem.lower() == "nvidia-smi":
            reject("nvidia-smi")()
        return popen(args, *other, **kwargs)

    for name in ("cpu_percent", "virtual_memory", "Process", "process_iter"):
        patch.setattr(monitor_system.psutil, name, reject(name))
    patch.setattr(monitor_system, "_load_nvml", reject("NVML"))
    patch.setattr(subprocess, "Popen", guarded_popen)
    return calls


@pytest.fixture(autouse=True)
def _guard_statusline_host_probes(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The test's own monkeypatch: one undo stack, so a test's later patch cannot leave a guard behind.
    calls = forbid_host_probes(monkeypatch) if request.path.name.startswith("test_statusline_") else []
    yield
    assert not calls, f"real host probes attempted: {calls}"
