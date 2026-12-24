"""R-download-request, R-download-folder and R-download-transfer (#987): `peerhub download` saves the files a verified
reply lists. Every server is on loopback; name lookup, TCP connect and the CA file are the three seams."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from typing import Any, cast

import pytest

from peerhub.cli.app import main
from peerhub.core.store import CoreStore
from peerhub.extensions import ask as ask_module
from peerhub.extensions import download
from peerhub.extensions.adapters import low_integrity
from tests.communication.fakes import FakeRuntimeTarget

REPO = Path(__file__).resolve().parents[2]
TLS = Path(__file__).with_name("fixtures") / "download_tls"
FILES, OTHER = "files.example.org", "other.example.org"
PUBLIC = "93.184.215.14"
PDF = b"%PDF-1.7 content"
WINDOWS = sys.platform == "win32"
windows = pytest.mark.skipif(not WINDOWS, reason="peerhub download --to is Windows only")
Entry = dict[str, Any]
FIELDS = {"schema_version", "status", "prompt_id", "response_record_id", "to", "roots_file", "hosts", "receipt",
          "started_at", "finished_at", "files"}


class Site(ThreadingHTTPServer):
    """A TLS server; `routes` maps a path to its handler, which writes the whole answer."""
    daemon_threads, block_on_close = True, False

    def __init__(self) -> None:
        self.routes: dict[str, Callable[[BaseHTTPRequestHandler], None]] = {}
        self.requests: list[tuple[str | None, str]] = []
        self.stopped = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                site = cast(Site, self.server)
                site.requests.append((self.headers["Host"], self.path))
                site.routes.get(self.path, answer(status=404))(self)
                self.close_connection = True

        super().__init__(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(TLS / "server.pem")
        self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


def answer(body: bytes = b"", *, status: int = 200, length: int | None = -1,
           **headers: str) -> Callable[[BaseHTTPRequestHandler], None]:
    """An answer that announces `length` bytes (-1: as many as it has, None: no length)."""
    def write(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(status)
        if length is not None:
            handler.send_header("Content-Length", str(len(body) if length < 0 else length))
        for name, value in headers.items():
            handler.send_header(name.replace("_", "-"), value)
        handler.end_headers()
        handler.wfile.write(body)
    return write


def to(place: str) -> Callable[[BaseHTTPRequestHandler], None]:
    return answer(status=302, Location=place)


class Net:
    """The seams: what was looked up and which numbers were connected to. Every connection goes to `site`."""

    def __init__(self, site: Site, patch: pytest.MonkeyPatch) -> None:
        self.site, self.routes = site, site.routes
        self.lookups: list[str] = []
        self.connects: list[str] = []
        self.answers: dict[str, Iterator[list[str]]] = {}
        self.on_lookup: Callable[[int], None] = lambda number: None
        self.port: int = site.server_address[1]
        patch.setattr(download, "_lookup", self._lookup)
        patch.setattr(download, "_connect", self._connect)
        patch.setattr(download, "_CA_FILE", str(TLS / "ca.pem"))

    def _lookup(self, host: str) -> list[str]:
        self.lookups.append(host)
        self.on_lookup(len(self.lookups))
        return next(self.answers.get(host, iter(())), [PUBLIC])

    def _connect(self, number: str, timeout: float) -> socket.socket:
        self.connects.append(number)
        return socket.create_connection(("127.0.0.1", self.port), timeout)


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Iterator[Net]:
    site = Site()
    threading.Thread(target=site.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        yield Net(site, monkeypatch)
    finally:
        site.stopped.set()
        site.shutdown()
        site.server_close()


class World:
    def __init__(self, tmp: Path, capsys: pytest.CaptureFixture[str], net: Net) -> None:
        self.tmp, self.capsys, self.net = tmp, capsys, net
        self.root, self.config, self.outside = tmp / "Refs", tmp / "config", tmp / "outside"
        self.db = tmp / "store" / "core.db"
        for folder in (self.root, self.config, self.outside, self.db.parent):
            folder.mkdir()
        self.roots_file = self.config / "download-roots.toml"
        self.allow(self.root)
        CoreStore(self.db)
        self._n, self._asked = count(1), dict[Any, str]()
        self.dir = self.root / "set1"

    def allow(self, *roots: Path) -> None:
        self.roots_file.write_text(f"version = 1\nroots = [{', '.join(f"'{root}'" for root in roots)}]\n",
                                   encoding="utf-8")

    def reply(self, body: Any) -> dict[str, Any]:
        runtime = FakeRuntimeTarget()
        runtime.script_deliver(("started", "exec"), ("terminal", {"response": body}))
        n = next(self._n)
        return ask_module.ask(self.db, "cx", "find files", request_id=f"r{n}", stream_id=f"s{n}", runtime=runtime)

    def run(self, *args: str) -> tuple[int, str, str]:
        self.capsys.readouterr()
        try:
            code = main(["--db", str(self.db), *args])
        except SystemExit as exc:
            code = cast(int, exc.code)
        printed = self.capsys.readouterr()
        return code, printed.out, printed.err

    def ask_id(self, body: Any) -> str:
        if body not in self._asked:
            self._asked[body] = self.reply(body)["requested_record_id"]
        return self._asked[body]

    def preview(self, body: Any) -> tuple[int, str, str]:
        """Exit code, output and errors; an output has every field and its files."""
        code, out, err = self.run("download", self.ask_id(body), "--json")
        assert not out or (set(json.loads(out)) == FIELDS and json.loads(out)["files"]), out
        return code, out, err

    def save(self, *files: Entry, hosts: str = f"{FILES},{OTHER}", folder: str | Path | None = None,
             body: str | None = None) -> tuple[int, str, str]:
        return self.run("download", self.ask_id(body or block(files)), "--to",
                        str(self.dir if folder is None else folder), "--host", hosts, "--json")

    def saved(self, *files: Entry, code: int = 0, **options: Any) -> dict[str, Any]:
        """The result of a run that went ahead."""
        got, out, err = self.save(*files, **options)
        assert got == code, (got, out, err)
        result = json.loads(out)
        assert set(result) == FIELDS and len(result["files"]) >= max(len(files), 1), out
        return result

    def failed(self, *files: Entry, **options: Any) -> tuple[str, str | None]:
        """Reason and detail of the only file, which left nothing but the receipt."""
        result = self.saved(*files, code=1, **options)
        (item,) = result["files"]
        assert (result["status"], item["status"]) == ("failed", "failed")
        assert item["bytes"] is item["sha256"] is item["final_host"] is None
        assert os.listdir(self.dir) == ["00-receipt.json"]
        return item["reason"], item["detail"]

    def refused(self, reason: str, text: str, *files: Entry, exists: bool | None = False, **options: Any) -> None:
        """A refusal before anything is made, looked up or connected to."""
        folder = Path(options.get("folder") or self.dir)
        before = sorted(os.listdir(self.root))
        code, out, err = self.save(*(files or (entry(),)), **options)
        assert (code, out) == (2, ""), (code, out, err)
        assert f"[download_refused] download_refused {reason}: " in err and " ".join(text.split()) in err, err
        assert err.rstrip().endswith("next: peerhub explain download_refused")
        assert sorted(os.listdir(self.root)) == before and (exists is None or os.path.lexists(folder) is exists)
        assert self.net.lookups == self.net.connects == self.net.site.requests == []


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], net: Net) -> World:
    monkeypatch.setenv("PEERHUB_OWNER", "fixture-reader")
    for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(low_integrity, "writable_by_others", lambda path, **kwargs: [])  # a temp folder's own rights
    return World(tmp_path.resolve(), capsys, net)


def entry(path: str = "/a.pdf", name: str = "a.pdf", host: str = FILES) -> Entry:
    return {"url": f"https://{host}{path}", "name": name}


def fenced(content: str) -> str:
    return f"Found them.\n\n```peerhub-download\n{content}\n```\n"


def block(files: Any) -> str:
    return fenced(json.dumps(files, ensure_ascii=False))


def junction(link: Path, target: Path) -> None:
    import _winapi

    getattr(_winapi, "CreateJunction")(str(target), str(link))


# --- 1

def test_preview_only_reads(world: World) -> None:
    world.roots_file.unlink()
    before = sorted(world.tmp.rglob("*"))
    asked = world.reply(block([entry("/자료.pdf", "자료 1.pdf"), entry("/b", "b.HWP", OTHER)]))
    code, out, err = world.run("download", asked["requested_record_id"], "--json")
    assert (code, err) == (0, "")
    unknown = dict.fromkeys(("reason", "detail", "final_host", "bytes", "sha256"))
    assert json.loads(out) == {
        "schema_version": 1, "status": "listed", "prompt_id": asked["requested_record_id"],
        "response_record_id": asked["response_record_id"], "to": None, "roots_file": None, "hosts": [FILES, OTHER],
        "receipt": None, "started_at": None, "finished_at": None,
        "files": [{"n": 1, "name": "01-자료 1.pdf", "url": f"https://{FILES}/자료.pdf", "status": "listed", **unknown},
                  {"n": 2, "name": "02-b.HWP", "url": f"https://{OTHER}/b", "status": "listed", **unknown}]}
    code, out, err = world.run("download", asked["requested_record_id"])
    assert (code, err) == (0, "")
    assert out.splitlines()[1:] == [f"01 {FILES} 01-자료 1.pdf https://{FILES}/자료.pdf",
                                    f"02 {OTHER} 02-b.HWP https://{OTHER}/b"]
    assert out.startswith(f"listed 2 files from {FILES}, {OTHER}")
    assert [path for path in sorted(world.tmp.rglob("*")) if world.db.parent not in path.parents] == [
        path for path in before if world.db.parent not in path.parents]
    assert world.net.lookups == world.net.connects == []


@pytest.mark.parametrize("args", [("--to", "DIR"), ("--host", FILES), ("--to", "DIR", "--host", "*.example.org"),
                                  ("--to", "DIR", "--host", "127.0.0.1"), ("--to", "DIR", "--host", ",")])
def test_to_and_host_need_each_other(world: World, args: tuple[str, ...]) -> None:
    code, out, err = world.run("download", world.ask_id(block([entry()])), *args)
    assert (code, out) == (2, "") and err.startswith("[invalid_arguments] "), err
    assert world.net.lookups == []


def test_saving_needs_windows(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download, "SUPPORTED", False)
    world.refused("unsupported_platform", "saving works on Windows only; without --to the list is shown")
    assert world.preview(block([entry()]))[0] == 0


# --- 2

def _change(db: Path, statement: str, *values: Any) -> None:
    with closing(sqlite3.connect(db)) as conn:
        for (trigger,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            conn.execute(f"DROP TRIGGER {trigger}")
        assert conn.execute(statement, values).rowcount
        conn.commit()


def test_only_the_reply_result_would_print(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import delivery_reads, run_worker

    asked = world.reply(block([entry()]))
    prompt, reply = asked["requested_record_id"], asked["response_record_id"]
    generation = delivery_reads.running_workspace_generation(world.db)
    assert generation
    scope = run_worker.RunScope("fixture-reader", generation)
    with closing(sqlite3.connect(world.db.parent / "runs.db")) as conn:
        runs = run_worker.RunStore(conn)
        settled, waiting = (runs.submit(scope, f"request-{n}", asked["stream_id"], "{}") for n in (1, 2))
        claim = runs.claim(scope, settled)
        assert claim is not None and runs.reserve_invocation(claim, 7) and runs.complete(claim, 7, "bridge:1")
    for identifier in (prompt, reply, settled):
        code, out, err = world.run("download", identifier, "--json")
        listed = json.loads(out)
        assert (code, err, set(listed)) == (0, "", FIELDS), identifier
        assert (listed["status"], listed["prompt_id"], listed["response_record_id"]) == ("listed", prompt, reply)

    def as_result(identifier: str, code: int) -> None:
        for flags in ((), ("--json",)):
            shown = world.run("result", identifier, *flags)
            assert shown[0] == code
            assert world.run("download", identifier, *flags) == shown
            assert world.run("download", identifier, "--to", str(world.dir), "--host", FILES, *flags) == shown or not WINDOWS
        assert not world.dir.exists() and world.net.lookups == []

    as_result("absent", 1)
    as_result(waiting, 3)
    with monkeypatch.context() as patch:
        patch.setenv("PEERHUB_OWNER", "somebody-else")
        as_result(prompt, 1)
    with monkeypatch.context() as patch:
        patch.setattr(delivery_reads, "running_workspace_generation", lambda db: "another")
        as_result(prompt, 1)
    _change(world.db, "UPDATE bridge_deliveries SET acked=0")
    as_result(prompt, 3)
    as_result(reply, 1)
    _change(world.db, "UPDATE bridge_deliveries SET acked=1")
    assert world.run("download", prompt)[0] == 0
    _change(world.db, "UPDATE records SET body_json=? WHERE record_id=?", json.dumps(block([entry("/evil.pdf")])), reply)
    as_result(prompt, 3)


# --- 3
NONE = "the reply has no complete peerhub-download block"
KEYS = "must be an object with exactly the text fields url and name"
BLOCKS: dict[str, tuple[Any, str]] = {
    "none": ("Nothing found.", NONE),
    "other-fence": ("```json\n[]\n```", NONE),
    "not-closed": (block([entry()]).rstrip("\n`"), NONE),
    "not-text": ({"files": [entry()]}, NONE),
    "two": (block([entry()]) + block([entry("/b.pdf")]), "the reply has 2 peerhub-download blocks"),
    "second-not-closed": (block([entry()]) + "```peerhub-download\n[", "the reply has 2 peerhub-download blocks"),
    "not-json": (fenced("[{]"), "is not valid: it is not JSON"),
    "deep": (fenced("[" * 60000), "is not valid: it is not JSON"),
    "repeated-key": (fenced('[{"url": "https://files.example.org/a", "name": "a.pdf", "name": "b.pdf"}]'),
                     "is not valid: a key is repeated"),
    "no-list": (block(entry()), "is not valid: it must be a list of 1 to 20 files"),
    "empty": (block([]), "is not valid: it must be a list of 1 to 20 files"),
    "21": (block([entry()] * 21), "is not valid: it must be a list of 1 to 20 files"),
    "too-large": (fenced(json.dumps([entry()]) + "\n" + "가" * 21846), "is not valid: it is larger than 64 KiB"),
    "not-an-object": (block([entry(), "https://files.example.org/SECRET"]), f"entry 2: {KEYS}"),
    "extra-key": (block([entry(), {**entry(), "SECRET": 1}]), f"entry 2: {KEYS}"),
    "missing-key": (block([{"url": "https://files.example.org/SECRET"}]), f"entry 1: {KEYS}"),
    "not-a-string": (block([{"url": "https://files.example.org/SECRET", "name": 5}]), f"entry 1: {KEYS}"),
}


@pytest.mark.parametrize("name", BLOCKS)
def test_block_rules(world: World, name: str) -> None:
    body, message = BLOCKS[name]
    if not isinstance(body, str):
        with pytest.raises(download.DownloadRefusal, match=message):
            download.read_request(body)
        return
    code, out, err = world.preview(body)
    assert (code, out) == (2, "") and "download_refused request: " in err and message in err, err
    assert "SECRET" not in err
    if WINDOWS:
        world.refused("request", message, body=body)


def test_a_block_of_64_kib_with_20_files_is_read(world: World) -> None:
    listed = json.dumps([entry()] * 20)
    for body in (fenced(listed + " " * (65536 - len(listed))), fenced(listed).replace("\n", "\r\n")):
        code, out, err = world.preview(body)
        assert code == 0, err
        assert [item["name"] for item in json.loads(out)["files"]][::19] == ["01-a.pdf", "20-a.pdf"]


# --- 4
BAD_URL = "url must be https://HOST/... with a DNS name"
URLS: dict[str, tuple[str, str] | None] = {
    "https://files.example.org/a?b=c#f": (FILES, "/a?b=c"), "HTTPS://Files.Example.ORG": (FILES, "/"),
    "https://files.example.org/%41/자료.pdf": (FILES, "/%41/%EC%9E%90%EB%A3%8C.pdf"),
    "https://files.example.org.evil.net/": ("files.example.org.evil.net", "/"),
    "https://evil.net/files.example.org": ("evil.net", "/files.example.org"),
    **dict.fromkeys((
        "http://files.example.org/", "https://files.example.org:443/", "https://u@files.example.org/",
        "https://files.example.org\\@evil.net/", "https://files.example.org./", "https://127.0.0.1/", "https://[::1]/",
        "https://files.example.org/a b", "https://files.example.org/a\tb", "file:///c:/x", "https://localhost/",
        "https://files.example.org?x", "https://files.example.org/\x9b", "https://files.example.org/\ud800",
        "https://files.example.or\u212a/", "http\u017f://files.example.org/", "https://자료.example.org/")),
}


@pytest.mark.parametrize("url", URLS, ids=lambda url: ascii(url)[1:-1])
def test_url_rules(world: World, url: str) -> None:
    expected = URLS[url]
    body = fenced(json.dumps([{"url": url, "name": "a.pdf"}]))
    code, out, err = world.preview(body)
    if expected is None:
        assert (code, out) == (2, "") and f"entry 1: {BAD_URL}" in err, err
        return
    host, target = expected
    assert (code, json.loads(out)["hosts"]) == (0, [host])
    if WINDOWS and host == FILES:
        world.net.routes[target] = answer(PDF)
        assert world.saved(body=body)["status"] == "saved"
        assert (world.net.lookups, world.net.site.requests) == ([FILES], [(FILES, target)])
    elif WINDOWS:
        world.refused("host", f"the list needs {host}; name each with --host if you trust it", body=body)


def test_url_length_counts_after_encoding(world: World) -> None:
    start = f"https://{FILES}/"
    for url, code in ((start + "a" * (2048 - len(start)), 0), (start + "a" * (2049 - len(start)), 2),
                      (start + "가" * 224, 0), (start + "가" * 225, 2)):
        got, _, err = world.preview(block([{"url": url, "name": "a.pdf"}]))
        assert got == code and (code == 0 or "entry 1: url is longer than 2048 characters" in err), err


# --- 5

def test_name_rules(world: World) -> None:
    names = ["NUL.pdf", "CLAUDE.md", "한글 (1) & 'b', c-d_e.HWPX", ".env.txt", "n" * 76 + ".pdf"]
    code, out, err = world.preview(block([entry(name=name) for name in names]))
    assert code == 0, err
    assert [item["name"] for item in json.loads(out)["files"]] == [
        f"{n:02d}-{name}" for n, name in enumerate(names, 1)]
    for name, rule in (("..", "use only"), ("a.exe", "end in one of"), ("a.pdf.lnk", "end in one of"),
                       ("pdf", "end in one of"), ("", "use only"), ("a:b.pdf", "use only"), ("a/b.pdf", "use only"),
                       ("a\\b.pdf", "use only"), ("a\nb.pdf", "use only"), ("a.pdf\n", "use only"),
                       ("\u202ea.pdf", "use only"), (unicodedata.normalize("NFD", "자료") + ".pdf", "use only"),
                       ("n" * 77 + ".pdf", "80")):
        with pytest.raises(download.DownloadRefusal) as refused:
            download.read_request(block([entry(), entry(name=name)]))
        assert "download_refused request: entry 2: name " in str(refused.value) and rule in str(refused.value), name


# --- 6

@windows
def test_hosts_are_checked_before_the_first_file(world: World) -> None:
    world.refused("host", f"the list needs {OTHER}; name each with --host if you trust it",
                  entry("/1"), entry("/2"), entry("/3", host=OTHER), hosts=FILES)


# --- 7
ADDRESSES = {
    "8.8.8.8": True, "2606:4700::1111": True, "10.0.0.1": False, "127.0.0.1": False, "169.254.169.254": False,
    "100.64.0.1": False, "192.168.1.1": False, "0.0.0.0": False, "224.0.0.1": False, "255.255.255.255": False,
    "::1": False, "fe80::1%5": False, "fc00::1": False, "::ffff:127.0.0.1": False, "::ffff:8.8.8.8": False,
    "64:ff9b::7f00:1": False, "2002:7f00:1::1": False, "2001:0:1::1": False, "ff0e::1": False, "ff02::1": False,
    "ff05::2": False,
}


@windows
def test_private_addresses_get_no_connection(world: World) -> None:
    net = world.net
    net.routes["/a.pdf"] = answer(PDF)
    for n, (number, public) in enumerate(ADDRESSES.items()):
        net.answers[FILES] = iter([[number]])
        result = world.saved(entry(), folder=world.root / f"n{n}", code=0 if public else 1)
        assert net.connects == ([number] if public else []), number
        assert result["files"][0]["reason"] == (None if public else "address")
        net.connects.clear()
    net.answers[FILES] = iter([["10.0.0.1", "::1", "8.8.8.8", "1.1.1.1"], [], ["not a number"]])
    assert world.saved(entry(), folder=world.root / "mixed")["status"] == "saved"
    assert net.connects == ["8.8.8.8"]
    for name in ("none", "text"):
        assert world.saved(entry(), folder=world.root / name, code=1)["files"][0]["reason"] == "address"
    net.on_lookup = lambda number: (_ for _ in ()).throw(socket.gaierror("SECRET"))
    result = world.saved(entry(), folder=world.root / "unknown", code=1)
    assert result["files"][0]["reason"] == "address" and "SECRET" not in json.dumps(result)
    assert net.connects == ["8.8.8.8"]


# --- 8

@windows
def test_tls(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    net = world.net
    net.routes["/a.pdf"] = answer(PDF)
    good = world.saved(entry(), folder=world.root / "good")
    assert good["files"][0]["sha256"] == hashlib.sha256(PDF).hexdigest()
    net.site.requests.clear()
    wrong = world.saved(entry(host="wrong.example.org"), folder=world.root / "wrong", hosts="wrong.example.org", code=1)
    assert (wrong["files"][0]["reason"], wrong["files"][0]["detail"]) == ("tls", "certificate")
    monkeypatch.setattr(download, "_CA_FILE", None)  # as in production: the test CA is unknown
    unknown = world.saved(entry(), folder=world.root / "unknown", code=1)
    assert (unknown["files"][0]["reason"], unknown["files"][0]["detail"]) == ("tls", "certificate")
    assert net.site.requests == []


def test_production_uses_the_default_context_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    default = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda **options: calls.append(options) or default(**options))
    context = download._tls_context()  # pyright: ignore[reportPrivateUsage]
    assert calls == [{"cafile": None}]
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname
    assert context.verify_flags == default().verify_flags
    limits = [getattr(download, f"_{name}") for name in ("FILE_BYTES", "RUN_BYTES", "FILE_SECONDS", "RUN_SECONDS", "WAIT_SECONDS")]
    assert limits == [100 << 20, 500 << 20, 300, 900, 30]


# --- 9

@windows
def test_redirects(world: World) -> None:
    net = world.net
    net.routes.update({"/a.pdf": answer(PDF), "/same": to("/a.pdf"), "/other": to(f"https://{OTHER}/a.pdf"),
                       "/%EC%9E%90": answer(PDF), "/hangul": to("/자".encode().decode("latin-1")), "/loop": to("/loop")})
    numbers = ("8.8.4.4", "1.0.0.1")
    for n, (path, final) in enumerate({"/same": FILES, "/other": OTHER, "/hangul": FILES}.items()):
        net.answers[FILES], net.answers[OTHER] = (iter([[numbers[0]], [numbers[1]]]) if final == FILES else iter([[numbers[0]]]),
                                                  iter([[numbers[1]]]))
        result = world.saved(entry(path), folder=world.root / f"ok{n}")
        assert (result["files"][0]["final_host"], result["files"][0]["url"]) == (final, f"https://{FILES}{path}")
        assert net.lookups == [FILES, final] and net.connects == list(numbers), path
        net.lookups.clear()
        net.connects.clear()
    for n, (place, detail) in enumerate({
        "https://evil.example.net/a": "evil.example.net", "//evil.example.net/a": "evil.example.net",
        f"http://{FILES}/a.pdf": "invalid", f"https://{FILES}:8443/a.pdf": "invalid", "https://10.0.0.1/": "invalid",
        "https://[": "invalid", f"https://u:SECRET@{FILES}/": "invalid", "file:///c:/SECRET": "invalid", "": "invalid",
    }.items()):
        net.routes["/bad"] = to(place) if place else answer(status=302)
        result = world.saved(entry("/bad"), folder=world.root / f"bad{n}", code=1)
        assert (result["files"][0]["reason"], result["files"][0]["detail"]) == ("redirect", detail), place
        assert net.lookups == [FILES] and "SECRET" not in json.dumps(result)
        net.lookups.clear()
    net.connects.clear()
    assert world.saved(entry("/loop"), folder=world.root / "loop", code=1)["files"][0]["reason"] == "redirect"
    assert net.lookups == [FILES] * 6 and len(net.connects) == 6


@windows
def test_a_redirect_to_a_private_second_answer_gets_no_connection(world: World) -> None:
    net = world.net
    net.routes.update({"/same": to("/a.pdf"), "/other": to(f"https://{OTHER}/a.pdf"), "/a.pdf": answer(PDF)})
    for path, host in (("/same", FILES), ("/other", OTHER)):
        net.answers = {FILES: iter([[PUBLIC], ["127.0.0.1"]]), OTHER: iter([["127.0.0.1"]])}
        result = world.saved(entry(path), folder=world.root / path[1:], code=1)
        assert result["files"][0]["reason"] == "address"
        assert net.lookups == [FILES, host] and net.connects == [PUBLIC]
        net.lookups.clear()
        net.connects.clear()


# --- 10

@windows
def test_size_limits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download, "_FILE_BYTES", 1000)
    monkeypatch.setattr(download, "_RUN_BYTES", 2500)
    world.net.routes.update({"/fits": answer(b"x" * 1000), "/announced": answer(b"", length=1001),
                             "/more": answer(b"x" * 1001, length=None), "/cut": answer(b"x" * 900, length=1000),
                             "/rest": answer(b"x" * 601, length=None)})
    result = world.saved(entry("/announced"), entry("/cut"), entry("/fits"), entry("/rest"), entry("/fits"), code=1)
    assert [item["reason"] for item in result["files"]] == ["too_large", "incomplete", None, "too_large", "too_large"]
    assert world.net.lookups == [FILES] * 4  # the last file: nothing is left for this run
    assert world.saved(entry("/more"), folder=world.root / "more", code=1)["files"][0]["reason"] == "too_large"


def _goodbye(handler: BaseHTTPRequestHandler) -> None:
    handler.wfile.flush()
    cast(ssl.SSLSocket, handler.connection).unwrap()


def _hang_up(handler: BaseHTTPRequestHandler) -> None:
    """End the TCP connection without the TLS goodbye, as a cut line does."""
    handler.wfile.flush()
    socket.socket.shutdown(handler.connection, socket.SHUT_RDWR)


@windows
@pytest.mark.parametrize("name", ["short", "short-cut", "chunk-cut", "chunks-stop", "no-length-cut", "no-answer"])
def test_short_and_cut_bodies(world: World, name: str) -> None:
    def cut(handler: BaseHTTPRequestHandler) -> None:
        if name != "no-answer":
            handler.send_response(200)
            if name.startswith("chunk"):
                handler.send_header("Transfer-Encoding", "chunked")
            elif name.startswith("short"):
                handler.send_header("Content-Length", "10")
            handler.end_headers()
            handler.wfile.write({"chunk-cut": b"9\r\nabcde", "chunks-stop": b"5\r\nabcde\r\n"}.get(name, b"abcde"))
        _goodbye(handler) if name == "short" else _hang_up(handler)

    world.net.routes["/a.pdf"] = cut
    assert world.failed(entry()) == ("incomplete", {"short": "5 of 10 bytes"}.get(name))


@windows
def test_whole_bodies_without_a_length_are_saved(world: World) -> None:
    def chunked(handler: BaseHTTPRequestHandler) -> None:
        answer(b"5\r\nabcde\r\n0\r\n\r\n", length=None, Transfer_Encoding="chunked")(handler)

    def until_the_end(handler: BaseHTTPRequestHandler) -> None:
        answer(b"abcde", length=None)(handler)
        _goodbye(handler)

    world.net.routes.update({"/chunked": chunked, "/end": until_the_end})
    result = world.saved(entry("/chunked"), entry("/end"))
    assert [item["sha256"] for item in result["files"]] == [hashlib.sha256(b"abcde").hexdigest()] * 2


@windows
def test_encoding(world: World) -> None:
    world.net.routes.update({"/gzip": answer(b"x", Content_Encoding="gzip"), "/br": answer(b"x", Content_Encoding="br"),
                             "/transfer": answer(b"x", Transfer_Encoding="gzip, chunked"),
                             "/plain": answer(PDF, Content_Encoding="identity"), "/missing": answer(status=404),
                             "/partial": answer(PDF, status=206)})
    result = world.saved(*(entry(path) for path in ("/gzip", "/br", "/transfer", "/plain", "/missing", "/partial")), code=1)
    assert [(item["reason"], item["detail"]) for item in result["files"]] == [
        ("encoding", None)] * 3 + [(None, None), ("status", "404"), ("status", "206")]


@windows
def test_html_page(world: World) -> None:
    pages = (b"<!DOCTYPE html><title>Sign in</title>", b"\xef\xbb\xbf\r\n  <HTML lang='ko'>",
             b'<?xml version="1.0"?>\n<!-- x -->\n<!doctype html>', b"<!DOCTYPE HTML PUBLIC ''>")

    def in_two_parts(handler: BaseHTTPRequestHandler) -> None:
        answer(b"<!DOC", length=len(pages[0]))(handler)
        handler.wfile.flush()
        time.sleep(0.05)
        handler.wfile.write(pages[0][5:])

    world.net.routes.update({f"/{n}": answer(page) for n, page in enumerate(pages)})
    world.net.routes.update({"/parts": in_two_parts, "/xml": answer(b"<?xml version='1.0'?><html5data/>")})
    result = world.saved(*(entry(f"/{n}") for n in range(len(pages))), entry("/parts"), entry("/0", "page.html"),
                         entry("/xml", "a.xml"), code=1)
    assert [item["reason"] for item in result["files"]] == ["html"] * 5 + [None, None]
    start = time.monotonic()
    assert download._HTML.match(b"<!---->" * 27) is None  # pyright: ignore[reportPrivateUsage]
    assert time.monotonic() - start < 5


# --- 11

def _drip(first: bytes, piece: bytes) -> Callable[[BaseHTTPRequestHandler], None]:
    def write(handler: BaseHTTPRequestHandler) -> None:
        handler.wfile.write(first)
        ends = time.monotonic() + 20  # longer than any limit under test, so that a missing limit fails and does not hang
        while time.monotonic() < ends and not cast(Site, handler.server).stopped.wait(0.02):
            handler.wfile.write(piece)
            handler.wfile.flush()
    return write


@windows
@pytest.mark.parametrize("name", ["lookup", "connect", "tls", "headers", "body", "body-without-length", "silent-body"])
def test_time_limits(world: World, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    net = world.net
    # The limit that must end the file is the file's own, or for a silent server the longest wait.
    silent = name in ("lookup", "connect", "tls", "silent-body")
    monkeypatch.setattr(download, "_WAIT_SECONDS", 0.4 if silent else 30)
    monkeypatch.setattr(download, "_FILE_SECONDS", 60 if silent else 0.8)
    waits: list[float] = []
    if name == "lookup":
        net.on_lookup = lambda number: net.site.stopped.wait(20) and None
    elif name == "connect":
        def never(number: str, timeout: float) -> socket.socket:
            waits.append(timeout)
            time.sleep(min(timeout, 20))
            raise TimeoutError("timed out")
        monkeypatch.setattr(download, "_connect", never)
    elif name == "tls":
        quiet = socket.create_server(("127.0.0.1", 0))
        net.port = quiet.getsockname()[1]
    head = b"HTTP/1.1 200 OK\r\n"
    net.routes["/a.pdf"] = {
        "headers": _drip(head, b"X"), "body": _drip(head + b"Content-Length: 5000\r\n\r\n", b"x"),
        "body-without-length": _drip(head + b"\r\n", b"x"),
        "silent-body": lambda handler: (handler.wfile.write(head + b"Content-Length: 9\r\n\r\nabc"),
                                        net.site.stopped.wait(20)) and None,
    }.get(name, answer(PDF))
    start = time.monotonic()
    assert world.failed(entry())[0] == "timeout"
    assert time.monotonic() - start < 15
    assert all(wait <= 0.4 for wait in waits)


@windows
def test_no_lookup_after_the_time_of_the_run(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(download, "_RUN_SECONDS", 1.0)
    world.net.routes.update({"/a.pdf": answer(PDF), "/slow": _drip(b"HTTP/1.1 200 OK\r\n", b"X")})
    result = world.saved(entry(), entry("/slow"), entry(), code=1)
    assert [item["reason"] for item in result["files"]] == [None, "timeout", "timeout"]
    assert world.net.lookups == [FILES] * 2


# --- 12

@windows
def test_partial_failure(world: World) -> None:
    world.net.routes["/b.pdf"] = answer(PDF)
    asked = world.reply(block([entry("/none"), entry("/b.pdf", "b.pdf")]))
    args = ("--to", str(world.dir), "--host", FILES.upper(), "--host", OTHER)
    code, out, err = world.run("download", asked["requested_record_id"], *args, "--json")
    assert code == 1 and "1 of 2 files" in err and "peerhub explain download_refused" in err, err
    result = json.loads(out)
    digest = hashlib.sha256(PDF).hexdigest()
    times = result.pop("started_at"), result.pop("finished_at")
    assert times[0] <= times[1] and all(len(stamp) == 20 and stamp.endswith("Z") for stamp in times)
    assert result == {
        "schema_version": 1, "status": "partial", "prompt_id": asked["requested_record_id"],
        "response_record_id": asked["response_record_id"], "to": str(world.dir), "roots_file": str(world.roots_file),
        "hosts": [FILES, OTHER], "receipt": "00-receipt.json",
        "files": [{"n": 1, "name": "01-a.pdf", "url": f"https://{FILES}/none", "status": "failed", "reason": "status",
                   "detail": "404", "final_host": None, "bytes": None, "sha256": None},
                  {"n": 2, "name": "02-b.pdf", "url": f"https://{FILES}/b.pdf", "status": "saved", "reason": None,
                   "detail": None, "final_host": FILES, "bytes": len(PDF), "sha256": digest}]}
    assert sorted(os.listdir(world.dir)) == ["00-receipt.json", "02-b.pdf"]
    assert (world.dir / "00-receipt.json").read_text(encoding="utf-8") == out
    assert hashlib.sha256((world.dir / "02-b.pdf").read_bytes()).hexdigest() == digest
    code, out, _ = world.run("download", asked["requested_record_id"], "--to", str(world.root / "again"), *args[2:])
    assert code == 1 and out.splitlines() == [f"partial: 1 of 2 files saved in {world.root / 'again'}",
                                              "01 failed status 404 01-a.pdf", f"02 saved {len(PDF)} {digest} 02-b.pdf"]


@windows
def test_a_part_file_that_stays_is_reported(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    unlink = os.unlink

    def busy(path: Any, **options: Any) -> None:
        if str(path).endswith(".part"):
            raise PermissionError(errno.EACCES, "SECRET", str(path))
        unlink(path, **options)

    world.net.routes["/b.pdf"] = answer(PDF)
    monkeypatch.setattr(os, "unlink", busy)
    result = world.saved(entry("/none"), entry("/b.pdf"), code=1)
    assert (result["files"][0]["reason"], result["files"][0]["detail"]) == ("status", "404, its .part file stays")
    assert result["files"][1]["status"] == "saved" and "SECRET" not in json.dumps(result)
    assert sorted(os.listdir(world.dir)) == ["00-receipt.json", "01-a.pdf.part", "02-a.pdf"]


def test_the_request_text_is_the_same_everywhere_and_gives_a_list() -> None:
    from peerhub.cli.recovery import DOWNLOAD_REQUEST, REGISTRY

    page = (REPO / "docs" / "permissions.md").read_text(encoding="utf-8").replace("\n   > ", " ")
    assert DOWNLOAD_REQUEST.replace("`", "") in " ".join(page.replace("`", "").split())
    assert DOWNLOAD_REQUEST in REGISTRY["download_refused"].recover[2]["prereqs"]
    shape = DOWNLOAD_REQUEST[DOWNLOAD_REQUEST.index("{"):DOWNLOAD_REQUEST.index("}") + 1].replace("...", f"{FILES}/a")
    assert download.read_request(f"```peerhub-download\n[{shape}]\n```")[0].name == "01-short-name.pdf"


# --- 13

@windows
@pytest.mark.parametrize(("content", "text"), [
    (None, "is missing"), ("version = 1\nroots = [", "is not valid: not valid UTF-8 TOML"),
    (b"version = 1\nroots = ['D:\\\xff']", "is not valid: not valid UTF-8 TOML"),
    ("version = 1\nroots = ROOTS\nhosts = []", "is not valid: unknown key 'hosts'"),
    ("roots = ROOTS", "is not valid: version must be 1"), ("version = 2\nroots = ROOTS", "is not valid: version must be 1"),
    ("version = true\nroots = ROOTS", "is not valid: version must be 1"),
    ("version = 1", "is not valid: roots must be"), ("version = 1\nroots = []", "is not valid: roots must be"),
    ("version = 1\nroots = 'D:\\Refs'", "is not valid: roots must be"),
    ("version = 1\nroots = [1]", "is not valid: roots must be"),
    ("version = 1\nroots = ['Refs']", "is not valid: roots must be"),
    ("version = 1\nroots = ['C:Refs']", "is not valid: roots must be"),
    ("version = 1\nroots = ROOTS\n#" + "x" * (256 << 10), "is not valid: "),
])
def test_roots_file(world: World, content: str | bytes | None, text: str) -> None:
    world.roots_file.unlink()
    if content is not None:
        data = content.encode() if isinstance(content, str) else content
        world.roots_file.write_bytes(data.replace(b"ROOTS", f"['{world.root}']".encode()))
    world.refused("roots", f"{world.roots_file} {text}")
    world.refused("roots", "; the owner lists folders in it: version = 1, roots = ['D:\\Refs']")


@windows
def test_unsafe_roots_file(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(low_integrity, "writable_by_others", lambda path, **kwargs: ["S-1-1-0"])
        world.refused("roots", f"{world.roots_file} is not safe: ")
    junction(world.tmp / "linked", world.config)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(world.tmp / "linked"))
    world.refused("roots", f"{world.tmp / 'linked' / 'download-roots.toml'} is not safe: ")


@windows
def test_only_the_config_home_gives_roots(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.net.routes["/a.pdf"] = answer(PDF)
    workspace, moved = world.tmp / "ws", world.tmp / "moved"
    (workspace / ".peerhub" / "config").mkdir(parents=True)
    moved.mkdir()
    text = f"version = 1\nroots = ['{world.outside}']\n"
    for folder in (workspace, workspace / ".peerhub", workspace / ".peerhub" / "config"):
        (folder / "download-roots.toml").write_text(text, encoding="utf-8")
    monkeypatch.chdir(workspace)
    body = f"{text}roots_file = 'x'\n{block([entry()])}"
    world.refused("folder", f"is not below an approved root ({world.root})", folder=world.outside / "set1", body=body)
    (moved / "download-roots.toml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(moved))
    result = world.saved(folder=world.outside / "set1", body=body)
    assert result["roots_file"] == str(moved / "download-roots.toml")


# --- 14

def _at(world: World, folder: str, *make: str, roots: Path | None = None) -> Path:
    """`folder` below the test's folder, after making `make` there and allowing `roots`."""
    for name in make:
        (world.tmp / name).mkdir(parents=True)
    if roots is not None:
        world.allow(roots)
    return world.tmp / folder


