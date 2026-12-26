"""Wave 7 package tier: REL-001, REL-002, REL-003, REL-008, REL-009 (built wheel + sdist, fresh venv, no repo on the path)."""
import hashlib
import json
import re
import subprocess
import sys
import tarfile
import textwrap
import zipfile
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

from tests.communication.harness import pkg_env
from tests.communication.harness.pkg_env import REPO

pytestmark = [pytest.mark.package, pytest.mark.release, pytest.mark.timeout(900)]

# Packaging allowlist (literal): runtime data that MUST ship, and development junk that MUST NOT.
CORE_SCHEMAS = {"offset", "peer", "record", "stream"}
EXT_SCHEMAS = {"peer-observation", "resource-pool"}
PROHIBITED_PARTS = {"tests", "docs", ".github", "__pycache__", ".pytest_cache", ".hypothesis", "build", ".git", ".peerhub", "tools"}
PROHIBITED_SUFFIXES = (".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".log", ".orig", ".rej", ".swp")


def test_release_tree_excludes_review_scratch():
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "_review/"], cwd=REPO)
    paths = [name.decode("utf-8") for name in tracked.split(b"\0") if name]
    assert not [name for name in paths if (REPO / name).exists()]


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _repo_py_files() -> set[str]:
    return {p.relative_to(REPO).as_posix() for p in (REPO / "peerhub").rglob("*.py") if "__pycache__" not in p.parts}


def _meta(text: str, key: str) -> list[str]:
    return re.findall(rf"^{key}: (.*)$", text, re.M)


# ---------------------------------------------------------------------- REL-001
def test_rel_001_build_wheel_and_sdist_from_clean_checkout_with_consistent_metadata(dist):
    ver = pkg_env.source_version()
    assert dist.wheel.name == f"peerhub-{ver}-py3-none-any.whl"
    assert dist.sdist.name == f"peerhub-{ver}.tar.gz"
    wmeta = pkg_env.wheel_text(dist.wheel, ".dist-info/METADATA")
    with tarfile.open(dist.sdist) as t:
        smeta = t.extractfile(f"peerhub-{ver}/PKG-INFO").read().decode("utf-8").replace("\r\n", "\n")
    for meta in (wmeta, smeta):
        assert _meta(meta, "Name") == ["peerhub"] and _meta(meta, "Version") == [ver]
        assert [SpecifierSet(x) for x in _meta(meta, "Requires-Python")] == [SpecifierSet(pkg_env.pyproject()["project"]["requires-python"])]
        assert {re.split(r"[<>=!~ ;]", d)[0] for d in _meta(meta, "Requires-Dist") if "extra ==" not in d} == {
            re.split(r"[<>=!~ ;]", d)[0] for d in pkg_env.pyproject()["project"]["dependencies"]}
    ep = pkg_env.wheel_text(dist.wheel, ".dist-info/entry_points.txt")
    assert "peerhub = peerhub.cli:main" in ep and "peerhub-m1" not in ep
    # the built wheel and the source tree agree on the version actually importable from the wheel
    assert pkg_env.wheel_text(dist.wheel, "peerhub/_version.py").strip() == f'__version__ = "{ver}"'


# ---------------------------------------------------------------------- REL-002
def test_rel_002_fresh_environment_install_and_import_cli_smoke(installed, outside):
    probe = installed.run(["-I", "-c", "import peerhub, peerhub.core, sys; print(peerhub.__file__); print(peerhub.core.__file__)"],
                          cwd=outside)
    assert probe.returncode == 0, probe.stderr
    for line in probe.stdout.split("\n")[:2]:
        p = Path(line.strip()).resolve()
        assert str(installed.venv.resolve()) in str(p) and REPO not in p.parents  # installed artifact, not the checkout
    ver = pkg_env.source_version()
    v = pkg_env.run([installed.script("peerhub"), "--version"], cwd=outside)
    assert v.returncode == 0 and ver in v.stdout
    for exe in ("peerhub",):
        h = pkg_env.run([installed.script(exe), "--help"], cwd=outside)
        assert h.returncode == 0 and "usage:" in h.stdout.lower(), (exe, h.stderr)
    core = installed.run(["-I", "-c", "from peerhub.core import Peer, Stream, Record, Offset; "
                          "from peerhub.core.store import CoreStore; print('core-import-ok')"], cwd=outside)
    assert core.stdout.strip() == "core-import-ok", core.stderr
    # negative control for the probe itself: a module that is not in the wheel really fails to import
    bad = installed.run(["-I", "-c", "import peerhub.definitely_not_shipped"], cwd=outside)
    assert bad.returncode != 0 and "ModuleNotFoundError" in bad.stderr


