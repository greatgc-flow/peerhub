"""M1 public CLI cutover gate items 1, 3, 5: canonical command inventory (derived from the REAL parser), no inert options, help/exit/JSON contract."""
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli.app import build_parser, main
from tests.communication.spec import ROOT
from tools import command_inventory as inv

pytestmark = [pytest.mark.integration]
CT = "2026-10-01T00:00:00Z"


# ------------------------------------------------------------------ gate item 1: inventory derived from the parser, committed, compared
def test_inventory_file_equals_the_real_parser():
    committed = json.loads(inv.INVENTORY.read_text(encoding="utf-8"))
    assert committed == json.loads(inv.render(inv.derive()))
    assert [c["command"] for c in committed["commands"]] == [
        "account bind", "account list", "account show", "ask", "batch run", "diag health", "diag integrity", "diag permissions", "diag quota", "diag readiness", "diag running", "download", "explain",
        "followup cancel", "followup enqueue", "followup import", "followup list", "followup revise", "followup show", "guide", "host-check approve", "host-check list", "host-check show", "host-check verify", "monitor abandon", "monitor inspect-efficiency", "monitor open", "monitor orphan-override", "monitor repair", "observation refresh", "offset advance", "offset get", "outcome", "peer get", "peer list", "peer register",
        "probe", "profile check", "profile list", "profile show", "profile stats", "record append", "record read", "result", "review summary",
        "run ack", "run await", "run inbox", "run submit", "run work", "sandbox grant-read", "session list", "session show", "show ask", "statusline install", "statusline status", "statusline uninstall", "store retarget", "stream create", "stream list", "stream show", "temp", "update"]  # literal oracle: a new/removed leaf must be a conscious edit here and in the file


def test_inventory_detects_divergence_positive_control(monkeypatch):
    real = inv.derive()
    real_build = build_parser

    def extended():
        p = real_build()
        leaf = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction").choices["peer"]._subparsers._group_actions[0].choices["get"]
        leaf.add_argument("--ghost")
        return p

    monkeypatch.setattr("peerhub.cli.app.build_parser", extended)
    assert inv.derive() != real and inv.main(["--check"]) == 1  # an extra parser option makes the committed-file check fail
    monkeypatch.undo()
    assert inv.derive() == real and inv.main(["--check"]) == 0


def test_command_reference_matches_the_parser_inventory():
    reference = (ROOT / "docs" / "commands.md").read_text(encoding="utf-8")
    names = re.findall(r"^\| `([^`]+)` \|", reference, re.MULTILINE)
    assert len(names) == len(set(names)), "duplicate command reference rows"

    inventory = inv.derive()
    expected = {name for node in inventory["groups"] + inventory["commands"]
                for name in (node["command"], *node.get("aliases", []))}
    missing, stale = expected - set(names), set(names) - expected
    assert not (missing or stale), f"docs/commands.md missing {sorted(missing)}, stale {sorted(stale)}"


@pytest.mark.parametrize(("command", "option"), [
    ("ask", "--final-only"), ("batch run", "--responses"),
])
def test_output_flag_is_documented_in_reference_and_help(command, option, capsys):
    reference = (ROOT / "docs" / "commands.md").read_text(encoding="utf-8")
    assert re.search(rf"`[^`]*{re.escape(option)}(?: |`)", reference)
    code, out, err = run(capsys, "unused.db", *command.split(), "--help")
    assert code == 0 and option in out and not err


# ------------------------------------------------------------------ helpers
def run(capsys, db, *args):
    try:
        code = main(["--db", str(db), *args])
    except SystemExit as e:  # argparse
        code = e.code
    cap = capsys.readouterr()
    return code, cap.out, cap.err


@pytest.fixture
def env(tmp_path, capsys):
    class E:
        pass

    e = E()
    e.tmp, e.n = tmp_path, 0

    def fresh(populate=True):
        e.n += 1
        db = tmp_path / f"db{e.n}" / "core.db"
        db.parent.mkdir()
        if populate:
            for a in (("peer", "register", "--peer", "a"), ("peer", "register", "--peer", "b"), ("stream", "create", "--stream", "s", "--members", "a", "b")):
                assert run(capsys, db, *a)[0] == 0
            for i in range(3):
                assert run(capsys, db, "record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message", "--body", json.dumps(f"m{i}"),
                           "--idempotency-key", f"k{i}", "--created-at", CT)[0] == 0
        return db

    def j(db, *a, code=0):
        c, out, err = run(capsys, db, *a, "--json")
        assert c == code, (a, c, err[-300:])
        return json.loads(out) if out.strip() else None

    e.fresh, e.j, e.run, e.capsys = fresh, j, lambda db, *a: run(capsys, db, *a), capsys
    return e


# ------------------------------------------------------------------ gate item 3: every published option has a behavioural proof of effect
APPEND = ("record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message", "--body", '"m"', "--idempotency-key", "kk", "--created-at", CT)


def _swap(args, flag, value):
    a = list(args)
    a[a.index(flag) + 1] = value
    return a


def _quota_world(e):
    from tests.communication.e2e.test_cli_diag_quota import seed
    from tests.communication.harness.observation import ObservationHarness

    h = ObservationHarness(e.tmp / f"qw{e.n}")
    e.n += 1
    seed(h.db_path, pools=[("P", "QUOTA")], rows=[("peer:a", "quota", "P", "MEASURED", 5, {"remaining": 1}, "s"), ("peer:b", "rate_limit", None, "MEASURED", 5, {"used": 2}, "s")])
    return h.db_path


def x_db(e):
    d1, d2 = e.fresh(), e.fresh(populate=False)
    assert e.j(d1, "peer", "get", "--peer", "a")["peer_id"] == "a"
    assert e.run(d2, "peer", "get", "--peer", "a")[0] == 5  # missing read-only store is unavailable and never bootstrapped


def list_effect(e, entity, option):
    db = e.fresh(populate=False)
    if entity == "peer":
        for peer in ("a", "b", "c"):
            e.j(db, "peer", "register", "--peer", peer)
        command = ["peer", "list"]
        key = "peer_id"
    else:
        for stream in ("a", "b", "c"):
            e.j(db, "stream", "create", "--stream", stream)
        command = ["stream", "list"]
        key = "stream_id"
    if option == "--limit":
        page = e.j(db, *command, "--limit", "1")
        assert len(page["items"]) == 1 and page["next_cursor"]
    elif option == "--cursor":
        first = e.j(db, *command, "--limit", "1")
        second = e.j(db, *command, "--limit", "1", "--cursor", first["next_cursor"])
        assert second["items"][0][key] > first["items"][0][key]


def reg_id(e):
    db = e.fresh(populate=False)
    assert e.j(db, "peer", "register", "--peer", "zed")["peer_id"] == "zed" and e.j(db, "peer", "get", "--peer", "zed")["peer_id"] == "zed"


def reg_name(e):
    assert e.j(e.fresh(False), "peer", "register", "--peer", "p", "--name", "Nom")["display_name"] == "Nom"


def reg_adapter(e):
    assert e.j(e.fresh(False), "peer", "register", "--peer", "p", "--adapter", "ad:1")["adapter_ref"] == "ad:1"


