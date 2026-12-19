"""`peerhub batch run`: flat bounded-parallel asks (spec: batch B1-B10). Workers are fakes; no provider is called."""
import tempfile
from uuid import uuid4
import errno
import hashlib
import json
import ntpath
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub._model_config import batch_worker_seconds
from peerhub._reply_completeness import reply_evidence
from peerhub.core.helper_python import MAIN_MODULE_CODE, helper_python
from peerhub.core.load_limits import ResourceSample
from peerhub.extensions import batch
from peerhub.extensions.ask import provider_traits
from peerhub.extensions.batch import ManifestError, Task

FAKE = str(Path(__file__).resolve().parent / "harness" / "fake_worker.py")
KINDS = {"cc": "cc", "cx": "cx", "ag": "ag", "claude": "cc"}


def task(tid="t1", peer="cc", mode="ok", ws=None, writable=False, **kw):
    return Task(task_id=tid, peer=peer, prompt=f"mode:{mode}\n", workspace=ws, profile=None, writable=writable,
                timeout_s=kw.pop("timeout_s", 30.0), overlap=kw.pop("overlap", None))


def builder(outdir):
    def build(t, *, stream, request_id, db, query_file):
        return [sys.executable, FAKE, str(query_file), str(outdir), t.task_id, stream, request_id, t.peer]
    return build


def run(tmp_path, tasks, n=2, **kw):
    return batch.run_batch(tasks, batch_id="b1", max_parallel=n, db=str(tmp_path / "x.db"),
                           argv_builder=builder(tmp_path), resource_reader=ResourceSample, **kw)


def status_of(report):
    return {r["task_id"]: r["status"] for r in report["tasks"]}


def events(tmp_path):
    rows = [ln.split() for p in tmp_path.glob("events-*.log") for ln in p.read_text().splitlines()]
    return sorted(((k, t, float(ts)) for k, t, ts in rows), key=lambda e: e[2])


def alive(pid):
    if sys.platform == "win32":
        import subprocess
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
        return str(pid).encode() in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ---- ids -------------------------------------------------------------------------------------------------------------
def test_ids_are_stable_prefixed_and_collision_free():
    s1, r1 = batch.derive_ids("a-b", "c")
    s2, r2 = batch.derive_ids("a", "b-c")
    assert (s1, r1) == batch.derive_ids("a-b", "c")
    assert s1 != s2 and r1 != r2
    assert re.fullmatch(r"batch-[0-9a-f]{20}", s1) and re.fullmatch(r"b-[0-9a-f]{20}", r1)
    assert s1[len("batch-"):] != r1[len("b-"):]  # stream and request digests are domain-separated


@pytest.mark.parametrize("stop, stopped_after", [(None, 3), ("middle-object", 2), ("final-object", 3),
                                                  ("cancelled", 2), ("unconfirmed", 2), ("before-gate", 1),
                                                  ("after-gate", 1), ("after-final", 3), ("worker-error", 2),
                                                  ("worker-interrupt", 2)])
def test_chain_orders_gates_and_completes_once(monkeypatch, stop, stopped_after):
    batch_id = "CON"
    db = Path.cwd() / "chain-store.db"
    tasks = [replace(task(str(i), "cx"), task_class="review", after=str(i - 1) if i > 1 else None,
                     chain_binding=("cx", ".", "cx.standard", "binding", "fingerprint", "argv")) for i in range(1, 4)]
    launches = []
    cancel = threading.Event()
    files = {}
    claims = set()

    def publish(name, raw):
        if name == "step-1.json" and stop == "before-gate":
            raise OSError("interrupted")
        assert name not in files
        files[name] = raw
        if (name, stop) in {("step-1.json", "after-gate"), ("final.json", "after-final")}:
            raise OSError("interrupted")

    @contextmanager
    def claim_chain(path, digest):
        assert path == str(db)
        if digest in claims:
            raise batch.ChainAlreadyUsed()
        claims.add(digest)
        yield SimpleNamespace(publish=publish)

    def run_worker(one, **options):
        t, = one
        step = int(t.task_id)
        launches.append(step)
        assert options["chain"] is True and options["max_parallel"] == 1
        assert json.loads(files["claim.json"])["batch_id"] == batch_id
        if step > 1:
            gate = json.loads(files[f"step-{step - 1}.json"])
            assert gate["decision"] == "advance" and gate["verdict"] == "AGREE"
        if step == 2 and stop == "worker-error":
            raise ValueError("unexpected worker failure")
        if step == 2 and stop == "worker-interrupt":
            raise KeyboardInterrupt
        stream, _ = batch.derive_ids(batch_id, t.task_id, chain=True)
        verdict = "OBJECT" if (stop, step) in {("middle-object", 2), ("final-object", 3)} else "AGREE"
        response = f"VERDICT: {verdict}\nSCORE: 100/100\nREPORT\nChecked.\nEND REPORT"
        if step == 2 and stop == "cancelled":
            cancel.set()
        status = "UNCERTAIN" if step == 2 and stop == "unconfirmed" else "COMPLETED"
        return {"tasks": [dict(task_id=t.task_id, **{"class": "review"}, status=status, certainty="TERMINAL",
                               record_id=t.task_id, requested_record_id=t.task_id, response=response,
                               stream_id=stream, response_record_id="response", response_position=1,
                               **reply_evidence(terminal=True, answer_loss=False))]}

    monkeypatch.setattr(batch, "run_batch", run_worker)
    monkeypatch.setattr(batch, "claim_chain", claim_chain)
    run_once = lambda: batch.run_chain(tasks, batch_id=batch_id, db=str(db), cancel=cancel)
    if stop in {"before-gate", "after-gate", "after-final"}:
        with pytest.raises(OSError, match="interrupted"):
            run_once()
        assert ("step-1.json" in files) == (stop != "before-gate")
        assert json.loads(files["final.json"])["status"] == ("completed" if stop == "after-final" else "blocked")
    elif stop in {"worker-error", "worker-interrupt"}:
        error = ValueError if stop == "worker-error" else KeyboardInterrupt
        with pytest.raises(error):
            run_once()
        final = json.loads(files["final.json"])
        assert final["status"] == "blocked"
        assert [row["task_id"] for row in final["rows"]] == ["1"]
    else:
        receipt = run_once()
        assert receipt == files["final.json"]
        final = json.loads(receipt)
        assert final["event"] == "chain_completed" and final["status"] == ("completed" if stop is None else "blocked")
    assert launches == list(range(1, stopped_after + 1))
    assert batch.derive_ids(batch_id, "1", chain=True) != batch.derive_ids(batch_id, "1")
    with pytest.raises(batch.ChainAlreadyUsed, match="chain ID already used; inspect saved evidence"):
        batch.run_chain([replace(tasks[0], prompt="Changed"), *tasks[1:]], batch_id=batch_id, db=str(db), cancel=cancel)
    assert len(launches) == stopped_after