@pytest.mark.parametrize(("args", "code", "messages"), [
    (["--live", "--only", "ag.read_only_tools"], 1, ("cannot fingerprint agy (not saved)",)),
    (["--only", "ag.read_only_tools"], 2, ("the following arguments are required: --live",)),
    (["--live"], 2, ("the following arguments are required: --only",)),
    (["--live", "--only", "unknown.option"], 2, ("invalid choice", "ag.read_only_tools", "cc.restricted", "cx.ephemeral")),
], ids=["no-agy", "missing-live", "missing-only", "unknown-name"])
def test_installed_probe_command(installed, outside, args, code, messages):
    env = pkg_env.clean_env({"PATH": str(outside), "PEERHUB_CONFIG_HOME": str(outside / "config")})
    env.pop("PEERHUB_DB", None)
    if code == 1:
        isolated = installed.run(["-I", "-c", "import importlib.util; assert importlib.util.find_spec('filelock') is None"],
                                 cwd=outside, env=env)
        assert isolated.returncode == 0, isolated.stderr
    cmd = [installed.script("peerhub"), "--db", str(outside / "unused.db"), "probe", *args]
    result = pkg_env.run(cmd, cwd=outside, env=env)
    assert result.returncode == code, (result.stdout, result.stderr)
    output = result.stdout if code == 1 else result.stderr
    assert all(message in output for message in messages), output
    if code == 1:
        machine = pkg_env.run([*cmd, "--json"], cwd=outside, env=env)
        assert machine.returncode == code, machine.stderr
        assert json.loads(machine.stdout) == {"checks": [
            {"name": "ag.read_only_tools", "status": "FAIL", "evidence": "cannot fingerprint agy", "saved": False},
        ]}
    assert not list(outside.glob("unused.db*"))


def test_installed_monitor_guide_matches_wheel_repository_metadata(dist, installed, outside):
    repository = pkg_env.pyproject()["project"]["urls"]["Repository"]
    wmeta = pkg_env.wheel_text(dist.wheel, ".dist-info/METADATA")
    assert f"Repository, {repository}" in _meta(wmeta, "Project-URL")
    probe = installed.run(["-I", "-c", "from peerhub.cli.monitor_links import guide_text_url; "
                           "print(guide_text_url({})); print(guide_text_url({}, version='1.2.3.dev0'))"], cwd=outside)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.splitlines() == [f"{repository}/blob/v{pkg_env.source_version()}/docs/monitor.md",
                                        f"{repository}/blob/main/docs/monitor.md"]


