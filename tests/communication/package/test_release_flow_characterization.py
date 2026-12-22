"""Batch 0a characterization tests for release_flow and release_ci."""
from __future__ import annotations

import json
import subprocess
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest

from peerhub._version import __version__ as VERSION
from tests.communication.package.test_release_flow import Fake, NOTES, REPO, RUN_ID, TAG, draft, job
from tools import release_ci, release_flow

pytestmark = [pytest.mark.package, pytest.mark.release]

HEAD_A = "a" * 40
HEAD_B = "b" * 40
DRAFT_ID = 7
HOSTED_DRY_RUN_ID = 51
ASSET_ID = 99
RECEIPT_BYTES = b'{"schema_version":1}\n'


class CutTape(Fake):
    """Runner double adapting Fake to record ordered argv, return bytes, refs, state bytes and injected failures."""

    def __init__(self, root: Path, *, head: str = HEAD_B, fail_at_ordinal: int | None = None) -> None:
        super().__init__(root)
        self.head = head
        self.fail_at_ordinal = fail_at_ordinal
        self.ordered_argv: list[tuple[str, ...]] = []
        self.return_bytes: list[bytes] = []
        self.requested_refs: list[str] = []
        self.state_file_bytes: list[bytes] = []
        self.delete_calls = 0
        self.publish_calls = 0
        self.dispatched = False
        self.remote_release: dict[str, object] | None = None

    def record_state(self, state_path: Path) -> None:
        if state_path.is_file():
            self.state_file_bytes.append(state_path.read_bytes())

    def _record_refs(self, cmd: list[str]) -> None:
        for arg in cmd:
            if arg.startswith(("refs/", "rel/", "target_commitish=")):
                self.requested_refs.append(arg)
            elif arg in {"HEAD", HEAD_A, HEAD_B}:
                self.requested_refs.append(arg)
        if "repos/" in cmd[-1]:
            endpoint = cmd[-1].removeprefix(f"repos/{REPO}/")
            if endpoint.startswith(("releases", "actions/", "git/")):
                self.requested_refs.append(endpoint)

    def __call__(self, cmd: list[str], *, cwd: Path | None = None, timeout: float | None = None) -> subprocess.CompletedProcess[bytes]:
        self.ordered_argv.append(tuple(cmd))
        self._record_refs(cmd)
        ordinal = len(self.ordered_argv)
        if self.fail_at_ordinal is not None and ordinal == self.fail_at_ordinal:
            raise subprocess.TimeoutExpired(cmd, timeout or 1)

        if cmd[0] == "git":
            result = self._handle_git(cmd)
        elif cmd[0] == "gh":
            result = self._handle_gh(cmd)
        else:
            raise AssertionError(f"unexpected command {cmd}")
        self.return_bytes.append(result.stdout)
        return result

    def _handle_git(self, cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        sub = cmd[1]
        if sub == "fetch":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if sub == "rev-parse" and cmd[2] == "HEAD":
            return subprocess.CompletedProcess(cmd, 0, f"{self.head}\n".encode(), b"")
        if sub == "status":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if sub == "remote" and cmd[2] == "get-url":
            return subprocess.CompletedProcess(cmd, 0, f"https://github.com/{REPO}.git\n".encode(), b"")
        if sub == "ls-tree":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if sub == "show":
            spec = cmd[-1]
            _, _, rel = spec.partition(":")
            if rel == release_flow.VERSION_FILE:
                body = f'__version__ = "{VERSION}"\n'.encode()
            elif rel == "docs/STATUS.md":
                body = f"## Current source: v{VERSION}\n".encode()
            elif rel == "CHANGELOG.md":
                body = f"## [Unreleased]\n\n## [{VERSION}] - 2026-12-06\n\n- Prepared release.\n".encode()
            else:
                raise AssertionError(f"unexpected git show path: {spec}")
            return subprocess.CompletedProcess(cmd, 0, body, b"")
        if sub == "ls-remote":
            if cmd[2] == "--refs":
                return subprocess.CompletedProcess(cmd, 0, f"{self.head}\t{cmd[-1]}\n".encode(), b"")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if sub == "push":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        raise AssertionError(f"unexpected git command {cmd}")

    def _handle_gh(self, cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        if "DELETE" in cmd:
            self.delete_calls += 1
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if cmd[1] == "workflow" and cmd[2] == "run":
            self.dispatched = True
            url = f"https://github.com/{REPO}/actions/runs/{HOSTED_DRY_RUN_ID}\n".encode()
            return subprocess.CompletedProcess(cmd, 0, url, b"")
        if cmd[1] != "api":
            raise AssertionError(f"unexpected gh command {cmd}")

        endpoint = cmd[-1]
        if endpoint.startswith("https://uploads.github.com/"):
            asset = {"id": ASSET_ID, "name": release_flow.release_receipt.RECEIPT_NAME, "state": "uploaded",
                     "size": len(RECEIPT_BYTES), "digest": f"sha256:{release_flow.sha256(RECEIPT_BYTES)}"}
            assert self.remote_release is not None
            assets = self.remote_release["assets"]
            assert isinstance(assets, list)
            assets.append(asset)
            return subprocess.CompletedProcess(cmd, 0, b"{}", b"")

        short = endpoint.removeprefix(f"repos/{REPO}/")
        if short == "releases" and "POST" in cmd:
            self.remote_release = dict(draft(target=self.head, is_draft=True, names=(), release_id=DRAFT_ID),
                                       body=NOTES.decode())
            raw = b'HTTP/2.0 201 Created\n\n' + json.dumps({"id": DRAFT_ID}).encode()
            return subprocess.CompletedProcess(cmd, 0, raw, b"")
        if short == f"releases/{DRAFT_ID}" and "PATCH" in cmd:
            self.publish_calls += 1
            assert self.remote_release is not None
            self.remote_release["draft"] = False
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if short == f"releases/assets/{ASSET_ID}":
            return subprocess.CompletedProcess(cmd, 0, RECEIPT_BYTES, b"")
        if short.startswith("actions/workflows/") and "runs" in short:
            repo_obj = {"full_name": REPO}
            runs = [{
                "id": HOSTED_DRY_RUN_ID,
                "event": "workflow_dispatch",
                "head_sha": self.head,
                "head_branch": "main",
                "path": ".github/workflows/publish.yml",
                "repository": repo_obj,
                "head_repository": repo_obj,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }] if self.dispatched else []
            return subprocess.CompletedProcess(cmd, 0, json.dumps([{"workflow_runs": runs}]).encode(), b"")
        if short == f"actions/runs/{HOSTED_DRY_RUN_ID}":
            repo_obj = {"full_name": REPO}
            row = {
                "id": HOSTED_DRY_RUN_ID,
                "event": "workflow_dispatch",
                "head_sha": self.head,
                "head_branch": "main",
                "path": ".github/workflows/publish.yml",
                "repository": repo_obj,
                "head_repository": repo_obj,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(row).encode(), b"")
        if short == f"actions/runs/{RUN_ID}":
            repo_obj = {"full_name": REPO}
            row = {
                "id": RUN_ID,
                "event": "push",
                "head_sha": self.head,
                "head_branch": "main",
                "path": f".github/workflows/{release_ci.WORKFLOW}",
                "repository": repo_obj,
                "head_repository": repo_obj,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(row).encode(), b"")
        if self.remote_release is not None:
            self.release = self.remote_release
        return self.api(cmd)


def _write_state(root: Path, state: release_flow.State) -> Path:
    flow_dir = root / ".peerhub" / "work" / "release-flow"
    flow_dir.mkdir(parents=True, exist_ok=True)
    state_path = flow_dir / f"state-{VERSION}.json"
    state_path.write_bytes(release_flow.release_receipt.canonical_json(asdict(state)))
    return state_path


def test_stale_state_no_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _write_state(tmp_path, release_flow.State(HEAD_A, RUN_ID, release_id=DRAFT_ID))
    tape = CutTape(tmp_path, head=HEAD_B)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *args: None)

    rc = release_flow.main(["run", "--version", VERSION], runner=tape, root=tmp_path, sleep=lambda _: None)

    err = capsys.readouterr().err
    assert rc == 1
    assert err.startswith(f"Release flow stopped: state binds {HEAD_A} (draft ID {DRAFT_ID}); checkout HEAD is {HEAD_B}.")
    assert f"--version {VERSION} --abandon-stale" in err
    assert tape.delete_calls == 0


def test_archive_ambiguous_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    state_path = _write_state(
        tmp_path, release_flow.State(HEAD_A, RUN_ID, release_id=DRAFT_ID, create_sent=True),
    )
    live_path = state_path.with_name(f"live-{VERSION}.json")
    live_path.write_text("{}", encoding="utf-8")
    evidence_dir = state_path.with_name(f"evidence-{VERSION}")
    evidence_dir.mkdir()
    tape = CutTape(tmp_path, head=HEAD_B)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *args: None)

    rc = release_flow.main(
        ["run", "--version", VERSION, "--abandon-stale"], runner=tape, root=tmp_path, sleep=lambda _: None,
    )

    err = capsys.readouterr().err
    archive_moves = len(list(state_path.parent.glob(f"archive-{VERSION}-*")))
    assert rc == 1
    assert "draft creation may be pending" in err
    assert archive_moves == 0
    assert tape.delete_calls == 0
    assert state_path.is_file()
    assert live_path.is_file()
    assert evidence_dir.is_dir()


