import base64
import csv
import hashlib
import io
import tarfile
import zipfile

import pytest

from tools.verify_release_artifacts import verify_sdist, verify_wheel

VERSION = "1.2.3"


@pytest.mark.parametrize(("problem", "message"), [
    ("", ""),
    ("version", "metadata version"),
    ("hash", "hash or size mismatch"),
    ("coverage", "must list every file exactly once"),
    ("license", "missing its license"),
])
def test_wheel_verification(problem, message):
    info = f"peerhub-{VERSION}.dist-info"
    record = f"{info}/RECORD"
    files = {
        "peerhub/__init__.py": b"",
        f"{info}/METADATA": f"Name: peerhub\nVersion: {'9.9.9' if problem == 'version' else VERSION}\n".encode(),
    }
    if problem != "license":
        files[f"{info}/licenses/LICENSE"] = b"MIT"
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as wheel:
        rows = io.StringIO()
        writer = csv.writer(rows)
        for name, data in files.items():
            wheel.writestr(name, data)
            if problem == "coverage" and name == "peerhub/__init__.py":
                continue
            hashed = hashlib.sha256(b"tampered" if problem == "hash" else data).digest()
            writer.writerow([name, "sha256=" + base64.urlsafe_b64encode(hashed).decode().rstrip("="), len(data)])
        writer.writerow([record, "", ""])
        wheel.writestr(record, rows.getvalue())
    with zipfile.ZipFile(content) as wheel:
        if message:
            with pytest.raises(ValueError, match=message):
                verify_wheel(wheel, VERSION)
        else:
            verify_wheel(wheel, VERSION)


@pytest.mark.parametrize(("version", "license_data", "message"), [
    (VERSION, b"MIT", ""),
    ("9.9.9", b"MIT", "metadata version"),
    (VERSION, b"", "missing its license"),
])
def test_sdist_verification(version, license_data, message):
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w:gz") as sdist:
        for name, data in {"PKG-INFO": f"Name: peerhub\nVersion: {version}\n".encode(), "LICENSE": license_data}.items():
            member = tarfile.TarInfo(f"peerhub-{VERSION}/{name}")
            member.size = len(data)
            sdist.addfile(member, io.BytesIO(data))
    content.seek(0)
    with tarfile.open(fileobj=content, mode="r:gz") as sdist:
        if message:
            with pytest.raises(ValueError, match=message):
                verify_sdist(sdist, VERSION)
        else:
            verify_sdist(sdist, VERSION)