def test_rel_002_installed_ask_emits_final_session_contract(installed, outside):
    script = textwrap.dedent("""
        import io, json, sys
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from peerhub.cli.app import main
        from peerhub.extensions.runtime_contract import reply_evidence
        import peerhub.extensions.ask_budgets, peerhub.extensions.bridge_registry, peerhub.extensions.delivery_projections
        import peerhub.extensions.session_receipts
        class Runtime:
            runtime_kind = 'custom'
            workspace_access = 'none'  # scripted replies: no tools, no workspace
            resumable = True
            def fingerprint(self): return 'fake-v1'
            def binding(self): return 'binding'
            def create_session(self): return 'local'
            def resume_session(self, external_session_id, *, vendor_session_id=None): return 'ok'
            def deliver(self, external_session_id, record, catch_up):
                yield 'started', 'execution'
                yield 'terminal', {'response': 'answer', **reply_evidence(terminal=True, answer_loss=False)}
        output = io.StringIO()
        with patch('peerhub.extensions.ask.CliRuntimeTarget', lambda *a, **kw: Runtime()):
            with redirect_stdout(output):
                code = main(['--db', sys.argv[1], 'ask', 'cx', 'hello', '--request-id', 'one', '--json'])
        print(json.dumps({'exit':code, 'result':json.loads(output.getvalue())}))
    """)
    run = installed.run(["-I", "-c", script, str(outside / "session-ask.db")], cwd=outside)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["exit"] == 0 and result["result"]["error"] is None
    session = result["result"]["session"]
    assert re.fullmatch(r"sess_[0-9a-f]{16}", session["handle"])
    assert session["generation"] == 1 and session["mode"] == "fresh" and session["reason"] == "no_prior"
    assert session["telemetry"]["context_pct"] is None and session["telemetry"]["source"] == "unknown"


# ---------------------------------------------------------------------- REL-003
CRASH_SNIPPET = textwrap.dedent("""
    import os, sys
    from peerhub.core.store import CoreStore
    def hook(point):
        if point == "append.before_commit":
            os._exit(17)
    CoreStore(sys.argv[1], fault_hook=hook).append_record(
        stream_id="s", author_peer_id="a", kind="message", body="third", idempotency_key="k3",
        created_at="2026-10-04T00:00:00Z")
""")


def _cli(installed, outside, db, *args):
    return pkg_env.run([installed.script("peerhub"), "--db", str(db), *args, "--json"], cwd=outside)


def test_rel_003_fresh_workspace_smoke_with_restart_and_crash(installed, outside, tmp_path):
    ws = tmp_path / "fresh workspace"
    ws.mkdir()
    db = ws / "core.db"
    assert not db.exists()
    for peer in ("a", "b"):
        assert _cli(installed, outside, db, "peer", "register", "--peer", peer).returncode == 0  # each call = a new process
    assert _cli(installed, outside, db, "stream", "create", "--stream", "s", "--members", "a", "b").returncode == 0
    for i in (1, 2):
        r = _cli(installed, outside, db, "record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message",
                 "--body", json.dumps(f"m{i}"), "--idempotency-key", f"k{i}", "--created-at", "2026-10-04T00:00:00Z")
        assert r.returncode == 0, r.stderr
    recs = json.loads(_cli(installed, outside, db, "record", "read", "--stream", "s").stdout)
    assert [(r["position"], r["body"]) for r in recs] == [(1, "m1"), (2, "m2")]
    adv = _cli(installed, outside, db, "offset", "advance", "--peer", "b", "--stream", "s", "--position", "1", "--revision", "1")
    assert adv.returncode == 0 and json.loads(adv.stdout)["revision"] == 2
    stale = _cli(installed, outside, db, "offset", "advance", "--peer", "b", "--stream", "s", "--position", "2", "--revision", "1")
    assert stale.returncode == 3  # CAS lost: explicit error, nothing changed
    off = json.loads(_cli(installed, outside, db, "offset", "get", "--peer", "b", "--stream", "s").stdout)
    assert (off["read_through_position"], off["revision"]) == (1, 2)
    # hard crash mid-append (real process death), then restart: old state intact, retry lands exactly once
    crash = installed.run(["-I", "-c", CRASH_SNIPPET, str(db)], cwd=outside)
    assert crash.returncode == 17
    assert len(json.loads(_cli(installed, outside, db, "record", "read", "--stream", "s").stdout)) == 2
    for _ in range(2):  # the retry is idempotent
        r = _cli(installed, outside, db, "record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message",
                 "--body", json.dumps("third"), "--idempotency-key", "k3", "--created-at", "2026-10-04T00:00:00Z")
        assert r.returncode == 0, r.stderr
    final = json.loads(_cli(installed, outside, db, "record", "read", "--stream", "s").stdout)
    assert [(r["position"], r["body"]) for r in final] == [(1, "m1"), (2, "m2"), (3, "third")]