def get_id(e):
    db = e.fresh()
    assert e.j(db, "peer", "get", "--peer", "b")["peer_id"] == "b" and e.run(db, "peer", "get", "--peer", "nobody")[0] == 1


def sc_id(e):
    assert e.j(e.fresh(), "stream", "create", "--stream", "s2")["stream_id"] == "s2"


def sc_title(e):
    assert e.j(e.fresh(), "stream", "create", "--stream", "s2", "--title", "Ttl")["title"] == "Ttl"


def sc_members(e):
    assert e.j(e.fresh(), "stream", "create", "--stream", "s2", "--members", "b", "a")["members"] == ["b", "a"]


def ss_id(e):
    db = e.fresh()
    assert e.j(db, "stream", "show", "--stream", "s")["stream_id"] == "s" and e.run(db, "stream", "show", "--stream", "nope")[0] == 1


def ra_stream(e):
    db = e.fresh()
    e.j(db, "stream", "create", "--stream", "s2", "--members", "a")
    assert e.j(db, *_swap(APPEND, "--stream", "s2"))["stream_id"] == "s2" and e.j(db, *APPEND)["stream_id"] == "s"


def ra_author(e):
    assert e.j(e.fresh(), *_swap(APPEND, "--author-peer", "b"))["author_peer_id"] == "b"


def ra_kind(e):
    assert e.j(e.fresh(), *_swap(APPEND, "--kind", "note"))["kind"] == "note"


def ra_body(e):
    assert e.j(e.fresh(), *_swap(APPEND, "--body", '{"q": 1}'))["body"] == {"q": 1}


def ra_idemp(e):
    db = e.fresh()
    first = e.j(db, *APPEND)
    assert e.j(db, *APPEND)["record_id"] == first["record_id"]  # same key: idempotent retry
    other = e.j(db, *_swap(APPEND, "--idempotency-key", "other"))
    assert other["record_id"] != first["record_id"] and other["position"] == first["position"] + 1  # other key: new record


def ra_created(e):
    assert e.j(e.fresh(), *_swap(APPEND, "--created-at", "2026-01-02T03:04:05Z"))["created_at"] == "2026-01-02T03:04:05Z"


def ra_targets(e):
    assert e.j(e.fresh(), *APPEND, "--targets", "b")["targets"] == ["b"]


def rr_stream(e):
    db = e.fresh()
    e.j(db, "stream", "create", "--stream", "s2", "--members", "a")
    assert len(e.j(db, "record", "read", "--stream", "s")) == 3 and e.j(db, "record", "read", "--stream", "s2") == []


def rr_after(e):
    assert [r["position"] for r in e.j(e.fresh(), "record", "read", "--stream", "s", "--after", "2")] == [3]


def rr_limit(e):
    assert [r["position"] for r in e.j(e.fresh(), "record", "read", "--stream", "s", "--limit", "2")] == [1, 2]


def og_peer(e):
    db = e.fresh()
    e.j(db, "offset", "advance", "--peer", "b", "--stream", "s", "--position", "2", "--revision", "1")
    assert e.j(db, "offset", "get", "--peer", "b", "--stream", "s")["read_through_position"] == 2 and e.j(db, "offset", "get", "--peer", "a", "--stream", "s")["read_through_position"] == 0


def og_stream(e):
    db = e.fresh()
    e.j(db, "stream", "create", "--stream", "s2", "--members", "a")
    e.j(db, "offset", "advance", "--peer", "a", "--stream", "s", "--position", "1", "--revision", "1")
    assert e.j(db, "offset", "get", "--peer", "a", "--stream", "s")["read_through_position"] == 1 and e.j(db, "offset", "get", "--peer", "a", "--stream", "s2")["read_through_position"] == 0


def oa_peer(e):
    db = e.fresh()
    e.j(db, "offset", "advance", "--peer", "a", "--stream", "s", "--position", "1", "--revision", "1")
    assert e.j(db, "offset", "get", "--peer", "b", "--stream", "s")["read_through_position"] == 0


def oa_stream(e):
    db = e.fresh()
    e.j(db, "stream", "create", "--stream", "s2", "--members", "a")
    e.j(db, "offset", "advance", "--peer", "a", "--stream", "s2", "--position", "0", "--revision", "1")
    assert e.j(db, "offset", "get", "--peer", "a", "--stream", "s")["revision"] == 1


def oa_position(e):
    assert e.j(e.fresh(), "offset", "advance", "--peer", "a", "--stream", "s", "--position", "3", "--revision", "1")["read_through_position"] == 3


def oa_revision(e):
    db = e.fresh()
    assert e.run(db, "offset", "advance", "--peer", "a", "--stream", "s", "--position", "1", "--revision", "9")[0] == 3  # CAS lost
    assert e.j(db, "offset", "advance", "--peer", "a", "--stream", "s", "--position", "1", "--revision", "1")["revision"] == 2


def dh_stream(e):
    db = e.fresh()
    assert e.j(db, "diag", "health", "--stream", "s")["record_count"] == 3
    missing = e.j(db, "diag", "health", "--stream", "zz", code=1)
    assert missing["status"] == "NOT_FOUND" and missing["schema_version"] == "2.0"


def dh_obsdb(e):
    db, q = e.fresh(), _quota_world(e)
    own = e.j(db, "diag", "health", "--stream", "s")["observations"]
    other = e.j(db, "diag", "health", "--stream", "s", "--observation-db", str(q))["observations"]
    assert own["source_db"] == str(db) and own["status"] == "UNAVAILABLE"
    assert other["source_db"] == str(q) and other["latest_total"] == 2 and other["status"] == "OK"


def dh_touches(e):
    db = e.fresh()
    command = ("diag", "health", "--stream", "s")
    assert "overlap" not in e.j(db, *command)["health"]
    assert e.j(db, *command, "--touches", "a.py,b.md")["health"]["overlap"] == {
        "status": "unavailable", "delivery_id": None, "requested": ["a.py", "b.md"],
        "dirty": None, "reason": "no_active_delivery",
    }


def diag_stale_roots_effect(e):
    from peerhub.core.store import CoreStore

    db = e.fresh()
    workspace = (e.tmp / "relocated").resolve()
    workspace.mkdir()
    recorded = workspace / "old-ask"
    CoreStore(db).append_record(stream_id="s", author_peer_id="a", kind="prompt", body="fixture",
                                metadata={"ask_workspace": str(recorded)}, idempotency_key="stale", created_at=CT)
    command = ("diag", "--stale-roots")
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(db.parent)
        default = e.j(db, *command)
        overridden = e.j(db, *command, "--workspace", str(workspace))

    assert default["workspace_root"] == str(db.parent.resolve())
    assert default["stale_prefixes"] == [{"root": str(recorded), "count": 1}]
    assert overridden["workspace_root"] == str(workspace)
    assert overridden["columns"]["records.metadata_json.ask_workspace"] == {"CURRENT": 1, "STALE": 0, "FOREIGN": 0}
    assert overridden["stale_prefixes"] == []


