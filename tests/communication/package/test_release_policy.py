"""Regression pins for release intake, classification, and receipt binding."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest


BASE, PARENT, HEAD, OTHER = (digit * 40 for digit in "1234")
EVIDENCE = "5" * 64


def test_classification_base_precedes_cut() -> None:
    from tools.release_classify import ReleaseRecord, classification_base

    first = ReleaseRecord("v0.30.2", BASE, "2026-11-30T12:00:00Z")
    previous = ReleaseRecord("v0.30.4", PARENT, "2026-12-03T12:00:00Z")
    current = ReleaseRecord("v0.30.5", HEAD, "2026-12-04T12:00:00Z")
    later = ReleaseRecord("v0.30.6", OTHER, "2026-12-05T12:00:00Z")
    draft = ReleaseRecord("v0.30.7", OTHER, None, draft=True)
    dated_draft = ReleaseRecord("v0.30.8", OTHER, "2026-12-04T11:59:00Z", draft=True)
    history = [later, draft, first, current, dated_draft, previous]
    intake = classification_base(
        [draft, first, replace(current, published_at=None, draft=True), dated_draft, previous],
        tag=current.tag,
    )
    assert intake.tag == previous.tag
    assert intake.sha == previous.sha
    assert classification_base(history, tag=current.tag) == intake
    assert classification_base([later, previous], tag=current.tag, published_at=current.published_at) == intake
    with pytest.raises(ValueError, match="predecessor"):
        classification_base([draft, current, later], tag=current.tag)


def test_tier_floor_uses_cumulative_diff_and_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools import release_classify as policy

    def edit(path: str, old: bytes, new: bytes) -> policy.DiffEntry:
        return policy.DiffEntry(path.encode(), "100644", BASE, "100644", HEAD, old, new)

    display = edit("peerhub/cli/monitor.py", b'print("Before")', b'print("After")')
    binding = edit("peerhub/cli/monitor.py", b'print("Before")', b'print(input())')
    assert policy.floor_tier([display], []) == 1
    assert policy.floor_tier([binding], []) == 2
    legend = edit("peerhub/cli/monitor_legend.py", b'MONITOR_LEGEND = ("One",)', b'MONITOR_LEGEND = ("Two",)')
    assert policy.floor_tier([legend], []) == 1
    assert policy.floor_tier([binding, legend], []) == 2
    assert policy.floor_tier([display], ["risk:full", "risk:low"]) == 3
    assert policy.floor_tier([display], ["guide-impact"]) == 3
    assert policy.floor_tier([display, edit("peerhub/cli/diag_cmd.py", b"a", b"b")], []) == 3
    assert policy.floor_tier(
        [edit("peerhub/cli/monitor.py", b'db.execute("SELECT 1")', b'db.execute("DELETE FROM facts")')], [],
    ) == 3
    readme = edit("README.md", b"# Old", b"# New")
    assert policy.floor_tier([readme], []) == 0
    fragment = edit("changelog.d/monitor-wording.md", b"- Old.\n", b"- New.\n")
    assert policy.floor_tier([readme, fragment], []) == 0
    assert policy.floor_tier([display, fragment], []) == 1
    assert policy.classify([readme], [], main_health="green").required_checks == ("affected-tests", "pr-ci")
    assert policy.floor_tier([readme, display], []) == 3
    assert policy.floor_tier([edit("pyproject.toml", b"a", b"b")], []) == 3
    assert policy.floor_tier([edit("new/path", b"a", b"b")], []) == 3
    assert policy.floor_tier([edit("tools/release_classify.py", b"a", b"b")], []) == 3
    assert policy.floor_tier([replace(display, new_mode="100755")], []) == 3
    assert policy.floor_tier([edit("docs/commands.md", b"a", b"b")], []) == 0
    assert policy.floor_tier([edit("docs/model-profiles/live-check-x.md", b"a", b"b")], []) != 0
    version = edit("peerhub/_version.py", b'__version__ = "0.30.4"\n', b'__version__ = "0.30.5"\n')
    assert policy.floor_tier([version], []) == 0
    assert policy.floor_tier([replace(version, new_mode="100755")], []) == 3
    lesson = b'[[lessons]]\nid = "example"\nsymptom = "An old title"\nfix = "Read the guide"\n'
    worded = edit("peerhub/config_data/lessons.toml", lesson, lesson.replace(b"old title", b"new title"))
    reference = b"## Example (`example`)\n\n- Symptom: An old title\n- Fix: Read the guide\n"
    generated = edit("docs/lessons.md", reference, reference.replace(b"old title", b"new title"))
    assert policy.floor_tier([worded, generated], []) == 1
    assert policy.floor_tier([replace(worded, new_content=lesson.replace(b"Read the guide", b"Skip the guide"))], []) == 3
    # The `updated` marker is not a content change, whether the fix adds it or replaces a version.
    marker = b'updated = "unreleased"\n'
    marked = lesson.replace(b"old title", b"new title") + marker
    marked_reference = reference.replace(b"- Symptom: An old", b"- Updated: unreleased\n- Symptom: An new")
    for old_lesson, old_reference in (
        (lesson, reference),
        (lesson + b'updated = "0.1.0"\n', reference.replace(b"- Symptom", b"- Updated: 0.1.0\n- Symptom")),
    ):
        entries = [edit("peerhub/config_data/lessons.toml", old_lesson, marked),
                   edit("docs/lessons.md", old_reference, marked_reference)]
        assert policy.floor_tier(entries, []) == 1
        skipped = replace(entries[0], new_content=marked.replace(b"Read the guide", b"Skip the guide"))
        assert policy.floor_tier([skipped, entries[1]], []) == 3
    assert policy.floor_tier([edit("peerhub/config_data/lessons.toml", lesson, lesson + marker),
                              edit("docs/lessons.md", reference, reference)], []) == 3

    script = b"def test_pin():\n    assert True\n\ndef test_other():\n    assert True\n"
    pins = (
        b"| R-mon | Monitor test | "
        b"`tests/communication/test_monitor_policy.py::test_pin` |\n"
    )
    deleted = b":100644 000000 " + BASE.encode() + b" " + b"0" * 40 + b" D\0peerhub/core/store.py\0"
    added = b":000000 100644 " + b"0" * 40 + b" " + BASE.encode() + b" A\0docs/renamed.md\0"
    test_change = (
        b":100644 100644 " + PARENT.encode() + b" " + HEAD.encode()
        + b" M\0tests/communication/test_monitor_policy.py\0"
    )
    commands: list[tuple[str, ...]] = []

    def git(root: Path, *args: str) -> bytes:
        commands.append(args)
        if args[0] == "diff-tree":
            return deleted + added + test_change
        if args[0] == "ls-tree":
            return b"100644 blob " + BASE.encode() + b"\tdocs/requirements.md\0"
        return {
            BASE: pins,
            PARENT: script,
            HEAD: script.replace(b"assert True", b"assert False", 1),
        }[args[-1]]

    monkeypatch.setattr(policy, "_git", git)
    cumulative = policy.read_diff(Path("."), BASE, HEAD)
    assert BASE in commands[0] and HEAD in commands[0] and "--no-renames" in commands[0]
    old_side, new_side, pinned = cumulative
    assert (old_side.path, new_side.path) == (b"peerhub/core/store.py", b"docs/renamed.md")
    assert policy.floor_tier([old_side], []) == 3
    assert policy.floor_tier([old_side, new_side], []) == 3
    assert pinned.pins == ("R-mon",)
    assert policy.floor_tier([display, pinned], []) == 3
    guarded = policy.classify([pinned], [], main_health="green")
    assert guarded.tier == 0 and guarded.guarded
    helper = edit("tests/helpers.py", b"a", b"b")
    assert policy.classify([helper], [], main_health="green").guarded
    assert policy.floor_tier([helper, display], []) == 3

    green = policy.classify([display], [], main_health="green")
    assert green.pins == ()
    assert "focused-tests" in green.required_checks
    assert "cli-snapshot" in green.required_checks
    assert all("review" not in check for check in green.required_checks)
    assert "candidate-matrix" in green.required_checks
    for health in ("red", "unknown"):
        result = policy.classify([display], [], main_health=health)
        assert result.main_health == health
        assert result.tier == green.tier
        assert set(result.required_checks) >= set(green.required_checks)

    guide = edit("peerhub/cli/guide.py", b"a", b"b")
    for path in ("tools/release_flow.py", "peerhub/extensions/approval.py", "peerhub/core/store.py"):
        result = policy.classify([guide, edit(path, b"a", b"b")], [], main_health="green")
        assert result.tier == 3
        assert {"focused-tests", "hosted-pyright"} <= set(result.required_checks)
        assert all("review" not in check for check in result.required_checks)


def test_promotion_uses_clean_approved_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    import tomllib

    from peerhub.extensions.adapters import profiles
    from tools.release_classify import DiffEntry, classify, profile_promotion

    path = b"peerhub/config_data/model-defaults.toml"
    before = b"""