# ---------------------------------------------------------------------- REL-008
def _artifact_names(dist):
    with zipfile.ZipFile(dist.wheel) as z:
        wheel = z.namelist()
    with tarfile.open(dist.sdist) as t:
        top = f"peerhub-{pkg_env.source_version()}/"
        sdist = [m.name[len(top):] for m in t.getmembers() if m.isfile()]
    return wheel, sdist


def test_rel_008_wheel_and_sdist_contain_all_runtime_data_and_every_module_and_no_dev_junk(dist, tmp_path):
    wheel, sdist = _artifact_names(dist)
    expected_data = ({f"peerhub/core/schemas/{n}.schema.json" for n in CORE_SCHEMAS}
                     | {f"peerhub/extensions/schemas/{n}.schema.json" for n in EXT_SCHEMAS}
                     | {f"peerhub/config_data/{name}.toml"
                        for name in ("model-defaults", "lessons", "orchestrator-settings")})
    assert len(expected_data) == 9
    retired = {"application", "dispatch", "governance", "persistence", "telemetry", "m1", "m2", "m3"}
    assert not any(len(p.split('/')) > 1 and p.split('/')[1] in retired for p in wheel if p.startswith('peerhub/'))
    for label, names in (("wheel", wheel), ("sdist", sdist)):
        missing = expected_data - set(names)
        assert not missing, f"{label} lacks runtime data: {sorted(missing)}"
    assert _repo_py_files() <= set(wheel), f"wheel lacks modules: {sorted(_repo_py_files() - set(wheel))}"
    assert _repo_py_files() <= set(sdist), f"sdist lacks modules: {sorted(_repo_py_files() - set(sdist))}"
    for label, names in (("wheel", wheel), ("sdist", sdist)):
        junk = [n for n in names if set(Path(n).parts) & PROHIBITED_PARTS or n.endswith(PROHIBITED_SUFFIXES) or Path(n).name == ".env"]
        assert not junk, f"{label} ships development junk: {junk[:10]}"
    assert {n.split("/")[0] for n in wheel} == {"peerhub", f"peerhub-{pkg_env.source_version()}.dist-info"}
    assert {n.split("/")[0] for n in sdist} <= {"peerhub", "pyproject.toml", "README.md", "LICENSE", "PKG-INFO", "setup.cfg",
                                                "peerhub.egg-info", "CONTRIBUTING.md", "CONVENTION.md"}
    # the shipped schema bytes are the frozen spec schemas (independent hashes of the spec files)
    spec = REPO / "docs/m1_spec/04_SCHEMAS"
    with zipfile.ZipFile(dist.wheel) as z:
        for n in sorted(CORE_SCHEMAS):
            assert _sha(z.read(f"peerhub/core/schemas/{n}.schema.json")) == _sha((spec / f"{n}.schema.json").read_bytes()), n
        for n in sorted(EXT_SCHEMAS):
            assert _sha(z.read(f"peerhub/extensions/schemas/{n}.schema.json")) == _sha((spec / f"{n}.schema.json").read_bytes()), n