def store_retarget_effect(e, key):
    from peerhub.core.store import CoreStore

    db = e.fresh()
    old, new = e.tmp / "old", e.tmp / "new"
    new.mkdir()
    CoreStore(db).append_record(stream_id="s", author_peer_id="a", kind="prompt", body="fixture",
                                metadata={"ask_workspace": str(old)}, idempotency_key="retarget", created_at=CT)
    before = db.read_bytes()
    command = ("store", "retarget", "--from", str(old), "--to", str(new))
    column = "records.metadata_json.ask_workspace"
    if key == "--from":
        result = e.j(db, *_swap(command, "--from", str(old.with_name("other"))))
        assert result["columns"][column]["count"] == 0
    elif key == "--to":
        other = new.with_name("other")
        result = e.j(db, *_swap(command, "--to", str(other)))
        assert result["columns"][column]["samples"] == [{"before": str(old), "after": str(other)}]
    elif key == "--apply":
        result = e.j(db, *command, "--apply")
        assert Path(result["backup_path"]).read_bytes() == before
        assert result["remaining_stale_count"] == 0 and db.read_bytes() != before
        return
    else:
        argv = ("store", "--json", *command[1:]) if key == "group JSON" else (*command, "--json")
        code, out, err = e.run(db, *argv)
        assert code == 0 and not err and json.loads(out)["columns"][column]["count"] == 1
    assert db.read_bytes() == before


def dq_obsdb(e):
    db, q = e.fresh(), _quota_world(e)
    assert e.j(db, "diag", "quota", "--json", code=5)["status"] == "UNAVAILABLE"
    assert e.j(db, "diag", "quota", "--json", "--observation-db", str(q))["status"] == "OK"


def dq_peer(e):
    q = _quota_world(e)
    items = [i["subject_ref"] for g in e.j(q, "diag", "quota", "--json", "--peer", "peer:b")["pools"] for i in g["items"]]
    assert items == ["peer:b"]


def dq_pool(e):
    q = _quota_world(e)
    items = [i["subject_ref"] for g in e.j(q, "diag", "quota", "--json", "--pool", "P")["pools"] for i in g["items"]]
    assert items == ["peer:a"]


def dq_json(e):
    q = _quota_world(e)
    assert e.j(q, "diag", "quota", "--json")["schema_version"] == "1.0"
    assert not e.run(q, "diag", "quota")[1].lstrip().startswith("{")  # human text, not JSON, without the flag


def version_effect(e, flag):
    from peerhub._version import __version__
    code, out, err = e.run(e.tmp / "unused.db", flag)
    assert code == 0 and out.strip() == f"peerhub {__version__}" and not err
    assert not (e.tmp / "unused.db").exists()


def update_effect(e, flag):
    from peerhub.cli import update
    from tests.communication.e2e.test_cli_update import fake_check

    with pytest.MonkeyPatch.context() as patch:
        if flag == "--plan":
            patch.setattr(update.psutil, "process_iter", lambda: iter(()))
            assert e.j(e.fresh(), "update", flag)["status"] == "READY"
        else:
            fake_check(patch, offline=True)
            db = e.tmp / "unused.db"
            code, out, err = e.run(db, "update", "--check")
            assert code == 0 and out.startswith("Packaged defaults ") and not err
            if flag == "--json":
                assert e.j(db, "update", "--check")["codex_models"]["source"] == "bundled"
            assert not db.exists()


EFFECT = {
    "* --version": lambda e: version_effect(e, "--version"),
    "* -v": lambda e: version_effect(e, "-v"),
    "* -V": lambda e: version_effect(e, "-V"),
    "* --db": x_db,
    "peer list --limit": lambda e: list_effect(e, "peer", "--limit"),
    "peer list --cursor": lambda e: list_effect(e, "peer", "--cursor"),
    "peer register --peer": reg_id, "peer register --name": reg_name, "peer register --adapter": reg_adapter, "peer get --peer": get_id,
    "stream create --stream": sc_id, "stream create --title": sc_title, "stream create --members": sc_members, "stream show --stream": ss_id,
    "stream list --limit": lambda e: list_effect(e, "stream", "--limit"),
    "stream list --cursor": lambda e: list_effect(e, "stream", "--cursor"),
    "record append --stream": ra_stream, "record append --author-peer": ra_author, "record append --kind": ra_kind, "record append --body": ra_body,
    "record append --idempotency-key": ra_idemp, "record append --created-at": ra_created, "record append --targets": ra_targets,
    "record read --stream": rr_stream, "record read --after": rr_after, "record read --limit": rr_limit,
    "offset get --peer": og_peer, "offset get --stream": og_stream, "offset advance --peer": oa_peer, "offset advance --stream": oa_stream,
    "offset advance --position": oa_position, "offset advance --revision": oa_revision,
    "diag --stale-roots": diag_stale_roots_effect,
    "store --json": lambda e: store_retarget_effect(e, "group JSON"),
    **{f"store retarget {flag}": lambda e, flag=flag: store_retarget_effect(e, flag)
       for flag in ("--from", "--to", "--apply", "--json")},
    "diag health --stream": dh_stream, "diag health --observation-db": dh_obsdb, "diag health --touches": dh_touches,
    "diag quota --observation-db": dq_obsdb, "diag quota --peer": dq_peer, "diag quota --pool": dq_pool, "diag quota --json": dq_json,
    "update --check": lambda e: update_effect(e, "--check"),
    "update --plan": lambda e: update_effect(e, "--plan"),
    "update --json": lambda e: update_effect(e, "--json"),
}

from tests.communication.e2e.cli_extension_effects import EFFECT as EXTENSION_EFFECT
EFFECT.update(EXTENSION_EFFECT)



def universal_json_effect(e, command):
    """Exercise JSON at its declared parser level, without a leaf flag masking it."""
    from types import SimpleNamespace
    from tests.communication.e2e.cli_extension_effects import (
        account_effect, batch_effect, refresh_effect, session_inspection_effect,
    )
    prefix = [] if command == "*" else command.split()
    def run(db, *argv):
        if list(argv[:len(prefix)]) != prefix or "--json" not in argv:
            return e.run(db, *argv)
        args = [arg for arg in argv if arg != "--json"]
        args.insert(len(prefix), "--json")
        return e.run(db, *args)
    def machine(db, *argv, code=0):
        actual, out, err = run(db, *argv, "--json")
        assert actual == code, err
        return json.loads(out)
    proxy = SimpleNamespace(**e.__dict__)
    proxy.run, proxy.j = run, machine
    root = prefix[0] if prefix else "peer"
    if root == "account":
        account_effect(proxy, "list", "--json")
    elif root == "batch":
        batch_effect(proxy, "--dry-run")
    elif root == "observation":
        refresh_effect(proxy, "--json")
    elif root == "session":
        session_inspection_effect(proxy, "show" if command.endswith("show") else "list", "--json")
    elif root == "profile":
        action = prefix[1] if len(prefix) == 2 else "list"
        argv = ["profile", action, *{"show": ["cx.standard"], "check": ["--offline"]}.get(action, [])]
        result = machine(e.tmp / "unused.db", *argv)
        assert result["schema_version"] == "1.0"
    elif root == "outcome":
        db, ask_id = _outcome_ask(e)
        assert machine(db, "outcome", ask_id, "accepted") == {"ask_id": ask_id, "outcome": "accepted"}
    else:
        db = e.fresh()
        commands = {
            "*": ["peer", "get", "--peer", "a"],
            "peer": ["peer", "get", "--peer", "a"],
            "peer register": ["peer", "register", "--peer", "json-worker"],
            "peer get": ["peer", "get", "--peer", "a"],
            "peer list": ["peer", "list"],
            "stream": ["stream", "show", "--stream", "s"],
            "stream create": ["stream", "create", "--stream", "json-stream"],
            "stream show": ["stream", "show", "--stream", "s"],
            "stream list": ["stream", "list"],
            "record": ["record", "read", "--stream", "s"],
            "record append": APPEND,
            "record read": ["record", "read", "--stream", "s"],
            "offset": ["offset", "get", "--peer", "a", "--stream", "s"],
            "offset get": ["offset", "get", "--peer", "a", "--stream", "s"],
            "offset advance": ["offset", "advance", "--peer", "a", "--stream", "s", "--position", "1", "--revision", "1"],
            "diag health": ["diag", "health"],
            "diag integrity": ["diag", "integrity"],
            "guide": ["guide"],
        }
        result = machine(db, *commands[command], code=4 if command == "diag health" else 0)
        assert result


