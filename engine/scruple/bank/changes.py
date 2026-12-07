"""The change-management log of evidence pack v2.

Three sources, merged in time order:

1. a change file (`--changes FILE`, YAML or JSON): the agent's release history as the
   fintech records it, one entry per change with the gate verdict and named approvers;
2. a Scrumple gate database (`--gate-db`): every rule approval request, grant and
   satisfied quorum from the tenant's hash-chained audit log (named approvers recorded
   by the API from authenticated credentials);
3. this validation itself: the release-gate verdict on this run, with the approver
   given on the command line.

Each entry is checked: approvers named, separation of duties (the requester never
approves), and no release over a BLOCK verdict. Findings become issues in the pack.
Names are recorded as supplied, except gate-database grants, which the API records
from authenticated credentials.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

CHANGE_KINDS = ("model", "prompt", "tools", "policy", "provider", "config", "validation", "rule")
Verdict = Literal["RELEASE", "HOLD", "BLOCK", "n/a"]
NAME = r"^[^\x00-\x1f]{1,120}$"


class ChangeEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    change_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
    at: str  # ISO date or datetime
    kind: Literal["model", "prompt", "tools", "policy", "provider", "config", "validation", "rule"]
    description: str = Field(min_length=1, max_length=2000)
    requested_by: str | None = Field(default=None, pattern=NAME)
    approvers: tuple[str, ...] = ()
    gate_verdict: Verdict = "n/a"
    released: bool = True
    run_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    ticket: str | None = Field(default=None, max_length=200)
    source: Literal["change_file", "gate_db", "this_validation"] = "change_file"

    @field_validator("at", mode="before")
    @classmethod
    def _from_yaml(cls, v: Any) -> Any:
        # YAML reads an unquoted 2026-11-01 as a date
        return v.isoformat() if isinstance(v, date | datetime) else v

    @field_validator("at")
    @classmethod
    def _iso(cls, v: str) -> str:
        try:
            datetime.fromisoformat(v) if "T" in v else date.fromisoformat(v)
        except ValueError as exc:
            raise ValueError(f"at: not an ISO date or datetime: {v!r}") from exc
        return v

    @field_validator("approvers")
    @classmethod
    def _names(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for n in v:
            if not n or len(n) > 120 or any(ord(ch) < 32 for ch in n):
                raise ValueError(
                    f"approver name {n!r} is empty, too long or has control characters"
                )
        if len(set(v)) != len(v):
            raise ValueError("an approver is listed twice")
        return v


def load_changes(path: Path | None) -> list[ChangeEntry]:
    if path is None:
        return []
    text = path.read_text(encoding="utf-8")
    if path.suffix in (".yaml", ".yml"):
        from scruple.security.safeyaml import safe_load

        raw = safe_load(text)
    else:
        raw = json.loads(text)
    if isinstance(raw, dict):
        raw = raw.get("changes", [])
    if not isinstance(raw, list):
        raise ValueError("changes: expected a list of entries (or {changes: [...]})")
    out = [ChangeEntry.model_validate(x) for x in raw]
    ids = [c.change_id for c in out]
    if len(set(ids)) != len(ids):
        raise ValueError("changes: duplicate change_id")
    return out


def from_gate_db(db: str) -> list[ChangeEntry]:
    """Approval events from a Scrumple gate database's audit log (read only)."""
    from scruple.gate.approval import EVENT_GRANTED, EVENT_REQUESTED, EVENT_SATISFIED
    from scruple.service import AgentGate

    g = AgentGate.open(db)
    req: dict[tuple[str, int], dict[str, Any]] = {}
    grants: dict[tuple[str, int], list[str]] = {}
    out: list[ChangeEntry] = []
    for e in g.audit.entries():
        p = e.payload
        if e.event_type not in (EVENT_REQUESTED, EVENT_GRANTED, EVENT_SATISFIED):
            continue
        key = (str(p.get("rule_id")), int(p.get("version", 0)))
        if e.event_type == EVENT_REQUESTED:
            req[key] = {"by": str(p.get("proposer") or e.actor), "at": e.at}
            grants[key] = []
        elif e.event_type == EVENT_GRANTED:
            grants.setdefault(key, []).append(str(p.get("approver") or e.actor))
        else:
            approvers = tuple(dict.fromkeys(str(x) for x in p.get("approvers", []))) or tuple(
                dict.fromkeys(grants.get(key, []))
            )
            out.append(
                ChangeEntry(
                    change_id=f"rule:{key[0]}:v{key[1]}"[:80],
                    at=e.at.isoformat(),
                    kind="rule",
                    description=f"rule {key[0]} version {key[1]} approved for activation "
                    f"(content {str(p.get('content_hash', ''))[:16]})",
                    requested_by=req.get(key, {}).get("by"),
                    approvers=approvers,
                    gate_verdict="n/a",
                    released=True,
                    source="gate_db",
                )
            )
    return out


def check_entry(c: ChangeEntry) -> list[str]:
    f: list[str] = []
    if c.released and not c.approvers:
        f.append("released without a named approver")
    if c.requested_by and c.requested_by in c.approvers:
        f.append(f"separation of duties: {c.requested_by} requested and approved")
    if c.released and c.gate_verdict == "BLOCK":
        f.append("released over a BLOCK verdict from the release gate")
    if c.released and c.gate_verdict == "HOLD":
        f.append("released on a HOLD verdict (not enough evidence)")
    return f


def change_log(
    entries: Sequence[ChangeEntry],
    *,
    this_validation: ChangeEntry,
) -> dict[str, Any]:
    allc = sorted([*entries, this_validation], key=lambda c: (c.at, c.change_id))
    rows = [c.model_dump(mode="json") | {"findings": check_entry(c)} for c in allc]
    approvers = sorted({a for c in allc for a in c.approvers})
    return {
        "entries": rows,
        "approvers": approvers,
        "sources": sorted({c.source for c in allc}),
        "findings": sum(len(r["findings"]) for r in rows),
        "approver_note": "Names from a change file or the command line are recorded as "
        "supplied; gate-database grants are recorded by the Scrumple API from authenticated "
        "credentials. Recording a name is not an approval by Scrumple.",
    }


__all__ = [
    "CHANGE_KINDS",
    "ChangeEntry",
    "change_log",
    "check_entry",
    "from_gate_db",
    "load_changes",
]
