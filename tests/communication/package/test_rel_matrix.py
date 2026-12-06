"""Wave 7: REL-010 (declared Python matrix) and REL-011 (declared OS matrix + Windows path/newline smoke).

Truthfulness rule (TD-18): everything the package metadata declares must be exercised by a CI job in the workflow matrix.
Each environment collects and executes only its own declared cell."""
import json
import platform
import re
import subprocess
import sys

import pytest
import yaml
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from tests.communication.harness import pkg_env
from tests.communication.harness.pkg_env import REPO
from tools import release_ci

pytestmark = [pytest.mark.package, pytest.mark.release, pytest.mark.matrix, pytest.mark.timeout(900)]

OS_CLASSIFIERS = {"ubuntu-latest": "Operating System :: POSIX :: Linux", "windows-latest": "Operating System :: Microsoft :: Windows",
                  "macos-latest": "Operating System :: MacOS"}


def _ci():
    wf = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = {k: wf["jobs"][k] for k in ("candidate-shard",) if k in wf["jobs"]}
    return wf, jobs


def _ci_matrix():
    _, jobs = _ci()
    if not jobs:
        return set()
    cells = set()
    for job in jobs.values():
        m = job["strategy"]["matrix"]
        assert not m.get("exclude") and not m.get("include"), "keep the declared matrix a plain cross product"
        for py in m["python-version"]:
            for os_ in m["os"]:
                cells.add((str(py), os_))
    return cells


def _declared_pythons():
    proj = pkg_env.pyproject()["project"]
    classified = {c.rsplit("::", 1)[1].strip() for c in proj["classifiers"]
                  if c.startswith("Programming Language :: Python :: 3.")}
    spec = SpecifierSet(proj["requires-python"])
    admitted = {f"3.{m}" for m in range(0, 40) if spec.contains(Version(f"3.{m}"))}
    return classified, admitted, proj["requires-python"]


def _declared_oses():
    classifiers = set(pkg_env.pyproject()["project"]["classifiers"])
    return {os_ for os_, c in OS_CLASSIFIERS.items() if c in classifiers}


EVIDENCE = REPO / "docs/history/m1_impl/matrix_evidence/windows-py3.11-3.13.json"
EVIDENCE_REL = "docs/history/m1_impl/matrix_evidence/windows-py3.11-3.13.json"
ARCHIVED_LOCAL_CELLS = {("3.11", "windows-latest"), ("3.12", "windows-latest"), ("3.13", "windows-latest")}
ARCHIVED_CI_CELLS = {("3." + str(minor), os_name) for minor in range(11, 15)
                     for os_name in ("ubuntu-latest", "windows-latest")}


def _verified_local():
    """Cells with recorded local execution evidence (VERIFIED-LOCAL). A cell counts only if its evidence says every directory ran with 0 failures."""
    if not EVIDENCE.exists():
        return set()
    ev = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    return {(c["python"], c["os"]) for c in ev["cells"] if c["failed"] == 0 and c["dirs"]}


CI_EVIDENCE_DIR = REPO / "docs/history/m1_impl/matrix_evidence"


def _ci_evidence_files():
    return sorted(CI_EVIDENCE_DIR.glob("ci-run-*.json"))


def _verified_ci():
    """{(python, os): run_url} for cells whose CI conclusion is recorded as success in a ci-run-<id>.json evidence file."""
    out = {}
    for f in _ci_evidence_files():
        ev = json.loads(f.read_text(encoding="utf-8"))
        for c in ev["cells"]:
            if c["conclusion"] == "success":
                out[(c["python"], c["os"])] = ev["run_url"]
    return out


def _cell_params():
    local_py = f"{sys.version_info.major}.{sys.version_info.minor}"
    local_os = pkg_env.local_os_name()
    return [pytest.param(local_py, local_os, id=f"py{local_py}-{local_os}")]


def test_rel_010_only_running_cell_is_collected():
    params = _cell_params()
    assert len(params) == 1
    assert params[0].values == (f"{sys.version_info.major}.{sys.version_info.minor}", pkg_env.local_os_name())
    assert not params[0].marks