for _command in (
    "*", "account", "batch", "diag health", "diag integrity", "guide",
    "observation", "observation refresh", "offset", "offset advance", "offset get", "outcome", "peer",
    "peer get", "peer list", "peer register", "profile", "profile check", "profile list", "profile show", "profile stats",
    "record", "record append", "record read", "session", "session list", "session show",
    "stream", "stream create", "stream list", "stream show",
):
    EFFECT[f"{_command} --json"] = lambda e, command=_command: universal_json_effect(e, command)


def _outcome_ask(e):
    from peerhub.extensions.ask import ask
    from tests.communication.fakes import FakeRuntimeTarget

    db = e.fresh(populate=False)
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("terminal", {"response": "ok"}))
    return db, ask(db, "cx", "question", runtime=runtime)["requested_record_id"]


def _outcome_effect(e, field):
    db, ask_id = _outcome_ask(e)
    if field == "ask_id":
        code, _, err = e.run(db, "outcome", "missing", "accepted")
        assert code == 1 and "[ask_not_found]" in err
        assert e.j(db, "outcome", ask_id, "accepted")["ask_id"] == ask_id
    else:
        for outcome in ("accepted", "rejected", "retried"):
            assert e.j(db, "outcome", ask_id, outcome)["outcome"] == outcome


EFFECT.update({f"outcome {field}": lambda e, field=field: _outcome_effect(e, field) for field in ("ask_id", "outcome")})


def _abandon_effect(e):
    from peerhub.extensions.ask import ask
    from tests.communication.fakes import FakeRuntimeTarget

    db = e.fresh(populate=False)
    lost = ask(db, "worker", "question", stream_id="stream", runtime=FakeRuntimeTarget().script_deliver(("started", "exec"), ("timeout", 1, True)))
    args = ("monitor", "abandon", "--stream", "stream", "--ask", lost["record_id"])
    assert e.j(db, *args)["status"] == "preview"
    closed = e.j(db, *args, "--apply", "--cause", "lost caller", "--queue", "keep")
    assert (closed["status"], closed["cause"], closed["queue"], closed["record_id"], closed["stream_id"]) == (
        "abandoned", "lost caller", "keep", lost["record_id"], "stream")


for _option in ("--stream", "--ask", "--apply", "--cause", "--queue", "--json"):
    EFFECT[f"monitor abandon {_option}"] = _abandon_effect

def _show_effect(e, field):
    from tests.communication.e2e.test_wait_job_views import PROMPT, RESPONSE, _seed_show

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("peerhub.extensions.caller.host_id", lambda: "fixture-host")
        db, _ = _seed_show(patch)
        assert e.j(db, "show", "ask", PROMPT, "--full")["response_record_id"] == RESPONSE
        if field == "record_id":
            assert e.j(db, "show", "ask", RESPONSE, "--full", code=1)["reason"] == "unknown_id"
        elif field == "--full":
            code, _, err = e.run(db, "show", "ask", PROMPT)
            assert code == 2 and "--full" in err
        else:
            missing = e.tmp / "missing-show.sqlite"
            assert e.j(missing, "show", "ask", PROMPT, "--full", code=5)["status"] == "UNAVAILABLE"
            code, out, err = e.run(missing, "show", "ask", PROMPT, "--full")
            assert code == 5 and not out and "store_missing" in err


def _show_group_json(e):
    missing = e.tmp / "missing-show.sqlite"
    code, out, _ = e.run(missing, "show", "--json", "ask", "missing", "--full")
    assert code == 5 and json.loads(out)["status"] == "UNAVAILABLE"


def _result_effect(e, field):
    from tests.communication.e2e.test_wait_job_views import PROMPT, RESPONSE, _seed_show

    with pytest.MonkeyPatch.context() as patch:
        db, _ = _seed_show(patch)
        if field == "record_id":
            assert e.j(db, "result", RESPONSE)["prompt_id"] == PROMPT
            assert e.j(db, "result", "s@3", code=1)["reason"] == "unknown_id"
        elif field == "--full":
            assert "response" not in e.j(db, "result", PROMPT)
            assert e.j(db, "result", PROMPT, "--full")["response"] == "complete answer"
        else:
            code, out, err = e.run(db, "result", PROMPT)
            assert code == 0 and "verified s@2" in out and not err
            assert e.j(db, "result", PROMPT)["locator"] == "s@2"


def _review_effect(e, field):
    from tests.communication.package.test_lead_output_contract import _review

    a, b = e.tmp / "a", e.tmp / "b"
    a.write_text(_review(95), encoding="utf-8", newline="\n")
    b.write_text(_review(91), encoding="utf-8", newline="\n")
    code, out, err = e.run("unused.db", "review", "summary", str(b), str(a))
    assert code == 0 and not err
    assert out.splitlines() == [f"{b} VERDICT AGREE SCORE 91 SAFETY 0 PRE 0 EDGE 0", f"{a} VERDICT AGREE SCORE 95 SAFETY 0 PRE 0 EDGE 0"]
    if field == "group":
        code, out, err = e.run("unused.db", "review", "--json", "summary", str(b), str(a))
    elif field == "summary":
        code, out, err = e.run("unused.db", "review", "summary", str(b), str(a), "--json")
    elif field == "--expect-sha":
        code, out, err = e.run("unused.db", "review", "summary", str(b), str(a), "--expect-sha", "a" * 40)
        assert (code, out) == (2, "")
        assert str(b) in err and "missing or invalid Reviewed-SHA" in err
        return
    else:
        return
    assert code == 0 and not err
    assert json.loads(out) == [dict(path=str(path), score=score, safety=0, pre=0, edge=0,
                                    verdict="AGREE", reviewed_sha=None)
                               for path, score in [(b, 91), (a, 95)]]


