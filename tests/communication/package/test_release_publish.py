"""Tests for hosted release receipt verification, PyPI upload deduplication, and staged-draft dry runs."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.communication.harness.pkg_env import REPO
from tools import release_ci, release_classify, release_evidence as ev, release_receipt

pytestmark = [pytest.mark.package, pytest.mark.release, pytest.mark.ci]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgSign=false", *args],
        cwd=root, check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()


def _make_receipt(root: Path, *, base: str, head: str, integration_base: str, tier: int = 3,
                  labels: list[str] | None = None, g3_shas: dict[str, str] | None = None) -> bytes:
    labels_sorted = sorted(set(labels or []), key=lambda s: s.encode("utf-8"))
    diff_digest = release_ci.compute_diff_digest(root, base, head)
    classification = {
        "base": base,
        "head": head,
        "diff_digest": diff_digest,
        "labels": labels_sorted,
    }
    classification_digest = release_ci.compute_classification_digest(classification)
    payload = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": integration_base,
        "tier": tier,
        "classification": classification,
        "classification_digest": classification_digest,
        "preparation": {"name": "PEERHUB_RELEASE_PREPARED", "sha256": "1" * 64},
        "candidate": {
            "head": head,
            "run_id": 42,
            "attempt": 1,
            "path": "post_merge",
            "reports": {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64},
        },
        "g3": g3_shas or {"g3.xml": "a" * 64, "g3-slow.xml": "b" * 64, "g3-e2e.xml": "c" * 64},
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def test_publish_preserves_gates_and_deduplicates_upload(tmp_path: Path):
    # 1. G5 before OIDC and original-event replay in publish.yml
    wf = yaml.safe_load((REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    publish_job = wf["jobs"]["publish"]
    assert "release-evidence" in publish_job["needs"]
    assert publish_job["if"] == "github.event_name == 'release'"
    assert publish_job["permissions"] == {"id-token": "write"}
    assert wf["concurrency"]["group"] == "pypi-${{ github.event.release.tag_name || github.run_id }}"
    assert wf["concurrency"]["cancel-in-progress"] is False
    # Only publish job has id-token: write, and it plans PyPI upload before gh-action-pypi-publish.
    step_runs = "\n".join(s.get("run", "") for s in publish_job["steps"])
    assert "release_ci" in step_runs and "pypi" in step_runs.lower()
    pypi_step = next(s for s in publish_job["steps"] if str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish@"))
    assert pypi_step.get("if")

    # 2. Receipt verification and rejection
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

    g3 = {"g3.xml": "a" * 64, "g3-slow.xml": "b" * 64, "g3-e2e.xml": "c" * 64}
    good_raw = _make_receipt(repo, base=base, head=head, integration_base=base, g3_shas=g3)
    verified = release_ci.verify_release_receipt(
        good_raw, root=repo, head=head, base_sha=base, expected_g3_shas=g3, expected_integration_base=base,
    )
    assert verified["head"] == head

    # Altered head, base, labels, diff_digest, classification_digest, g3 are all rejected.
    good_obj = json.loads(good_raw)
    for field, bad_val in [
        ("head", "f" * 40),
        ("integration_base", "e" * 40),
        ("classification_digest", "0" * 64),
        ("g3", {**g3, "g3.xml": "9" * 64}),
    ]:
        bad_obj = {**good_obj, field: bad_val}
        with pytest.raises(ValueError):
            release_ci.verify_release_receipt(
                json.dumps(bad_obj).encode("utf-8"),
                root=repo, head=head, base_sha=base, expected_g3_shas=g3, expected_integration_base=base,
            )

    bad_labels = {**good_obj, "classification": {**good_obj["classification"], "labels": ["extra"]}}
    with pytest.raises(ValueError):
        release_ci.verify_release_receipt(
            json.dumps(bad_labels).encode("utf-8"), root=repo, head=head, base_sha=base, expected_g3_shas=g3,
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

    g3_bytes = {
        "g3.xml": b"<testsuite><testcase name='t1'/></testsuite>",
        "g3-slow.xml": b"<testsuite><testcase name='t2'/></testsuite>",
        "g3-e2e.xml": b"<testsuite><testcase name='t3'/></testsuite>",
    }
    g3_shas = {k: hashlib.sha256(v).hexdigest() for k, v in g3_bytes.items()}
    receipt_bytes = _make_receipt(repo, base=base, head=head, integration_base=base, g3_shas=g3_shas)

    release_obj = {
        "id": 777,
        "draft": True,
        "tag_name": "v0.30.5",
        "target_commitish": head,
        "assets": [
            {"id": 1, "name": "g3.xml"},
            {"id": 2, "name": "g3-slow.xml"},
            {"id": 3, "name": "g3-e2e.xml"},
            {"id": 4, "name": "release-receipt.json"},
        ],
    }
    asset_data = {1: g3_bytes["g3.xml"], 2: g3_bytes["g3-slow.xml"], 3: g3_bytes["g3-e2e.xml"], 4: receipt_bytes}

    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    monkeypatch.setattr(release_ci, "download_release_asset", lambda r, aid: asset_data[aid])

    out_dir = tmp_path / "draft-assets"
    verified = release_ci.verify_staged_draft(
        repo="greatgc-flow/peerhub",
        release_id=777,
        head=head,
        root=repo,
        out_dir=out_dir,
        base_sha=base,
    )
    assert verified["head"] == head
    assert (out_dir / "g3.xml").read_bytes() == g3_bytes["g3.xml"]

    # Wrong target_commitish -> rejected
    bad_release = {**release_obj, "target_commitish": "f" * 40}
    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: bad_release)
    with pytest.raises(ValueError, match="target_commitish|SHA"):
        release_ci.verify_staged_draft(
            repo="greatgc-flow/peerhub", release_id=777, head=head, root=repo, out_dir=out_dir, base_sha=base,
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

    hosted_diff_digest = release_ci.compute_diff_digest(repo, base, head)
    hosted_class_digest = release_ci.compute_classification_digest({
        "base": base,
        "head": head,
        "diff_digest": hosted_diff_digest,
        "labels": unsorted_labels,
    })
    assert hosted_diff_digest == local_diff_digest
    assert hosted_class_digest == local_class_digest

    g3 = {"g3.xml": "a" * 64, "g3-slow.xml": "b" * 64, "g3-e2e.xml": "c" * 64}
    receipt_obj: release_receipt.ReleaseReceipt = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": base,
        "tier": 3,
        "classification": local_inputs,
        "classification_digest": local_class_digest,
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": "1" * 64},
        "candidate": {
            "head": head,
            "run_id": 42,
            "attempt": 1,
            "path": "post_merge",
            "reports": {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64},
        },
        "g3": g3,
    }
    raw = release_receipt.encode_receipt(receipt_obj)
    verified = release_ci.verify_release_receipt(
        raw,
        root=repo,
        head=head,
        base_sha=base,
        expected_labels=unsorted_labels,
        expected_g3_shas=g3,
        expected_integration_base=base,
    )
    assert verified["classification_digest"] == local_class_digest

    # Non-canonical JSON must be rejected by the hosted verifier just as decode_receipt rejects it.
    non_canonical = json.dumps(receipt_obj, indent=2).encode("utf-8")
    with pytest.raises(ValueError, match="canonical"):
        release_ci.verify_release_receipt(
            non_canonical,
            root=repo,
            head=head,
            base_sha=base,
            expected_labels=unsorted_labels,
            expected_g3_shas=g3,
            expected_integration_base=base,
        )


def test_publish_reads_prepared_record_from_env(tmp_path: Path, monkeypatch):
    import sys

    wf_text = (REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    assert "actions/variables/PEERHUB_RELEASE_PREPARED" not in wf_text
    wf = yaml.safe_load(wf_text)
    live_steps = wf["jobs"]["live-validation"]["steps"]
    verify_step = next(s for s in live_steps if "--verify-draft-id" in s.get("run", ""))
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

    g3_bytes = {
        "g3.xml": b"<testsuite><testcase name='t1'/></testsuite>",
        "g3-slow.xml": b"<testsuite><testcase name='t2'/></testsuite>",
        "g3-e2e.xml": b"<testsuite><testcase name='t3'/></testsuite>",
    }
    g3_shas = {k: hashlib.sha256(v).hexdigest() for k, v in g3_bytes.items()}
    prepared_entry = {"head": head, "version": "0.30.5", "tier": 3, "base": base}
    prep_sha = hashlib.sha256(release_receipt.canonical_json(prepared_entry)).hexdigest()

    diff_digest = release_ci.compute_diff_digest(repo, base, head)
    classification = {"base": base, "head": head, "diff_digest": diff_digest, "labels": []}
    receipt_obj: release_receipt.ReleaseReceipt = {
        "schema_version": 1,
        "version": "0.30.5",
        "head": head,
        "integration_base": base,
        "tier": 3,
        "classification": classification,
        "classification_digest": release_ci.compute_classification_digest(classification),
        "preparation": {"name": release_receipt.PREPARED_NAME, "sha256": prep_sha},
        "candidate": {
            "head": head,
            "run_id": 42,
            "attempt": 1,
            "path": "post_merge",
            "reports": {"g2-rc-matrix-windows-latest-py3.14.xml": "d" * 64},
        },
        "g3": g3_shas,
    }
    receipt_bytes = release_receipt.encode_receipt(receipt_obj)

    release_obj = {
        "id": 777,
        "draft": True,
        "tag_name": "v0.30.5",
        "target_commitish": head,
        "assets": [
            {"id": 1, "name": "g3.xml"},
            {"id": 2, "name": "g3-slow.xml"},
            {"id": 3, "name": "g3-e2e.xml"},
            {"id": 4, "name": "release-receipt.json"},
        ],
    }
    asset_data = {1: g3_bytes["g3.xml"], 2: g3_bytes["g3-slow.xml"], 3: g3_bytes["g3-e2e.xml"], 4: receipt_bytes}

    monkeypatch.setattr(release_ci, "fetch_release_by_id", lambda r, rid: release_obj)
    monkeypatch.setattr(release_ci, "download_release_asset", lambda r, aid: asset_data[aid])
    monkeypatch.chdir(repo)

    out_dir = tmp_path / "draft-assets"
    monkeypatch.setattr(
        sys, "argv",
        ["release_ci", "--verify-draft-id", "777", "--repo", "greatgc-flow/peerhub",
         "--commit", head, "--draft-out", str(out_dir)],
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
    candidate with shard jobs is selectable and legacy-only job lists are never assumed."""
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[3] / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    step = workflow[workflow.index("id: candidate-ci"):workflow.index("Download candidate CI reports")]
    assert 'shard_plan="$GITHUB_WORKSPACE/ci/release-shard-plan.json"' in step
    assert "peerhub/_version.py" in step and step.index("peerhub/_version.py") < step.index('cd "$RUNNER_TEMP/verifier"')
    assert '--shard-plan "$shard_plan" --version "$candidate_version"' in step