def test_chain_claim_requires_windows(monkeypatch):
    from peerhub.extensions import chain_storage

    monkeypatch.setattr(chain_storage, "sys", SimpleNamespace(platform="linux"))
    with pytest.raises(ValueError, match="execution requires Windows"), chain_storage.claim_chain("/store.db", "claim"):
        pytest.fail("unexpected chain claim")


@pytest.mark.parametrize("batch_id", [".", "..", "CON", "trailing."])
def test_chain_claims_are_handle_bound_and_exclusive(tmp_path, batch_id):
    from peerhub.extensions.chain_storage import claim_chain

    db = tmp_path / "store.db"
    claim = hashlib.sha256(b"peerhub:chain:claim:v1\0" + batch_id.encode("ascii")).hexdigest()
    path = db.with_suffix(".db.chains") / claim
    with claim_chain(str(db), claim) as evidence, ThreadPoolExecutor(max_workers=1) as executor:
        def claim_again():
            with claim_chain(str(db), claim):
                pytest.fail("an already claimed ID was accepted")

        with pytest.raises(batch.ChainAlreadyUsed):
            executor.submit(claim_again).result(timeout=10)
        out = tmp_path / "replacement"
        with pytest.raises(PermissionError):
            path.rename(out)
        evidence.publish("claim.json", b"{}\n")
        assert path.is_dir() and not out.exists()
        with pytest.raises(FileExistsError):
            evidence.publish("claim.json", b"new")
        assert (path / "claim.json").read_bytes() == b"{}\n"


def test_chain_max_receipt_and_case_distinct_ids(tmp_path, monkeypatch):
    tasks = [replace(task(str(i) * 64, "cx", ws=tmp_path), task_class="review", after=str(i - 1) * 64 if i else None,
                     chain_binding=("cx", str(tmp_path), None, "binding", "fingerprint", "argv")) for i in range(8)]
    calls = []

    def worker(one, *, batch_id, **options):
        t, = one
        calls.append(batch.derive_ids(batch_id, t.task_id, chain=True))
        response = "VERDICT: AGREE\nSCORE: 100/100\nREPORT\n" + "a" * 766 + "\nEND REPORT"
        row = {"task_id": t.task_id, "class": "review", "status": "COMPLETED", "certainty": "TERMINAL",
               "record_id": t.task_id, "requested_record_id": t.task_id, "response": response,
               "stream_id": "s" * 254, "response_record_id": "r" * 254, "response_position": 2**63 - 1,
               **reply_evidence(terminal=True, answer_loss=False)}
        return {"tasks": [row]}

    monkeypatch.setattr(batch, "run_batch", worker)
    db = str(tmp_path / "store.db")
    for batch_id in ("A" * 64, "a" * 64):
        raw = batch.run_chain(tasks, batch_id=batch_id, db=db, cancel=threading.Event())
        receipt = json.loads(raw)
        assert len(raw) <= 16528 and raw.isascii() and raw.endswith(b"\n")
        assert receipt["batch_id"] == batch_id and receipt["status"] == "completed"
        assert len(receipt["rows"]) == 8 and all(row["report"] == "a" * 766 for row in receipt["rows"])
    assert len(set(calls)) == len(calls) == 16


def test_chain_refuses_aliased_store_and_changed_claim_before_launch(tmp_path, monkeypatch):
    from peerhub.extensions.chain_storage import _Handles

    db = tmp_path / "store.db"
    alias = tmp_path / "alias.db"
    db.touch()
    os.link(db, alias)
    binding = ("cx", str(tmp_path), None, "binding", "fingerprint", "argv")
    tasks = [replace(task("a", "cx", ws=tmp_path), task_class="lookup", chain_binding=binding),
             replace(task("b", "cx", ws=tmp_path), task_class="lookup", after="a", chain_binding=binding)]
    monkeypatch.setattr(batch, "run_batch", lambda *a, **kw: pytest.fail("unexpected worker"))
    with pytest.raises(OSError, match="multiple hard links"):
        batch.run_chain(tasks, batch_id="claim", db=str(alias), cancel=threading.Event())
    assert not alias.with_name("alias.db.chains").exists()
    alias.unlink()

    digest = hashlib.sha256(b"peerhub:chain:claim:v1\0claim").hexdigest()
    parent = tmp_path / "store.db.chains"
    verify = _Handles.verify_entry

    def replaced(handles, parent_handle, name, child_handle):
        if name == digest:
            raise OSError("chain storage directory changed identity")
        verify(handles, parent_handle, name, child_handle)

    monkeypatch.setattr(_Handles, "verify_entry", replaced)
    with pytest.raises(OSError, match="changed identity"):
        batch.run_chain(tasks, batch_id="claim", db=str(db), cancel=threading.Event())
    assert (parent / digest).is_dir() and not list((parent / digest).iterdir())