def _override_effect(e, field):
    from peerhub.extensions import bridge_recovery

    db = e.fresh()
    (db.parent / "workspace.generation").write_bytes(b"i00-fixture-generation")
    argv = ("monitor", "orphan-override", "--delivery", "d", "--invocation", "1")
    seen = []
    real_override = bridge_recovery.orphan_override

    def observe(path, delivery, invocation, **options):
        seen.append((path, delivery, invocation, options))
        return real_override(path, delivery, invocation, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bridge_recovery, "orphan_override", observe)
        if field == "--delivery":
            argv = _swap(argv, field, "selected")
        elif field == "--invocation":
            argv = _swap(argv, field, "2")
        extra = {"--apply": ("--apply",), "--expect-fence": ("--apply", "--expect-fence", "digest"),
                 "--reason": ("--apply", "--expect-fence", "digest", "--reason", "Reviewed")}.get(field, ())
        result = e.j(db, *argv, *extra, code=2)
        assert result["reason"] == {"--apply": "expected_fence_required",
                                   "--expect-fence": "override_reason_required"}.get(field, "override_fence_changed")
        assert seen == [(db, argv[3], int(argv[5]), {
            "apply": bool(extra), "expect_fence": "digest" if "--expect-fence" in extra else None,
            "reason": "Reviewed" if "--reason" in extra else None,
        })]
        if field == "--json":
            code, out, _ = e.run(db, *argv)
            assert code == 2 and len(out.splitlines()) > 1 and json.loads(out) == result


EFFECT.update({f"show ask {flag}": lambda e, flag=flag: _show_effect(e, flag)
               for flag in ("record_id", "--full", "--json")})
EFFECT["show --json"] = _show_group_json
EFFECT.update({f"result {field}": lambda e, field=field: _result_effect(e, field)
               for field in ("record_id", "--full", "--json")})
EFFECT["review summary paths"] = lambda e: _review_effect(e, "paths")
EFFECT["review --json"] = lambda e: _review_effect(e, "group")
EFFECT["review summary --json"] = lambda e: _review_effect(e, "summary")
EFFECT["review summary --expect-sha"] = lambda e: _review_effect(e, "--expect-sha")
EFFECT.update({f"monitor orphan-override {flag}": lambda e, flag=flag: _override_effect(e, flag)
               for flag in ("--delivery", "--invocation", "--apply", "--expect-fence", "--reason", "--json")})


def _run_workspace(e, patch):
    from peerhub.extensions import caller, run_worker

    db = e.fresh(populate=False)
    (db.parent / "workspace.generation").write_text("generation", encoding="utf-8")
    patch.setenv(run_worker.ENABLE_ENV, "1")
    patch.setattr(caller, "detect_caller", lambda: {"session": "caller"})
    return db


def _run_submit_effect(e):
    with pytest.MonkeyPatch.context() as patch:
        db = _run_workspace(e, patch)
        argv = ["run", "submit", "lane", "--request-key", "key", "--ask-json", '{"writable":true}']
        code, out, err = e.run(db, *argv)
        assert code == 0 and out.strip() and not err
        assert e.run(db, *argv) == (0, out, "")
        for json_argv in ([*argv, "--json"], ["run", "--json", *argv[1:]]):
            code, payload, err = e.run(db, *json_argv)
            assert code == 0 and not err and json.loads(payload) == {"run_id": out.strip()}
        code, other, err = e.run(db, *_swap(argv, "--request-key", "other"))
        assert code == 0 and other.strip() and other != out and not err
        code, _, err = e.run(db, *_swap(argv, "--ask-json", '{"writable":false}'))
        assert code == 2 and "run_submit_rejected" in err
        with closing(sqlite3.connect(db.parent / "runs.db")) as conn:
            saved = conn.execute("SELECT stream, ask_json FROM runs WHERE run_id = ?", (out.strip(),)).fetchone()
        assert saved == ("lane", '{"writable":true}')


def _run_inbox_effect(e):
    from peerhub.extensions import run_worker

    with pytest.MonkeyPatch.context() as patch:
        db = _run_workspace(e, patch)
        scope = run_worker.RunScope("caller", "generation")
        with closing(sqlite3.connect(db.parent / "runs.db")) as conn:
            store = run_worker.RunStore(conn)
            for invocation in (1, 2):
                run_id = store.submit(scope, str(invocation), "lane", "{}")
                claim = store.claim(scope, run_id)
                assert claim is not None and store.reserve_invocation(claim, invocation)
                assert store.complete(claim, invocation, f"bridge:{invocation}")
            first, second = store.inbox(scope)

        code, out, err = e.run(db, "run", "inbox")
        assert code == 0 and not err
        assert [line.split("\t")[1] for line in out.splitlines()] == [first.run_id, second.run_id]
        code, payload, err = e.run(db, "run", "inbox", "--json")
        assert code == 0 and not err
        first_row, second_row = json.loads(payload)
        assert (first_row["run_id"], second_row["run_id"]) == (first.run_id, second.run_id)
        code, out, err = e.run(db, "run", "await", "--after", str(first.cursor))
        assert code == 0 and not err and out.split("\t")[1] == second.run_id
        code, payload, err = e.run(db, "run", "await", "--after", str(first.cursor), "--json")
        assert code == 0 and not err and json.loads(payload) == [second_row]
        assert e.run(db, "run", "ack", str(first.cursor)) == (0, f"{first.cursor}\n", "")
        code, payload, err = e.run(db, "run", "ack", str(first.cursor), "--json")
        assert code == 0 and not err and json.loads(payload) == {"cursor": first.cursor}
        code, unread, err = e.run(db, "run", "inbox")
        assert code == 0 and not err and unread == out
        assert e.run(db, "run", "inbox", "--ack") == (0, unread, "")
        assert e.run(db, "run", "inbox") == (0, "", "")


def _run_timeout_effect(e):
    from peerhub.extensions import run_worker

    timeouts = []
    with pytest.MonkeyPatch.context() as patch:
        db = _run_workspace(e, patch)
        patch.setattr(run_worker.RunInbox, "await_page", lambda self, scope, *, after=None, timeout=0: timeouts.append(timeout) or [])
        assert e.run(db, "run", "await") == (0, "", "")
        assert e.run(db, "run", "await", "--timeout", "0.25") == (0, "", "")
    assert timeouts == [0, 0.25]


EFFECT.update({f"run submit {flag}": _run_submit_effect for flag in ("stream", "--request-key", "--ask-json", "--json")})
EFFECT["run --json"] = _run_submit_effect
EFFECT.update(dict.fromkeys(("run await --after", "run ack cursor", "run inbox --ack",
                             "run await --json", "run ack --json", "run inbox --json"), _run_inbox_effect))
EFFECT["run await --timeout"] = _run_timeout_effect
_FOLLOWUP_PROVEN: set[str] = set()


def _followup_effect(name):
    """Each option is proven by the public follow-up scenario that exercises it; one run per scenario and process."""
    def effect(e):
        from tests.communication.e2e import test_cli_followup as followup

        if name in _FOLLOWUP_PROVEN:
            return
        from peerhub.extensions import run_worker

        with pytest.MonkeyPatch.context() as patch:
            e.n += 1
            tmp = e.tmp / f"followup{e.n}"
            tmp.mkdir()
            patch.setenv(run_worker.ENABLE_ENV, "1")
            getattr(followup, name)(followup.World(tmp, e.capsys, patch))
        _FOLLOWUP_PROVEN.add(name)
    return effect


