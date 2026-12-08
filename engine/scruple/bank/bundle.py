"""Write evidence pack v2 as files and as a deterministic zip bundle.

Bundle contents (flat, no directories):

- `evidence_pack.json`: the pack (canonical-sorted, indented);
- `evidence_pack.pdf`: the rendering (carries the pack digest);
- `scenarios.csv`: the scenario rows as a table;
- `controls.json`: the gap analysis section on its own;
- `verify.py`: the standalone stdlib-only verifier (`scruple/bank/verify.py`);
- `rating.json`, `rating_certificate.pdf`: with a `rating` section, the signed Scrumple
  Agent Rating and its certificate (passed as `extra`);
- `MANIFEST.json`: every other file's SHA-256 and size, the pack digest, the audit head;
- `SHA256SUMS`: `sha256sum -c` compatible checksums of every file except itself.

The zip is byte-for-byte deterministic: members are sorted, timestamps fixed at the
pack's as-of date, permissions fixed. Members are stored, not compressed, so every byte
of the zip is either a header field the verifier rebuilds from fixed rules or a byte of a
file whose SHA-256 it checks: no byte can change without detection (deflate padding bits,
for instance, could).
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scruple.bank.render import render_pdf, scenarios_csv

BUNDLE_VERSION = "1"
VERIFY_SRC = Path(__file__).parent / "verify.py"
FORMATS = ("json", "pdf", "csv", "zip")


def pack_json(pack: Mapping[str, Any]) -> bytes:
    return (json.dumps(pack, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def bundle_files(
    pack: Mapping[str, Any], extra: Mapping[str, bytes] | None = None
) -> dict[str, bytes]:
    files: dict[str, bytes] = dict(extra or {}) | {
        "evidence_pack.json": pack_json(pack),
        "evidence_pack.pdf": render_pdf(pack),
        "scenarios.csv": scenarios_csv(pack).encode("utf-8"),
        "controls.json": (json.dumps(pack["controls"], indent=1, sort_keys=True) + "\n").encode(),
        "verify.py": VERIFY_SRC.read_bytes(),
    }
    manifest = {
        "bundle_version": BUNDLE_VERSION,
        "kind": "scrumple-bank-evidence-bundle",
        "pack_sha256": pack["pack_sha256"],
        "audit_head": pack["audit_trail"]["head"],
        "as_of": pack["as_of"],
        "files": [
            {"path": k, "sha256": hashlib.sha256(v).hexdigest(), "bytes": len(v)}
            for k, v in sorted(files.items())
        ],
        "verify": "python3 verify.py evidence_bundle.zip",
    }
    files["MANIFEST.json"] = (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode()
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in sorted(files.items())
    ).encode()
    return files


def zip_bytes(files: Mapping[str, bytes], as_of: str) -> bytes:
    import io

    y, m, d = (int(x) for x in as_of[:10].split("-"))
    stamp = (max(1980, y), m, d, 0, 0, 0)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            info.create_system = 3
            z.writestr(info, files[name], compress_type=zipfile.ZIP_STORED)
    return buf.getvalue()


def write_bundle(
    pack: Mapping[str, Any],
    out: Path,
    formats: Sequence[str] = FORMATS,
    extra: Mapping[str, bytes] | None = None,
) -> list[Path]:
    """Write the requested formats into `out`; `zip` writes evidence_bundle.zip."""
    bad = [f for f in formats if f not in FORMATS]
    if bad:
        raise ValueError(f"unknown format(s) {bad}; choose from {', '.join(FORMATS)}")
    out.mkdir(parents=True, exist_ok=True)
    files = bundle_files(pack, extra)
    paths = []
    single = {"json": "evidence_pack.json", "pdf": "evidence_pack.pdf", "csv": "scenarios.csv"}
    for f in formats:
        if f == "zip":
            p = out / "evidence_bundle.zip"
            p.write_bytes(zip_bytes(files, pack["as_of"]))
        else:
            p = out / single[f]
            p.write_bytes(files[single[f]])
        paths.append(p)
    return paths


__all__ = ["BUNDLE_VERSION", "FORMATS", "bundle_files", "pack_json", "write_bundle", "zip_bytes"]
