from pathlib import Path

import pytest

from tests.communication.harness import CoreHarness


@pytest.fixture(autouse=True)
def _ag_transport_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Existing ag tests keep the argv transport; test_ag_stdin_stream.py restores real detection (#366 B1).

    Argv fakes cannot show toolPermission, so the writable stream guard is lifted here; the guard's own tests
    restore it (#1048)."""
    from peerhub.extensions.adapters import ag, ag_transport

    monkeypatch.setattr(ag_transport, "_detect_ag_transport",
                        lambda *args, **kwargs: ag_transport.AgTransport("argv", "help", None))
    monkeypatch.setattr(ag, "require_writable_stream", lambda *_: None)


@pytest.fixture
def harness(tmp_path: Path) -> CoreHarness:
    return CoreHarness(tmp_path / "ws")


@pytest.fixture
def bridge_h(tmp_path: Path):
    from tests.communication.harness.bridge import BridgeHarness

    return BridgeHarness(tmp_path / "ws")


@pytest.fixture
def obs_h(tmp_path: Path):
    from tests.communication.harness.observation import ObservationHarness

    return ObservationHarness(tmp_path / "ws")
