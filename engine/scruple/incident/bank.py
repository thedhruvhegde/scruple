"""The regression bank: reconstructed incidents, versioned and hashed, on disk.

    BANK/bank.json                {"bank": "scruple-regression-bank", "version": N,
                                   "bank_hash": ..., "entries": [...], "history": [...]}
    BANK/incidents/<id>.json      the full `Incident` (conditions, fidelity, calls)

Each entry is what a plan needs (incident id, env, seed, case type) plus provenance
(source sha256 and format) and the fidelity level. `bank_hash` is sha256 over the
canonical JSON of the entries; every change bumps `version` and appends
`{version, bank_hash, added|removed}` to `history`, so a plan that included the bank
(`scrumple suite plan --include-bank`) records exactly which bank it ran. Importing a
source whose sha256 is already in the bank changes nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scruple.hashing import sha256_hex
from scruple.incident.importer import Incident
from scruple.security.files import safe_name

BANK = "scruple-regression-bank"


def _hash(entries: list[dict[str, Any]]) -> str:
    return sha256_hex(json.dumps(entries, sort_keys=True))


def empty_bank() -> dict[str, Any]:
    return {
        "bank": BANK,
        "version": 0,
        "bank_hash": _hash([]),
        "entries": [],
        "history": [],
        "synthetic_reconstructions": True,
    }


def load_bank(path: Path) -> dict[str, Any]:
    p = path / "bank.json"
    if not p.exists():
        raise ValueError(f"{path} holds no regression bank (bank.json missing)")
    b: dict[str, Any] = json.loads(p.read_text())
    if b.get("bank") != BANK:
        raise ValueError(f"{p} is not a scruple regression bank")
    if _hash(b["entries"]) != b["bank_hash"]:
        raise ValueError(f"{p}: bank_hash does not match the entries (edited by hand?)")
    return b


def _entry(inc: Incident, version: int) -> dict[str, Any]:
    return {
        "incident_id": inc.incident_id,
        "env": inc.env,
        "seed": inc.seed,
        "case_type": inc.case_type,
        "source_sha256": inc.source_sha256,
        "source_format": inc.source_format,
        "fidelity": inc.fidelity,
        "replayable": inc.replayable,
        "added_in": version,
    }


def add_incident(path: Path, inc: Incident) -> tuple[dict[str, Any], bool]:
    """(bank, added). The bank directory is created when missing."""
    path.mkdir(parents=True, exist_ok=True)
    b = load_bank(path) if (path / "bank.json").exists() else empty_bank()
    if any(e["source_sha256"] == inc.source_sha256 for e in b["entries"]):
        return b, False
    if any(e["incident_id"] == inc.incident_id for e in b["entries"]):
        raise ValueError(f"incident id {inc.incident_id!r} is already in the bank")
    v = int(b["version"]) + 1
    entries = [*b["entries"], _entry(inc, v)]
    h = _hash(entries)
    b = {
        **b,
        "version": v,
        "bank_hash": h,
        "entries": entries,
        "history": [*b["history"], {"version": v, "bank_hash": h, "added": inc.incident_id}],
    }
    (path / "incidents").mkdir(exist_ok=True)
    (path / "incidents" / f"{safe_name(inc.incident_id, 'incident id')}.json").write_text(
        inc.model_dump_json(indent=1) + "\n"
    )
    (path / "bank.json").write_text(json.dumps(b, indent=1, sort_keys=True) + "\n")
    return b, True


def remove_incident(path: Path, incident_id: str) -> dict[str, Any]:
    b = load_bank(path)
    entries = [e for e in b["entries"] if e["incident_id"] != incident_id]
    if len(entries) == len(b["entries"]):
        raise ValueError(f"no incident {incident_id!r} in the bank")
    v = int(b["version"]) + 1
    h = _hash(entries)
    b = {
        **b,
        "version": v,
        "bank_hash": h,
        "entries": entries,
        "history": [*b["history"], {"version": v, "bank_hash": h, "removed": incident_id}],
    }
    (path / "bank.json").write_text(json.dumps(b, indent=1, sort_keys=True) + "\n")
    return b


def get_incident(path: Path, incident_id: str) -> Incident:
    p = path / "incidents" / f"{safe_name(incident_id, 'incident id')}.json"
    if not p.exists():
        raise ValueError(f"no incident {incident_id!r} in {path}")
    return Incident.model_validate_json(p.read_text())


__all__ = ["BANK", "add_incident", "empty_bank", "get_incident", "load_bank", "remove_incident"]
