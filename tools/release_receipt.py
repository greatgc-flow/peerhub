"""Canonical release receipt encoding and verification against trusted inputs."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict, cast

if TYPE_CHECKING:
    from tools.release_classify import DiffEntry

RECEIPT_NAME = "release-receipt.json"
PREPARED_NAME = "PEERHUB_RELEASE_PREPARED"
VERSION_FILE = "peerhub/_version.py"
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[a-z0-9.]+)?")


class ClassificationInputs(TypedDict):
    base: str
    head: str
    diff_digest: str
    labels: list[str]


class PreparationRef(TypedDict):
    name: str
    sha256: str


class TreeSource(TypedDict):
    tested: str
    push_run_id: int
    push_attempt: int
    artifacts: dict[str, int]
    artifact_digests: dict[str, str]


class CandidateRef(TypedDict):
    head: str
    run_id: int
    attempt: int
    path: Literal["pre_merge", "post_merge"]
    reports: dict[str, str]
    tree_source: NotRequired[TreeSource]


class ReleaseReceipt(TypedDict):
    schema_version: Literal[1]
    version: str
    head: str
    integration_base: str
    tier: int
    classification: ClassificationInputs
    classification_digest: str
    preparation: PreparationRef
    candidate: CandidateRef


def canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_commit_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None and value != "0" * 40


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def diff_digest(diff: Sequence[DiffEntry]) -> str:
    digest = hashlib.sha256()
    previous = b""
    for entry in sorted(diff, key=lambda item: item.path):
        if not entry.path or b"\0" in entry.path or entry.path == previous:
            raise ValueError("missing, invalid or duplicate diff path")
        previous = entry.path
        digest.update(entry.path + b"\0")
        for mode, oid in ((entry.old_mode, entry.old_oid), (entry.new_mode, entry.new_oid)):
            if (not re.fullmatch(r"[0-7]{6}", mode) or not _SHA.fullmatch(oid)
                    or (mode == "000000") != (oid == "0" * 40)):
                raise ValueError("invalid diff mode or object ID")
            digest.update(mode.encode("ascii") + b"\0" + oid.encode("ascii") + b"\0")
    return digest.hexdigest()


def classification_inputs(base: str, head: str, diff_digest: str, labels: Sequence[str]) -> ClassificationInputs:
    if not is_commit_sha(base) or not is_commit_sha(head) or not _is_digest(diff_digest):
        raise ValueError("invalid classification base, head or diff digest")
    if isinstance(labels, str) or not all(isinstance(label, str) and label for label in labels):
        raise ValueError("invalid classification labels")
    return {"base": base, "head": head, "diff_digest": diff_digest,
            "labels": sorted(set(labels), key=lambda label: label.encode("utf-8"))}


def classification_digest(inputs: ClassificationInputs) -> str:
    return _sha256(canonical_json(classification_inputs(
        inputs["base"], inputs["head"], inputs["diff_digest"], inputs["labels"],
    )))


def _object(value: object, keys: set[str], name: str) -> dict[str, object]:
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError(f"invalid receipt {name} fields")
    return cast(dict[str, object], value)


def _evidence(value: object, name: str) -> None:
    if not isinstance(value, dict) or not value:
        raise ValueError(f"missing receipt {name} digests")
    for filename, digest in cast(dict[object, object], value).items():
        if (not isinstance(filename, str) or not filename or filename in {".", ".."}
                or any(char in filename for char in "/\\\0") or not _is_digest(digest)):
            raise ValueError(f"invalid receipt {name} digest or name")


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _checked(value: object) -> ReleaseReceipt:
    record = _object(value, set(ReleaseReceipt.__required_keys__), "top-level")
    schema, tier, version = record["schema_version"], record["tier"], record["version"]
    if type(schema) is not int or schema != 1 or type(tier) is not int or tier not in (1, 2, 3):
        raise ValueError("invalid release receipt schema or tier")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError("invalid receipt version")
    head, parent = record["head"], record["integration_base"]
    if not is_commit_sha(head) or not is_commit_sha(parent) or head == parent:
        raise ValueError("invalid receipt head or integration base")
    inputs = _object(record["classification"], set(ClassificationInputs.__required_keys__), "classification")
    if not isinstance(inputs["labels"], list) or inputs["head"] != head:
        raise ValueError("invalid receipt classification head or labels")
    typed_inputs = cast(ClassificationInputs, inputs)
    normalized = classification_inputs(
        typed_inputs["base"], typed_inputs["head"], typed_inputs["diff_digest"], typed_inputs["labels"],
    )
    if typed_inputs != normalized or record["classification_digest"] != _sha256(canonical_json(normalized)):
        raise ValueError("invalid receipt classification binding")
    preparation = _object(record["preparation"], set(PreparationRef.__required_keys__), "preparation")
    if preparation["name"] != PREPARED_NAME or not _is_digest(preparation["sha256"]):
        raise ValueError("invalid receipt preparation reference")
    raw_candidate = record["candidate"]
    has_tree_source = isinstance(raw_candidate, dict) and "tree_source" in raw_candidate
    candidate_keys = (set(CandidateRef.__required_keys__) - {"tree_source"}
                      | ({"tree_source"} if has_tree_source else set()))
    candidate = _object(raw_candidate, candidate_keys, "candidate")
    if (candidate["head"] != head or candidate["path"] not in ("pre_merge", "post_merge")
            or not _positive_int(candidate["run_id"]) or not _positive_int(candidate["attempt"])):
        raise ValueError("invalid receipt candidate reference")
    _evidence(candidate["reports"], "candidate reports")
    if has_tree_source:
        source = _object(candidate["tree_source"], set(TreeSource.__required_keys__), "tree source")
        artifacts = _object(source["artifacts"], set(cast(dict[str, str], candidate["reports"])), "tree artifacts")
        digests = _object(source["artifact_digests"], set(artifacts), "tree artifact digests")
        if (candidate["path"] != "post_merge" or not is_commit_sha(source["tested"])
                or not _positive_int(source["push_run_id"]) or not _positive_int(source["push_attempt"])
                or source["push_run_id"] == candidate["run_id"]
                or not all(_positive_int(artifact) for artifact in artifacts.values())
                or len(set(artifacts.values())) != len(artifacts)
                or not all(_is_digest(digest) for digest in digests.values())):
            raise ValueError("invalid receipt tree source")
    return cast(ReleaseReceipt, record)


def encode_receipt(receipt: ReleaseReceipt) -> bytes:
    return canonical_json(_checked(receipt))


def decode_receipt(raw: bytes) -> ReleaseReceipt:
    receipt = _checked(json.loads(raw.decode("utf-8")))
    if canonical_json(receipt) != raw:
        raise ValueError("release receipt must be canonical UTF-8 JSON")
    return receipt


def verify_receipt(
    receipt: ReleaseReceipt,
    *,
    version: str,
    head: str,
    integration_base: str,
    base: str,
    diff_digest: str,
    labels: Sequence[str],
    preparation: PreparationRef,
    candidate: CandidateRef,
) -> None:
    """Match the receipt against Git and independently obtained evidence."""
    _checked(receipt)
    expected = classification_inputs(base, head, diff_digest, labels)
    checks = (
        ("version", receipt["version"], version),
        ("head", receipt["head"], head),
        ("integration base", receipt["integration_base"], integration_base),
        ("classification", receipt["classification"], expected),
        ("preparation", receipt["preparation"], preparation),
        ("candidate", receipt["candidate"], candidate),
    )
    for field, recorded, actual in checks:
        if recorded != actual:
            raise ValueError(f"release receipt {field} binding differs from verified inputs")
