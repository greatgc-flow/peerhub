"""Tests for hosted release receipt verification, PyPI upload deduplication, and staged-draft dry runs."""
from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml

from peerhub import __version__
from tests.communication.harness.pkg_env import REPO, add_required_release_cases
from tools import ci_platform, release_ci, release_classify, release_evidence as ev, release_flow, release_receipt

pytestmark = [pytest.mark.package, pytest.mark.release, pytest.mark.ci]

DRAFT_BINDING = {"run_id": "123", "run_attempt": "1", "updated_at": "2026-12-03T12:00:00Z"}


def test_hosted_verifier_uses_candidate_source_catalog(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    workflow = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    run = next(step["run"] for step in workflow["jobs"]["candidate-ci"]["steps"]
               if step.get("name") == "Verify all candidate CI reports and source catalog coverage")
    candidate = REPO / "candidate"
    verifier = REPO / "verifier"
    policy = (REPO / ev.RELEASE_POLICY_REL).read_text(encoding="utf-8")

    def read_catalog(path: Path, *, encoding: str) -> str:
        assert encoding == "utf-8"
        if path == Path("policy.json"):
            return policy
        assert path.is_relative_to(candidate) or path.is_relative_to(verifier)
        ids = ["REL-001", "REL-002"] if path.is_relative_to(verifier) else ["REL-001"]
        if path.name == "test-catalog.json":
            return json.dumps({"tests": [{"id": tid} for tid in ids]})
        if path.name == "TEST_RELEASE_GATE_MAP.json":
            return json.dumps({"entries": [{"test_id": tid, "primary_gate": "G2"} for tid in ids]})
        return '{"tests": []}'

    monkeypatch.setattr(ev, "ROOT", verifier)
    monkeypatch.setattr(Path, "read_text", read_catalog)
    report = ET.ElementTree(ET.fromstring('<testsuite><testcase name="test_rel_001"/></testsuite>'))
    monkeypatch.setattr(ev, "assess_evidence", lambda *_: [])
    monkeypatch.setattr(ev.ET, "parse", lambda *_: report)
    args = ["--verify-ci-junit", "ci-junit", "--verify-source-catalog", "--commit", "a" * 40,
            "--release-policy", "policy.json"]
    assert ev.main(args) == 1
    assert "blocking source test REL-002" in capsys.readouterr().err
    assert '--source-catalog-root "$GITHUB_WORKSPACE"' in run
    assert ev.main([*args, "--source-catalog-root", str(candidate)]) == 0


def test_publish_isolates_draft_release_reads():
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert {
        name for name, job in jobs.items()
        if job.get("permissions", wf["permissions"]).get("contents") == "write"
    } == {"draft-release"}
    reader = jobs["draft-release"]
    assert reader["permissions"] == {"contents": "write"}
    fetch, upload = reader["steps"]
    dispatch_only = "github.event_name == 'workflow_dispatch'"
    assert fetch["if"] == upload["if"] == dispatch_only
    assert "uses" not in fetch
    assert not re.search(r"\b(?:git|python\w*|bash|source)\b|\btools/", fetch["run"])
    assert "gh api \"repos/$GITHUB_REPOSITORY/releases/$RELEASE_ID\"" in fetch["run"]
    assert "/releases/assets/$asset_id" in fetch["run"]
    assert "sha256sum" in fetch["run"]
    assert fetch["run"].count('gh api "repos/$GITHUB_REPOSITORY/releases/$RELEASE_ID"') == 2
    assert 'test "$snapshot" = "$current"' in fetch["run"]
    assert '$GITHUB_RUN_ID' in fetch["run"] and '$GITHUB_RUN_ATTEMPT' in fetch["run"]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert reader["outputs"]["sha256"] == "${{ steps.fetch.outputs.sha256 }}"
    assert reader["outputs"]["updated-at"] == "${{ steps.fetch.outputs.updated-at }}"
    assert reader["outputs"]["artifact-id"] == "${{ steps.upload.outputs.artifact-id }}"

    for name, job in jobs.items():
        if name != "draft-release":
            assert all(not re.search(r"/releases/|\bgh\s+release\b", step.get("run", "")) for step in job["steps"])
    for name, option in (("candidate-ci", "--candidate-out"), ("staged-verification", "--verify-draft-id")):
        job = jobs[name]
        assert job.get("permissions", wf["permissions"])["contents"] == "read"
        assert "draft-release" in job["needs"]
        download = next(step for step in job["steps"]
                        if step.get("with", {}).get("artifact-ids") == "${{ needs.draft-release.outputs.artifact-id }}")
        verify = next(step for step in job["steps"] if option in step.get("run", ""))
        assert job["steps"].index(download) < job["steps"].index(verify)
        assert download["uses"].startswith("actions/download-artifact@")
        assert download["if"] == dispatch_only
        assert verify["env"]["DRAFT_SNAPSHOT_SHA256"] == "${{ needs.draft-release.outputs.sha256 }}"
        assert verify["env"]["DRAFT_SNAPSHOT_UPDATED_AT"] == "${{ needs.draft-release.outputs.updated-at }}"
        assert '--draft-snapshot-sha256 "$DRAFT_SNAPSHOT_SHA256"' in verify["run"]
        assert '"${draft_args[@]}"' in next(line for line in verify["run"].splitlines() if option in line)
    assert jobs["publish"]["if"] == "github.event_name == 'release'"
    staged_steps = jobs["staged-verification"]["steps"]
    verified = next(step for step in staged_steps if step.get("with", {}).get("name") == "verified-draft-${{ github.run_attempt }}")
    staged_check = next(step for step in staged_steps if "--verify-draft-id" in step.get("run", ""))
    assert staged_steps.index(staged_check) < staged_steps.index(verified)
    assert verified["if"] == dispatch_only and verified["with"]["if-no-files-found"] == "error"


def _draft_tar(release: dict, assets: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, raw in {"release.json": json.dumps({**DRAFT_BINDING, **release}).encode(), **assets}.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return buffer.getvalue()


def _deny_draft_api(monkeypatch):
    def unexpected_fetch(*args):
        pytest.fail("read-only workflow attempted to fetch draft release metadata or assets")

    monkeypatch.setattr(release_ci, "fetch_release_by_id", unexpected_fetch)
    monkeypatch.setattr(release_ci, "download_release_asset", unexpected_fetch)


@pytest.mark.parametrize(("failure", "message"), [
    ("tampered-json", "snapshot SHA-256"),
    ("wrong-id", "release ID"),
    ("wrong-tag", "tag_name"),
    ("not-draft", "not a draft"),
    ("missing-metadata-asset", "missing required assets"),
    ("missing-file", "missing required files"),
])
def test_draft_snapshot_rejects_invalid_handoff(failure, message):
    assets = {name: b"test evidence" for name in release_ci.REQUIRED_RELEASE_ASSETS}
    release = {
        "id": 777, "tag_name": "v0.30.5", "draft": True,
        "assets": [{"name": name, "id": i} for i, name in enumerate(assets, 1)],
    }
    original_digest = hashlib.sha256(_draft_tar(release, assets)).hexdigest()
    if failure == "tampered-json":
        release["body"] = "edited"
    elif failure == "wrong-id":
        release["id"] = 778
    elif failure == "wrong-tag":
        release["tag_name"] = "v0.30.4"
    elif failure == "not-draft":
        release["draft"] = False
    elif failure == "missing-metadata-asset":
        release["assets"].pop()
    elif failure == "missing-file":
        assets.pop(release_ci.RECEIPT_ASSET_NAME)
    raw = _draft_tar(release, assets)
    digest = original_digest if failure == "tampered-json" else hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match=message):
        release_ci.decode_draft_snapshot(raw, expected_sha256=digest, release_id=777, expected_tag="v0.30.5",
                                         **DRAFT_BINDING)


@pytest.mark.parametrize("mode", ["candidate", "live"])
@pytest.mark.parametrize(("env", "value", "message"), [
    ("GITHUB_RUN_ATTEMPT", "2", "run_attempt"),
    ("GITHUB_RUN_ID", "124", "run_id"),
    ("DRAFT_SNAPSHOT_UPDATED_AT", "2026-12-03T12:00:01Z", "updated_at"),
    ("DRAFT_SNAPSHOT_UPDATED_AT", "", "updated_at"),
])
def test_draft_snapshot_rejects_stale_binding(monkeypatch, capsys, mode, env, value, message):
    archive = _draft_tar({"id": 777, "tag_name": "v0.30.5", "draft": True, "assets": [
        {"name": name, "id": i} for i, name in enumerate(release_ci.REQUIRED_RELEASE_ASSETS, 1)
    ]}, dict.fromkeys(release_ci.REQUIRED_RELEASE_ASSETS, b"evidence"))
    monkeypatch.setattr(Path, "read_bytes", lambda path: archive)
    _deny_draft_api(monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_RUN_ID", DRAFT_BINDING["run_id"])
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", DRAFT_BINDING["run_attempt"])
    monkeypatch.setenv("DRAFT_SNAPSHOT_UPDATED_AT", DRAFT_BINDING["updated_at"])
    monkeypatch.setenv(env, value)
    options = ["--release-id", "777"] if mode == "candidate" else ["--verify-draft-id", "777", "--draft-out", "unused"]
    monkeypatch.setattr("sys.argv", [
        "release_ci", "--repo", "example/example", "--commit", "a" * 40, "--version", "0.30.5", *options,
        "--draft-snapshot", "draft.tar", "--draft-snapshot-sha256", hashlib.sha256(archive).hexdigest(),
    ])
    with pytest.raises(SystemExit) as exc:
        release_ci.main()
    assert exc.value.code == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["candidate", "live"])
def test_dispatched_publish_requires_snapshot_before_draft_api(monkeypatch, capsys, mode):
    import sys

    _deny_draft_api(monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    options = ["--release-id", "777"] if mode == "candidate" else ["--verify-draft-id", "777", "--draft-out", "unused"]
    monkeypatch.setattr(sys, "argv", [
        "release_ci", "--repo", "example/example", "--commit", "a" * 40, "--version", "0.30.5", *options,
    ])
    with pytest.raises(SystemExit) as exc:
        release_ci.main()
    assert exc.value.code == 1
    assert "requires --draft-snapshot and --draft-snapshot-sha256" in capsys.readouterr().err


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgSign=false", *args],
        cwd=root, check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()


def _fixture_diff_digest(root: Path, base: str, head: str) -> str:
    return release_receipt.diff_digest(release_classify.read_diff(root, base, head))


def _make_receipt(*, base: str, head: str, integration_base: str, diff_digest: str, tier: int = 3,
                  labels: list[str] | None = None) -> bytes:
    classification = release_receipt.classification_inputs(base, head, diff_digest, labels or [])
    payload = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": integration_base,
        "tier": tier,
        "classification": classification,
        "classification_digest": release_receipt.classification_digest(classification),
        "preparation": {"name": "PEERHUB_RELEASE_PREPARED", "sha256": "1" * 64},
        "candidate": {
            "head": head,
            "run_id": 42,
            "attempt": 1,
            "path": "post_merge",
            "reports": {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64},
        },
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _report_receipt(*, head, run_id, reports, source=None):
    base = "f" * 40
    receipt = json.loads(_make_receipt(base=base, head=head, integration_base=base, diff_digest="1" * 64))
    receipt["candidate"].update(run_id=run_id, reports=reports)
    if source is not None:
        receipt["candidate"]["tree_source"] = source
    return receipt


@pytest.mark.parametrize(("prepared_attempt", "attempt", "bound_attempt", "has_files", "download_ok", "result"), [
    pytest.param(1, 1, 1, "true", False, "blocked", id="first-plan-download-fails"),
    pytest.param(1, 2, 1, "true", True, "upload", id="publish-only-retry"),
    pytest.param(1, 2, 1, "false", True, "no-op", id="publish-only-verified-no-op"),
    pytest.param(2, 2, 1, "true", True, "blocked", id="superseded-plan-id"),
    pytest.param(2, 2, 2, "true", True, "upload", id="retry-with-preparation"),
    pytest.param(2, 2, 2, "false", True, "no-op", id="verified-no-op"),
])
def test_publish_requires_current_upload_plan(prepared_attempt, attempt, bound_attempt, has_files, download_ok, result):
    jobs = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
    prepare, publish = jobs["prepare-upload"], jobs["publish"]
    marker = next(step for step in prepare["steps"] if step.get("id") == "upload-plan")
    guard, download = publish["steps"][0], publish["steps"][1]
    assert "if" not in guard and not guard.get("continue-on-error")
    assert marker["with"]["name"] == "pypi-plan-${{ github.run_attempt }}"
    assert not marker["with"].get("overwrite")
    assert prepare["outputs"]["plan-artifact-id"] == "${{ steps.upload-plan.outputs.artifact-id }}"
    assert download["with"]["artifact-ids"] == "${{ needs.prepare-upload.outputs.plan-artifact-id }}"
    assert "name" not in download["with"]
    assert "if" not in marker and "if" not in download
    assert not download.get("continue-on-error")
    assert marker["with"]["if-no-files-found"] == "error"
    condition = publish["steps"][-1]["if"]
    assert condition == "needs.prepare-upload.outputs.has-files == 'true'"
    produced_id = f"plan-{prepared_attempt}"
    requested_id = f"plan-{bound_attempt}"
    observed = "blocked"
    if attempt >= prepared_attempt and produced_id == requested_id and download_ok:
        observed = "upload" if has_files == "true" else "no-op"
    assert observed == result


@pytest.mark.parametrize(("plan_id", "has_files", "package_id", "passes"), [
    ("", "true", "22", False),
    ("", "false", "", False),
    ("   ", "true", "22", False),
    ("0", "true", "22", False),
    ("11", "true", "", False),
    ("11", "true", "   ", False),
    ("11", "true", "0", False),
    ("11", "", "22", False),
    ("11", "maybe", "22", False),
    ("11", "false", "", True),
    ("11", "true", "22", True),
])
def test_publish_rejects_empty_preparation_artifact_ids_before_downloads(plan_id, has_files, package_id, passes):
    publish = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]["publish"]
    guard, plan_download, package_download, upload = publish["steps"]
    assert guard["shell"] == "bash" and "uses" not in guard
    assert "if" not in guard and not guard.get("continue-on-error")
    assert "${{" not in guard["run"]
    assert guard["env"] == {
        "HAS_FILES": "${{ needs.prepare-upload.outputs.has-files }}",
        "PACKAGE_ARTIFACT_ID": "${{ needs.prepare-upload.outputs.artifact-id }}",
        "PLAN_ARTIFACT_ID": "${{ needs.prepare-upload.outputs.plan-artifact-id }}",
    }
    assert plan_download["uses"].startswith("actions/download-artifact@")
    assert package_download["uses"].startswith("actions/download-artifact@")
    assert upload["uses"].startswith("pypa/gh-action-pypi-publish@")

    script = guard["run"]
    plan_pattern = re.search(r'\[\[\s*"\$PLAN_ARTIFACT_ID"\s*=~\s*(\S+)\s*\]\]', script)
    pkg_pattern = re.search(r'\[\[\s*"\$PACKAGE_ARTIFACT_ID"\s*=~\s*(\S+)\s*\]\]', script)
    assert plan_pattern is not None and pkg_pattern is not None
    assert 'if [[ "$HAS_FILES" == true ]]; then' in script
    assert 'elif [[ "$HAS_FILES" != false ]]; then' in script
    ok = (
        bool(re.fullmatch(plan_pattern.group(1), plan_id))
        and has_files in {"true", "false"}
        and (has_files == "false" or bool(re.fullmatch(pkg_pattern.group(1), package_id)))
    )
    assert ok is passes


def test_publish_artifact_downloads_survive_failed_job_reruns():
    jobs = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]

    def upstream_jobs(job_name: str) -> set[str]:
        seen: set[str] = set()
        stack = list(jobs[job_name].get("needs", []))
        while stack:
            need = stack.pop()
            if need not in seen:
                seen.add(need)
                stack.extend(jobs[need].get("needs", []))
        return seen

    uploads_by_job = {
        name: [step for step in job.get("steps", []) if step.get("uses", "").startswith("actions/upload-artifact@")]
        for name, job in jobs.items()
    }
    for job_name, steps in uploads_by_job.items():
        for step in steps:
            artifact_name = str(step["with"]["name"])
            if "github.run_attempt" in artifact_name:
                assert not step["with"].get("overwrite"), (
                    f"{job_name} attempt-suffixed artifact {artifact_name!r} must stay immutable"
                )

    for job_name, job in jobs.items():
        ancestors = upstream_jobs(job_name)
        for step in job.get("steps", []):
            if not step.get("uses", "").startswith("actions/download-artifact@"):
                continue
            with_args = step["with"]
            for key in ("name", "pattern", "artifact-ids"):
                assert "github.run_attempt" not in str(with_args.get(key, "")), (
                    f"{job_name} downloads {key}={with_args.get(key)!r} with github.run_attempt"
                )
            if "run-id" in with_args:
                continue
            if "artifact-ids" in with_args:
                match = re.fullmatch(r"\$\{\{\s*needs\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)\s*\}\}",
                                     with_args["artifact-ids"])
                assert match is not None, f"{job_name} must bind artifact-ids from a producer output"
                producer, output_name = match.groups()
                assert producer in job.get("needs", []), f"{job_name} must need producer {producer}"
                output_expr = jobs[producer].get("outputs", {}).get(output_name, "")
                step_match = re.fullmatch(r"\$\{\{\s*steps\.([A-Za-z0-9_-]+)\.outputs\.artifact-id\s*\}\}", output_expr)
                assert step_match is not None, f"{producer}.outputs.{output_name} must export upload artifact-id"
                upload_id = step_match.group(1)
                assert any(up.get("id") == upload_id for up in uploads_by_job[producer])
            elif "name" in with_args:
                target = with_args["name"]
                producers = [up for anc in ancestors for up in uploads_by_job[anc] if up["with"]["name"] == target]
                assert producers, f"{job_name} downloads unknown artifact {target!r}"
                assert all(up["with"].get("overwrite") is True for up in producers)
            else:
                pattern = with_args["pattern"]
                assert pattern.endswith("*"), f"{job_name} unexpected download pattern {pattern!r}"
                prefix = pattern[:-1]
                producers = [up for anc in ancestors for up in uploads_by_job[anc]
                             if str(up["with"]["name"]).startswith(prefix)]
                assert producers, f"{job_name} pattern {pattern!r} matches no upstream uploads"
                assert all("github.run_attempt" not in str(up["with"]["name"]) and up["with"].get("overwrite") is True
                           for up in producers)