def _smoke(installed, workdir):
    """Minimal install/workspace/append/restart smoke through the installed wheel (separate processes = restart)."""
    db = workdir / "core.db"
    def cli(*a):
        return pkg_env.run([installed.script("peerhub"), "--db", str(db), *a, "--json"], cwd=workdir)
    assert cli("peer", "register", "--peer", "a").returncode == 0
    assert cli("stream", "create", "--stream", "s", "--members", "a").returncode == 0
    r = cli("record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message", "--body", '"hi"', "--idempotency-key", "k",
            "--created-at", "2026-10-04T00:00:00Z")
    assert r.returncode == 0, r.stderr
    got = cli("record", "read", "--stream", "s")
    return json.loads(got.stdout)


# ------------------------------------------------------------------------------------------- REL-010
def test_rel_010_declared_python_support_equals_what_the_ci_matrix_exercises():
    classified, admitted, spec = _declared_pythons()
    ci_pythons = {py for py, _ in _ci_matrix()}
    assert ci_pythons, "ci.yml has no matrix job"
    assert classified, "no Python classifiers declared"
    # requires-python must not silently promise more than the classifiers/CI (open-ended '>=3.11' admits 3.99)
    assert admitted == classified, f"requires-python {spec!r} admits {sorted(admitted)} but classifiers say {sorted(classified)}"
    assert classified == ci_pythons, f"declared {sorted(classified)} vs CI matrix {sorted(ci_pythons)}"
    # positive control for the comparator: an open-ended specifier is NOT equal to the classifier set
    assert {f"3.{m}" for m in range(40) if SpecifierSet(">=3.11").contains(Version(f"3.{m}"))} != classified


def test_rel_010_local_interpreter_is_inside_the_declared_matrix(record_property):
    classified, _, _ = _declared_pythons()
    local = f"{sys.version_info.major}.{sys.version_info.minor}"
    record_property("matrix_local_python", local)
    record_property("matrix_local_os", pkg_env.local_os_name())
    record_property("matrix_local_impl", platform.python_implementation())
    assert local in classified, f"local python {local} is not a declared version: local results would not be matrix evidence"


@pytest.mark.parametrize(("py", "os_"), _cell_params())
def test_rel_010_python_matrix_cell(py, os_, installed, tmp_path, record_property):
    assert (py, os_) in _ci_matrix(), "running environment is outside the declared matrix"
    record_property("matrix_cell_executed", f"python={py};os={os_}")
    out = installed.run(["-I", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], cwd=tmp_path)
    assert out.stdout.strip() == py  # the venv under test really is the declared interpreter
    assert [r["body"] for r in _smoke(installed, tmp_path)] == ["hi"]