@pytest.mark.parametrize("drift", ["profile", "workspace", "grant", "prompt"])
def test_chain_worker_refuses_binding_drift_before_store_mutation(monkeypatch, drift):
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.ask import ask, build_ask_target
    from peerhub.extensions.runtime_contract import PrespawnError

    workspace = Path.cwd()
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(workspace / "no-global"))
    db = Path(tempfile.gettempdir()) / f"peerhub-{uuid4().hex}" / "unused-chain-binding-test.db"  # #1052: outside the workspace
    target = build_ask_target("cx", workspace, profile="cx.standard")
    binding = json.dumps([target.read_only_chain_binding(), hashlib.sha256(b"Original").hexdigest(), "a" * 32],
                         ensure_ascii=True, separators=(",", ":"))
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    monkeypatch.setattr(ask_module, "Workspace", lambda *a, **kw: pytest.fail("unexpected store mutation"))
    options = dict(workspace=workspace.parent if drift == "workspace" else workspace,
                   profile="cx.effort" if drift == "profile" else "cx.standard", writable=drift == "grant")
    with pytest.raises(PrespawnError, match="chain"):
        ask(db, "cx", "Changed" if drift == "prompt" else "Original", fresh=True, _chain_binding=binding, **options)
    assert not db.exists()


@pytest.mark.parametrize("bad", ["", "a b", "a/b", "x" * 65, "a\0b", "é"])
def test_ids_reject_bad_charset(bad):
    with pytest.raises(ManifestError):
        batch.derive_ids(bad, "t")
    with pytest.raises(ManifestError):
        batch.derive_ids("b", bad)


# ---- manifest --------------------------------------------------------------------------------------------------------
def write(tmp_path, doc):
    p = tmp_path / "m.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_manifest_loads_prompt_and_prompt_file(tmp_path):
    (tmp_path / "p.txt").write_text("héllo", encoding="utf-8")
    m = write(tmp_path, {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "hi"},
                                   {"task_id": "b", "peer": "cx", "prompt_file": "p.txt", "profile": "cx.standard",
                                    "timeout_s": 12, "writable": True, "workspace": str(tmp_path)}]})
    a, b = batch.load_manifest(m, batch_id="b1")
    assert (a.prompt, a.writable, a.timeout_s) == ("hi", False, batch.UNSET)
    assert (b.prompt, b.profile, b.writable, b.timeout_s, b.workspace) == ("héllo", "cx.standard", True, 12.0, tmp_path)


@pytest.mark.parametrize("doc", [
    {}, {"tasks": []}, {"tasks": "x"}, {"tasks": [{"peer": "cc", "prompt": "x"}]},
    {"tasks": [{"task_id": "a", "peer": "cc"}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "prompt_file": "y"}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "  "}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "stream": "s"}]},       # stream field removed (B2')
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "bogus": 1}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x"}, {"task_id": "a", "peer": "cx", "prompt": "y"}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "timeout_s": 0}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "timeout_s": float("inf")}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "timeout_s": True}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "writable": "yes"}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "overlap": "write"}]},
    {"tasks": [{"task_id": "a", "peer": "cc", "prompt": "x", "overlap": "read", "writable": True}]},
    {"tasks": [{"task_id": "a b", "peer": "cc", "prompt": "x"}]},
])
def test_manifest_rejects_invalid(tmp_path, doc):
    with pytest.raises(ManifestError):
        batch.load_manifest(write(tmp_path, doc), batch_id="b1")


def test_manifest_rejects_missing_prompt_file_and_bad_json(tmp_path, capsys):
    from peerhub.cli.app import main

    with pytest.raises(ManifestError) as exc_pf:
        batch.load_manifest(write(tmp_path, {"tasks": [{"task_id": "a", "peer": "cc", "prompt_file": "nope.txt"}]}), batch_id="b1")
    assert "[Errno" not in str(exc_pf.value)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ManifestError):
        batch.load_manifest(bad, batch_id="b1")
    with pytest.raises(ManifestError) as exc_mf:
        batch.load_manifest(tmp_path / "missing.json", batch_id="b1")
    assert "[Errno" not in str(exc_mf.value)
    assert main(["batch", "run", "nofile.json", "--batch-id", "b1", "--max-parallel", "1"]) == 1
    err = capsys.readouterr().err
    assert "[Errno" not in err
    assert "next: check manifest path 'nofile.json' (or run peerhub batch run --help)" in err


def test_invalid_json_manifest_reports_line_number_hint(tmp_path, capsys):
    from peerhub.cli.app import main

    bad = tmp_path / "broken.json"
    bad.write_text('{\n  "tasks": [\n    not-json\n  ]\n}\n', encoding="utf-8")
    for extra in ([], ["--json"]):
        assert main(["batch", "run", str(bad), "--batch-id", "b1", "--max-parallel", "1", *extra]) == 1
        captured = capsys.readouterr()
        assert "invalid JSON at line 3" in captured.err
        assert "check manifest path" not in captured.err
        if extra:
            assert json.loads(captured.out)["error"]["code"] == "invalid_manifest"


@pytest.mark.parametrize("n", [0, -1, True, 1.5, float("nan"), "2"])
def test_max_parallel_bounds(n):
    with pytest.raises(ManifestError):
        batch.check_max_parallel(n)


def test_max_parallel_accepts_any_positive_integer():
    values = (1, sys.maxsize, sys.maxsize + 1)
    assert tuple(batch.check_max_parallel(n) for n in values) == values



# ---- validation: peers and workspace overlap -------------------------------------------------------------------------
def test_validate_rejects_unknown_peer(tmp_path):
    with pytest.raises(ManifestError, match="peer"):
        batch.validate_tasks([task(peer="nobody", ws=tmp_path)], kind_of=KINDS.get, traits_of=provider_traits)


def test_validate_requires_existing_workspace(tmp_path):
    with pytest.raises(ManifestError, match="workspace"):
        batch.validate_tasks([task(ws=tmp_path / "missing")], kind_of=KINDS.get, traits_of=provider_traits)


def mk(tmp_path, *names):
    paths = []
    for n in names:
        p = tmp_path / n
        p.mkdir(parents=True, exist_ok=True)
        paths.append(p)
    return paths