def test_changed_cell_attempt(tmp_path: Path) -> None:
    required_path = tmp_path / release_ci.REQUIRED_CASES_REL
    required_path.parent.mkdir(parents=True, exist_ok=True)
    required_path.write_text("tests/communication/package/test_release_flow.py::test_example\n", encoding="utf-8")

    report_path = tmp_path / "g2-rc-matrix-windows-py3.14.xml"
    root_el = ET.Element("testsuites")
    suite = ET.SubElement(root_el, "testsuite", {"name": "pytest"})
    props = ET.SubElement(suite, "properties")
    for name, value in (
        ("shard.commit", HEAD_B),
        ("shard.run_id", str(RUN_ID)),
        ("shard.attempt", "1"),
        ("shard.cell", "windows-py3.14"),
    ):
        ET.SubElement(props, "property", {"name": name, "value": value})
    case = ET.SubElement(suite, "testcase", {"classname": "tests.communication.package.test_release_flow", "name": "test_example"})
    case_props = ET.SubElement(case, "properties")
    ET.SubElement(case_props, "property", {"name": "node_id", "value": "tests/communication/package/test_release_flow.py::test_example"})
    ET.ElementTree(root_el).write(report_path, encoding="utf-8", xml_declaration=True)

    tape = CutTape(tmp_path, head=HEAD_B)
    flow = release_flow.ReleaseFlow(VERSION, tmp_path, tape, lambda _: None)
    flow.head = HEAD_B
    flow.repo = REPO

    lane = "candidate-merge (windows, 3.14)"
    topology = release_ci.CandidateTopology({}, {"windows-py3.14": lane})
    accepted = True
    with pytest.raises(release_flow.FlowError, match="differs from its effective run, attempt or cell"):
        try:
            flow.check_report_provenance([report_path], RUN_ID, {lane: 2}, topology=topology)
        except release_flow.FlowError:
            accepted = False
            raise

    assert accepted is False
    assert tape.publish_calls == 0