def test_publish_preserves_gates_and_deduplicates_upload():
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    publish_job = wf["jobs"]["publish"]
    assert "release-evidence" in publish_job["needs"]
    assert publish_job["if"] == "github.event_name == 'release'"
    assert publish_job["permissions"] == {"contents": "read", "id-token": "write"}
    assert wf["concurrency"]["group"] == "pypi-${{ github.event.release.tag_name || github.run_id }}"
    assert wf["concurrency"]["cancel-in-progress"] is False
    assert {
        name for name, job in wf["jobs"].items()
        if job.get("permissions", wf["permissions"]).get("id-token") == "write"
    } == {"publish"}
    assert all(not step.get("uses", "").startswith("actions/checkout@") for step in publish_job["steps"])
    guard, plan_download, download, publish = publish_job["steps"]
    assert "uses" not in guard and not guard.get("if") and not guard.get("continue-on-error")
    assert not re.search(r"\b(?:git|python\w*|bash|source)\b|\btools/", guard["run"])
    assert all("run" not in step for step in (plan_download, download, publish))
    assert re.fullmatch(r"actions/download-artifact@[0-9a-f]{40}", plan_download["uses"])
    assert re.fullmatch(r"actions/download-artifact@[0-9a-f]{40}", download["uses"])
    assert re.fullmatch(r"pypa/gh-action-pypi-publish@[0-9a-f]{40}", publish["uses"])
    assert "prepare-upload" in publish_job["needs"]
    prepare = wf["jobs"]["prepare-upload"]
    assert prepare["permissions"] == {"contents": "read", "actions": "read", "pull-requests": "read"}
    assert {"candidate-ci", "release-evidence"} <= set(prepare["needs"])
    assert download["if"] == publish["if"] == "needs.prepare-upload.outputs.has-files == 'true'"
    assert download["with"] == {"artifact-ids": "${{ needs.prepare-upload.outputs.artifact-id }}",
                                "path": publish["with"]["packages-dir"]}
    upload = next(step for step in prepare["steps"] if step.get("id") == "upload")
    assert re.fullmatch(r"actions/upload-artifact@[0-9a-f]{40}", upload["uses"])
    assert prepare["outputs"]["artifact-id"] == f"${{{{ steps.{upload['id']}.outputs.artifact-id }}}}"
    assert upload["with"]["if-no-files-found"] == "error"
    plan = next(step for step in prepare["steps"] if "--plan-pypi-upload" in step.get("run", ""))
    assert prepare["outputs"]["has-files"] == f"${{{{ steps.{plan['id']}.outputs.has-files }}}}"
    assert upload["if"] == f"steps.{plan['id']}.outputs.has-files == 'true'"
    assert upload["with"]["path"] == download["with"]["path"]
    assert (plan["run"].index("--verify-publish-bundle") < plan["run"].index("--plan-pypi-upload evidence/packages")
            < plan["run"].index("--verify-release-binding") < plan["run"].index('>> "$GITHUB_OUTPUT"'))
    assert plan["env"]["RELEASE_ID"] == "${{ github.event.release.id }}"