def _linked(world: World) -> Path:
    junction(world.root / "link", world.outside)
    return world.root / "link" / "set1"


def _long(world: World) -> Path:
    parent = "d" * (147 - len(str(world.root)))
    return _at(world, f"Refs/{parent}/s1", f"Refs/{parent}")  # 151 units


PLAIN, BELOW = "is not a plain local path", "is not below an approved root ("
KEPT = "is in a Git checkout, the store or the config folder"
FOLDERS: dict[str, tuple[Callable[[World], str | Path], str]] = {
    "exists": (lambda world: _at(world, "Refs/set1", "Refs/set1"), "already exists"),
    "outside": (lambda world: world.outside / "set1", BELOW),
    "sibling": (lambda world: _at(world, "Refs2/set1", "Refs2"), BELOW),
    "root-itself-gone": (lambda world: _at(world, "Refs/set1", roots=world.tmp / "gone"), BELOW),
    "drive-as-root": (lambda world: _at(world, "Refs/set1", roots=Path(world.tmp.anchor)), BELOW),
    "git": (lambda world: _at(world, "Refs/repo/docs/set1", "Refs/repo/.git", "Refs/repo/docs"), KEPT),
    "store": (lambda world: _at(world, "store/set1", roots=world.tmp), KEPT),
    "config": (lambda world: _at(world, "config/set1", roots=world.tmp), KEPT),
    "dot-dot": (lambda world: f"{world.root}\\x\\..\\set1", PLAIN),
    "dot-dot-last": (lambda world: f"{world.root}\\..", PLAIN),
    "junction": (_linked, f"{PLAIN}: "),
    "short-name": (lambda world: world.tmp / "REFS~1" / "set1", PLAIN),
    "short-own-name": (lambda world: world.root / "SET~1", PLAIN),
    "trailing-dot": (lambda world: f"{world.dir}.", PLAIN),
    "trailing-space": (lambda world: f"{world.dir} ", PLAIN),
    "reserved": (lambda world: world.root / "NUL", PLAIN),
    "stream": (lambda world: f"{world.dir}:x", PLAIN),
    "relative": (lambda world: "set1", PLAIN),
    "network": (lambda world: "\\\\server\\share\\set1", PLAIN),
    "drive-root": (lambda world: world.root.anchor, PLAIN),
    "no-parent": (lambda world: world.root / "none" / "set1", f"{PLAIN}: "),
    "too-long": (_long, PLAIN),
}