_FOLLOWUP_KEYS = {
    "test_enqueue_is_idempotent_starts_nothing_and_the_drain_delivers_fifo": (
        "followup --json", "followup enqueue stream", "followup enqueue --prompt-file", "followup enqueue --request-id",
        "followup enqueue --json", "followup list stream", "followup list --all", "followup list --after",
        "followup list --json", "followup show queue_id", "followup show --full", "followup show --json", "run work --json"),
    "test_empty_stream_anchors_no_turn_and_peer_selection_is_explicit": ("followup enqueue --peer", "followup enqueue --allow-heavy"),
    "test_revise_and_cancel_race_on_revision_and_foreign_ids_read_as_unknown": (
        "followup revise queue_id", "followup revise --prompt-file", "followup revise --expected-revision",
        "followup revise --request-id", "followup revise --allow-heavy", "followup revise --json",
        "followup cancel queue_id", "followup cancel --expected-revision", "followup cancel --json"),
    "test_import_prints_the_report_holds_unproven_rows_and_is_idempotent": ("followup import source", "followup import --json"),
}
EFFECT.update({key: _followup_effect(name) for name, keys in _FOLLOWUP_KEYS.items() for key in keys})


def _deliver_followups_effect(e):
    from peerhub.extensions import run_worker
    from tests.communication.e2e import test_cli_followup as followup

    with pytest.MonkeyPatch.context() as patch:
        e.n += 1
        tmp = e.tmp / f"deliver{e.n}"
        tmp.mkdir()
        patch.setenv(run_worker.ENABLE_ENV, "1")
        followup.test_a_follow_up_queued_during_a_running_ask_is_delivered(followup.Flagged(tmp, e.capsys, patch))


EFFECT["ask --deliver-followups"] = _deliver_followups_effect


def _sandbox_effect(capsys, key):
    from tests.communication.adapters.test_cx_read_grants import mock_windows_acl

    directory = r"C:\tools\interpreter"
    command = ("sandbox", "grant-read", directory)
    with pytest.MonkeyPatch.context() as monkeypatch:
        calls = mock_windows_acl(monkeypatch)
        code, text, err = run(capsys, "unused.db", *command)
        assert code == 0 and not err and f"directory: {directory}" in text
        if key == "sandbox grant-read directory":
            other = r"C:\tools\other-interpreter"
            code, out, err = run(capsys, "unused.db", *command[:2], other)
            assert code == 0 and not err and f"directory: {other}" in out
            assert [argv[1] for argv in calls] == [directory, other]
        else:
            args = ("sandbox", "--json", *command[1:]) if key == "sandbox --json" else (*command, "--json")
            code, out, err = run(capsys, "unused.db", *args)
            assert code == 0 and not err
            assert json.loads(out) == {"status": "granted", "directory": directory, "grants": calls[0][4:]}
            assert len(calls) == 2 and calls[0] == calls[1]


_SANDBOX_EFFECT_KEYS = ("sandbox --json", "sandbox grant-read --json", "sandbox grant-read directory")
EFFECT.update({key: lambda e, key=key: _sandbox_effect(e.capsys, key) for key in _SANDBOX_EFFECT_KEYS})