@pytest.mark.parametrize(("change", "message"), [
    ("tampered", "checksum mismatch"),
    ("wrong-commit", "commit"),
    ("wrong-version", "version"),
    ("extra-package", "package inventory"),
    ("missing-package", "package inventory"),
    ("missing-reports", "missing report"),
    ("unstamped-report", "unbound"),
    ("expired-report", "stale"),
    ("manifest-hash", "differs from evidence.json"),
    ("different-g2", "differ from the verified receipt"),
    ("none", None),
])
def test_publish_verifies_g5_packages(tmp_path, monkeypatch, change, message):
    commit = "a" * 40
    wheel = "peerhub-0.30.5-py3-none-any.whl"
    bundle, dist = tmp_path / "evidence", tmp_path / "dist"
    dist.mkdir()
    (dist / wheel).write_bytes(b"approved package")
    package_hash = hashlib.sha256(b"approved package").hexdigest()
    manifest = {"commit": commit, "version": "0.30.5", "release_ready": True,
                "packages": [{"file": wheel, "sha256": package_hash}]}
    g2 = {f"{name}.xml" for name in release_ci.REPORT_NAMES}
    g4 = {"g4.xml", *(f"g4-matrix-{os}-py{version}.xml" for os, version in release_ci.CELLS)}
    reports = [tmp_path / name for name in sorted(g2 | g4)]
    for path in reports:
        gate = "G2" if path.name in g2 else "G4"
        path.write_bytes(b'<testsuite><testcase name="test_ok"/></testsuite>')
        if change == "unstamped-report" and path.name == "g4.xml":
            continue
        now = datetime.now(timezone.utc)
        if change == "expired-report" and path.name == "g4.xml":
            now -= timedelta(days=365)
        ev.stamp_junit(path, commit=commit, gate=gate, dist_dir=dist if gate == "G4" else None, at=now)
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in reports}
    receipt = json.loads(_make_receipt(base="b" * 40, head=commit, integration_base="b" * 40, diff_digest="d" * 64))
    receipt["candidate"]["reports"] = {name: hashes[name] for name in g2}
    receipt_path = tmp_path / "verified-receipt.json"
    receipt_path.write_bytes(release_receipt.canonical_json(receipt))
    if change in ("different-g2", "manifest-hash"):
        name = sorted(g2)[0] if change == "different-g2" else "g4.xml"
        path = tmp_path / name
        path.write_bytes(path.read_bytes() + b"\n")
        if change != "manifest-hash":
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest["deterministic_suite"] = {"junit_sha256": hashes}
    if change == "wrong-commit":
        manifest["commit"] = "b" * 40
    elif change == "wrong-version":
        manifest["version"] = "0.30.4"
    ev.write_bundle(bundle, manifest, [] if change == "missing-reports" else reports, dist)
    if change in ("extra-package", "missing-package"):
        # Keep the checksum inventory consistent with the incorrect package directory.
        sums = bundle / "SHA256SUMS"
        if change == "extra-package":
            (bundle / "packages" / "extra.whl").write_bytes(b"approved package")
            sums.write_bytes(sums.read_bytes() + f"{package_hash}  packages/extra.whl\n".encode())
        else:
            (bundle / "packages" / wheel).unlink()
            sums.write_bytes(b"".join(line for line in sums.read_bytes().splitlines(keepends=True)
                                      if b"packages/" not in line))
    if change == "tampered":
        (bundle / "packages" / wheel).write_bytes(b"tampered")
    monkeypatch.setattr(ev, "source_version", lambda: "0.30.5")
    errors = ev.verify_publish_bundle(bundle, commit=commit, verified_receipt=receipt_path)
    if message is None:
        assert errors == []
    else:
        assert any(message in error for error in errors)