@pytest.mark.parametrize("fail_at_ordinal", [None, 15], ids=["publish", "draft-create-timeout"])
def test_release_tape_full_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    fail_at_ordinal: int | None,
) -> None:
    tape = CutTape(tmp_path, head=HEAD_B, fail_at_ordinal=fail_at_ordinal)
    real_flow = release_flow.ReleaseFlow

    def build_flow(*args, **kwargs):
        flow = real_flow(*args, **kwargs)
        orig_save = flow.save_state

        def recording_save(state: release_flow.State) -> None:
            orig_save(state)
            tape.record_state(flow.state_path)

        monkeypatch.setattr(flow, "save_state", recording_save)
        for name in ("check_publish_ancestry", "check_main_health_for_publish",
                     "verify_dry_run", "check_verified_draft", "wait_for_pypi"):
            monkeypatch.setattr(flow, name, lambda *a, **kw: None)
        monkeypatch.setattr(flow, "prepared", lambda **kw: {"tier": "patch"})
        monkeypatch.setattr(flow, "select_ci", lambda _: release_flow.State(HEAD_B, RUN_ID))
        monkeypatch.setattr(flow, "wait_for_ci", lambda _: 1)
        monkeypatch.setattr(flow, "notes", NOTES.decode)
        monkeypatch.setattr(flow, "publication_receipt", lambda _: RECEIPT_BYTES)
        return flow

    monkeypatch.setattr(release_flow, "ReleaseFlow", build_flow)
    monkeypatch.setattr(release_flow.release_ci, "require_on_main", lambda *args: None)
    monkeypatch.setattr(release_flow.release_ci, "verify_remote_tag", lambda *args: None)

    rc = release_flow.main(["run", "--version", VERSION, "--publish"], runner=tape, root=tmp_path, sleep=lambda _: None)

    api = ("gh", "api", "--hostname", "github.com")
    repo = f"repos/{REPO}"
    evidence_dir = tmp_path / ".peerhub" / "work" / "release-flow" / f"evidence-{VERSION}"
    receipt = "release-receipt.json"
    read_draft = (*api, "--include", f"{repo}/releases/{DRAFT_ID}")
    read_receipt = (*api, "-H", "Accept: application/octet-stream", f"{repo}/releases/assets/{ASSET_ID}")
    check_tag = ("git", "ls-remote", "--tags", "origin", f"refs/tags/{TAG}")
    candidate_ref = f"refs/heads/rel/ci-{HEAD_B}"
    remote = f"https://github.com/{REPO}.git"
    releases_query = """
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    releases(first: 100, after: $endCursor) {
      nodes { databaseId tagName }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
    expected_argv = [
        ("git", "fetch", "origin", "+refs/heads/main:refs/remotes/origin/main", "--tags"),
        ("git", "rev-parse", "HEAD"),
        ("git", "status", "--porcelain", "--untracked-files=all"),
        ("git", "rev-parse", "HEAD"),
        ("git", "remote", "get-url", "origin"),
        ("git", "ls-tree", "--name-only", "-z", "--end-of-options", f"{HEAD_B}^{{commit}}", "--", "changelog.d/",
         "peerhub/config_data/lessons.toml", "docs/lessons.md"),
        ("git", "show", "--end-of-options", f"{HEAD_B}^{{commit}}:peerhub/_version.py"),
        ("git", "show", "--end-of-options", f"{HEAD_B}^{{commit}}:docs/STATUS.md"),
        ("git", "show", "--end-of-options", f"{HEAD_B}^{{commit}}:CHANGELOG.md"),
        (*api, "--paginate", "--slurp", f"{repo}/releases"),
        (*api, "--include", f"{repo}/releases/tags/{TAG}"),
        (*api, "--paginate", "--slurp", "-f", f"query={releases_query}", "-f", "owner=owner", "-f", "name=peerhub", "graphql"),
        (*api, f"{repo}/actions/runs/{RUN_ID}"),
        check_tag,
        (*api, "--method", "POST", "-f", f"tag_name={TAG}", "-f", f"target_commitish={HEAD_B}", "-f", f"name={TAG}",
         "-F", "draft=true", "-F", f"body=@{evidence_dir / 'notes.md'}", "--include", f"{repo}/releases"),
        read_draft,
        read_draft,
        (*api, "--method", "POST", "--input", str(evidence_dir / receipt), "-H", "Content-Type: application/octet-stream",
         f"https://uploads.github.com/{repo}/releases/{DRAFT_ID}/assets?name={receipt}"),
        read_draft,
        read_receipt,
        (*api, "--paginate", "--slurp", f"{repo}/actions/workflows/publish.yml/runs?branch=main&event=workflow_dispatch"),
        ("gh", "workflow", "run", "publish.yml", "--ref", "main", "-f", f"release_id={DRAFT_ID}",
         "-f", f"release_tag={TAG}", "-f", f"release_sha={HEAD_B}", "--repo", f"github.com/{REPO}"),
        (*api, f"{repo}/actions/runs/{HOSTED_DRY_RUN_ID}"),
        check_tag,
        read_draft,
        read_receipt,
        (*api, "--method", "PATCH", "-F", "draft=false", "--include", f"{repo}/releases/{DRAFT_ID}"),
        read_draft,
        read_receipt,
        ("git", "ls-remote", "--refs", remote, candidate_ref),
        ("git", "push", "--no-follow-tags", f"--force-with-lease={candidate_ref}:{HEAD_B}", remote, f":{candidate_ref}"),
    ]
    # A timed-out command is recorded on dispatch, but has no returned stdout.
    assert tape.ordered_argv == expected_argv[:fail_at_ordinal]
    assert len(tape.return_bytes) == len(tape.ordered_argv) - (fail_at_ordinal is not None)
    assert tape.return_bytes[9:12] == [
        b"[[], []]",
        b"HTTP/2.0 404 Not Found\n\n{}",
        b'[{"data": {"repository": {"releases": {"nodes": []}}}}]',
    ]
    expected_state_0 = release_flow.release_receipt.canonical_json(asdict(release_flow.State(HEAD_B, RUN_ID)))
    expected_state_1 = release_flow.release_receipt.canonical_json(
        asdict(release_flow.State(HEAD_B, RUN_ID, create_sent=True)),
    )
    if fail_at_ordinal is not None:
        assert rc == 1
        assert "timed out" in capsys.readouterr().err
        assert tape.state_file_bytes == [expected_state_0, expected_state_1]
        assert tape.remote_release is None
        assert tape.publish_calls == 0
        return

    assert rc == 0, capsys.readouterr().err
    assert tape.publish_calls == 1
    assert tape.return_bytes[14] == f'HTTP/2.0 201 Created\n\n{{"id": {DRAFT_ID}}}'.encode()
    assert tape.return_bytes[21] == f"https://github.com/{REPO}/actions/runs/{HOSTED_DRY_RUN_ID}\n".encode()
    assert tape.return_bytes[-2:] == [f"{HEAD_B}\t{candidate_ref}\n".encode(), b""]
    assert [raw for argv, raw in zip(tape.ordered_argv, tape.return_bytes, strict=True) if argv == read_receipt] == [
        RECEIPT_BYTES, RECEIPT_BYTES, RECEIPT_BYTES,
    ]
    expected_state_2 = release_flow.release_receipt.canonical_json(
        asdict(release_flow.State(HEAD_B, RUN_ID, release_id=DRAFT_ID, create_sent=False)),
    )
    expected_state_3 = release_flow.release_receipt.canonical_json(
        asdict(release_flow.State(HEAD_B, RUN_ID, release_id=DRAFT_ID, create_sent=False, staged_asset_id=ASSET_ID)),
    )
    expected_state_4 = release_flow.release_receipt.canonical_json(
        asdict(release_flow.State(
            HEAD_B, RUN_ID, release_id=DRAFT_ID, create_sent=False, staged_asset_id=ASSET_ID, dry_run_id=HOSTED_DRY_RUN_ID,
        )),
    )
    assert tape.state_file_bytes == [
        expected_state_0,
        expected_state_1,
        expected_state_2,
        expected_state_3,
        expected_state_4,
    ]
    assert tape.requested_refs == [
        "HEAD",
        "HEAD",
        "releases",
        f"releases/tags/{TAG}",
        f"actions/runs/{RUN_ID}",
        f"refs/tags/{TAG}",
        f"target_commitish={HEAD_B}",
        "releases",
        f"releases/{DRAFT_ID}",
        f"releases/{DRAFT_ID}",
        f"releases/{DRAFT_ID}",
        f"releases/assets/{ASSET_ID}",
        "actions/workflows/publish.yml/runs?branch=main&event=workflow_dispatch",
        f"actions/runs/{HOSTED_DRY_RUN_ID}",
        f"refs/tags/{TAG}",
        f"releases/{DRAFT_ID}",
        f"releases/assets/{ASSET_ID}",
        f"releases/{DRAFT_ID}",
        f"releases/{DRAFT_ID}",
        f"releases/assets/{ASSET_ID}",
        candidate_ref,
    ]