schema_version = 1
defaults_revision = "one"
[profiles."cx.effort"]
model = "before"
selection_mode = "pinned"
[profiles."cx.deepthink"]
alias_of = "cx.effort"
effort_override = "high"
"""
    after = before.replace(b'"before"', b'"after"')
    entry = DiffEntry(path, "100644", BASE, "100644", HEAD, before, after)
    approval = profile_promotion([entry])
    assert approval is not None
    assert set(approval.effective) == {"cx.effort", "cx.deepthink"}
    assert classify([entry], [], main_health="green", promotion_approval=approval.digest).tier == 1
    assert classify([entry], [], main_health="green").tier > 1
    expected = (
        b'def test_owner_decision_resolves_the_exact_cli_bindings():\n'
        b'    expected = {"cx.effort": ("before", None), "cx.deepthink": ("before", "high")}\n'
        b'    assert bindings() == expected\n'
    )
    fixture = DiffEntry(
        b"tests/communication/adapters/test_model_profiles_manifest.py", "100644", BASE, "100644", HEAD,
        expected, expected.replace(b'"before"', b'"after"'),
    )
    with_fixture = profile_promotion([entry, fixture])
    assert with_fixture is not None
    assert classify([entry, fixture], [], main_health="green", promotion_approval=with_fixture.digest).tier == 1
    assert fixture.new_content is not None
    weakened = replace(fixture, new_content=fixture.new_content.replace(b"assert bindings() == expected", b"pass"))
    assert profile_promotion([entry, weakened]) is None
    pinned = replace(fixture, pins=("R-packaged-cli-bindings-2026-12-02",))
    assert classify([entry, pinned], [], main_health="green", promotion_approval=with_fixture.digest).tier == 3

    drift = replace(entry, new_oid=OTHER, new_content=after.replace(b'"after"', b'"masked-by-overlay"'))
    assert drift.new_content is not None
    monkeypatch.setattr(profiles, "_load_layers", lambda _: [
        ("packaged", tomllib.loads(drift.new_content.decode())),
        ("workspace", {"profiles": {"cx.effort": {"model": "after"}}}),
    ])
    assert profiles.resolve_profile("cx", "effort", ".")[0] == "after"
    assert profile_promotion([drift]) is not None
    assert classify([drift], [], main_health="green", promotion_approval=approval.digest).tier > 1
    replay = replace(entry, new_oid=OTHER, new_content=after.replace(b'"one"', b'"two"'))
    assert classify([replay], [], main_health="green", promotion_approval=approval.digest).tier > 1
    moved_alias = replace(
        entry, new_oid=OTHER, new_content=after.replace(b'alias_of = "cx.effort"', b'alias_of = "cx.missing"'),
    )
    assert classify([moved_alias], [], main_health="green", promotion_approval=approval.digest).tier > 1
    shifted_policy = replace(
        entry, new_oid=OTHER, new_content=after + b'\n[ask_timeouts.vote]\ntotal = 2\n',
    )
    assert classify([shifted_policy], [], main_health="green", promotion_approval=approval.digest).tier == 3
    unexpected_fixture = DiffEntry(
        b"docs/model-profiles/model-profiles.json", "100644", BASE, "100644", HEAD, b"{}", b'{"policy": 1}',
    )
    assert classify(
        [entry, unexpected_fixture], [], main_health="green", promotion_approval=approval.digest,
    ).tier == 3
    code = DiffEntry(b"peerhub/cli/monitor.py", "100644", BASE, "100644", HEAD, b'print("a")', b'print("b")')
    mixed = classify([entry, code], [], main_health="green", promotion_approval=approval.digest)
    assert (mixed.track, mixed.tier) == ("code", 3)

    root = Path(__file__).resolve().parents[3]
    packaged = (root / path.decode()).read_bytes()
    evidence = (root / "docs/model-profiles/probe-evidence.json").read_bytes()
    readme = (root / "docs/model-profiles/README.md").read_bytes()
    revision = tomllib.loads(packaged.decode())["defaults_revision"].encode()
    updated_revision = re.sub(rb"\d+$", lambda match: str(int(match[0]) + 1).encode(), revision)
    revised = DiffEntry(
        path, "100644", BASE, "100644", HEAD,
        packaged, packaged.replace(b'"' + revision + b'"', b'"' + updated_revision + b'"', 1),
        profile_evidence=evidence,
    )
    generated = DiffEntry(
        b"docs/model-profiles/README.md", "100644", PARENT, "100644", OTHER,
        readme, readme.replace(b"Defaults revision `" + revision, b"Defaults revision `" + updated_revision),
        profile_evidence=evidence,
    )
    generated_approval = profile_promotion([revised, generated])
    assert generated_approval is not None
    assert classify([revised, generated], [], main_health="green", promotion_approval=generated_approval.digest).tier == 1
    assert profile_promotion([revised]) is None
    assert generated.new_content is not None
    assert profile_promotion([revised, replace(generated, new_content=generated.new_content + b"\nExtra prose\n")]) is None


def test_receipt_canonical_bindings() -> None:
    from tools.release_classify import DiffEntry
    from tools.release_receipt import (
        ReleaseReceipt, classification_digest, classification_inputs, decode_receipt, diff_digest,
        encode_receipt, verify_receipt,
    )

    zero = "0" * 40
    delete = DiffEntry(b"old\xff", "100644", BASE, "000000", zero, b"same", None)
    add = DiffEntry(b"new", "000000", zero, "100755", BASE, None, b"same")
    expected = b"".join(field + b"\0" for field in (
        b"new", b"000000", zero.encode(), b"100755", BASE.encode(),
        b"old\xff", b"100644", BASE.encode(), b"000000", zero.encode(),
    ))
    delta = hashlib.sha256(expected).hexdigest()
    assert diff_digest([delete, add]) == diff_digest([add, delete]) == delta
    labels = ["é", "Alpha", "é", "alpha"]
    classification = classification_inputs(BASE, HEAD, delta, labels)
    assert classification["labels"] == ["Alpha", "alpha", "é"]
    expected_json = (
        f'{{"base":"{BASE}","diff_digest":"{delta}","head":"{HEAD}","labels":["Alpha","alpha","é"]}}'
    ).encode()
    assert classification_digest(classification) == hashlib.sha256(expected_json).hexdigest()
    receipt: ReleaseReceipt = {
        "schema_version": 1, "version": "0.30.5", "head": HEAD, "integration_base": PARENT, "tier": 3,
        "classification": classification, "classification_digest": classification_digest(classification),
        "preparation": {"name": "PEERHUB_RELEASE_PREPARED", "sha256": EVIDENCE},
        "candidate": {"head": HEAD, "run_id": 101, "attempt": 2, "path": "post_merge",
                      "reports": {"source.xml": EVIDENCE}},
    }
    encoded = encode_receipt(receipt)
    assert encoded.startswith(b'{"candidate":') and b'"labels":["Alpha","alpha","\xc3\xa9"]' in encoded
    assert encoded.endswith(b'"version":"0.30.5"}') and b"\n" not in encoded
    assert decode_receipt(encoded) == receipt
    with pytest.raises(ValueError):
        decode_receipt(encoded + b"\n")
    with pytest.raises(ValueError):
        decode_receipt(encoded.replace(b'"tier":3', b'"tier":1,"tier":3'))

    def verify(*, head: str = HEAD, parent: str = PARENT, base: str = BASE,
               expected_labels: Sequence[str] = labels, evidence: str = EVIDENCE) -> None:
        verify_receipt(
            receipt, version="0.30.5", head=head, integration_base=parent, base=base, diff_digest=delta,
            labels=expected_labels,
            preparation={"name": "PEERHUB_RELEASE_PREPARED", "sha256": evidence},
            candidate=receipt["candidate"],
        )

    verify()
    for changed in ("head", "parent", "base", "expected_labels", "evidence"):
        with pytest.raises(ValueError, match="binding"):
            if changed == "head":
                verify(head=OTHER)
            elif changed == "parent":
                verify(parent=OTHER)
            elif changed == "base":
                verify(base=OTHER)
            elif changed == "expected_labels":
                verify(expected_labels=["é", "Alpha"])
            else:
                verify(evidence="0" * 64)
    with pytest.raises(ValueError):
        decode_receipt(encoded.replace(EVIDENCE.encode(), b"x" * 64, 1))
    with pytest.raises(ValueError):
        decode_receipt(encoded.replace(PARENT.encode(), HEAD.encode(), 1))
    with pytest.raises(ValueError):
        decode_receipt(encoded.replace(delta.encode(), b"6" * 64, 1))
    for altered in (
        encoded.replace(b'"version":"0.30.5"', b'"version":"0.30.6"'),
        encoded.replace(b'"source.xml":"' + EVIDENCE.encode(), b'"source.xml":"' + b"6" * 64),
    ):
        with pytest.raises(ValueError, match="binding"):
            verify_receipt(
                decode_receipt(altered), version="0.30.5", head=HEAD, integration_base=PARENT, base=BASE,
                diff_digest=delta, labels=labels, preparation=receipt["preparation"],
                candidate=receipt["candidate"],
            )