def test_publish_receipt_verification_and_upload_deduplication(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "peerhub").mkdir()
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.4"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.4")
    base = _git(repo, "rev-parse", "HEAD")

    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.5")
    head = _git(repo, "rev-parse", "HEAD")

    prep_entry = {"head": head, "version": "0.30.5", "classification": {"labels": []}}
    prep_raw = json.dumps({head: prep_entry})
    good_raw = _make_receipt(base=base, head=head, integration_base=base, diff_digest=_fixture_diff_digest(repo, base, head))
    good_obj = json.loads(good_raw)
    good_obj["preparation"] = {"name": "PEERHUB_RELEASE_PREPARED", "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()}
    good_raw = release_receipt.canonical_json(good_obj)
    verified = release_ci.verify_release_receipt(
        good_raw, root=repo, head=head, base_sha=base, expected_labels=[],
        expected_integration_base=base, expected_candidate=good_obj["candidate"], prepared_raw=prep_raw,
    )
    assert verified["head"] == head

    # Altered head, base, labels, diff_digest, classification_digest are all rejected.
    for field, bad_val in [
        ("head", "f" * 40),
        ("integration_base", "e" * 40),
        ("classification_digest", "0" * 64),
    ]:
        bad_obj = {**good_obj, field: bad_val}
        with pytest.raises(ValueError):
            release_ci.verify_release_receipt(
                json.dumps(bad_obj).encode("utf-8"),
                root=repo, head=head, base_sha=base, expected_labels=[],
                expected_integration_base=base, expected_candidate=good_obj["candidate"], prepared_raw=prep_raw,
            )

    bad_labels = {**good_obj, "classification": {**good_obj["classification"], "labels": ["extra"]}}
    with pytest.raises(ValueError):
        release_ci.verify_release_receipt(
            json.dumps(bad_labels).encode("utf-8"), root=repo, head=head, base_sha=base, expected_labels=[],
            prepared_raw=prep_raw,
        )

    # 3. PyPI deduplication: matching, partial, conflicting
    dist = tmp_path / "dist"
    dist.mkdir()
    whl = dist / "peerhub-0.30.5-py3-none-any.whl"
    sdist = dist / "peerhub-0.30.5.tar.gz"
    whl.write_bytes(b"wheel-content")
    sdist.write_bytes(b"sdist-content")
    whl_sha = hashlib.sha256(b"wheel-content").hexdigest()
    sdist_sha = hashlib.sha256(b"sdist-content").hexdigest()

    # Not on PyPI -> both uploaded
    assert release_ci.plan_pypi_upload(dist, version="0.30.5", pypi_files=[]) == [whl, sdist]
    # Matching -> nothing uploaded (idempotent replay)
    matching = [
        {"filename": whl.name, "digests": {"sha256": whl_sha}},
        {"filename": sdist.name, "digests": {"sha256": sdist_sha}},
    ]
    assert release_ci.plan_pypi_upload(dist, version="0.30.5", pypi_files=matching) == []
    # Partial -> only missing file uploaded
    partial = [{"filename": whl.name, "digests": {"sha256": whl_sha}}]
    assert release_ci.plan_pypi_upload(dist, version="0.30.5", pypi_files=partial) == [sdist]
    # Conflicting digest -> blocks upload
    conflicting = [{"filename": whl.name, "digests": {"sha256": "0" * 64}}]
    with pytest.raises(ValueError, match="conflict|digest|mismatch"):
        release_ci.plan_pypi_upload(dist, version="0.30.5", pypi_files=conflicting)


def test_dry_run_verifies_staged_draft(tmp_path: Path, monkeypatch):
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    triggers = wf.get("on", wf.get(True))
    dispatch_inputs = triggers["workflow_dispatch"]["inputs"]
    assert "release_id" in dispatch_inputs

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "peerhub").mkdir()
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.4"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.4")
    base = _git(repo, "rev-parse", "HEAD")

    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.5")
    head = _git(repo, "rev-parse", "HEAD")

    prep_entry = {"head": head, "version": "0.30.5", "classification": {"labels": []}}
    prep_raw = json.dumps({head: prep_entry})
    receipt_obj = json.loads(_make_receipt(
        base=base, head=head, integration_base=base, diff_digest=_fixture_diff_digest(repo, base, head),
    ))
    receipt_obj["preparation"] = {"name": "PEERHUB_RELEASE_PREPARED", "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()}
    receipt_bytes = release_receipt.canonical_json(receipt_obj)

    release_obj = {
        "id": 777,
        "draft": True,
        "tag_name": "v0.30.5",
        "target_commitish": head,
        "assets": [
            {"id": 4, "name": "release-receipt.json"},
        ],
    }
    assets = {release_ci.RECEIPT_ASSET_NAME: receipt_bytes}
    archive = _draft_tar(release_obj, assets)
    snapshot = release_ci.decode_draft_snapshot(
        archive, expected_sha256=hashlib.sha256(archive).hexdigest(), release_id=777, expected_tag="v0.30.5",
        **DRAFT_BINDING,
    )
    _deny_draft_api(monkeypatch)

    out_dir = tmp_path / "draft-assets"
    verified = release_ci.verify_staged_draft(
        repo="greatgc-flow/peerhub",
        release_id=777,
        head=head,
        root=repo,
        out_dir=out_dir,
        base_sha=base,
        prepared_raw=prep_raw,
        draft_snapshot=snapshot,
    )
    assert verified["head"] == head

    # Wrong target_commitish -> rejected
    bad_release = {**release_obj, "target_commitish": "f" * 40}
    archive = _draft_tar(bad_release, assets)
    bad_snapshot = release_ci.decode_draft_snapshot(
        archive, expected_sha256=hashlib.sha256(archive).hexdigest(), release_id=777, expected_tag="v0.30.5",
        **DRAFT_BINDING,
    )
    with pytest.raises(ValueError, match="target_commitish|SHA"):
        release_ci.verify_staged_draft(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo, out_dir=out_dir, base_sha=base,
            prepared_raw=prep_raw, draft_snapshot=bad_snapshot,
        )


def test_hosted_and_local_receipt_digests_agree(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "peerhub").mkdir()
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.4"\n', encoding="utf-8")
    (repo / "peerhub/old_name.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "peerhub/script.py").write_text("print('hi')\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.4")
    base = _git(repo, "rev-parse", "HEAD")

    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    _git(repo, "mv", "peerhub/old_name.py", "peerhub/new_name.py")
    _git(repo, "update-index", "--chmod=+x", "peerhub/script.py")
    _git(repo, "add", "peerhub/_version.py")
    _git(repo, "commit", "-m", "v0.30.5 with rename and mode change")
    head = _git(repo, "rev-parse", "HEAD")

    unsorted_labels = ["risk:full", "guide-impact", "risk:full", "alpha"]
    local_diff = release_classify.read_diff(repo, base, head)
    local_diff_digest = release_receipt.diff_digest(local_diff)
    local_inputs = release_receipt.classification_inputs(base, head, local_diff_digest, unsorted_labels)
    local_class_digest = release_receipt.classification_digest(local_inputs)

    prep_entry = {"head": head, "version": "0.30.5", "classification": {"labels": unsorted_labels}}
    prep_raw = json.dumps({head: prep_entry})
    cand_ref: release_receipt.CandidateRef = {
        "head": head,
        "run_id": 42,
        "attempt": 1,
        "path": "post_merge",
        "reports": {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64},
    }
    receipt_obj: release_receipt.ReleaseReceipt = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": base,
        "tier": 3,
        "classification": local_inputs,
        "classification_digest": local_class_digest,
        "preparation": {"name": release_receipt.PREPARED_NAME,
                        "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()},
        "candidate": cand_ref,
    }
    raw = release_receipt.encode_receipt(receipt_obj)
    verified = release_ci.verify_release_receipt(
        raw,
        root=repo,
        head=head,
        base_sha=base,
        expected_labels=unsorted_labels,
        expected_integration_base=base,
        expected_candidate=cand_ref,
        prepared_raw=prep_raw,
    )
    assert verified == receipt_obj

    # Non-canonical JSON must be rejected by the hosted verifier just as decode_receipt rejects it.
    non_canonical = json.dumps(receipt_obj, indent=2).encode("utf-8")
    with pytest.raises(ValueError, match="canonical"):
        release_ci.verify_release_receipt(
            non_canonical,
            root=repo,
            head=head,
            base_sha=base,
            expected_labels=unsorted_labels,
            expected_integration_base=base,
            expected_candidate=cand_ref,
            prepared_raw=prep_raw,
        )


def test_publish_reads_prepared_record_from_env(tmp_path: Path, monkeypatch):
    import sys

    wf_text = (REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    assert "actions/variables/PEERHUB_RELEASE_PREPARED" not in wf_text
    wf = yaml.safe_load(wf_text)
    staged_steps = wf["jobs"]["staged-verification"]["steps"]
    verify_step = next(s for s in staged_steps if "--verify-draft-id" in s.get("run", ""))
    assert verify_step["env"]["PEERHUB_RELEASE_PREPARED"] == "${{ vars.PEERHUB_RELEASE_PREPARED }}"

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "peerhub").mkdir()
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.4"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.4")
    base = _git(repo, "rev-parse", "HEAD")

    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.5")
    head = _git(repo, "rev-parse", "HEAD")

    diff_digest = _fixture_diff_digest(repo, base, head)
    classification = {"base": base, "head": head, "diff_digest": diff_digest, "labels": []}
    prepared_entry = {"head": head, "version": "0.30.5", "tier": 3, "base": base, "classification": classification}
    prep_sha = hashlib.sha256(release_receipt.canonical_json(prepared_entry)).hexdigest()
    receipt_obj: release_receipt.ReleaseReceipt = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": base,
        "tier": 3,
        "classification": classification,
        "classification_digest": release_receipt.classification_digest(classification),
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": prep_sha},
        "candidate": {
            "head": head,
            "run_id": 42,
            "attempt": 1,
            "path": "post_merge",
            "reports": {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64},
        },
    }
    receipt_bytes = release_receipt.encode_receipt(receipt_obj)

    release_obj = {
        "id": 777,
        "draft": True,
        "tag_name": "v0.30.5",
        "target_commitish": head,
        "assets": [
            {"id": 4, "name": "release-receipt.json"},
        ],
    }
    archive = _draft_tar(release_obj, {release_ci.RECEIPT_ASSET_NAME: receipt_bytes})
    snapshot_path = tmp_path / "draft-release.tar"
    snapshot_path.write_bytes(archive)
    _deny_draft_api(monkeypatch)
    monkeypatch.setattr(release_ci, "classification_base_for_tag", lambda root, repo_slug, **kw: ("v0.30.4", base))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_RUN_ID", DRAFT_BINDING["run_id"])
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", DRAFT_BINDING["run_attempt"])
    monkeypatch.setenv("DRAFT_SNAPSHOT_UPDATED_AT", DRAFT_BINDING["updated_at"])
    monkeypatch.chdir(repo)

    out_dir = tmp_path / "draft-assets"
    monkeypatch.setattr(
        sys, "argv",
        ["release_ci", "--verify-draft-id", "777", "--repo", "greatgc-flow/peerhub",
         "--commit", head, "--draft-out", str(out_dir), "--version", "0.30.5",
         "--draft-snapshot", str(snapshot_path), "--draft-snapshot-sha256", hashlib.sha256(archive).hexdigest()],
    )

    # Matching PEERHUB_RELEASE_PREPARED entry in env -> passes.
    monkeypatch.setenv("PEERHUB_RELEASE_PREPARED", json.dumps({head: prepared_entry}))
    release_ci.main()

    # Missing env var -> holds.
    monkeypatch.delenv("PEERHUB_RELEASE_PREPARED", raising=False)
    with pytest.raises(SystemExit) as exc:
        release_ci.main()
    assert exc.value.code == 1

    # Missing head entry -> holds.
    monkeypatch.setenv("PEERHUB_RELEASE_PREPARED", json.dumps({"f" * 40: prepared_entry}))
    with pytest.raises(SystemExit) as exc:
        release_ci.main()
    assert exc.value.code == 1

    # Mismatched entry -> holds.
    monkeypatch.setenv("PEERHUB_RELEASE_PREPARED", json.dumps({head: {**prepared_entry, "tier": 1}}))
    with pytest.raises(SystemExit) as exc:
        release_ci.main()
    assert exc.value.code == 1


def test_publish_selects_candidate_with_candidate_plan_and_version():
    """The hosted selector reads the shard plan and version from the verified candidate tree, so a frozen-branch
    candidate with shard jobs is selectable and unsharded job lists are never assumed."""
    jobs = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
    for job, option in (("candidate-ci", "--candidate-out"), ("staged-verification", "--verify-draft-id")):
        lines = next(step["run"].splitlines() for step in jobs[job]["steps"] if option in step.get("run", ""))
        read_version = (
            "candidate_version=\"$(python -c 'import sys; from pathlib import Path; "
            "from tools.release_evidence import source_version; print(source_version(Path(sys.argv[1])))' "
            '"$GITHUB_WORKSPACE")"'
        )
        select = next(line for line in lines if option in line)
        assert lines.index('PYTHONPATH="$RUNNER_TEMP/verifier"') < lines.index('cd "$RUNNER_TEMP/verifier"')
        assert lines.index('cd "$RUNNER_TEMP/verifier"') < lines.index(read_version) < lines.index(select)
        assert '--version "$candidate_version"' in select
        if job == "candidate-ci":
            assert '--candidate-root "$GITHUB_WORKSPACE"' in select
    verify = next(step["run"] for step in jobs["candidate-ci"]["steps"] if "--verify-ci-reports" in step.get("run", ""))
    assert '--candidate-root "$GITHUB_WORKSPACE"' in verify


def _seed_release_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "ci").mkdir()
    manifest = {
        "schema_version": 1,
        "protected": ["ci/**", "tools/release_*", "peerhub/_version.py" if False else "ci/release-protected-paths.json"],
        "payload": ["peerhub/**", "tests/**"],
    }
    (repo / "ci/release-protected-paths.json").write_text(json.dumps(manifest), encoding="utf-8")
    plan = (REPO / release_ci.SHARD_PLAN_REL).read_text(encoding="utf-8")
    # Keep the fixture's plan byte-identical to its Git blob when core.autocrlf is enabled.
    (repo / release_ci.SHARD_PLAN_REL).write_text(plan, encoding="utf-8", newline="\n")
    (repo / "peerhub").mkdir()
    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.4"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v0.30.4")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v0.30.4")

    (repo / "peerhub/_version.py").write_text('__version__ = "0.30.5"\n', encoding="utf-8")
    _git(repo, "add", "peerhub/_version.py")
    _git(repo, "commit", "-m", "v0.30.5")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", head)
    return repo, base, head


def test_release_repo_fixture_binds_plan_from_crlf_checkout(monkeypatch):
    plan = (REPO / release_ci.SHARD_PLAN_REL).read_text(encoding="utf-8")
    with TemporaryDirectory(prefix="peerhub-release-plan-") as directory:
        root = Path(directory)
        checkout = root / "checkout"
        source = checkout / release_ci.SHARD_PLAN_REL
        source.parent.mkdir(parents=True)
        source.write_text(plan, encoding="utf-8", newline="\r\n")
        monkeypatch.setenv("CI", "true")
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
        monkeypatch.setattr(sys.modules[__name__], "REPO", checkout)
        monkeypatch.setattr(sys.modules[__name__], "_git", lambda *args: "a" * 40)

        repo, _, _ = _seed_release_repo(root)
        # Git's text clean filter stores this plan with LF on the Windows runner.
        digest = hashlib.sha256(plan.encode("utf-8")).hexdigest()
        release_ci.resolve_candidate_topology(plan=repo / release_ci.SHARD_PLAN_REL, plan_sha256=digest)