def test_overlap_two_readers_ok_writer_reader_rejected(tmp_path):
    (w,) = mk(tmp_path, "w")
    batch.validate_tasks([task("a", peer="cx", ws=w), task("b", peer="cx", ws=w)], kind_of=KINDS.get, traits_of=provider_traits)  # cx: an OS read-only sandbox
    with pytest.raises(ManifestError, match="overlap"):
        batch.validate_tasks([task("a", ws=w, writable=True), task("b", peer="cx", ws=w)], kind_of=KINDS.get, traits_of=provider_traits)


@pytest.mark.parametrize("api", ["oa", "ca", "ga"])
def test_overlap_ignores_api_tasks_that_touch_no_workspace(tmp_path, api):
    """A workspace-free API task shares the launch directory with a policy-only writer without a conflict (docs/batch.md)."""
    from peerhub.core.peer_kinds import ALIASES

    (w,) = mk(tmp_path, "w")
    kinds = {**KINDS, **ALIASES}
    paths = batch.validate_tasks([task("a", ws=w, writable=True), task("b", peer=api, ws=w)], kind_of=kinds.get, traits_of=provider_traits)
    assert paths == {"a": paths["a"], "b": paths["a"]}  # still resolved, so the worker runs in its directory
    batch.validate_tasks([task("a", ws=w), task("b", peer=api, ws=w), task("c", peer=api, ws=w)], kind_of=kinds.get, traits_of=provider_traits)
    with pytest.raises(ManifestError, match="overlap"):  # positive control: the same cc task still conflicts with a real writer
        batch.validate_tasks([task("a", ws=w), task("b", ws=w, writable=True)], kind_of=kinds.get, traits_of=provider_traits)


def test_overlap_ancestor_descendant_and_siblings(tmp_path):
    parent, child, sib = mk(tmp_path, "p", "p/c", "s")
    with pytest.raises(ManifestError, match="overlap"):
        batch.validate_tasks([task("a", ws=parent, writable=True), task("b", ws=child, writable=True)], kind_of=KINDS.get, traits_of=provider_traits)
    batch.validate_tasks([task("a", ws=child, writable=True), task("b", ws=sib, writable=True)], kind_of=KINDS.get, traits_of=provider_traits)


@pytest.mark.parametrize("peer", ["ag", "cc"])
def test_overlap_policy_only_read_only_counts_as_writer_unless_the_task_opts_in(tmp_path, peer):
    """#544: a provider whose read-only mode is its own policy (ag plan mode, cc headless rules) is a writer by default;
    the capability decides, and a task may accept the trade-off with `overlap: read`."""
    (w,) = mk(tmp_path, "w")
    with pytest.raises(ManifestError, match=r'overlap.*"overlap": "read"'):
        batch.validate_tasks([task("a", peer=peer, ws=w), task("b", peer="cx", ws=w)], kind_of=KINDS.get, traits_of=provider_traits)
    batch.validate_tasks([task("a", peer=peer, ws=w, overlap="read"), task("b", peer="cx", ws=w)], kind_of=KINDS.get, traits_of=provider_traits)
    batch.validate_tasks([task("a", peer=peer, ws=w, overlap="read"), task("b", peer=peer, ws=w, overlap="read")], kind_of=KINDS.get, traits_of=provider_traits)
    with pytest.raises(ManifestError, match="overlap"):  # one opt-in does not cover the other task
        batch.validate_tasks([task("a", peer=peer, ws=w, overlap="read"), task("b", peer=peer, ws=w)], kind_of=KINDS.get, traits_of=provider_traits)
    with pytest.raises(ManifestError, match="overlap"):  # a real writer is never excused
        batch.validate_tasks([task("a", peer="cx", ws=w, writable=True), task("b", peer=peer, ws=w, overlap="read")], kind_of=KINDS.get, traits_of=provider_traits)


def test_overlap_read_is_a_manifest_field(tmp_path):
    (w,) = mk(tmp_path, "w")
    doc = {"tasks": [{"task_id": "a", "peer": "ag", "prompt": "x", "workspace": str(w), "overlap": "read"},
                     {"task_id": "b", "peer": "cx", "prompt": "x", "workspace": str(w)}]}
    a, b = batch.load_manifest(write(tmp_path, doc), batch_id="b1")
    assert (a.overlap, b.overlap) == ("read", None)
    batch.validate_tasks([a, b], kind_of=KINDS.get, traits_of=provider_traits)
    assert '"overlap"' in batch.manifest_help()


def test_the_overlap_rule_asks_the_adapter_not_a_provider_name():
    """Every spec states how far it can reach and what keeps a read-only ask read-only (R-adapter-boundary)."""
    from peerhub.extensions.adapters.registry import SPECS

    assert {kind: (s.workspace_access, s.read_only_isolation) for kind, s in SPECS.items()} == {
        "cc": ("write", "provider_policy"), "cx": ("write", "os_sandbox"), "ag": ("write", "provider_policy")}
    for kind in ("ca", "oa", "ga"):
        assert provider_traits(kind).workspace_access == "none"
    assert provider_traits("nobody") is None and provider_traits(None) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only: case-insensitive paths")
def test_overlap_casefold_on_windows(tmp_path):
    (w,) = mk(tmp_path, "Work")
    with pytest.raises(ManifestError, match="overlap"):
        batch.validate_tasks([task("a", ws=w, writable=True), task("b", ws=Path(str(w).upper()), writable=True)], kind_of=KINDS.get, traits_of=provider_traits)


def test_overlap_default_workspace_is_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ManifestError, match="overlap"):
        batch.validate_tasks([task("a", writable=True), task("b", writable=True)], kind_of=KINDS.get, traits_of=provider_traits)


# ---- classification (default UNCERTAIN) ------------------------------------------------------------------------------
def j(**kw):
    from peerhub.extensions.runtime_contract import reply_evidence

    if kw.get("status") in ("delivered", "recovered_terminal") and kw.get("certainty") == "TERMINAL":
        kw = {**reply_evidence(terminal=True, answer_loss=False), **kw}
    return json.dumps(kw)


