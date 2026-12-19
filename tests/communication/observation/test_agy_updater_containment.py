"""#1201: agy's background self-updater must not outlive a synchronous quota probe on Windows."""
import os
import subprocess
import sys
from pathlib import Path

import psutil
import pytest

from peerhub.extensions.quota_probes import agy, common

pytestmark = [pytest.mark.platform_sensitive,
              pytest.mark.skipif(os.name != "nt", reason="Windows only: real Job Objects (#1201)")]

WAIT_SECONDS = 10
UPDATER_SLEEP_SECONDS = 6 * WAIT_SECONDS

# A stand-in for agy: it starts a detached "updater" that writes its PID and keeps running, then prints a clean
# zero-token slash-command envelope and exits, as `agy -p /usage` and `agy -p /credits` do.
FAKE_AGY = """
import json, os, subprocess, sys, time
pid_file = sys.argv[1]
if sys.argv[2] == "updater":
    with open(pid_file + ".tmp", "w") as handle:
        handle.write(str(os.getpid()))  # the fixture kills only a process whose command line names this script
    os.replace(pid_file + ".tmp", pid_file)
    time.sleep({sleep})
    sys.exit(0)
flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
subprocess.Popen([sys.executable, __file__, pid_file, "updater"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, creationflags=flags)
deadline = time.monotonic() + {wait}
while not os.path.exists(pid_file) and time.monotonic() < deadline:
    time.sleep(0.05)
name = sys.argv[sys.argv.index("-p") + 1].lstrip("/")
print(json.dumps({{"status": "SUCCESS", "command": {{"name": name}}, "usage": {{"total_tokens": 0}}, "num_turns": 0}}))
""".format(sleep=UPDATER_SLEEP_SECONDS, wait=WAIT_SECONDS)


class _Ids:
    def new_id(self, prefix: str) -> str:
        return f"{prefix}-1"


@pytest.fixture
def fake_agy(monkeypatch, tmp_path):
    script = tmp_path / "fake_agy.py"
    script.write_text(FAKE_AGY, encoding="utf-8")
    pid_file = tmp_path / "updater.pid"
    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    monkeypatch.setattr(common, "launch_command", lambda *a: [sys.executable, str(script), str(pid_file)])
    monkeypatch.setattr(common, "launch_env", lambda peer: dict(os.environ))
    workspace = tmp_path / "workspace"
    (workspace / "_sys").mkdir(parents=True)
    yield workspace / "_sys", pid_file, script
    if pid_file.is_file():  # never leave the updater this test started running, whatever the assertion said
        try:
            updater = psutil.Process(int(pid_file.read_text()))
            if str(script) in updater.cmdline():  # a reused PID belongs to someone else: leave it alone
                updater.kill()
                updater.wait(WAIT_SECONDS)
        except (psutil.Error, ValueError):
            pass


def _assert_updater_dead(pid_file: Path) -> None:
    assert pid_file.is_file(), "the fake agy never started its updater"
    try:
        updater = psutil.Process(int(pid_file.read_text()))
    except psutil.NoSuchProcess:
        return
    try:
        updater.wait(WAIT_SECONDS)  # job termination is asynchronous: allow it to land
    except psutil.TimeoutExpired:
        pytest.fail("agy's background updater outlived the probe")


def test_credits_probe_without_cancellation_kills_the_updater(fake_agy):
    sys_dir, pid_file, _ = fake_agy
    result = agy.poll_agy_account(sys_dir=sys_dir, deadline_sec=WAIT_SECONDS)  # no options: the agy.py:595 path

    assert result is not None and result.state.name == "MEASURED", result
    _assert_updater_dead(pid_file)


def test_usage_probe_without_cancellation_kills_the_updater(fake_agy):
    """The single-peer `observation refresh --peers ag` and pre-ask dispatch refresh reach /usage with no cancellation."""
    sys_dir, pid_file, _ = fake_agy
    observed = agy.poll_agy_usage(_Ids(), "ag", "default", sys_dir=sys_dir, deadline_sec=WAIT_SECONDS, cancellation=None)

    assert not any(obs.extra.get("reason") == "agy_usage_spawn_failed" for obs in observed), observed
    _assert_updater_dead(pid_file)