def _write_matrix_reports(ci_dir: Path, *, head: str, run_id: int, attempts: dict[str, int],
                          omit_case: str | None = None) -> dict[str, str]:
    digests: dict[str, str] = {}
    for os_name, py in release_ci.CELLS:
        cell = f"{os_name}-py{py}"
        name = f"g2-rc-matrix-{cell}.xml"
        report = ci_dir / f"junit-g2-rc-matrix-{cell}" / name
        report.parent.mkdir(parents=True, exist_ok=True)
        attempt = attempts[f"candidate-merge ({os_name}, {py})"]
        xml_bytes = (
            f'<testsuite name="pytest"><properties>'
            f'<property name="shard.commit" value="{head}"/>'
            f'<property name="shard.run_id" value="{run_id}"/>'
            f'<property name="shard.attempt" value="{attempt}"/>'
            f'<property name="shard.cell" value="{cell}"/>'
            f'</properties><testcase name="test_ok"/></testsuite>'
        ).encode("utf-8")
        suite = ET.fromstring(xml_bytes)
        add_required_release_cases(suite, omit_param=omit_case if py == "3.15" else None)
        ET.ElementTree(suite).write(report, encoding="utf-8")
        ev.stamp_junit(report, commit=head, gate="G2")
        digests[name] = hashlib.sha256(report.read_bytes()).hexdigest()
    return digests


@pytest.mark.parametrize("route", ["hosted", "reuse", "local"])
def test_candidate_verifiers_require_all_rel005_cases(tmp_path, monkeypatch, route):
    head, base, run_id = "a" * 40, "b" * 40, 42
    attempts = {f"candidate-merge ({os_name}, {py})": 1 for os_name, py in release_ci.CELLS}
    ci_dir = tmp_path / "ci-junit"
    reports = _write_matrix_reports(ci_dir, head=head, run_id=run_id, attempts=attempts, omit_case="xfail")
    monkeypatch.setattr(ev, "catalogs", lambda path: ([], set(), {}))
    with pytest.raises(ValueError if route != "local" else release_flow.FlowError,
                       match=r"missing passing required release cases: .*\[xfail\]"):
        if route == "hosted":
            release_ci.verify_ci_reports(ci_dir, head=head, receipt=_report_receipt(head=head, run_id=run_id, reports=reports),
                                         job_attempts=attempts,
                                         topology=release_ci.resolve_candidate_topology(candidate_root=REPO),
                                         required_cases=ci_platform.REQUIRED_RELEASE_CASES)
        elif route == "reuse":
            monkeypatch.setattr(ci_platform, "_protected_equal", lambda *a: True)
            monkeypatch.setattr(ci_platform, "_find_reusable_candidate",
                                lambda *a, **kw: dict(head=head, run_id=run_id, attempt=1))
            monkeypatch.setattr(ci_platform, "_verify_frozen_candidate", lambda *a, **kw: None)
            monkeypatch.setattr(ci_platform, "_effective_merge_attempts", lambda *a, **kw: {
                f"{os_name}-py{py}": "1" for os_name, py in release_ci.CELLS})
            ci_platform.verify_reuse(repo="owner/repo", commit=head, base=base, run_id=run_id, attempt=1,
                                     junit_dir=ci_dir, root=REPO)
        else:
            flow = release_flow.ReleaseFlow(__version__, REPO, release_flow.run, lambda _: None)
            flow.head = head
            flow.repo = "owner/repo"
            flow.state_path = tmp_path / "state.json"

            def download(*args):
                for src, dest in zip(release_ci.matrix_junit_paths(ci_dir),
                                     release_ci.matrix_junit_paths(Path(args[-1])), strict=True):
                    dest.parent.mkdir()
                    dest.write_bytes(src.read_bytes())
                return subprocess.CompletedProcess(args, 0, b"")

            monkeypatch.setattr(flow, "gh", download)
            flow.verify_ci_reports(run_id, attempts=attempts)


@pytest.mark.parametrize(("cell", "filename"), [
    ("windows-latest-py3.14", "shard-9.xml"),
    ("windows-latest-py3.15", "monitor-timing.xml"),
])
def test_hosted_candidate_rejects_shard_attempts_outside_plan(cell, filename):
    head, run_id = "a" * 40, 42
    topology = release_ci.resolve_candidate_topology(candidate_root=REPO)
    reports = {f"g2-rc-matrix-{name}.xml": "b" * 64 for name in topology.merge_cells}
    with pytest.raises(release_ci.CandidateVerificationError, match="Invalid selected candidate shard attempts"):
        release_ci.verify_ci_reports(
            REPO, head=head, receipt=_report_receipt(head=head, run_id=run_id, reports=reports),
            job_attempts=dict.fromkeys(topology.merge_cells.values(), 2),
            topology=topology, required_cases=REPO / release_ci.REQUIRED_CASES_REL,
            shard_attempts={cell: {filename: ["1"]}},
        )


@pytest.mark.parametrize("defect", ["unmapped", "wrong-sha", "wrong-attempt", "wrong-cell"])
def test_hosted_candidate_requires_provenance_in_every_cell_and_suite(tmp_path, defect):
    head, tested, run_id = "a" * 40, "b" * 40, 42
    plan = json.loads((REPO / release_ci.SHARD_PLAN_REL).read_text(encoding="utf-8"))
    attempts = {cell["merge"]: attempt for attempt, cell in enumerate(plan["cells"], start=1)}
    reports = _write_matrix_reports(tmp_path, head=tested, run_id=run_id, attempts=attempts)
    source = {
        "tested": tested, "push_run_id": 99, "push_attempt": 1,
        "artifacts": {name: number for number, name in enumerate(reports, start=1)},
        "artifact_digests": dict.fromkeys(reports, "2" * 64),
    }
    receipt = _report_receipt(head=head, run_id=run_id, reports=reports, source=source)
    plan_path = tmp_path / release_ci.SHARD_PLAN_REL
    plan_path.parent.mkdir()

    def verify():
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        release_ci.verify_ci_reports(tmp_path, head=head, receipt=receipt, job_attempts=attempts,
                                     topology=release_ci.resolve_candidate_topology(candidate_root=tmp_path),
                                     required_cases=ci_platform.REQUIRED_RELEASE_CASES)

    verify()
    if defect == "unmapped":
        plan["cells"].pop()
        error = "candidate_topology_mismatch"
    else:
        path = release_ci.matrix_junit_paths(tmp_path)[-1]
        suite = ET.parse(path).getroot()
        report = ET.Element("testsuites")
        report.append(suite)
        second = ET.SubElement(report, "testsuite")
        properties = ET.fromstring(ET.tostring(suite.find("properties")))
        second.append(properties)
        field, wrong = {"wrong-sha": ("commit", head), "wrong-attempt": ("attempt", "1"),
                        "wrong-cell": ("cell", "other-py3.15")}[defect]
        properties.find(f"property[@name='shard.{field}']").set("value", wrong)
        ET.ElementTree(report).write(path, encoding="utf-8")
        reports[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        error = rf"shard\.{field}"
    with pytest.raises(ValueError, match=error):
        verify()


@pytest.mark.parametrize(("field", "wrong"), [
    ("commit", "a" * 40), ("attempt", "2"), ("cell", "windows-latest-py3.15"),
])
def test_local_candidate_binds_every_suite_to_the_effective_merge(monkeypatch, field, wrong):
    head, tested, run_id = "a" * 40, "b" * 40, 42
    flow = release_flow.ReleaseFlow(__version__, REPO, release_flow.run, lambda _: None)
    flow.head = head
    flow.repo = "owner/repo"
    path = release_ci.matrix_junit_paths(REPO)[0]
    cell = "windows-latest-py3.14"
    lane = "candidate-merge (windows-latest, 3.14)"
    suite = ET.fromstring(f"""<testsuite><properties>
        <property name="shard.commit" value="{tested}" />
        <property name="shard.run_id" value="{run_id}" />
        <property name="shard.attempt" value="1" />
        <property name="shard.cell" value="{cell}" />
        </properties></testsuite>""")
    second = ET.fromstring(ET.tostring(suite))
    ET.SubElement(second.find("properties"), "property", {"name": "other", "value": "different"})
    add_required_release_cases(suite)
    report = ET.Element("testsuites")
    report.extend([suite, second])
    is_file = Path.is_file
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "is_file", lambda self: self == path or is_file(self))
    monkeypatch.setattr(Path, "read_bytes", lambda self: ET.tostring(report) if self == path else read_bytes(self))

    topology = release_ci.CandidateTopology({}, {cell: lane})
    flow.check_report_provenance([path], run_id, {lane: 1}, tested=tested, topology=topology)
    with pytest.raises(release_flow.FlowError, match="missing effective candidate merge"):
        flow.check_report_provenance([path], run_id, {}, tested=tested, topology=topology)
    second.find(f"properties/property[@name='shard.{field}']").set("value", wrong)
    with pytest.raises(release_flow.FlowError, match=rf"shard\.{field}"):
        flow.check_report_provenance([path], run_id, {lane: 1}, tested=tested, topology=topology)


@pytest.mark.parametrize("omit_case", [None, "xfail"])
def test_hosted_rel005_uses_the_candidate_manifest(tmp_path, monkeypatch, capsys, omit_case):
    workflow = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    verify = next(step["run"] for step in workflow["jobs"]["candidate-ci"]["steps"]
                  if "--verify-ci-reports" in step.get("run", ""))
    assert '--required-cases "$GITHUB_WORKSPACE/ci/release-required-cases.txt"' in verify
    head, run_id = "a" * 40, 42
    attempts = {f"candidate-merge ({os_name}, {py})": 1 for os_name, py in release_ci.CELLS}
    ci_dir = tmp_path / "ci-junit"
    digests = _write_matrix_reports(ci_dir, head=head, run_id=run_id, attempts=attempts, omit_case=omit_case)
    state = tmp_path / "state.json"
    state.write_text(json.dumps(dict(receipt=_report_receipt(head=head, run_id=run_id, reports=digests),
                                     job_attempts=attempts)), encoding="utf-8")
    candidate_manifest = tmp_path / "candidate-cases.txt"
    candidate_manifest.write_bytes(ci_platform.REQUIRED_RELEASE_CASES.read_bytes())
    verifier_manifest = tmp_path / "verifier-cases.txt"
    verifier_manifest.write_bytes(candidate_manifest.read_bytes() + b"tests/new.py::test_later_case\n")
    verify_required_cases = ci_platform.verify_required_cases
    monkeypatch.setattr(ci_platform, "verify_required_cases",
                        lambda root, manifest=verifier_manifest: verify_required_cases(root, manifest))
    protected = {
        release_ci.SHARD_PLAN_REL: (REPO / release_ci.SHARD_PLAN_REL).read_bytes(),
        release_ci.REQUIRED_CASES_REL: candidate_manifest.read_bytes(),
    }
    monkeypatch.setattr(release_ci, "_protected_candidate_digest",
                        lambda root, sha, path: hashlib.sha256(protected[path]).hexdigest())
    monkeypatch.setattr("sys.argv", ["release_ci", "--verify-ci-reports", str(ci_dir), "--commit", head,
                                    "--candidate-state", str(state), "--shard-plan", str(REPO / release_ci.SHARD_PLAN_REL),
                                    "--required-cases", str(candidate_manifest)])
    if omit_case is None:
        release_ci.main()
    else:
        with pytest.raises(SystemExit, match="^1$"):
            release_ci.main()
        assert "[xfail]" in capsys.readouterr().err


