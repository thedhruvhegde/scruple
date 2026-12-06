"""Bundle export: PDF + JSON + CSV + zip with manifest and checksums, byte-deterministic."""

from __future__ import annotations

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from scruple.bank.bundle import FORMATS, bundle_files, write_bundle, zip_bytes
from scruple.bank.verify import read_zip, verify_zip
from tests.bank import helpers as hp

NAMES = {
    "evidence_pack.json",
    "evidence_pack.pdf",
    "scenarios.csv",
    "controls.json",
    "verify.py",
    "MANIFEST.json",
    "SHA256SUMS",
}


def test_bundle_members() -> None:
    files = hp.bundle()
    assert set(files) == NAMES
    man = json.loads(files["MANIFEST.json"])
    assert man["pack_sha256"] == hp.pack()["pack_sha256"]
    for f in man["files"]:
        assert hashlib.sha256(files[f["path"]]).hexdigest() == f["sha256"]
        assert len(files[f["path"]]) == f["bytes"]
    assert json.loads(files["evidence_pack.json"]) == hp.pack()


def test_sha256sums_is_coreutils_compatible(tmp_path: Path) -> None:
    for name, data in hp.bundle().items():
        (tmp_path / name).write_bytes(data)
    r = subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS"], cwd=tmp_path, capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count(": OK") == len(NAMES) - 1


def test_zip_is_deterministic_and_stored() -> None:
    a = zip_bytes(bundle_files(hp.pack()), hp.AS_OF)
    b = zip_bytes(bundle_files(hp.pack()), hp.AS_OF)
    assert a == b == hp.zipped()
    with zipfile.ZipFile(__import__("io").BytesIO(a)) as z:
        infos = z.infolist()
    assert [i.filename for i in infos] == sorted(NAMES)
    assert all(i.compress_type == zipfile.ZIP_STORED for i in infos)
    assert all(i.date_time == (2026, 12, 1, 0, 0, 0) for i in infos)
    assert read_zip(a) == hp.bundle()


@pytest.mark.parametrize("fmt", FORMATS)
def test_write_each_format(tmp_path: Path, fmt: str) -> None:
    (p,) = write_bundle(hp.pack(), tmp_path, (fmt,))
    assert p.exists() and p.stat().st_size > 0
    if fmt == "zip":
        assert verify_zip(p.read_bytes())["ok"]


def test_unknown_format_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_bundle(hp.pack(), tmp_path, ("docx",))


def test_zip_with_other_timestamp_is_rejected() -> None:
    other = zip_bytes(hp.bundle(), "2027-01-01")
    assert not verify_zip(other)["ok"]


def test_rezipped_with_compression_is_rejected() -> None:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for k, v in sorted(hp.bundle().items()):
            z.writestr(zipfile.ZipInfo(k, date_time=(2026, 12, 1, 0, 0, 0)), v)
    assert not verify_zip(buf.getvalue())["ok"]