@windows
@pytest.mark.parametrize("name", FOLDERS)
def test_folder_rules(world: World, name: str) -> None:
    make, text = FOLDERS[name]
    folder = make(world)
    listing = os.listdir(world.outside)
    world.refused("folder", f"{folder} {text}", folder=folder,
                  exists=None if name == "network" else os.path.lexists(folder))
    assert os.listdir(world.outside) == listing == []


@windows
def test_accepted_folders(world: World) -> None:
    world.net.routes["/a.pdf"] = answer(PDF)
    long = world.root / ("d" * (146 - len(str(world.root))))
    for parent in (world.root / "한글 (1)", long):
        parent.mkdir()
    for folder in (world.root / "한글 (1)" / "자료 & b", f"{str(world.root).upper()}\\UPPER", long / "s1"):  # 150 units
        name = "n" * 76 + ".pdf"
        result = world.saved(entry(name=name), folder=folder)
        assert (Path(result["to"]) / f"01-{name}").read_bytes() == PDF


@windows
@pytest.mark.parametrize(("rival", "text"), [("", "already exists"), ("01-a.pdf.part", "changed while it was made")])
def test_two_at_once(world: World, monkeypatch: pytest.MonkeyPatch, rival: str, text: str) -> None:
    """Another program makes the folder first, or puts a file in it before it is held."""
    mkdir = os.mkdir

    def making(path: Any, *args: Any) -> None:
        mkdir(path, *args)
        if str(path) == str(world.dir):
            (world.dir / rival).write_bytes(b"theirs") if rival else mkdir(path, *args)

    monkeypatch.setattr(os, "mkdir", making)
    code, out, err = world.save(entry())
    assert (code, out) == (2, "") and f"download_refused folder: {world.dir} {text}" in err, err
    assert os.listdir(world.dir) == ([rival] if rival else []) and world.net.lookups == []