def test_publish_rejects_receipt_for_superseded_attempt(tmp_path: Path, monkeypatch):
    repo, base, head = _seed_release_repo(tmp_path)
    plan_path = repo / "ci/release-shard-plan.json"
    attempts = {
        "candidate-merge (windows-latest, 3.14)": 1,
        "candidate-merge (windows-latest, 3.15)": 1,
    }
    ci_dir = tmp_path / "ci-junit"
    reports = _write_matrix_reports(ci_dir, head=head, run_id=42, attempts=attempts)

    prep_entry = {
        "head": head,
        "version": "0.30.5",
        "classification": {"base": base, "head": head, "diff_digest": _fixture_diff_digest(repo, base, head), "labels": []},
    }
    prep_raw = json.dumps({head: prep_entry})
    receipt_obj: release_receipt.ReleaseReceipt = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": base,
        "tier": 3,
        "classification": prep_entry["classification"],
        "classification_digest": release_receipt.classification_digest(prep_entry["classification"]),
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()},
        "candidate": {"head": head, "run_id": 42, "attempt": 1, "path": "post_merge", "reports": reports},
    }
    receipt_bytes = release_receipt.encode_receipt(receipt_obj)
    assets = {release_ci.RECEIPT_ASSET_NAME: receipt_bytes}
    release_obj = {
        "id": 777,
        "draft": True,
        "tag_name": "v0.30.5",
        "target_commitish": head,
        "assets": [{"id": i, "name": name} for i, name in enumerate(assets, 1)],
    }
    archive = _draft_tar(release_obj, assets)
    snapshot = release_ci.decode_draft_snapshot(
        archive, expected_sha256=hashlib.sha256(archive).hexdigest(), release_id=777, expected_tag="v0.30.5",
        **DRAFT_BINDING,
    )
    _deny_draft_api(monkeypatch)
    monkeypatch.setattr(release_ci, "fetch_releases", lambda r: [{"tag_name": "v0.30.4", "draft": False, "published_at": "2026-12-01T00:00:00Z"}])

    req = release_ci.required_jobs(plan_path)
    run_obj = {
        "id": 42, "run_attempt": 1, "status": "completed", "conclusion": "success",
        "head_sha": head, "event": "push", "head_branch": "main",
        "path": ".github/workflows/ci.yml",
        "head_repository": {"full_name": "greatgc-flow/peerhub"},
        "repository": {"full_name": "greatgc-flow/peerhub"},
    }
    jobs_by_attempt = {
        1: [{"name": name, "run_id": 42, "head_sha": head, "status": "completed", "conclusion": "success"} for name in sorted(req)],
    }
    monkeypatch.setattr(release_ci, "fetch_workflow_run", lambda r, rid: run_obj)
    monkeypatch.setattr(release_ci, "github_rows", lambda ep, key: jobs_by_attempt[int(ep.split("/attempts/")[1].split("/")[0])])

    # Attempt 1 is current -> accepted and reports verify.
    selected = release_ci.select_receipt_candidate(
        repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
        plan=plan_path, version="0.30.5", prepared_raw=prep_raw, draft_snapshot=snapshot,
    )
    assert selected["run_id"] == 42
    release_ci.verify_ci_reports(ci_dir, head=head, receipt=selected["receipt"], job_attempts=selected["job_attempts"],
                                 topology=release_ci.resolve_candidate_topology(candidate_root=repo),
                                 required_cases=ci_platform.REQUIRED_RELEASE_CASES)

    # Attempt 1 superseded by run_attempt == 2 -> rejected!
    run_obj["run_attempt"] = 2
    jobs_by_attempt[2] = [{"name": "ci-pass", "run_id": 42, "head_sha": head, "status": "completed", "conclusion": "success"}]
    with pytest.raises(ValueError, match="attempt|superseded"):
        release_ci.select_receipt_candidate(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
            plan=plan_path, version="0.30.5", prepared_raw=prep_raw, draft_snapshot=snapshot,
        )


def test_publish_rejects_receipt_with_forged_base_labels_or_parent(tmp_path: Path, monkeypatch):
    repo, base, head = _seed_release_repo(tmp_path)
    (repo / "peerhub/extra.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "peerhub/extra.py")
    _git(repo, "commit", "-m", "second commit")
    real_head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", real_head)
    real_parent = head

    plan_path = repo / "ci/release-shard-plan.json"
    attempts = {
        "candidate-merge (windows-latest, 3.14)": 1,
        "candidate-merge (windows-latest, 3.15)": 1,
    }
    ci_dir = tmp_path / "ci-junit"
    reports = _write_matrix_reports(ci_dir, head=real_head, run_id=42, attempts=attempts)
    prep_entry = {
        "head": real_head,
        "version": "0.30.5",
        "classification": {"base": base, "head": real_head, "diff_digest": _fixture_diff_digest(repo, base, real_head), "labels": ["risk:full"]},
    }
    prep_raw = json.dumps({real_head: prep_entry})

    def make_receipt_bytes(*, rec_base: str = base, rec_parent: str = real_parent, rec_labels: list[str] | None = None,
                           rec_reports: dict[str, str] | None = None) -> bytes:
        labels = ["risk:full"] if rec_labels is None else rec_labels
        cls = {"base": rec_base, "head": real_head, "diff_digest": _fixture_diff_digest(repo, rec_base, real_head), "labels": sorted(labels)}
        obj: release_receipt.ReleaseReceipt = {
            "schema_version": 1,
            "version": "0.30.5",
            "head": real_head,
            "integration_base": rec_parent,
            "tier": 3,
            "classification": cls,
            "classification_digest": release_receipt.classification_digest(cls),
            "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()},
            "candidate": {"head": real_head, "run_id": 42, "attempt": 1, "path": "post_merge", "reports": rec_reports or reports},
        }
        return release_receipt.encode_receipt(obj)

    current_receipt = make_receipt_bytes()
    release_obj = {
        "id": 777, "draft": True, "tag_name": "v0.30.5", "target_commitish": real_head,
        "assets": [{"id": 4, "name": "release-receipt.json"}],
    }
    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    monkeypatch.setattr(release_ci, "download_release_asset", lambda r, aid: current_receipt)
    monkeypatch.setattr(release_ci, "fetch_releases", lambda r: [{"tag_name": "v0.30.4", "draft": False, "published_at": "2026-12-01T00:00:00Z"}])
    req = release_ci.required_jobs(plan_path)
    run_obj = {
        "id": 42, "run_attempt": 1, "status": "completed", "conclusion": "success",
        "head_sha": real_head, "event": "push", "head_branch": "main",
        "path": ".github/workflows/ci.yml",
        "head_repository": {"full_name": "greatgc-flow/peerhub"},
        "repository": {"full_name": "greatgc-flow/peerhub"},
    }
    monkeypatch.setattr(release_ci, "fetch_workflow_run", lambda r, rid: run_obj)
    monkeypatch.setattr(release_ci, "github_rows", lambda ep, key: [{"name": n, "run_id": 42, "head_sha": real_head, "status": "completed", "conclusion": "success"} for n in sorted(req)])

    # Forged base (uses real_parent instead of v0.30.4) -> rejected!
    current_receipt = make_receipt_bytes(rec_base=real_parent)
    with pytest.raises(ValueError, match="classification|receipt"):
        release_ci.select_receipt_candidate(
            repo="greatgc-flow/peerhub", release_id=777, head=real_head, root=repo,
            plan=plan_path, version="0.30.5", prepared_raw=prep_raw,
        )

    # Forged labels (dropped risk:full) -> rejected!
    current_receipt = make_receipt_bytes(rec_labels=[])
    with pytest.raises(ValueError, match="classification|receipt"):
        release_ci.select_receipt_candidate(
            repo="greatgc-flow/peerhub", release_id=777, head=real_head, root=repo,
            plan=plan_path, version="0.30.5", prepared_raw=prep_raw,
        )

    # Forged integration_base -> rejected!
    current_receipt = make_receipt_bytes(rec_parent=base)
    with pytest.raises(ValueError, match="integration base|receipt"):
        release_ci.select_receipt_candidate(
            repo="greatgc-flow/peerhub", release_id=777, head=real_head, root=repo,
            plan=plan_path, version="0.30.5", prepared_raw=prep_raw,
        )

    # Forged report digest -> rejected by verify_ci_reports!
    current_receipt = make_receipt_bytes(rec_reports={**reports, "g2-rc-matrix-windows-latest-py3.14.xml": "0" * 64})
    selected = release_ci.select_receipt_candidate(
        repo="greatgc-flow/peerhub", release_id=777, head=real_head, root=repo,
        plan=plan_path, version="0.30.5", prepared_raw=prep_raw,
    )
    with pytest.raises(ValueError, match="digest|receipt"):
        release_ci.verify_ci_reports(ci_dir, head=real_head, receipt=selected["receipt"], job_attempts=selected["job_attempts"],
                                     topology=release_ci.resolve_candidate_topology(candidate_root=repo),
                                     required_cases=ci_platform.REQUIRED_RELEASE_CASES)


@pytest.mark.parametrize("pinned_dispatch", [False, True])
def test_hosted_selection_enforces_evidence_path(tmp_path: Path, monkeypatch, pinned_dispatch):
    repo, base, head = _seed_release_repo(tmp_path)
    plan_path = repo / "ci/release-shard-plan.json"
    req = release_ci.required_jobs(plan_path)
    prep_entry = {
        "head": head,
        "version": "0.30.5",
        "classification": {"base": base, "head": head, "diff_digest": _fixture_diff_digest(repo, base, head), "labels": []},
    }
    prep_raw = json.dumps({head: prep_entry})
    reports = {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64}

    def receipt_for(cand_path: str) -> bytes:
        obj: release_receipt.ReleaseReceipt = {
            "schema_version": 1, "version": "0.30.5", "head": head, "integration_base": base, "tier": 3,
            "classification": prep_entry["classification"],
            "classification_digest": release_receipt.classification_digest(prep_entry["classification"]),
            "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()},
            "candidate": {"head": head, "run_id": 42, "attempt": 1, "path": cand_path, "reports": reports},
        }
        return release_receipt.encode_receipt(obj)

    release_obj = {"id": 777, "draft": True, "tag_name": "v0.30.5", "target_commitish": head, "assets": [{"id": 4, "name": "release-receipt.json"}]}
    current_receipt = receipt_for("post_merge")
    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    monkeypatch.setattr(release_ci, "download_release_asset", lambda r, aid: current_receipt)
    monkeypatch.setattr(release_ci, "fetch_releases", lambda r: [{"tag_name": "v0.30.4", "draft": False, "published_at": "2026-12-01T00:00:00Z"}])

    # 1. Main dispatch without matching push record -> rejected!
    dispatch_main = {
        "id": 42, "run_attempt": 1, "status": "completed", "conclusion": "success",
        "head_sha": head, "event": "workflow_dispatch", "head_branch": f"rel/ci-{head}" if pinned_dispatch else "main",
        "path": ".github/workflows/ci.yml",
        "head_repository": {"full_name": "greatgc-flow/peerhub"},
        "repository": {"full_name": "greatgc-flow/peerhub"},
    }
    push_run = {**dispatch_main, "id": 51, "event": "push", "head_branch": "main"}
    monkeypatch.setattr(release_ci, "fetch_workflow_run", lambda r, rid: dispatch_main)
    monkeypatch.setattr(
        release_ci, "github_rows",
        lambda ep, key: [dispatch_main, push_run] if key == "workflow_runs" else [{"name": n, "run_id": 42, "head_sha": head, "status": "completed", "conclusion": "success"} for n in sorted(req)],
    )
    monkeypatch.setattr(release_ci, "fetch_push_record", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="push record"):
        release_ci.select_receipt_candidate(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
            plan=plan_path, version="0.30.5", prepared_raw=prep_raw,
        )

    # Matching push record -> accepted!
    monkeypatch.setattr(
        release_ci, "fetch_push_record",
        lambda *a, **kw: {"repository": "greatgc-flow/peerhub", "ref": "refs/heads/main", "before": base, "after": head, "run_id": 51, "attempt": 1},
    )
    assert release_ci.select_receipt_candidate(
        repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
        plan=plan_path, version="0.30.5", prepared_raw=prep_raw,
    )["run_id"] == 42

    # 2. Frozen-branch dispatch with protected-control change -> rejected by verify_frozen_candidate!
    (repo / "ci/extra.json").write_text("{}\n", encoding="utf-8")
    _git(repo, "add", "ci/extra.json")
    _git(repo, "commit", "--amend", "-m", "v0.30.5 with protected edit")
    bad_frozen_head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", base)
    prep_entry_bad = {
        "head": bad_frozen_head, "version": "0.30.5",
        "classification": {"base": base, "head": bad_frozen_head, "diff_digest": _fixture_diff_digest(repo, base, bad_frozen_head), "labels": []},
    }
    prep_raw_bad = json.dumps({bad_frozen_head: prep_entry_bad})
    current_receipt = release_receipt.encode_receipt({
        "schema_version": 1, "version": "0.30.5", "head": bad_frozen_head, "integration_base": base, "tier": 3,
        "classification": prep_entry_bad["classification"],
        "classification_digest": release_receipt.classification_digest(prep_entry_bad["classification"]),
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry_bad)).hexdigest()},
        "candidate": {"head": bad_frozen_head, "run_id": 42, "attempt": 1, "path": "pre_merge", "reports": reports},
    })
    release_obj["target_commitish"] = bad_frozen_head
    frozen_dispatch = {**dispatch_main, "head_sha": bad_frozen_head, "head_branch": "rel/0.30.5-ff1"}
    monkeypatch.setattr(release_ci, "fetch_workflow_run", lambda r, rid: frozen_dispatch)
    monkeypatch.setattr(
        release_ci, "github_rows",
        lambda ep, key: [{"name": n, "run_id": 42, "head_sha": bad_frozen_head, "status": "completed", "conclusion": "success"} for n in sorted(req)],
    )
    with pytest.raises(ValueError, match="Protected"):
        release_ci.select_receipt_candidate(
            repo="greatgc-flow/peerhub", release_id=777, head=bad_frozen_head, root=repo,
            plan=plan_path, version="0.30.5", prepared_raw=prep_raw_bad,
        )


