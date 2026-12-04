"""Verify the PeerHub wheel and sdist before publication."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path


def verify_metadata(data: bytes, version: str, filename: str) -> None:
    metadata = BytesParser().parsebytes(data, headersonly=True)
    if metadata.get_all("Name") != ["peerhub"] or metadata.get_all("Version") != [version]:
        raise ValueError(f"{filename}: expected peerhub metadata version {version}")


def verify_wheel(wheel: zipfile.ZipFile, version: str) -> None:
    info = f"peerhub-{version}.dist-info"
    record = f"{info}/RECORD"
    files = [entry.filename for entry in wheel.infolist() if not entry.is_dir()]
    with wheel.open(record) as data:
        rows = list(csv.reader(io.TextIOWrapper(data, encoding="utf-8", newline=""), strict=True))
    if any(len(row) != 3 for row in rows):
        raise ValueError("wheel RECORD rows must have three fields")
    recorded = {row[0] for row in rows}
    if recorded != set(files) or len(recorded) != len(files) or len(recorded) != len(rows):
        raise ValueError("wheel RECORD must list every file exactly once")
    for path, digest, size in rows:
        if path == record:
            if digest or size:
                raise ValueError("wheel RECORD must have an empty self-hash and size")
            continue
        algorithm, _, expected = digest.partition("=")
        if algorithm not in {"sha256", "sha384", "sha512"}:
            raise ValueError(f"wheel RECORD requires a SHA-2 hash for {path}")
        with wheel.open(path) as data:
            hashed = hashlib.file_digest(data, algorithm)
        actual = base64.urlsafe_b64encode(hashed.digest()).decode("ascii").rstrip("=")
        if expected != actual or size != str(wheel.getinfo(path).file_size):
            raise ValueError(f"wheel RECORD hash or size mismatch for {path}")
    license_path = f"{info}/licenses/LICENSE"
    if license_path not in recorded or wheel.getinfo(license_path).file_size == 0:
        raise ValueError("wheel is missing its license file")
    verify_metadata(wheel.read(f"{info}/METADATA"), version, "wheel")


def verify_sdist(sdist: tarfile.TarFile, version: str) -> None:
    root = f"peerhub-{version}"
    license_file = sdist.getmember(f"{root}/LICENSE")
    if not license_file.isfile() or license_file.size == 0:
        raise ValueError("sdist is missing its license file")
    metadata = sdist.getmember(f"{root}/PKG-INFO")
    if not metadata.isfile() or (data := sdist.extractfile(metadata)) is None:
        raise ValueError("sdist is missing its metadata file")
    with data:
        verify_metadata(data.read(), version, "sdist")


def verify_artifacts(dist: Path, tag: str) -> None:
    version = tag.removeprefix("v")
    if not tag.startswith("v") or not version:
        raise ValueError("expected a release tag in the form vVERSION")
    wheels = list(dist.glob("*.whl"))
    sdists = list(dist.glob("*.tar.gz"))
    if (len(wheels) != 1 or wheels[0].name.split("-")[:2] != ["peerhub", version]
            or len(sdists) != 1 or sdists[0].name != f"peerhub-{version}.tar.gz"):
        raise ValueError(f"expected one peerhub wheel and one sdist named for {tag}")
    with zipfile.ZipFile(wheels[0]) as wheel:
        verify_wheel(wheel, version)
    with tarfile.open(sdists[0], "r:gz") as sdist:
        verify_sdist(sdist, version)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    try:
        verify_artifacts(args.dist, args.tag)
    except (ValueError, OSError, KeyError, csv.Error, zipfile.BadZipFile, tarfile.TarError) as exc:
        parser.exit(1, f"Release artifact verification failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
