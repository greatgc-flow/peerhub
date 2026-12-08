"""On the Windows host, run python -m tools.qualify_run_worker from the checkout."""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4
from xml.etree import ElementTree as ET

import psutil

from peerhub.extensions.run_worker import Completion, RunInbox, RunScope, RunStore
from peerhub.extensions.win_job import CREATE_BREAKAWAY_FROM_JOB, Job

SCOPE = RunScope("qualification", "scratch-v1")
INVOCATION = 1
CHECKOUT = Path(__file__).resolve().parents[1]
TIMEOUT = 20


def _store_path(root: Path) -> Path:
    return root / "runs.db"


@contextmanager
def store(root: Path) -> Iterator[RunStore]:
    with closing(sqlite3.connect(_store_path(root))) as conn:
        yield RunStore(conn)


@contextmanager
def read_inbox(root: Path) -> Iterator[RunInbox]:
    uri = _store_path(root).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as conn:
        yield RunInbox(conn)


def submit(root: Path) -> str:
    with store(root) as runs:
        run_id = runs.submit(SCOPE, "first", "fake-lane", '{"prompt":"qualification"}')
    staging = root / "submitted.tmp"
    staging.write_text(run_id, encoding="ascii")
    staging.replace(root / "submitted")
    return run_id


def command(role: str, root: Path) -> list[str]:
    return [sys.executable, "-m", "tools.qualify_run_worker", role, str(root)]


def lead(root: Path) -> None:
    if sys.stdin.buffer.read(1) != b"x":
        raise RuntimeError("lead did not enter its job")
    try:
        subprocess.run([sys.executable, "-c", "pass"], check=True, timeout=TIMEOUT,
                       creationflags=CREATE_BREAKAWAY_FROM_JOB)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 5:
            raise
    else:
        raise RuntimeError("lead job allowed breakaway")
    submit(root)
    if sys.stdin.buffer.read(1) != b"":
        raise RuntimeError("unexpected lead input")


def worker(root: Path) -> None:
    run_id = (root / "submitted").read_text(encoding="ascii")
    with store(root) as runs:
        if (root / "owner-exited").exists():
            claim = runs.active_claim(SCOPE, run_id)
            if claim is None or not runs.recover(claim):
                raise RuntimeError("restart could not reconcile the stopped worker's claim")
            if claim.invocation_id is not None:
                return
        claim = runs.claim(SCOPE, run_id)
        if claim is None:
            return
        if not runs.reserve_invocation(claim, INVOCATION):
            raise RuntimeError("lost the launch fence")

    (root / "worker.pid").write_text(str(os.getpid()), encoding="ascii")
    with subprocess.Popen(command("provider", root), stdin=subprocess.PIPE, cwd=CHECKOUT) as provider:
        try:
            provider.wait(timeout=3 * TIMEOUT)
        finally:
            if provider.poll() is None:
                provider.kill()


def fake_provider(root: Path) -> None:
    with (root / "provider-starts").open("ab") as starts:
        starts.write(b"start\n")
    (root / "provider-ready").touch()
    sys.stdin.buffer.read(1)


def wait_for(description: str, ready: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + TIMEOUT
    while not (observed := ready()):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"waiting for {description}")
        time.sleep(0.05)
    return observed


def exercise_restart(
    root: Path, run_id: str, start: Callable[[], None], stop: Callable[[], None],
    after_start: Callable[[], None],
) -> tuple[Completion, bool, int]:
    start()
    wait_for("fake provider start", lambda: (root / "provider-ready").is_file())
    old_worker = psutil.Process(int((root / "worker.pid").read_text(encoding="ascii")))
    after_start()
    if not old_worker.is_running():
        raise RuntimeError("worker did not survive submitting lead teardown")
    stop()
    old_worker.wait(timeout=TIMEOUT)
    (root / "owner-exited").touch()
    start()

    with read_inbox(root) as inbox:
        if not any(row.run_id == run_id for row in inbox.await_page(SCOPE, timeout=TIMEOUT)):
            raise TimeoutError("waiting for restart settlement")
        result = inbox.completion(SCOPE, run_id)
    if result != Completion("held", INVOCATION, None):
        raise RuntimeError(f"unexpected qualification outcome: {result}")
    starts = (root / "provider-starts").read_text(encoding="ascii").splitlines()
    provider_starts = len(starts)
    if starts != ["start"]:
        raise RuntimeError("expected exactly one fake provider start")
    return result, True, provider_starts