OK = j(status="delivered", certainty="TERMINAL", response="pong", error=None)


@pytest.mark.parametrize("rc,out,kw,expect", [
    (0, OK, {}, ("COMPLETED", None)),
    (0, j(status="recovered_terminal", certainty="TERMINAL", response="x", error=None), {}, ("COMPLETED", None)),
    (0, j(status="delivered", certainty="TERMINAL", response="", error=None), {}, ("UNVERIFIED", "empty_response")),
    (0, j(status="delivered", certainty="TERMINAL", response="  \n", error=None), {}, ("UNVERIFIED", "empty_response")),
    (1, j(status="failed_not_started", certainty="NOT_STARTED", response=None, error={"code": "delivery_failed"}), {}, ("FAILED", "not_started")),
    (1, j(status="not_executed", certainty="STARTED", task_outcome="NOT_EXECUTED", reason="quota_exhausted", error={"code": "x"}), {}, ("FAILED", "not_executed:quota_exhausted")),
    (1, j(status="uncertain", certainty="STARTED", response=None, error={"code": "delivery_failed"}), {}, ("UNCERTAIN", "uncertain")),
    # #1226: an ag turn a provider limit ended after tool steps spent quota: its own reason, not quota_refused
    (1, j(status="incomplete", certainty="STARTED", response=None, reason="incomplete", refusal_reason="usage_limit",
          error={"code": "incomplete"}), {}, ("FAILED", "incomplete:usage_limit")),
    (1, j(status="incomplete", certainty="STARTED", response=None, reason="incomplete", error={"code": "incomplete"}), {},
     ("FAILED", "incomplete")),
    (1, j(status="error", response=None, error={"code": "delivery_failed"}, guidance={"code": "ask_claim_held"}), {}, ("BLOCKED", "ask_claim_held")),
    (1, j(status="pending_earlier_record", certainty="STARTED", response=None, error={"code": "x"}), {}, ("BLOCKED", "pending_earlier_record")),
    # NOT evidence of NOT_STARTED: whole-command ValueError / conflict / schema codes (spec B5''')
    (2, j(status="error", response=None, error={"code": "invalid_arguments", "message": "x"}), {}, ("UNCERTAIN", "invalid_arguments")),
    (2, j(status="error", response=None, error={"code": "idempotency_conflict", "message": "x"}), {}, ("UNCERTAIN", "idempotency_conflict")),
    (6, j(status="error", response=None, error={"code": "schema_version_error", "message": "x"}), {}, ("UNCERTAIN", "schema_version_error")),
    (3, "", {}, ("UNCERTAIN", "no_result")),
    (0, "\x00 garbage", {}, ("UNCERTAIN", "no_result")),
    (0, "[1,2]", {}, ("UNCERTAIN", "no_result")),
    (0, OK, {"overflow": True}, ("UNCERTAIN", "output_overflow")),
    (None, "", {"killed": True}, ("UNCERTAIN", "killed")),
    # delivered but exit non-zero / error present is not success
    (1, OK, {}, ("UNCERTAIN", "exit_1")),
    (0, j(status="delivered", certainty="TERMINAL", response="x", error={"code": "e"}), {}, ("UNCERTAIN", "error_present")),
    (0, j(status="delivered", certainty="STARTED", response="x", error=None), {}, ("UNCERTAIN", "certainty_STARTED")),
])
def test_classify_table(rc, out, kw, expect):
    assert batch.classify_worker(rc, out, **kw) == expect


def test_classify_uses_last_json_document_and_ignores_leading_noise():
    assert batch.classify_worker(0, "warn: x\n" + OK + "\n") == ("COMPLETED", None)


@pytest.mark.parametrize("output", [
    OK.replace('"pong"', '"SAFETY: missing", "response": "pong"'),
    OK.encode().replace(b"pong", b"p\xffng"),
    OK + '\n{"response": "SAFETY:',
])
def test_classify_rejects_damaged_reply_envelope(output):
    assert batch.classify_worker(0, output) == ("UNCERTAIN", "no_result")


# ---- scheduler -------------------------------------------------------------------------------------------------------
def max_overlap(ev):
    cur = best = 0
    for kind, _t, _ts in sorted(ev, key=lambda e: (e[2], 0 if e[0] == "E" else 1)):
        cur += 1 if kind == "S" else -1
        best = max(best, cur)
    return best


def test_statuses_for_every_worker_mode(tmp_path):
    modes = {"ok": "COMPLETED", "empty": "UNVERIFIED", "notstarted": "FAILED", "refused": "FAILED", "uncertain": "UNCERTAIN",
             "claimheld": "BLOCKED", "valueerror": "UNCERTAIN", "crash": "UNCERTAIN", "garbage": "UNCERTAIN"}
    report = run(tmp_path, [task(f"t-{m}", mode=m) for m in modes], n=4)
    assert status_of(report) == {f"t-{m}": s for m, s in modes.items()}
    assert batch.exit_code(report) == 1


def test_all_completed_exit_zero_and_report_shape(tmp_path):
    report = run(tmp_path, [task("a"), task("b", peer="cx")], n=2)
    assert batch.exit_code(report) == 0
    assert set(report) >= {"batch_id", "max_parallel", "tasks"} and report["batch_id"] == "b1" and report["max_parallel"] == 2
    for row in report["tasks"]:
        assert set(row) >= {"task_id", "peer", "stream", "status", "request_id", "elapsed_s"}
        assert (row["stream"], row["request_id"]) == batch.derive_ids("b1", row["task_id"])
        assert "response" not in row  # replies are included only with responses=True
    assert [r["task_id"] for r in report["tasks"]] == ["a", "b"]  # manifest order, not completion order