def _host_check_setup(e, monkeypatch):
    """A repo with a linked worktree and an owner allowlist in the test's temp config home (#1213)."""
    import os
    from peerhub.extensions.adapters import host_check as hc
    from peerhub.extensions.adapters import low_integrity

    monkeypatch.setattr(low_integrity, "writable_by_others", lambda path, **kwargs: [])
    e.n += 1
    root, lane = e.tmp / f"hc{e.n}" / "repo", e.tmp / f"hc{e.n}" / "lane"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")

    def git(*argv):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=root, check=True,
                       capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("worktree", "add", "-q", "--detach", str(lane))
    home = Path(os.environ["PEERHUB_CONFIG_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / hc.ALLOWLIST_NAME).write_text(
        f"version = 1\n[[repo]]\nroot = '{root}'\n[[repo.check]]\nid = 'pytest-node'\n"
        f"argv = ['{sys.executable}', '-m', 'pytest', '--confcutdir={{workspace}}', '--rootdir={{workspace}}', '{{node...}}']\n"
        "slots = { node = 'workspace_test_path' }\n", encoding="utf-8")
    return root, lane


def _host_check_effect(e, key):
    if sys.platform != "win32":
        return  # host checks are Windows only; the other-platform refusal is proven in test_host_check.py
    db = e.tmp / "unused.db"
    with pytest.MonkeyPatch.context() as monkeypatch:
        root, lane = _host_check_setup(e, monkeypatch)
        if key in ("host-check --json", "host-check list --json", "host-check approve --json"):
            listed = e.j(db, "host-check", "list") if key != "host-check --json" else json.loads(
                e.run(db, "host-check", "--json", "list")[1])
            assert listed["approved"] == "not_approved" and listed["repos"][0]["checks"] == ["pytest-node"]
            if key == "host-check approve --json":
                assert e.j(db, "host-check", "approve")["status"] == "approved"
                assert e.j(db, "host-check", "list")["approved"] == "yes"
        elif key.startswith("host-check show"):
            assert e.j(db, "host-check", "show", "pytest-node")["argv"][0] == sys.executable
            code, _, err = e.run(db, "host-check", "show", "absent")
            assert code != 0 and "unknown_check" in err
        elif key.startswith("host-check verify"):
            assert e.j(db, "host-check", "approve")["status"] == "approved"
            flag = "--workspace" if key.endswith("--workspace") else "-w"
            ready = e.j(db, "host-check", "verify", "pytest-node", flag, str(lane), "--host-check-arg",
                        "node=tests/test_a.py", "--expect-paths", "tests/**")
            assert ready["status"] == "ready" and ready["argv"][-1] == "tests/test_a.py"
            assert ready["expect_paths"] == ["tests/**"] and ready["argv"][-2] == "--rootdir={workspace}"
            if key.endswith(("-w", "--workspace")):  # the main checkout's Git folder is writable: refused
                code, _, err = e.run(db, "host-check", "verify", "pytest-node", flag, str(root), "--host-check-arg",
                                     "node=tests/test_a.py")
                assert code != 0 and "git_dir_writable" in err
            if key.endswith("--host-check-arg"):
                code, _, err = e.run(db, "host-check", "verify", "pytest-node", "-w", str(lane), "--host-check-arg",
                                     "node=../outside.py")
                assert code != 0 and "slot_invalid" in err
            if key.endswith("--expect-paths"):
                assert e.j(db, "host-check", "verify", "pytest-node", "-w", str(lane), "--host-check-arg",
                           "node=tests/test_a.py")["expect_paths"] == ["**"]
        else:  # the ask flags reach the plan before any prompt is stored
            assert e.j(db, "host-check", "approve")["status"] == "approved"
            base = ("ask", "cx", "prompt", "-w", str(lane), "--writable", "--expect-paths", "tests/**")
            if key == "ask --host-check-retries":
                code, _, err = e.run(db, *base, "--host-check-retries", "1")
                assert code == 2 and "need --host-check" in err
                code, _, err = e.run(db, *base, "--host-check", "pytest-node", "--host-check-arg", "node=tests/test_a.py",
                                     "--host-check-retries", "4")
                assert code == 2 and "takes 0 to 3" in err
            elif key == "ask --host-check":
                code, _, err = e.run(db, *base, "--host-check", "absent")
                assert code == 2 and "unknown_check" in err
            else:
                code, _, err = e.run(db, *base, "--host-check", "pytest-node", "--host-check-arg", "node=../outside.py")
                assert code == 2 and "slot_invalid" in err
            assert not db.exists()


_HOST_CHECK_EFFECT_KEYS = (
    "host-check --json", "host-check list --json", "host-check approve --json", "host-check show --json",
    "host-check show id", "host-check verify id", "host-check verify -w", "host-check verify --workspace",
    "host-check verify --host-check-arg", "host-check verify --expect-paths", "host-check verify --json",
    "ask --host-check", "ask --host-check-arg", "ask --host-check-retries")
EFFECT.update({key: lambda e, key=key: _host_check_effect(e, key) for key in _HOST_CHECK_EFFECT_KEYS})


def _temp_json_effect(e):
    from peerhub.core import temp_names

    root = e.tmp / "temp"
    root.mkdir()
    (root / f"{temp_names.JOB}example").write_bytes(b"abc")
    db = e.tmp / "unused.db"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(temp_names, "temp_candidates", lambda: [str(root)])
        code, text, err = e.run(db, "temp")
        assert code == 0 and not err and f"{temp_names.JOB}example" in text
        payload = e.j(db, "temp")
    assert payload["entries"][0]["bytes"] == 3 and payload["ownership_proven"] is False


EFFECT["temp --json"] = _temp_json_effect


def _probe_option_effects(e):
    from peerhub.extensions import launch_probe

    db = e.tmp / "unused.db"
    calls = []

    def check(label, workspace, **_kwargs):
        calls.append((label, workspace))
        return 0

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(launch_probe, "_run_probe", check)
        code, _, err = e.run(db, "probe", "--only", "cc.restricted")
        assert code == 2 and "required: --live" in err
        code, _, err = e.run(db, "probe", "--live")
        assert code == 2 and "required: --only" in err
        assert calls == []
        assert e.run(db, "probe", "--live", "--only", "cc.restricted")[0] == 0
        assert e.run(db, "probe", "--live", "--only", "ag.read_only_tools", "--only", "cc.restricted",
                     "--ag-workspace", str(e.tmp))[0] == 0
    assert calls == [("cc.restricted", Path.cwd()), ("ag.read_only_tools", e.tmp), ("cc.restricted", e.tmp)]
    assert not db.exists()


EFFECT.update(dict.fromkeys(("probe --live", "probe --only", "probe --ag-workspace"), _probe_option_effects))


def _probe_clear_effect(e):
    from peerhub.extensions import launch_probe

    db = e.tmp / "unused.db"
    requests = []

    def check(label, workspace, *, results, recovery):
        requests.append((label, workspace, recovery))
        assert results is None
        return 0

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(launch_probe, "_run_probe", check)
        options = ["probe", "--live", "--only", "ag.read_only_tools", "--ag-workspace", str(e.tmp)]
        code, _, err = e.run(db, *options, "--clear-breach", "record", "--reason", "")
        assert code == 2 and "nonblank --reason" in err and requests == []
        assert e.run(db, *options, "--clear-breach", "record", "--reason", "reviewed")[0] == 0
    assert requests == [("ag.read_only_tools", e.tmp, launch_probe._BreachRecovery(("record",), "reviewed"))]
    assert not db.exists()


EFFECT.update(dict.fromkeys(("probe --clear-breach", "probe --reason"), _probe_clear_effect))


def _probe_json_effect(e):
    from peerhub.extensions import launch_probe

    db = e.tmp / "unused.db"
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(launch_probe.PROBES, "cc.restricted", lambda _: "observed restrictions")
        patch.setattr(launch_probe, "_record", lambda *args, **kwargs: launch_probe._Recorded(True))
        assert e.j(db, "probe", "--live", "--only", "cc.restricted") == {
            "checks": [{"name": "cc.restricted", "status": "PASS", "evidence": "observed restrictions", "saved": True}],
        }
    assert not db.exists()


EFFECT["probe --json"] = _probe_json_effect


def _statusline_effect(e, key):
    from peerhub.cli import statusline_cmd, statusline_install

    cfg = e.tmp / "sl-cfg"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
        patch.setenv("PEERHUB_CONFIG_HOME", str(cfg))
        patch.setattr(statusline_install, "_installed_launcher", lambda: str(cfg / "peerhub"))
        if key.endswith("--json"):
            argv = key.split()
            code, _, err = e.run(e.tmp / "unused.db", *argv)
            assert code == 2 and "json" in err.lower()
            return
        if key.startswith("statusline status"):
            patch.chdir(e.tmp)
            assert e.run(e.tmp / "unused.db", "statusline", "status")[0] == 0
            return
        if key.startswith("statusline uninstall"):
            assert e.run(e.tmp / "unused.db", "statusline", "uninstall", "--dry-run")[0] == 0
            return
        if key.startswith("statusline install"):
            flags = ["--max-lines", "3", "--dry-run"]
            if key.endswith("--force"):
                cfg.mkdir(exist_ok=True)
                (cfg / "settings.json").write_text('{"statusLine":{"type":"command","command":"other"}}', encoding="utf-8")
                assert e.run(e.tmp / "unused.db", "statusline", "install", *flags)[0] == 2
                flags.append("--force")
            code, out, err = e.run(e.tmp / "unused.db", "statusline", "install", *flags)
            assert code == 0 and not err and "--peerhub-entry --glyphs unicode --max-lines 3" in out
            assert (cfg / "settings.json").exists() == key.endswith("--force")
            return

        def draw(args, **_):
            assert (args.max_lines, args.color, args.glyphs, args.peerhub_entry) == (3, "never", "ascii", True)
            return "peerhub", False

        patch.setattr(statusline_cmd, "_draw_with_status", draw)
        assert e.run(e.tmp / "unused.db", "statusline", "--peerhub-entry", "--max-lines", "3", "--color", "never",
                     "--glyphs", "ascii")[0] == 0


for _sl_key in (
    "statusline --color",
    "statusline --max-lines",
    "statusline --peerhub-entry",
    "statusline --glyphs",
    "statusline --json",
    "statusline install --dry-run",
    "statusline install --force",
    "statusline install --max-lines",
    "statusline install --json",
    "statusline status --json",
    "statusline uninstall --dry-run",
    "statusline uninstall --json",
):
    EFFECT[_sl_key] = lambda e, key=_sl_key: _statusline_effect(e, key)


def test_every_published_option_has_an_effect_proof():
    assert inv.option_keys(inv.derive()) == sorted(EFFECT)  # a new option/positional/alias at any level without a behavioural proof (or a stale proof) fails here


def test_option_key_walker_closes_the_registry_loopholes():
    import argparse

    p = argparse.ArgumentParser(prog="t")
    p.add_argument("--db")
    sp = p.add_subparsers(dest="c", required=True)
    g = sp.add_parser("grp")
    g.add_argument("--group-level")  # option on an intermediate parser
    leaf = g.add_subparsers(dest="a", required=True).add_parser("leaf")
    leaf.add_argument("--opt", "-o", "--opt-alias")  # secondary aliases
    leaf.add_argument("thing")  # positional
    keys = inv.option_keys(inv.derive(p))
    assert keys == sorted(["* --db", "grp --group-level", "grp leaf --opt", "grp leaf -o", "grp leaf --opt-alias", "grp leaf thing"])
    assert not (set(keys) - {"* --db"}) & set(EFFECT)  # every one would be reported as lacking a proof


@pytest.mark.parametrize("key", sorted(EFFECT))
def test_option_has_observable_effect(key, env):
    EFFECT[key](env)


# ------------------------------------------------------------------ gate item 5: help / exit / JSON contract
LEAVES = [c for c in inv.derive()["commands"]]


@pytest.mark.parametrize("leaf", LEAVES, ids=[c["command"] for c in LEAVES])
def test_leaf_help_exit_zero_lists_every_option_and_unknown_option_exits_2(leaf, capsys):
    argv = leaf["command"].split()
    code, out, err = run(capsys, "unused.db", *argv, "--help")
    assert code == 0 and out.startswith(("usage: peerhub", "usage: peerhub-m1")) and "Traceback" not in err
    for o in leaf["options"]:
        label = o["flags"][0]
        if o["dest"] == "record_id":
            label = {("show", "ask"): "PROMPT_ID", ("result",): "ID", ("download",): "ID"}.get(tuple(argv), label)
        assert label in out, (leaf["command"], o)
    if argv[0] == "diag":
        assert "example" in out.lower()  # public diag leaves carry copyable examples
    values = {"group": "usage", "new_position": "1", "expected_revision": "1", "max_parallel": "1", "outcome": "accepted", "tier": "standard", "invocation": "1"}
    if argv == ["run", "ack"]:
        values["cursor"] = "1"
    req = [x for o in leaf["options"] if o["required"] for value in [values.get(o["dest"], "x")]
           for x in ((value,) if o["positional"] else (o["flags"][0], value))]
    if argv == ["show", "ask"]:
        req = ["x", "--full"]  # Keep the required prompt before options in the unknown-option probe.
    if argv == ["update"]:
        req = ["--check"]  # The mode group is required, so supply a mode to exercise unknown-option handling.
    if argv == ["probe"]:
        req = ["--live", "--only", "cc.restricted"]
    code, out, err = run(capsys, "unused.db", *argv, *req, "--definitely-unknown")
    assert code == 2 and "Traceback" not in err and "unrecognized arguments: --definitely-unknown" in err


@pytest.mark.parametrize("argv,cause,next_command", [
    (["batch", "list"], "invalid choice", "peerhub batch run --help"),
    (["profile", "missing"], "invalid choice", "peerhub profile --help"),
    (["missing"], "invalid choice", "peerhub --help"),
    (["quota"], "invalid choice", "peerhub diag quota --help"),
    (["monitor", "quota"], "invalid choice", "peerhub diag quota --help"),
    (["running"], "invalid choice", "peerhub diag running --help"),
    (["list"], "invalid choice", "peerhub --help"),
    (["create"], "invalid choice", "peerhub --help"),
])
def test_argument_errors_suggest_a_concrete_command(capsys, argv, cause, next_command):
    code, out, err = run(capsys, "unused.db", *argv)
    assert code == 2 and not out
    assert err.startswith("[invalid_arguments] ") and cause in err
    assert err.rstrip().endswith(f"next: {next_command}")


def test_root_help_and_bad_invocations(capsys):
    code, out, err = run(capsys, "x.db", "--help")
    assert code == 0 and all(w in out for w in ("peer", "stream", "record", "offset", "diag"))
    code, out, err = run(capsys, "x.db")
    assert code == 2 and "required" in err and "Traceback" not in err
    code, out, err = run(capsys, "x.db", "diag", "nonsense")
    assert code == 2 and "invalid choice" in err
    r = subprocess.run([sys.executable, "-m", "peerhub.cli.app", "peer", "--nope"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "Traceback" not in r.stderr  # real process, not only in-process


def test_monitor_help_documents_output_capabilities_and_cadence(capsys):
    code, out, err = run(capsys, "unused.db", "monitor", "--help")
    help_text = " ".join(out.split())
    assert code == 0 and not err
    assert all(text in help_text for text in ("TTY", "VT", "non-TTY", "every N s", "1 Hz", "without escapes"))


def test_explicit_default_path_is_classified_as_explicit():
    from peerhub.cli.store_select import DEFAULT_DB_PATH, select_store
    assert select_store(DEFAULT_DB_PATH, discover=False, env={}).source == "explicit"


def test_json_outputs_parse_with_stable_keys(env):
    db = env.fresh()
    assert set(env.j(db, "peer", "get", "--peer", "a")) == {"schema_version", "peer_id", "display_name", "adapter_ref", "metadata", "created_at"}
    assert set(env.j(db, "stream", "show", "--stream", "s")) == {"schema_version", "stream_id", "title", "state", "members", "revision", "metadata", "created_at"}
    rec = env.j(db, "record", "read", "--stream", "s")[0]
    assert set(rec) == {"schema_version", "record_id", "stream_id", "position", "author_peer_id", "kind", "body", "targets", "reply_to", "refs", "metadata",
                        "idempotency_key", "payload_digest", "created_at", "appended_at"}
    assert set(env.j(db, "offset", "get", "--peer", "a", "--stream", "s")) == {"schema_version", "peer_id", "stream_id", "read_through_position", "revision"}
    assert set(env.j(db, "diag", "health", "--stream", "s")) == {"schema_version", "status", "stream_id", "title", "state", "revision", "head_position", "record_count", "members",
                                                              "offsets", "observations", "health"}
    assert set(env.j(db, "diag", "health", "--stream", "s")["health"]) == {"verdict", "reasons", "action", "facts"}  # #522
    assert set(env.j(db, "diag", "health", "--stream", "s")["observations"]) == {"source_db", "status", "latest_total", "by_state", "error"}
    assert set(env.j(db, "diag", "quota", "--json", code=5)) == {"schema_version", "status", "source_db", "read_at", "filters", "overall", "pools", "reset_credits", "error"}


def test_documented_exit_codes_are_the_ones_returned(env):
    db = env.fresh()
    assert env.run(db, "peer", "get", "--peer", "nobody")[0] == 1
    assert env.run(db, *APPEND)[0] == 0
    assert env.run(db, *_swap(APPEND, "--body", '"different"'))[0] == 2  # idempotency conflict
    assert env.run(db, "offset", "advance", "--peer", "a", "--stream", "s", "--position", "1", "--revision", "9")[0] == 3
    assert Path(db).exists()


def test_store_selection_failure_uses_normal_cli_error(monkeypatch, capsys):
    def fail(*a, **k):
        raise ValueError("invalid store selection")
    monkeypatch.setattr("peerhub.cli.app.select_store", fail)
    assert main(["peer", "get", "--peer", "a"]) == 2
    assert "[invalid_arguments] ERROR: invalid store selection; next:" in capsys.readouterr().err


def test_core_read_missing_store_emits_json_when_requested(tmp_path, capsys, monkeypatch):
    missing_db = str(tmp_path / "does_not_exist.db")
    code = main(["--db", missing_db, "peer", "list", "--json"])
    assert code == 5
    out, err = capsys.readouterr()
    assert "database not found" in err
    payload = json.loads(out)
    assert payload["status"] == "UNAVAILABLE"
    assert "database not found" in payload["error"]

    # Default to human text on non-TTY output.
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    code_auto = main(["--db", missing_db, "peer", "list"])
    assert code_auto == 5
    out_auto, err_auto = capsys.readouterr()
    assert out_auto == ""
    assert "[store_missing]" in err_auto and "next:" in err_auto