def test_staged_verification_runs_pinned_verifier_with_floor(tmp_path: Path, monkeypatch):
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    live = wf["jobs"]["staged-verification"]
    checkout = next(st for st in live["steps"] if st.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    verify_step = next(st for st in live["steps"] if "--verify-draft-id" in st.get("run", ""))
    run_text = verify_step["run"]
    assert "git fetch --no-tags origin main" in run_text
    assert "git fetch --tags --force origin" in run_text
    assert "git worktree add --detach" in run_text
    assert "PYTHONPATH=" in run_text
    assert "--verify-classification" in run_text

    # 0.30.5 bootstrap: receipt tier 1 is rejected against Tier 3 floor.
    repo, base, head = _seed_release_repo(tmp_path)

    prep_entry = {
        "head": head, "version": "0.30.5",
        "classification": {"base": base, "head": head, "diff_digest": _fixture_diff_digest(repo, base, head), "labels": []},
    }
    prep_raw = json.dumps({head: prep_entry})
    receipt_bytes = release_receipt.encode_receipt({
        "schema_version": 1, "version": "0.30.5", "head": head, "integration_base": base, "tier": 1,
        "classification": prep_entry["classification"],
        "classification_digest": release_receipt.classification_digest(prep_entry["classification"]),
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()},
        "candidate": {"head": head, "run_id": 42, "attempt": 1, "path": "post_merge", "reports": {"g2.xml": "d" * 64}},
    })
    release_obj = {
        "id": 777, "draft": True, "tag_name": "v0.30.5", "target_commitish": head,
        "assets": [{"id": 4, "name": "release-receipt.json"}],
    }
    asset_data = {4: receipt_bytes}
    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    monkeypatch.setattr(release_ci, "download_release_asset", lambda r, aid: asset_data[aid])
    monkeypatch.setattr(release_ci, "fetch_releases", lambda r: [{"tag_name": "v0.30.4", "draft": False, "published_at": "2026-12-01T00:00:00Z"}])
    with pytest.raises(ValueError, match="Tier 3|tier"):
        release_ci.verify_staged_draft(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
            out_dir=tmp_path / "out", expected_tag="v0.30.5", prepared_raw=prep_raw, verify_floor=True,
        )


def test_manual_dispatch_requires_release_id_and_cuts_evidence_tag_route():
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    triggers = wf.get("on", wf.get(True))
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert "evidence_tag" not in inputs
    assert inputs["release_id"]["required"] is True
    assert inputs["release_tag"]["required"] is True
    assert inputs["release_sha"]["required"] is True
    assert wf["env"]["CANDIDATE_SHA"] == "${{ inputs.release_sha || github.sha }}"
    fetch = wf["jobs"]["draft-release"]["steps"][0]["run"]
    assert '--arg sha "$CANDIDATE_SHA"' in fetch and '.target_commitish == $sha' in fetch
    wf_text = (REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    assert "evidence_tag" not in wf_text
    assert "gh release download" not in wf_text


def test_verify_staged_draft_rejects_duplicate_asset_names(tmp_path: Path, monkeypatch):
    repo, base, head = _seed_release_repo(tmp_path)
    release_obj = {
        "id": 777, "draft": True, "tag_name": "v0.30.5", "target_commitish": head,
        "assets": [
            {"id": 99, "name": release_ci.RECEIPT_ASSET_NAME},
            {"id": 4, "name": "release-receipt.json"},
        ],
    }
    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    with pytest.raises(ValueError, match="duplicate"):
        release_ci.verify_staged_draft(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
            out_dir=tmp_path / "out", base_sha=base, prepared_raw="{}",
        )


def test_hosted_verification_runs_inside_the_verifier_worktree():
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    for job_name in ("candidate-ci", "staged-verification"):
        steps = wf["jobs"][job_name]["steps"]
        for step in steps:
            run_text = step.get("run", "")
            lines = [line.strip() for line in run_text.splitlines() if line.strip()]
            tool_indices = [i for i, line in enumerate(lines) if "python -m tools." in line]
            if not tool_indices:
                continue
            assert 'cd "$RUNNER_TEMP/verifier"' in lines, f"{job_name} step missing cd into verifier worktree"
            cd_idx = lines.index('cd "$RUNNER_TEMP/verifier"')
            assert all(idx > cd_idx for idx in tool_indices), f"{job_name} runs tools before cd into verifier"
            for idx in tool_indices:
                line = lines[idx]
                for rel in (" ci-junit", " ci/", " docs/", " junit"):
                    assert rel not in line, f"{job_name} passes relative candidate path {rel.strip()!r} in: {line}"


@pytest.mark.parametrize(("change", "message"), [
    ("none", ""),
    ("release-id", "release ID"),
    ("tag", "tag"),
    ("sha", "target_commitish"),
    ("draft", "published"),
    ("delete-receipt", "release-receipt.json"),
    ("replace-receipt", "Staged receipt SHA-256"),
    ("replace-receipt-mid-read", "changed during verification"),
    ("update-mid-read", "changed during verification"),
    ("replace-receipt-after-g5", ""),
    ("id-after-g5", ""),
    ("tag-after-g5", ""),
    ("sha-after-g5", ""),
    ("draft-after-g5", ""),
    ("updated-after-g5", ""),
    ("digest-after-g5", ""),
    ("receipt-after-g5", ""),
    ("local-receipt-after-g5", ""),
    ("run-after-g5", ""),
    ("attempt-after-g5", ""),
    ("remote-tag-after-g5", ""),
    ("supersede-ci", "superseded"),
])
def test_upload_authorization_rechecks_release_binding(tmp_path, monkeypatch, capsys, change, message):
    repo, head, base = "owner/repo", "a" * 40, "b" * 40
    raw = _make_receipt(base=base, head=head, integration_base=base, diff_digest="d" * 64)
    assets = {release_ci.RECEIPT_ASSET_NAME: raw}
    ids = {name: i for i, name in enumerate(assets, start=1)}
    release = dict(id=777, tag_name="v0.30.5", draft=False, target_commitish=head,
                   updated_at="2026-12-03T12:00:00Z",
                   assets=[dict(name=name, id=asset_id) for name, asset_id in ids.items()])
    data = {ids[name]: value for name, value in assets.items()}
    run = dict(id=42, path=".github/workflows/ci.yml", head_sha=head, event="push", head_branch="main",
               repository={"full_name": repo}, head_repository={"full_name": repo}, run_attempt=1,
               status="completed", conclusion="success")
    if change == "release-id":
        release["id"] = 778
    elif change == "tag":
        release["tag_name"] = "v0.30.4"
    elif change == "sha":
        release["target_commitish"] = base
    elif change == "draft":
        release["draft"] = True
    elif change == "delete-receipt":
        release["assets"].pop(0)
    elif change == "replace-receipt":
        data[ids[release_ci.RECEIPT_ASSET_NAME]] = b"<testsuite name='replacement'/>"
    elif change == "supersede-ci":
        run["run_attempt"] = 2

    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda *a: release)
    def download(_, asset_id):
        raw_asset = data[asset_id]
        if asset_id == ids[release_ci.RECEIPT_ASSET_NAME]:
            if change == "replace-receipt-mid-read":
                release["assets"][0]["id"] = 20
            elif change == "update-mid-read":
                release["updated_at"] = "2026-12-03T12:01:00Z"
        return raw_asset

    monkeypatch.setattr(release_ci, "download_release_asset", download)
    monkeypatch.setattr(release_ci, "fetch_workflow_run", lambda *a: run)
    verified = tmp_path / "verified-receipt.json"
    binding = tmp_path / "release-binding.json"
    monkeypatch.setattr("sys.argv", ["release_ci", "--verify-receipt-digest", hashlib.sha256(raw).hexdigest(),
                                    "--repo", repo, "--release-id", "777", "--commit", head,
                                    "--version", "0.30.5", "--receipt-out", str(verified),
                                    "--release-binding-out", str(binding)])
    if message:
        with pytest.raises(SystemExit):
            release_ci.main()
        assert message in capsys.readouterr().err and not verified.exists() and not binding.exists()
    else:
        release_ci.main()
        assert verified.read_bytes() == raw
        monkeypatch.setattr("sys.argv", ["release_ci", "--verify-release-binding", str(binding),
                                        "--repo", repo, "--release-id", "777", "--commit", head, "--version", "0.30.5",
                                        "--verified-receipt", str(verified),
                                        "--expected-receipt-sha256", hashlib.sha256(raw).hexdigest()])
        remote_head = base if change == "remote-tag-after-g5" else head

        def remote_ref(root, *args):
            assert args == ("ls-remote", "--exit-code", "origin", "refs/tags/v0.30.5", "refs/tags/v0.30.5^{}")
            return f"{'c' * 40}\trefs/tags/v0.30.5\n{remote_head}\trefs/tags/v0.30.5^{{}}\n"

        monkeypatch.setattr(release_ci, "git_output", remote_ref)
        if change.endswith("-after-g5"):
            if change == "replace-receipt-after-g5":
                release["assets"][0]["id"] = 20
            elif change == "id-after-g5":
                release["id"] = 778
            elif change == "tag-after-g5":
                release["tag_name"] = "v0.30.4"
            elif change == "sha-after-g5":
                release["target_commitish"] = base
            elif change == "draft-after-g5":
                release["draft"] = True
            elif change == "updated-after-g5":
                release["updated_at"] = "2026-12-03T12:02:00Z"
            elif change == "digest-after-g5":
                data[ids[release_ci.RECEIPT_ASSET_NAME]] += b"\n"
            elif change == "receipt-after-g5":
                data[ids[release_ci.RECEIPT_ASSET_NAME]] += b"\n"
            elif change == "local-receipt-after-g5":
                verified.write_bytes(raw + b"\n")
            elif change == "run-after-g5":
                run["id"] = 43
            elif change == "attempt-after-g5":
                run["run_attempt"] = 2
            with pytest.raises(SystemExit, match="^1$"):
                release_ci.main()
            err = capsys.readouterr()
            assert err.err and err.out == ""
        else:
            release_ci.main()