@pytest.mark.platform_sensitive
@pytest.mark.parametrize("task_ids", [("Review", "review"), ("CON", "NUL", "AUX", "COM1")])
def test_prompt_files_preserve_each_task_on_windows(tmp_path, task_ids):
    """Every worker reads its own prompt even when public task names alias Windows files."""
    tasks = [Task(tid, "cx", f"distinct instructions for {tid}", None, None, False, 30.0) for tid in task_ids]
    ready = threading.Barrier(len(tasks), timeout=30)
    paths = []
    echo = ("import json,sys; from pathlib import Path; "
            "print(json.dumps(dict(status='delivered',certainty='TERMINAL',error=None,"
            "reply_complete=True,reply_completeness_version=4,"
            "record_id='r',requested_record_id='r',stream_id=sys.argv[2],request_id=sys.argv[3],peer_id=sys.argv[4],"
            "response=Path(sys.argv[1]).read_text(encoding='utf-8'))))")

    def build(t, *, query_file, **kwargs):
        paths.append(query_file)
        ready.wait()  # Both writes happen before either child reads its prompt.
        return [sys.executable, "-c", echo, str(query_file), kwargs["stream"], kwargs["request_id"], t.peer]

    report = batch.run_batch(tasks, batch_id="filenames", max_parallel=len(tasks), db=str(tmp_path / "core.db"),
                             argv_builder=build, responses=True)
    assert status_of(report) == dict.fromkeys(task_ids, "COMPLETED")
    assert {row["task_id"]: row["response"] for row in report["tasks"]} == {task.task_id: task.prompt for task in tasks}
    assert len({ntpath.normcase(str(path)) for path in paths}) == len(tasks)
    assert not {path.stem.upper() for path in paths} & {"CON", "NUL", "AUX", "COM1"}
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize("db_dir,scratch", [(".peerhub", ".peerhub/tmp"), ("custom", "custom/.peerhub/tmp")])
def test_concurrent_batches_use_independent_store_scratch(tmp_path, db_dir, scratch):
    from concurrent.futures import ThreadPoolExecutor

    ready = threading.Barrier(2, timeout=10)
    queries = []

    def build(t, *, query_file, **kwargs):
        queries.append(query_file)
        slot = ready.wait()
        assert query_file.read_text(encoding="utf-8") == t.prompt
        return [sys.executable, FAKE, str(query_file), str(tmp_path), f"worker-{slot}", kwargs["stream"], kwargs["request_id"], t.peer]

    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [
            pool.submit(batch.run_batch, [task()], batch_id="b1", max_parallel=1,
                        db=str(tmp_path / db_dir / "core.db"), argv_builder=build)
            for _ in range(2)
        ]
        for run in runs:
            assert run.result()["tasks"][0]["status"] == "COMPLETED"
    assert len(queries) == 2 and queries[0].parent != queries[1].parent
    # On Windows Path.resolve() sometimes returns the same directory in extended-length form (prefix backslash x2 and
    # a question mark) when two threads create it at once, so compare directories by identity, not by string (#434).
    assert all(os.path.samefile(query.parent.parent, tmp_path / scratch) for query in queries)
    assert list((tmp_path / scratch).iterdir()) == []