def test_rel_008_both_artifacts_install_and_the_shipped_data_is_loadable(dist, installed, tmp_path, outside):
    # (a) wheel: the session venv; (b) sdist: built and installed into an isolated target directory
    target = tmp_path / "from_sdist"
    r = pkg_env.run([sys.executable, "-m", "pip", "install", "--no-deps", "--target", str(target), str(dist.sdist)], cwd=outside)
    assert r.returncode == 0, r.stderr[-2000:]
    loader = textwrap.dedent("""
        import importlib.resources as r, json, sys
        out = {}
        for pkg, names in (("peerhub.core", %r), ("peerhub.extensions", %r)):
            for n in names:
                data = json.loads(r.files(pkg).joinpath("schemas/" + n + ".schema.json").read_text(encoding="utf-8"))
                assert data["type"] == "object" and set(data["required"]) <= set(data["properties"]), n
                out[pkg + ":" + n] = sorted(data["required"])
        import peerhub, os
        out["file"] = os.path.dirname(peerhub.__file__)
        print(json.dumps(out))
    """) % (sorted(CORE_SCHEMAS), sorted(EXT_SCHEMAS))
    wheel_run = installed.run(["-I", "-c", loader], cwd=outside)
    assert wheel_run.returncode == 0, wheel_run.stderr
    sdist_run = pkg_env.run([sys.executable, "-c", loader], cwd=outside,
                            env=pkg_env.clean_env({"PYTHONPATH": str(target)}))
    assert sdist_run.returncode == 0, sdist_run.stderr
    w, s = json.loads(wheel_run.stdout), json.loads(sdist_run.stdout)
    assert str(target) in s.pop("file") and "site-packages" in w.pop("file")
    assert w == s and len(w) == len(CORE_SCHEMAS) + len(EXT_SCHEMAS)
    lesson_args = ["-m", "peerhub", "explain", "orchestrator-check"]
    for result in (installed.run(["-I", *lesson_args], cwd=outside),
                   pkg_env.run([sys.executable, *lesson_args], cwd=outside,
                               env=pkg_env.clean_env({"PYTHONPATH": str(target)}))):
        assert result.returncode == 0, result.stderr
        assert "Orchestrator self-check" in result.stdout
        assert "default 30000 characters" in result.stdout


# ---------------------------------------------------------------------- REL-009
def test_rel_009_installed_artifact_runs_without_dev_dependencies(installed, outside, tmp_path):
    # precondition: this venv really lacks every dev-only tool (so a pass proves independence from them)
    dev = ["pytest", "pyright", "hypothesis", "alembic", "build", "yaml", "coverage", "setuptools_scm"]
    absent = installed.run(["-I", "-c", "import importlib.util as u; print([m for m in %r if u.find_spec(m)])" % dev], cwd=outside)
    assert absent.stdout.strip() == "[]", absent.stdout
    # every module of the artifact imports (no hidden dev-only import), including the Core-only CLI and the extensions
    walk = textwrap.dedent("""
        import importlib, pkgutil, peerhub
        bad = []
        for m in pkgutil.walk_packages(peerhub.__path__, "peerhub."):
            if m.name.endswith("__main__"):
                continue
            try:
                importlib.import_module(m.name)
            except Exception as e:
                bad.append(m.name + ": " + type(e).__name__ + ": " + str(e)[:100])
        print(bad)
    """)
    res = installed.run(["-I", "-c", walk], cwd=outside)
    assert res.returncode == 0 and res.stdout.strip() == "[]", res.stdout + res.stderr
    # initialize a workspace and validate the packaged schemas against what the runtime actually emits
    db = tmp_path / "ws" / "core.db"
    db.parent.mkdir()
    assert _cli(installed, outside, db, "peer", "register", "--peer", "a").returncode == 0
    assert _cli(installed, outside, db, "stream", "create", "--stream", "s", "--members", "a").returncode == 0
    rec = _cli(installed, outside, db, "record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message", "--body", '"x"',
               "--idempotency-key", "k", "--created-at", "2026-10-04T00:00:00Z")
    assert rec.returncode == 0, rec.stderr
    emitted = json.loads(rec.stdout)
    req = installed.run(["-I", "-c", "import importlib.resources as r, json; print(json.dumps(json.loads(r.files('peerhub.core')"
                         ".joinpath('schemas/record.schema.json').read_text(encoding='utf-8'))['required']))"], cwd=outside)
    required = json.loads(req.stdout)
    assert required and set(required) <= set(emitted), sorted(set(required) - set(emitted))
    assert emitted["stream_id"] == "s" and emitted["position"] == 1