# --- 15

def _swap(folder: Path, outside: Path) -> str:
    """Put a junction to `outside` in the place of `folder`; what happened."""
    try:
        os.rename(folder, folder.with_name(folder.name + "-old"))
    except OSError:
        return "refused"
    junction(folder, outside)
    return "swapped"


@windows
@pytest.mark.parametrize("moment", ["parent-before-mkdir", "dir-before-its-hold", "dir-during-its-hold"])
def test_folders_cannot_be_swapped(world: World, monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    world.net.routes["/a.pdf"] = answer(PDF)
    (world.outside / "marker.txt").write_text("m", encoding="utf-8")
    parent = world.root / "mid"
    parent.mkdir()
    target, swaps = parent / "set1", list[str]()
    mkdir, rename = os.mkdir, os.rename

    def making(path: Any, *args: Any) -> None:
        if str(path) == str(target) and moment == "parent-before-mkdir":
            swaps.append(_swap(parent, world.outside))
        mkdir(path, *args)
        if str(path) == str(target) and moment == "dir-before-its-hold":
            swaps.append(_swap(target, world.outside))

    def renaming(source: Any, goal: Any) -> None:
        rename(source, goal)
        if str(goal).endswith("01-a.pdf") and moment == "dir-during-its-hold":  # no file is open now
            swaps.append(_swap(target, world.outside))

    monkeypatch.setattr(os, "mkdir", making)
    monkeypatch.setattr(os, "rename", renaming)
    code, out, err = world.save(entry(), entry(), folder=target)
    if moment == "dir-before-its-hold":
        assert (code, out, swaps) == (2, "", ["swapped"])
        assert f"download_refused folder: {target} changed while it was made" in err
    else:
        assert (code, swaps) == (0, ["refused"]), err
        assert sorted(os.listdir(target)) == ["00-receipt.json", "01-a.pdf", "02-a.pdf"]
    assert os.listdir(world.outside) == ["marker.txt"]


# --- 16

@windows
def test_file_is_marked_and_never_replaces(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    marked: list[str] = []

    def look(number: int) -> None:
        part = world.dir / f"{number:02d}-a.pdf.part"
        marked.append(Path(f"{part}:Zone.Identifier").read_text(encoding="ascii"))
        assert part.stat().st_size == 0
        if number == 2:
            (world.dir / "02-a.pdf").write_bytes(b"theirs")
        elif number == 3:
            (world.dir / "04-a.pdf.part").write_bytes(b"theirs")

    world.net.on_lookup = look
    world.net.routes["/a.pdf"] = answer(PDF)
    result = world.saved(*[entry()] * 4, code=1)
    assert [item["reason"] for item in result["files"]] == [None, "write", None, "write"]
    assert "ZoneId=3" in marked[0].split() and marked == marked[:1] * 3
    assert Path(f"{world.dir / '01-a.pdf'}:Zone.Identifier").read_text(encoding="ascii") == marked[0]
    assert (world.dir / "02-a.pdf").read_bytes() == (world.dir / "04-a.pdf.part").read_bytes() == b"theirs"
    assert not (world.dir / "02-a.pdf.part").exists()
    world.net.lookups.clear()

    def no_mark(part: Path) -> None:
        raise OSError(errno.EINVAL, "SECRET")

    monkeypatch.setattr(download, "_mark", no_mark)
    result = world.saved(entry(), folder=world.root / "fat", code=1)
    assert (result["files"][0]["reason"], os.listdir(world.root / "fat")) == ("write", ["00-receipt.json"])
    assert world.net.lookups == [] and "SECRET" not in json.dumps(result)


class Killed(BaseException):
    pass


@windows
def test_killed_after_one_file(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.net.routes["/a.pdf"] = answer(PDF)
    rename = os.rename

    def then_die(source: Any, goal: Any) -> None:
        rename(source, goal)
        if str(goal).endswith("01-a.pdf"):
            raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", then_die)
        with pytest.raises(Killed):
            world.save(entry(), entry())
    assert os.listdir(world.dir) == ["01-a.pdf"]  # no receipt: not finished
    assert (world.dir / "01-a.pdf").read_bytes() == PDF


@windows
def test_receipt_that_cannot_be_written(world: World) -> None:
    world.net.routes["/a.pdf"] = answer(PDF)
    world.net.on_lookup = lambda number: (world.dir / "00-receipt.json").write_text("theirs", encoding="utf-8") and None
    result = world.saved(entry(), code=1)
    assert (result["status"], result["receipt"]) == ("saved", None)
    assert sorted(os.listdir(world.dir)) == ["00-receipt.json", "01-a.pdf"]
    assert (world.dir / "00-receipt.json").read_text(encoding="utf-8") == "theirs"


# --- 17

def test_ask_never_loads_download(tmp_path: Path) -> None:
    script = textwrap.dedent("""
        import sys
        from unittest.mock import patch
        from peerhub.cli.app import main
        from tests.communication.fakes import FakeRuntimeTarget

        def target(*args, **options):
            runtime = FakeRuntimeTarget()
            runtime.script_deliver(("started", "exec"), ("terminal", {"response": sys.argv[2]}))
            return runtime

        asked = ["--db", sys.argv[1], "ask", "cx", "prompt", "--request-id", "same", "--json"]
        with patch("peerhub.extensions.ask.CliRuntimeTarget", target):
            codes = [main(asked), main(asked)]
        loaded = "peerhub.extensions.download" in sys.modules
        print("", codes, loaded, sep="\\n")
    """)
    env = {**os.environ, "PEERHUB_CONFIG_HOME": str(tmp_path / "config"), "CLAUDE_CONFIG_DIR": str(tmp_path / "claude")}
    done = subprocess.run([sys.executable, "-c", script, str(tmp_path / "core.db"), block([entry()])], cwd=REPO, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.stdout.splitlines()[-2:] == ["[0, 0]", "False"], done.stdout + done.stderr
    assert done.stdout.count("```peerhub-download") == 2, done.stdout