@pytest.mark.parametrize("fault,reason", [
    ("write", "query_write_failed:OSError"),
    ("argv", "worker_setup_error:ValueError"),
    ("spawn", "spawn_failed:FileNotFoundError"),
])
def test_setup_failure_emits_complete_json_and_continues(tmp_path, monkeypatch, capsys, fault, reason):
    from peerhub.cli.app import main

    manifest = write(tmp_path, {"tasks": [
        {"task_id": tid, "peer": "cx", "prompt": "mode:ok"} for tid in ("bad", "good")
    ]})
    real_write = Path.write_bytes
    real_popen = batch.subprocess.Popen
    build = builder(tmp_path)
    attempted = []
    bad_request = batch.derive_ids("b1", "bad")[1]

    def failing_write(path, *args, **kwargs):
        if path.name == f"{bad_request}.txt":
            raise OSError(errno.ENOSPC, "injected full disk")
        return real_write(path, *args, **kwargs)

    def failing_builder(t, **kwargs):
        attempted.append(t.task_id)
        if fault == "argv" and t.task_id == "bad":
            raise ValueError("injected argv failure")
        return build(t, **kwargs)

    def failing_spawn(argv, **kwargs):
        if argv[4] == "bad":
            raise OSError(errno.ENOENT, "injected spawn failure")
        return real_popen(argv, **kwargs)

    if fault == "write":
        monkeypatch.setattr(Path, "write_bytes", failing_write)
    if fault == "spawn":
        monkeypatch.setattr(batch.subprocess, "Popen", failing_spawn)
    monkeypatch.setattr(batch, "default_argv_builder", failing_builder)
    assert main(["--db", str(tmp_path / "x.db"), "batch", "run", str(manifest),
                 "--batch-id", "b1", "--max-parallel", "1", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert [r["task_id"] for r in report["tasks"]] == ["bad", "good"]
    assert status_of(report) == {"bad": "FAILED", "good": "COMPLETED"}
    assert report["tasks"][0]["reason"] == reason
    assert attempted == (["good"] if fault == "write" else ["bad", "good"])
    assert [t for k, t, _ in events(tmp_path) if k == "S"] == ["good"]
    for row in report["tasks"]:
        assert (row["stream"], row["request_id"]) == batch.derive_ids("b1", row["task_id"])
        assert "elapsed_s" in row
    assert batch.exit_code(report) == 1
    assert list((tmp_path / ".peerhub" / "tmp").iterdir()) == []


def test_exception_after_launch_cleans_up_and_continues(tmp_path, monkeypatch):
    real_start = threading.Thread.start
    real_popen = batch.subprocess.Popen
    processes = []
    failed = False

    def popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        if args[0][:2] == [sys.executable, FAKE]:
            processes.append(proc)
        return proc

    def start(thread):
        nonlocal failed
        if thread._target is batch._drain and not failed:
            failed = True
            raise RuntimeError("injected reader setup failure")
        return real_start(thread)

    monkeypatch.setattr(batch.subprocess, "Popen", popen)
    monkeypatch.setattr(threading.Thread, "start", start)
    report = run(tmp_path, [task("bad", mode="hang"), task("good")], n=1)
    assert [r["task_id"] for r in report["tasks"]] == ["bad", "good"]
    assert status_of(report) == {"bad": "UNCERTAIN", "good": "COMPLETED"}
    assert report["tasks"][0]["reason"] == "worker_error:RuntimeError"
    assert len(processes) == 2  # no retry
    assert processes[0].poll() is not None
    assert processes[0].stdout.closed and processes[0].stderr.closed
    assert batch.exit_code(report) == 1


def test_missing_worker_row_is_uncertain_in_manifest_order(tmp_path, monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(threading.Thread, "join", lambda self: None)
    report = run(tmp_path, [task("a"), task("b")])
    assert [r["task_id"] for r in report["tasks"]] == ["a", "b"]
    assert status_of(report) == {"a": "UNCERTAIN", "b": "UNCERTAIN"}
    assert all(r["reason"] == "missing_worker_result:KeyError" for r in report["tasks"])
    assert batch.exit_code(report) == 1


def test_never_exceeds_max_parallel_and_reaches_it(tmp_path):
    tasks = [task(f"t{i}", mode="slow") for i in range(6)]
    run(tmp_path, tasks, n=2)
    assert max_overlap(events(tmp_path)) == 2
    for p in tmp_path.glob("events-*.log"):
        p.unlink()
    run(tmp_path, tasks, n=1)
    assert max_overlap(events(tmp_path)) == 1


def test_fifo_start_order(tmp_path):
    run(tmp_path, [task(f"t{i}", mode="slow") for i in range(5)], n=1)
    starts = [t for k, t, _ in events(tmp_path) if k == "S"]
    assert starts == [f"t{i}" for i in range(5)]


def test_uncertain_is_never_retried(tmp_path):
    run(tmp_path, [task("u", mode="uncertain")], n=1)
    assert [k for k, t, _ in events(tmp_path) if t == "u"] == ["S", "E"]


def test_huge_stdout_is_capped_without_deadlock(tmp_path):
    report = run(tmp_path, [task("h", mode="huge")], n=1)
    # Windows runners may report the overflow kill as unconfirmed (#598); both stay UNCERTAIN without deadlock.
    assert status_of(report) == {"h": "UNCERTAIN"}
    assert report["tasks"][0]["reason"] in ("output_overflow", "kill_unconfirmed")


def test_worker_timeout_is_killed_and_uncertain(tmp_path, monkeypatch):
    pid_file = tmp_path / "w-h.pid"
    limit = batch_worker_seconds(1, 1.0)  # the built-in worker margin wins over grace_s=1.0
    monkeypatch.setattr(batch, "time", SimpleNamespace(
        monotonic=lambda: time.monotonic() + (limit + 4 if pid_file.is_file() else 0), sleep=time.sleep))
    report = run(tmp_path, [task("h", mode="hang", timeout_s=1)], n=1, grace_s=1.0)
    assert status_of(report) == {"h": "UNCERTAIN"}
    assert report["tasks"][0]["reason"] in ("timeout", "killed")
    assert report["tasks"][0]["timeout_event"]["limit_seconds"] == limit
    assert not alive(int(pid_file.read_text()))


def test_cancel_kills_started_and_blocks_unlaunched(tmp_path):
    cancel = threading.Event()
    tasks = [task(f"t{i}", mode="grandchild") for i in range(4)]
    box = {}
    th = threading.Thread(target=lambda: box.update(r=run(tmp_path, tasks, n=2, cancel=cancel)))
    th.start()
    deadline = time.time() + 20
    while time.time() < deadline and len(list(tmp_path.glob("gc-*.pid"))) < 2:
        time.sleep(0.05)
    assert len(list(tmp_path.glob("gc-*.pid"))) == 2
    cancel.set()
    th.join(30)
    assert not th.is_alive()
    st = status_of(box["r"])
    assert sorted(st.values()) == ["BLOCKED", "BLOCKED", "UNCERTAIN", "UNCERTAIN"]
    assert st["t0"] == st["t1"] == "UNCERTAIN"
    assert batch.exit_code(box["r"]) == 1
    for pid_file in list(tmp_path.glob("gc-*.pid")) + list(tmp_path.glob("w-*.pid")):  # whole tree is gone, grandchildren too
        assert not alive(int(pid_file.read_text()))
    assert list((tmp_path / ".peerhub" / "tmp").iterdir()) == []


def test_kill_unconfirmed_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "kill_tree_confirmed", lambda proc, **kw: False)
    cancel = threading.Event()
    box = {}
    th = threading.Thread(target=lambda: box.update(r=run(tmp_path, [task("g", mode="hang")], n=1, cancel=cancel)))
    th.start()
    while not list(tmp_path.glob("w-*.pid")):
        time.sleep(0.05)
    cancel.set()
    th.join(30)
    row = box["r"]["tasks"][0]
    assert row["status"] == "UNCERTAIN" and row["reason"] == "kill_unconfirmed"
    os.kill(int((tmp_path / "w-g.pid").read_text()), 9) if sys.platform != "win32" else os.system(f"taskkill /F /T /PID {(tmp_path / 'w-g.pid').read_text()} >nul 2>&1")


def test_argv_builder_receives_derived_ids_and_prompt_file(tmp_path):
    seen = []

    def build(t, *, stream, request_id, db, query_file):
        seen.append((t.task_id, stream, request_id, db, Path(query_file).read_text(encoding="utf-8")))
        return [sys.executable, FAKE, str(query_file), str(tmp_path), t.task_id, stream, request_id, t.peer]

    database = str(tmp_path / "abs.db")
    batch.run_batch([task("a")], batch_id="b1", max_parallel=1, db=database, argv_builder=build, resource_reader=ResourceSample)
    tid, stream, rid, db, text = seen[0]
    assert (stream, rid) == batch.derive_ids("b1", tid) and db == database and text == "mode:ok\n"


def test_default_argv_passes_absolute_db_and_ask_flags(tmp_path):
    t = Task("a", "cx", "p", tmp_path, "cx.standard", True, 90.0)
    argv = batch.default_argv_builder(t, stream="S", request_id="R", db=str(tmp_path / "x.db"), query_file=tmp_path / "q.txt")
    assert argv[:argv.index("--db")] == helper_python(MAIN_MODULE_CODE)  # #1131: no cwd or PYTHONPATH namesake
    assert argv[argv.index("--db") + 1] == str(tmp_path / "x.db") and os.path.isabs(argv[argv.index("--db") + 1])
    assert argv.index("--db") < argv.index("ask")  # global option precedes the subcommand
    for flag, val in (("--stream", "S"), ("--request-id", "R"), ("--profile", "cx.standard"), ("--query-file", str(tmp_path / "q.txt")),
                      ("-w", str(tmp_path)), ("--timeout-seconds", "90.0")):
        assert argv[argv.index(flag) + 1] == val
    assert "--writable" in argv and "--json" in argv and "cx" in argv


def test_worker_interpreter_ignores_peerhub_namesakes(tmp_path, monkeypatch):
    # #1131: a `peerhub/` package in the worker's cwd or on PYTHONPATH neither runs nor gets bytecode.
    import subprocess

    from peerhub import __version__

    marker, decoy = tmp_path / "imported", tmp_path / "workspace" / "peerhub"
    decoy.mkdir(parents=True)
    (decoy / "__init__.py").write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    (decoy / "__main__.py").write_text("print('decoy')\n", encoding="utf-8")
    monkeypatch.chdir(decoy.parent)
    monkeypatch.setenv("PYTHONPATH", str(decoy.parent))
    done = subprocess.run([*helper_python(MAIN_MODULE_CODE), "--version"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and __version__ in done.stdout, done.stderr
    assert not marker.exists() and not (decoy / "__pycache__").exists()


def test_worker_parser_accepts_hyphen_prefixed_profile():
    from peerhub.cli.app import build_parser

    task = Task("a", "cx", "p", None, "-review", False, 30.0)
    argv = batch.default_argv_builder(task, stream="S", request_id="R", db="D:/x.db", query_file=Path("q"))
    assert build_parser().parse_args(argv[argv.index("--db"):]).profile == task.profile


def test_default_argv_omits_optional_flags():
    argv = batch.default_argv_builder(Task("a", "cc", "p", None, None, False, 30.0), stream="S", request_id="R", db="D:/x.db", query_file=Path("q"))
    assert "--writable" not in argv and "--profile" not in argv and "-w" not in argv


def test_report_text_table_is_compact(tmp_path):
    report = run(tmp_path, [task("a")], n=1)
    text = batch.render_text(report)
    assert "a" in text and "COMPLETED" in text and len(text.splitlines()) <= 4


def test_responses_opt_in_only_for_completed_tasks(tmp_path):
    tasks = [task("a"), task("b", mode="uncertain"), task("c", mode="notstarted")]
    plain = run(tmp_path, tasks)
    shown = run(tmp_path, tasks, responses=True)
    assert all("response" not in r for r in plain["tasks"])
    assert [r["response"] for r in shown["tasks"] if "response" in r] == ["pong"]
    assert "response" in shown["tasks"][0]
    strip = lambda rep: [{k: v for k, v in r.items() if k not in ("response", "elapsed_s")} for r in rep["tasks"]]
    assert strip(plain) == strip(shown)
    assert status_of(shown) == {"a": "COMPLETED", "b": "UNCERTAIN", "c": "FAILED"}


def test_denied_empty_task_reports_denied_action_names(tmp_path):
    report = run(tmp_path, [task("a"), task("d", peer="ag", mode="denied")], n=2)
    rows = {r["task_id"]: r for r in report["tasks"]}
    assert (rows["d"]["status"], rows["d"]["reason"]) == ("UNVERIFIED", "denied_empty")
    assert rows["d"]["denied_actions"] == ["read_file", "run_command"]  # names only
    assert "denied_actions" not in rows["a"]  # a task without denied actions keeps the old shape
    lines = batch.render_text(report).splitlines()
    assert "    denied: read_file, run_command" in lines
    assert sum(line.startswith("    denied:") for line in lines) == 1
    assert lines.index("    denied: read_file, run_command") == next(i for i, ln in enumerate(lines) if ln.startswith("d ")) + 1


def test_denied_actions_report_tool_names_only_for_cc_and_ag(tmp_path):
    report = run(tmp_path, [task("c", peer="cc", mode="denied_cc"), task("g", peer="ag", mode="denied")], n=2)
    rows = {r["task_id"]: r for r in report["tasks"]}
    assert rows["c"]["denied_actions"] == ["Edit", "Bash", "Read"]
    assert rows["g"]["denied_actions"] == ["read_file", "run_command"]
    serialized = json.dumps(report)
    assert "a.py" not in serialized and "b.py" not in serialized and "secret.txt" not in serialized
    text = batch.render_text(report)
    assert "    denied: Edit, Bash, Read" in text.splitlines()
    assert "    denied: read_file, run_command" in text.splitlines()
    assert "a.py" not in text and "secret.txt" not in text
    # Direct render_text also strips cc `: detail` suffixes.
    raw_text = batch.render_text({
        "batch_id": "b1", "max_parallel": 1,
        "tasks": [{"task_id": "raw", "peer": "cc", "status": "UNVERIFIED", "reason": "denied_empty",
                   "request_id": "r1", "denied_actions": ["Edit: private/path.py", "Edit: other.py"]}],
    })
    assert "    denied: Edit" in raw_text.splitlines()
    assert "private/path.py" not in raw_text


def test_render_text_adds_reply_only_when_present(tmp_path):
    plain = batch.render_text(run(tmp_path, [task("a")], n=1))
    text = batch.render_text(run(tmp_path, [task("a")], n=1, responses=True))
    assert "pong" not in plain
    assert text.splitlines()[:2] == plain.splitlines()[:2]
    assert text.splitlines()[-2:] == ["--- a reply ---", "pong"]