def exercise_windows(root: Path, start: Callable[[], None], stop: Callable[[], None]) -> dict[str, str | bool | int]:
    with subprocess.Popen(command("lead", root), stdin=subprocess.PIPE, cwd=CHECKOUT) as child:
        assert child.stdin is not None
        try:
            with closing(Job(int(getattr(child, "_handle")))) as job:
                child.stdin.write(b"x")
                child.stdin.flush()
                # The lead publishes the submission only after observing breakaway denial.
                breakaway_denied = wait_for(
                    "breakaway denial and committed submission", lambda: (root / "submitted").is_file(),
                )
                run_id = (root / "submitted").read_text(encoding="ascii")
                lead_job_terminated = False

                def tear_down() -> None:
                    nonlocal lead_job_terminated
                    lead_job_terminated = (
                        child.poll() is None and job.terminate() and child.wait(timeout=TIMEOUT) != 0
                    )
                    if not lead_job_terminated:
                        raise RuntimeError("lead job teardown did not terminate the submitting process")

                completion, worker_restarted, provider_starts = exercise_restart(root, run_id, start, stop, tear_down)
                return {
                    "run_id": run_id, "breakaway_denied": breakaway_denied,
                    "lead_job_terminated": lead_job_terminated, "worker_restarted": worker_restarted,
                    "provider_starts": provider_starts, "outcome": completion.outcome,
                }
        finally:
            if child.poll() is None:
                child.kill()


def scheduler(*args: str) -> str:
    # schtasks prints in the console code page (cp949 on a Korean host), not UTF-8.
    return subprocess.check_output(["schtasks.exe", *args], encoding="oem", errors="replace", timeout=TIMEOUT)


@dataclass
class ScheduledWorker:
    start: Callable[[], None]
    stop: Callable[[], None]
    task_removed: bool = False


@contextmanager
def scheduled_worker(root: Path) -> Iterator[ScheduledWorker]:
    account = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"], text=True, timeout=TIMEOUT)
    sid = next(csv.reader(account.splitlines()))[1]
    name = f"PeerHub-Qualification-{uuid4().hex}"
    task = ET.Element("Task", version="1.2", xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task")
    trigger = ET.SubElement(ET.SubElement(task, "Triggers"), "LogonTrigger")
    ET.SubElement(trigger, "UserId").text = sid
    principal = ET.SubElement(ET.SubElement(task, "Principals"), "Principal", id="Caller")
    ET.SubElement(principal, "UserId").text = sid
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    settings = ET.SubElement(task, "Settings")
    ET.SubElement(settings, "DisallowStartIfOnBatteries").text = "false"
    ET.SubElement(settings, "StopIfGoingOnBatteries").text = "false"
    restart = ET.SubElement(settings, "RestartOnFailure")
    ET.SubElement(restart, "Interval").text = "PT1M"
    ET.SubElement(restart, "Count").text = "1"
    action = ET.SubElement(ET.SubElement(task, "Actions", Context="Caller"), "Exec")
    ET.SubElement(action, "Command").text = sys.executable
    ET.SubElement(action, "Arguments").text = subprocess.list2cmdline(command("worker", root)[1:])
    ET.SubElement(action, "WorkingDirectory").text = str(CHECKOUT)
    xml = root / "task.xml"
    ET.ElementTree(task).write(xml, encoding="utf-16", xml_declaration=True)
    scheduler("/Create", "/TN", name, "/XML", str(xml))

    def start() -> None:
        scheduler("/Run", "/TN", name)

    def stop() -> None:
        scheduler("/End", "/TN", name)

    worker = ScheduledWorker(start, stop)
    try:
        yield worker
    finally:
        try:
            subprocess.run(["schtasks.exe", "/End", "/TN", name], capture_output=True, timeout=TIMEOUT)
        finally:
            scheduler("/Delete", "/TN", name, "/F")
            try:
                scheduler("/Query", "/TN", name)
            except subprocess.CalledProcessError as exc:
                worker.task_removed = exc.returncode != 0
            if not worker.task_removed:
                raise RuntimeError(f"qualification task still exists after deletion: {name}")


def qualify(root: Path) -> dict[str, str | bool | int]:
    with scheduled_worker(root) as worker:
        receipt = exercise_windows(root, worker.start, worker.stop)
    return {**receipt, "task_removed": worker.task_removed}


if __name__ == "__main__":
    if len(sys.argv) == 3:
        roles = {"lead": lead, "worker": worker, "provider": fake_provider}
        roles[sys.argv[1]](Path(sys.argv[2]))
    elif len(sys.argv) != 1 or sys.platform != "win32":
        raise SystemExit("Run python -m tools.qualify_run_worker on the Windows host.")
    else:
        with TemporaryDirectory(prefix="peerhub-qualification-") as temp:
            receipt = qualify(Path(temp))
        print(json.dumps(receipt))