@pytest.mark.parametrize("rerun", ["failed-matrix", "full"])
def test_publish_reruns_replace_g4_artifacts(rerun):
    jobs = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
    matrix_name = "junit-g4-matrix-${{ matrix.os }}-py${{ matrix.python-version }}"
    uploads = {"matrix": {matrix_name}}
    if rerun == "full":
        uploads["build"] = {"junit-g4", "dist"}
    for job, names in uploads.items():
        steps = {step["with"]["name"]: step for step in jobs[job]["steps"]
                 if step.get("uses", "").startswith("actions/upload-artifact@")}
        assert names <= steps.keys()
        for name in names:
            assert steps[name]["with"].get("overwrite") is True
            if name.startswith("junit-"):
                assert steps[name]["if"] == "always()"


def test_jobs_verify_one_receipt_digest(tmp_path: Path, monkeypatch):
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    cand_outputs = wf["jobs"]["candidate-ci"]["outputs"]
    assert cand_outputs["receipt-sha256"] == "${{ steps.candidate-ci.outputs.receipt-sha256 }}"
    staged_step = next(st for st in wf["jobs"]["staged-verification"]["steps"] if "--verify-draft-id" in st.get("run", ""))
    assert staged_step["env"]["EXPECTED_RECEIPT_SHA256"] == "${{ needs.candidate-ci.outputs.receipt-sha256 }}"
    assert '--expected-receipt-sha256 "$EXPECTED_RECEIPT_SHA256"' in staged_step["run"]

    pub_steps = wf["jobs"]["prepare-upload"]["steps"]
    verify_idx = next(i for i, st in enumerate(pub_steps) if "--verify-receipt-digest" in st.get("run", ""))
    dist_idx = next(i for i, st in enumerate(pub_steps) if st.get("with", {}).get("artifact-ids")
                    == "${{ needs.release-evidence.outputs.artifact-id }}")
    assert verify_idx < dist_idx
    assert pub_steps[verify_idx]["env"]["EXPECTED_RECEIPT_SHA256"] == "${{ needs.candidate-ci.outputs.receipt-sha256 }}"
    assert pub_steps[verify_idx]["env"]["RELEASE_TAG"] == "${{ github.event.release.tag_name }}"
    assert 'test "$(git rev-parse \'FETCH_HEAD^{commit}\')" = "$GITHUB_SHA"' in pub_steps[verify_idx]["run"]

    # Mismatched receipt digest in verify_staged_draft or verify_receipt_digest -> rejected.
    repo, base, head = _seed_release_repo(tmp_path)

    prep_entry = {
        "head": head, "version": "0.30.5",
        "classification": {"base": base, "head": head, "diff_digest": _fixture_diff_digest(repo, base, head), "labels": []},
    }
    prep_raw = json.dumps({head: prep_entry})
    receipt_bytes = release_receipt.encode_receipt({
        "schema_version": 1, "version": "0.30.5", "head": head, "integration_base": base, "tier": 3,
        "classification": prep_entry["classification"],
        "classification_digest": release_receipt.classification_digest(prep_entry["classification"]),
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": hashlib.sha256(release_receipt.canonical_json(prep_entry)).hexdigest()},
        "candidate": {"head": head, "run_id": 42, "attempt": 1, "path": "post_merge", "reports": {"g2.xml": "d" * 64}},
    })
    good_digest = hashlib.sha256(receipt_bytes).hexdigest()
    release_obj = {
        "id": 777, "draft": True, "tag_name": "v0.30.5", "target_commitish": head,
        "assets": [{"id": 4, "name": "release-receipt.json"}],
    }
    asset_data = {4: receipt_bytes}
    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    monkeypatch.setattr(release_ci, "download_release_asset", lambda r, aid: asset_data[aid])

    release_ci.verify_staged_draft(
        repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
        out_dir=tmp_path / "out", base_sha=base, prepared_raw=prep_raw, expected_receipt_sha256=good_digest,
    )
    release_obj.update(draft=False, updated_at="2026-12-03T12:00:00Z")
    monkeypatch.setattr(release_ci, "fetch_workflow_run", lambda repo, run_id: {
        "id": run_id, "head_sha": head, "run_attempt": 1, "path": ".github/workflows/ci.yml", "event": "push",
        "head_branch": "main", "status": "completed", "conclusion": "success",
        "repository": {"full_name": repo}, "head_repository": {"full_name": repo},
    })
    verified_path = tmp_path / "verified-receipt.json"
    assert release_ci.verify_receipt_digest(repo="greatgc-flow/peerhub", release_id=777,
                                            head=head, version="0.30.5",
                                            expected_receipt_sha256=good_digest, receipt_out=verified_path) == good_digest
    assert verified_path.read_bytes() == receipt_bytes
    with pytest.raises(ValueError, match="SHA-256|digest"):
        release_ci.verify_staged_draft(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo,
            out_dir=tmp_path / "out2", base_sha=base, prepared_raw=prep_raw, expected_receipt_sha256="0" * 64,
        )
    verified_path.unlink()
    asset_data[4] = b"changed after candidate verification"
    with pytest.raises(ValueError, match="SHA-256|digest"):
        release_ci.verify_receipt_digest(repo="greatgc-flow/peerhub", release_id=777,
                                          head=head, version="0.30.5",
                                          expected_receipt_sha256=good_digest, receipt_out=verified_path)
    assert not verified_path.exists()



def test_local_candidate_verifier_returns_report_digests_on_success(tmp_path, monkeypatch):
    head, run_id = "a" * 40, 42
    attempts = {f"candidate-merge ({os_name}, {py})": 1 for os_name, py in release_ci.CELLS}
    ci_dir = tmp_path / "ci-junit"
    _write_matrix_reports(ci_dir, head=head, run_id=run_id, attempts=attempts, omit_case=None)
    monkeypatch.setattr(ev, "catalogs", lambda path: ([], set(), {}))
    flow = release_flow.ReleaseFlow(__version__, REPO, release_flow.run, lambda _: None)
    flow.head = head
    flow.repo = "owner/repo"
    flow.state_path = tmp_path / "state.json"

    def download(*args):
        for src, dest in zip(release_ci.matrix_junit_paths(ci_dir),
                             release_ci.matrix_junit_paths(Path(args[-1])), strict=True):
            dest.parent.mkdir()
            dest.write_bytes(src.read_bytes())
        return subprocess.CompletedProcess(args, 0, b"")

    monkeypatch.setattr(flow, "gh", download)
    digests = flow.verify_ci_reports(run_id, attempts=attempts)
    assert digests and all(len(value) == 64 for value in digests.values())