def test_rel_010_verified_local_claims_are_backed_by_evidence():
    """Archived local claims must match the supported cells and tests of their recorded snapshot."""
    text = {"docs/index.md": (REPO / "docs/index.md").read_text(encoding="utf-8"), "ci.yml": (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")}
    claims = {name: t for name, t in text.items() if "VERIFIED-LOCAL" in t}
    if not EVIDENCE.exists():
        assert not claims, f"VERIFIED-LOCAL claimed in {sorted(claims)} but {EVIDENCE_REL} is missing"
        return
    ev = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    required = {"m1/architecture", "m1/meta", "m1/schema", "m1/property", "m1/migration", "m1/core", "m1/integration", "m1/observation", "m1/diag",
                "m1/bridge", "m1/control", "m1/security", "m1/concurrency", "m1/fault", "m1/e2e", "m1/adapters", "unit/m1", "m1/package", "m1/soak"}
    assert {(cell["python"], cell["os"]) for cell in ev["cells"]} == ARCHIVED_LOCAL_CELLS
    for c in ev["cells"]:
        assert set(c["dirs"]) == required, f"evidence for python {c['python']} misses {sorted(required - set(c['dirs']))}"
        assert c["failed"] == 0 and all(not d.get("failed") and not d.get("error") and d.get("passed", 0) > 0 for d in c["dirs"].values())
        assert c["sqlite_version"] and c["python_full"].startswith(c["python"] + ".")
    assert claims, "evidence exists but no doc claims it"
    for name, t in claims.items():
        assert EVIDENCE_REL.removeprefix("docs/") in t, f"{name} claims VERIFIED-LOCAL without citing {EVIDENCE_REL}"
    # negative control: a cell without evidence is not VERIFIED-LOCAL
    assert ("3.11", "ubuntu-latest") not in _verified_local()


def test_rel_010_verified_ci_claims_are_backed_by_run_evidence():
    """Historical CI evidence is bound to the archived matrix and its recorded run."""
    text = {"docs/index.md": (REPO / "docs/index.md").read_text(encoding="utf-8"), "ci.yml": (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")}
    claims = {name: t for name, t in text.items() if "VERIFIED-CI" in t}
    files = _ci_evidence_files()
    if not files:
        assert not claims, f"VERIFIED-CI claimed in {sorted(claims)} but no {CI_EVIDENCE_DIR.name}/ci-run-<id>.json evidence exists"
        return
    for f in files:
        ev = json.loads(f.read_text(encoding="utf-8"))
        run_id = f.stem.removeprefix("ci-run-")
        assert run_id.isdigit() and ev["run_id"] == run_id, f"{f.name}: run_id must equal the file name id"
        assert ev["run_url"] == f"https://github.com/greatgc-flow/peerhub/actions/runs/{run_id}", f"{f.name}: run_url must point at the run"
        assert re.fullmatch(r"[0-9a-f]{40}", ev["head_sha"]), f"{f.name}: head_sha must be a full commit sha"
        seen = set()
        for c in ev["cells"]:
            cell = (c["python"], c["os"])
            assert cell in ARCHIVED_CI_CELLS, f"{f.name}: unknown archived matrix cell {cell}"
            assert cell not in seen, f"{f.name}: duplicate cell {cell}"
            seen.add(cell)
            assert c["conclusion"] in {"success", "failure", "cancelled", "skipped"}
            assert c["job_url"].startswith(ev["run_url"] + "/job/"), f"{f.name}: job_url of {cell} does not belong to the run"
    verified = _verified_ci()
    assert claims, "CI evidence exists but no doc claims it"
    for name, t in claims.items():
        assert any(f.name in t for f in files), f"{name} claims VERIFIED-CI without citing a ci-run-<id>.json evidence file"
    # a doc may claim the whole matrix only if every declared cell has green evidence
    if any("all 8 cells VERIFIED-CI" in t for t in claims.values()):
        assert set(verified) == ARCHIVED_CI_CELLS, f"claimed all archived cells VERIFIED-CI but evidence is green only for {sorted(verified)}"
    # negative control: a cell without evidence is not VERIFIED-CI
    assert ("3.99", "ubuntu-latest") not in verified


# ------------------------------------------------------------------------------------------- REL-011
def test_rel_011_declared_os_support_equals_ci_matrix_and_includes_windows():
    declared = _declared_oses()
    ci_oses = {os_ for _, os_ in _ci_matrix()}
    assert ci_oses, "ci.yml has no matrix job"
    assert "windows-latest" in declared, "Windows must be declared (OS classifier)"
    assert declared == ci_oses, f"declared {sorted(declared)} vs CI {sorted(ci_oses)}"
    assert all(OS_CLASSIFIERS[o] in pkg_env.pyproject()["project"]["classifiers"] for o in ci_oses)


BODIES = ["line1\r\nline2\nline3\rline4", "\n", "\r\n\r\n", "tab\tand trailing space ", "café 한글 ✓ \U0001f642", "a b c"]


@pytest.mark.parametrize(("py", "os_"), _cell_params())
def test_rel_011_os_matrix_cell_path_and_newline_smoke(py, os_, installed, tmp_path, record_property):
    assert (py, os_) in _ci_matrix(), "running environment is outside the declared matrix"
    record_property("matrix_cell_executed", f"python={py};os={os_}")
    work = tmp_path / "dir with spaces 한글 üñî"  # spaces + non-ASCII, as on a real Windows profile path
    work.mkdir()
    db = work / "core é.db"

    def cli(*a):
        return pkg_env.run([installed.script("peerhub"), "--db", str(db), *a, "--json"], cwd=work)  # NO PYTHONUTF8: default console encoding

    assert cli("peer", "register", "--peer", "a").returncode == 0
    assert cli("stream", "create", "--stream", "s", "--members", "a").returncode == 0
    for i, body in enumerate(BODIES):
        r = cli("record", "append", "--stream", "s", "--author-peer", "a", "--kind", "message", "--body", json.dumps(body, ensure_ascii=False),
                "--idempotency-key", f"k{i}", "--created-at", "2026-10-04T00:00:00Z")
        assert r.returncode == 0, (i, r.stderr)
        assert json.loads(r.stdout)["body"] == body  # lossless in the command's own output
    read = cli("record", "read", "--stream", "s")  # after restart (new process)
    assert read.returncode == 0, read.stderr
    assert [r["body"] for r in json.loads(read.stdout)] == BODIES  # byte-exact: CR/LF/CRLF, tabs, non-BMP, LS/PS
    assert db.exists() and not (work / "core.db").exists()


def test_sharded_candidate_cells_match_declared_matrix():
    plan_path = REPO / release_ci.SHARD_PLAN_REL
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan_cells = {(str(c["python"]), c["os"]) for c in plan["cells"]}
    classified, _, _ = _declared_pythons()
    declared_cells = {(py, os_) for py in classified for os_ in _declared_oses()}
    assert plan_cells == declared_cells


@pytest.mark.parametrize(("workflow", "job"), [
    ("ci", "candidate-shard"), ("ci", "candidate-merge"), ("publish", "matrix"),
])
def test_release_workflow_cells_match_protected_plan(workflow, job):
    wf = yaml.safe_load((REPO / f".github/workflows/{workflow}.yml").read_text(encoding="utf-8"))
    matrix = wf["jobs"][job]["strategy"]["matrix"]
    assert not matrix.get("exclude") and not matrix.get("include")
    cells = [(os_name, py) for os_name in matrix["os"] for py in matrix["python-version"]]
    assert len(cells) == len(set(cells))
    assert set(cells) == set(release_ci.CELLS)


def test_shard_matrix_matches_candidate_job_selection():
    wf, _ = _ci()
    plan_job = wf["jobs"]["plan"]
    step = next(step for step in plan_job["steps"] if step.get("id") == "shards")
    path = step["env"]["SHARD_PLAN"]
    assert path == release_ci.SHARD_PLAN_REL
    command, script = step["run"].split("\n", 1)
    assert command == """python -I - "$SHARD_PLAN" >> "$GITHUB_OUTPUT" <<'PY'"""
    assert script.endswith("\nPY\n")
    result = subprocess.run(
        [sys.executable, "-I", "-", path], input=script.removesuffix("PY\n"), cwd=REPO,
        text=True, capture_output=True, check=True, timeout=10,
    )
    outputs = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert outputs["path"] == path
    assert plan_job["outputs"]["shard_indices"] == "${{ steps.shards.outputs.indices }}"
    assert plan_job["outputs"]["shard_plan"] == "${{ steps.shards.outputs.path }}"
    shard = wf["jobs"]["candidate-shard"]
    assert shard["strategy"]["matrix"]["shard"] == "${{ fromJSON(needs.plan.outputs.shard_indices) }}"
    run = next(step for step in shard["steps"] if step.get("name") == "Run shard tests")
    assert run["env"]["PEERHUB_SHARD_PLAN"] == "${{ needs.plan.outputs.shard_plan }}"
    assert run["env"]["PEERHUB_SHARD_INDEX"] == "${{ matrix.shard }}"
    indices = json.loads(outputs["indices"])
    assert len(indices) == len(set(indices))
    names = {
        shard["name"].replace("${{ matrix.os }}", os_name).replace("${{ matrix.python-version }}", py)
        .replace("${{ matrix.shard }}", str(index))
        for py, os_name in _ci_matrix()
        for index in indices
    }
    required = release_ci.required_jobs(REPO / path)
    assert names == {name for name in required if name.startswith("candidate-shard (")}

