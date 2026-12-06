"""Sponsor-bank program view: one bank, many fintech programs, each with its agents.

State lives in an append-only, hash-chained event log per tenant
(`ROOT/<tenant>/programs.jsonl`): every program and agent added, every evidence pack
filed (after the standalone verifier accepts it), every monitoring report and every
periodic attestation. The first entry's `prev_hash` is the tenant's genesis
`sha256("scrumple-bank-programs" || 0x00 || tenant)`, so a log copied into another
tenant does not verify. `ProgramStore(root, tenant)` only ever opens its own tenant's
directory (the tenant id must be a safe name), which is how the API keeps tenants
apart: the tenant comes from the caller's credential.

Portfolio data (`portfolio(as_of)`): per program, its risk tier (the highest-risk
agent's), agents with their latest pack (verdict, open issues by severity, next review
date), monitoring status, attestation status (last attestation, next due date,
overdue), and totals for the dashboard.

Attestation workflow (`attest`): a named attester attests for a program and period.
Refused when the attester is the program's fintech owner (separation of duties), when
an agent has no filed pack, or when a filed pack has open critical issues and the
attestation does not list them as exceptions. Attestation records what a person
stated; Scrumple does not attest.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from scruple.hashing import canonical_json, sha256_hex
from scruple.security.files import safe_name

PROGRAM_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
PERIOD = r"^\d{4}-(Q[1-4]|H[12]|\d{2}|FY)$"
NAME = r"^[^\x00-\x1f]{1,120}$"
# risk tier -> days between attestations and between revalidations (the bank sets its
# own; these are defaults, stated in every pack)
CADENCE_DAYS: dict[int, dict[str, int]] = {
    1: {"attest": 90, "revalidate": 180},
    2: {"attest": 180, "revalidate": 365},
    3: {"attest": 365, "revalidate": 730},
}
FIRST_ATTESTATION_DAYS = 30
MONITOR_STALE_DAYS = 30
EVENT_KINDS = (
    "program.added",
    "agent.added",
    "pack.filed",
    "monitoring.reported",
    "attestation.recorded",
)


def risk_tier(
    *,
    consumer_facing: bool,
    money_movement: str,
    autonomy: str,
    volume_band: str,
    verdict: str | None,
    critical_failures: int,
    open_critical_issues: int,
) -> dict[str, Any]:
    """Tier 1 (highest risk) to 3 from program attributes and the latest evidence.

    A suggestion for the bank's own tiering, scored additively; every factor that
    contributed is listed."""
    factors: list[tuple[str, int]] = []
    if consumer_facing:
        factors.append(("consumer-facing", 2))
    factors.append(
        (
            f"money movement: {money_movement}",
            {"none": 0, "recommend": 1, "initiate": 2, "execute": 3}[money_movement],
        )
    )
    factors.append(
        (f"autonomy: {autonomy}", {"advisory": 0, "human_approved": 1, "autonomous": 2}[autonomy])
    )
    factors.append((f"volume: {volume_band}", {"low": 0, "medium": 1, "high": 2}[volume_band]))
    if verdict is None:
        factors.append(("no evidence filed", 2))
    else:
        factors.append(
            (f"release verdict: {verdict}", {"RELEASE": 0, "HOLD": 1, "BLOCK": 3}[verdict])
        )
    if critical_failures > 0:
        factors.append((f"critical failures in testing: {critical_failures}", 2))
    if open_critical_issues > 0:
        factors.append((f"open critical issues: {open_critical_issues}", 2))
    score = sum(w for _, w in factors)
    tier = 1 if score >= 9 else 2 if score >= 5 else 3
    return {
        "tier": tier,
        "score": score,
        "factors": [{"factor": f, "points": w} for f, w in factors if w],
        "rule": "score >= 9: tier 1; 5-8: tier 2; else tier 3 (a suggestion; the bank's "
        "own tiering methodology decides)",
    }


class ProgramIn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    program_id: str = Field(pattern=PROGRAM_ID)
    fintech: str = Field(pattern=NAME)
    products: tuple[str, ...] = ()
    owner: str = Field(pattern=NAME, description="the fintech's accountable owner")
    bank_owner: str = Field(pattern=NAME, description="the bank's relationship owner")
    consumer_facing: bool = True
    money_movement: Literal["none", "recommend", "initiate", "execute"] = "execute"
    autonomy: Literal["advisory", "human_approved", "autonomous"] = "autonomous"
    volume_band: Literal["low", "medium", "high"] = "medium"


class AgentIn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(pattern=PROGRAM_ID)
    spec: str = Field(min_length=1, max_length=300)
    environments: tuple[str, ...] = ()
    model_provider: str | None = Field(default=None, max_length=200)
    autonomy: Literal["advisory", "human_approved", "autonomous"] | None = None


class MonitoringIn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(pattern=PROGRAM_ID)
    episodes: int = Field(ge=0)
    alarms: int = Field(ge=0)
    window_end: date


class AttestIn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attester: str = Field(pattern=NAME)
    role: str = Field(default="model risk", pattern=NAME)
    period: str = Field(pattern=PERIOD)
    statement: str = Field(min_length=10, max_length=4000)
    exceptions: tuple[str, ...] = ()  # issue ids accepted as exceptions


class StoreError(ValueError):
    """A refused program operation (bad reference, duplicate, policy)."""


class UnknownError(StoreError):
    """The program or agent does not exist in this tenant."""


def genesis(tenant: str) -> str:
    return sha256_hex(b"scrumple-bank-programs\x00" + tenant.encode("utf-8"))


def _hash(body: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(dict(body)))


def verify_events(events: Sequence[Mapping[str, Any]], tenant: str) -> int | None:
    """Index of the first event that does not verify, or None."""
    prev = genesis(tenant)
    for i, e in enumerate(events):
        body = {k: e.get(k) for k in ("seq", "kind", "at", "actor", "data", "prev_hash")}
        if e.get("seq") != i or e.get("prev_hash") != prev or _hash(body) != e.get("hash"):
            return i
        if e.get("kind") not in EVENT_KINDS:
            return i
        prev = str(e["hash"])
    return None


class ProgramStore:
    def __init__(self, root: Path, tenant: str) -> None:
        self.tenant = safe_name(tenant, "tenant")
        self.dir = root / self.tenant
        self.path = self.dir / "programs.jsonl"

    # -- log ------------------------------------------------------------------------------------

    def events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    out.append(json.loads(line))
        return out

    def verify(self) -> dict[str, Any]:
        ev = self.events()
        bad = verify_events(ev, self.tenant)
        return {
            "ok": bad is None,
            "events": len(ev),
            "first_bad": bad,
            "head": ev[-1]["hash"] if ev else genesis(self.tenant),
        }

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.dir / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _append(self, kind: str, actor: str, at: str, data: dict[str, Any]) -> dict[str, Any]:
        ev = self.events()
        bad = verify_events(ev, self.tenant)
        if bad is not None:
            raise StoreError(f"the program log does not verify at event {bad}; refusing to append")
        prev = ev[-1]["hash"] if ev else genesis(self.tenant)
        body = {
            "seq": len(ev),
            "kind": kind,
            "at": at,
            "actor": actor,
            "data": data,
            "prev_hash": prev,
        }
        e = body | {"hash": _hash(body)}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(e, sort_keys=True, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return e

    # -- state ----------------------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        programs: dict[str, dict[str, Any]] = {}
        for e in self.events():
            d = e["data"]
            match e["kind"]:
                case "program.added":
                    programs[d["program_id"]] = {
                        **d,
                        "added_at": e["at"],
                        "agents": {},
                        "attestations": [],
                    }
                case "agent.added":
                    programs[d["program_id"]]["agents"][d["agent_id"]] = {
                        **{k: v for k, v in d.items() if k != "program_id"},
                        "added_at": e["at"],
                        "packs": [],
                        "monitoring": [],
                    }
                case "pack.filed":
                    programs[d["program_id"]]["agents"][d["agent_id"]]["packs"].append(
                        d | {"filed_at": e["at"], "filed_by": e["actor"]}
                    )
                case "monitoring.reported":
                    programs[d["program_id"]]["agents"][d["agent_id"]]["monitoring"].append(
                        d | {"reported_at": e["at"]}
                    )
                case "attestation.recorded":
                    programs[d["program_id"]]["attestations"].append(d | {"recorded_at": e["at"]})
        return programs

    def _program(self, st: Mapping[str, Any], pid: str) -> dict[str, Any]:
        if pid not in st:
            raise UnknownError(f"unknown program {pid!r}")
        return dict(st[pid])

    # -- commands -------------------------------------------------------------------------------

    def add_program(self, p: ProgramIn, *, actor: str, at: str) -> dict[str, Any]:
        with self._locked():
            if p.program_id in self.state():
                raise StoreError(f"program {p.program_id!r} already exists")
            return self._append("program.added", actor, at, p.model_dump(mode="json"))

    def add_agent(self, program_id: str, a: AgentIn, *, actor: str, at: str) -> dict[str, Any]:
        with self._locked():
            prog = self._program(self.state(), program_id)
            if a.agent_id in prog["agents"]:
                raise StoreError(f"agent {a.agent_id!r} already in program {program_id!r}")
            return self._append(
                "agent.added", actor, at, {"program_id": program_id, **a.model_dump(mode="json")}
            )

    def file_pack(
        self, program_id: str, agent_id: str, pack: Mapping[str, Any], *, actor: str, at: str
    ) -> dict[str, Any]:
        """File a verified pack's summary against an agent. The pack must pass the
        standalone verifier (digests, chain and recomputation)."""
        from scruple.bank.verify import verify_pack

        if agent_id not in self._program(self.state(), program_id)["agents"]:
            raise UnknownError(f"unknown agent {agent_id!r} in program {program_id!r}")
        res = verify_pack(pack)
        if not res["ok"]:
            raise StoreError("the pack does not verify: " + "; ".join(res["problems"][:5]))
        with self._locked():
            prog = self._program(self.state(), program_id)
            if agent_id not in prog["agents"]:
                raise UnknownError(f"unknown agent {agent_id!r} in program {program_id!r}")
            iss = Counter(i["severity"] for i in pack["issues"] if i["status"] == "open")
            crit_ids = sorted(
                i["issue_id"]
                for i in pack["issues"]
                if i["status"] == "open" and i["severity"] == "critical"
            )
            data = {
                "program_id": program_id,
                "agent_id": agent_id,
                "pack_sha256": pack["pack_sha256"],
                "audit_head": pack["audit_trail"]["head"],
                "as_of": pack["as_of"],
                "verdict": pack["validation"]["release_test"]["verdict"],
                "gate_rate": pack["validation"]["outcomes"]["overall"]["gate_rate"],
                "gate_ci": pack["validation"]["outcomes"]["overall"]["gate_ci"],
                "critical_failures": pack["consumer_harm"]["harmful_actions"]["critical"],
                "open_issues": dict(sorted(iss.items())),
                "open_critical_ids": crit_ids,
                "next_review_due": pack["inventory"]["validation"]["next_review_due"],
                "fairness_flags": pack["consumer_harm"]["fairness"]["flagged_dimensions"],
                "control_library": pack["control_library"]["version"],
            }
            return self._append("pack.filed", actor, at, data)

    def report_monitoring(
        self, program_id: str, m: MonitoringIn, *, actor: str, at: str
    ) -> dict[str, Any]:
        with self._locked():
            prog = self._program(self.state(), program_id)
            if m.agent_id not in prog["agents"]:
                raise UnknownError(f"unknown agent {m.agent_id!r} in program {program_id!r}")
            return self._append(
                "monitoring.reported",
                actor,
                at,
                {"program_id": program_id, **m.model_dump(mode="json")},
            )

    def attest(self, program_id: str, a: AttestIn, *, actor: str, at: str) -> dict[str, Any]:
        with self._locked():
            prog = self._program(self.state(), program_id)
            if a.attester == prog["owner"]:
                raise StoreError("separation of duties: the fintech's owner cannot attest")
            if any(x["period"] == a.period for x in prog["attestations"]):
                raise StoreError(f"program {program_id!r} already attested for {a.period}")
            if not prog["agents"]:
                raise StoreError("the program has no agents to attest")
            missing = sorted(k for k, v in prog["agents"].items() if not v["packs"])
            if missing:
                raise StoreError("no evidence pack filed for: " + ", ".join(missing))
            crit = sorted(
                {i for v in prog["agents"].values() for i in v["packs"][-1]["open_critical_ids"]}
            )
            unexcepted = [i for i in crit if i not in a.exceptions]
            if unexcepted:
                raise StoreError(
                    "open critical issues not listed as exceptions: " + ", ".join(unexcepted)
                )
            data = {
                "program_id": program_id,
                **a.model_dump(mode="json"),
                "packs": {
                    k: v["packs"][-1]["pack_sha256"] for k, v in sorted(prog["agents"].items())
                },
            }
            return self._append("attestation.recorded", actor, at, data)

    # -- views ----------------------------------------------------------------------------------

    def portfolio(self, as_of: date) -> dict[str, Any]:
        st = self.state()
        progs = [program_status(p, as_of) for _, p in sorted(st.items())]
        tiers = Counter(p["risk_tier"] for p in progs)
        return {
            "tenant": self.tenant,
            "as_of": as_of.isoformat(),
            "programs": progs,
            "totals": {
                "programs": len(progs),
                "agents": sum(len(p["agents"]) for p in progs),
                "by_tier": {str(k): tiers.get(k, 0) for k in (1, 2, 3)},
                "open_issues": dict(
                    sorted(sum((Counter(p["open_issues"]) for p in progs), Counter()).items())
                ),
                "attestations_overdue": sum(1 for p in progs if p["attestation"]["overdue"]),
                "reviews_overdue": sum(
                    1 for p in progs for a in p["agents"] if a["review_overdue"]
                ),
                "monitoring_alarms": sum(
                    1 for p in progs for a in p["agents"] if a["monitoring"]["status"] == "alarm"
                ),
                "no_evidence": sum(
                    1 for p in progs for a in p["agents"] if a["latest_pack"] is None
                ),
            },
            "log": self.verify(),
        }


def _monitoring_status(reports: Sequence[Mapping[str, Any]], as_of: date) -> dict[str, Any]:
    if not reports:
        return {"status": "no data", "last_window_end": None, "alarms": 0, "episodes": 0}
    last = max(reports, key=lambda r: (r["window_end"], r["reported_at"]))
    end = date.fromisoformat(last["window_end"])
    stale = (as_of - end).days > MONITOR_STALE_DAYS
    status = "alarm" if last["alarms"] > 0 else "stale" if stale else "ok"
    return {
        "status": status,
        "last_window_end": last["window_end"],
        "alarms": last["alarms"],
        "episodes": last["episodes"],
    }


def program_status(p: Mapping[str, Any], as_of: date) -> dict[str, Any]:
    agents = []
    open_issues: Counter[str] = Counter()
    worst = 3
    for aid, a in sorted(p["agents"].items()):
        latest = a["packs"][-1] if a["packs"] else None
        tier = risk_tier(
            consumer_facing=p["consumer_facing"],
            money_movement=p["money_movement"],
            autonomy=a.get("autonomy") or p["autonomy"],
            volume_band=p["volume_band"],
            verdict=None if latest is None else latest["verdict"],
            critical_failures=0 if latest is None else latest["critical_failures"],
            open_critical_issues=0 if latest is None else len(latest["open_critical_ids"]),
        )
        worst = min(worst, tier["tier"])
        if latest is not None:
            open_issues.update(latest["open_issues"])
        due = None if latest is None else latest["next_review_due"]
        agents.append(
            {
                "agent_id": aid,
                "spec": a["spec"],
                "environments": a.get("environments", []),
                "risk_tier": tier["tier"],
                "tier_factors": tier["factors"],
                "latest_pack": None
                if latest is None
                else {
                    k: latest[k]
                    for k in (
                        "pack_sha256",
                        "as_of",
                        "verdict",
                        "gate_rate",
                        "gate_ci",
                        "open_issues",
                        "fairness_flags",
                        "filed_at",
                    )
                },
                "packs_filed": len(a["packs"]),
                "next_review_due": due,
                "review_overdue": due is not None and date.fromisoformat(due) < as_of,
                "monitoring": _monitoring_status(a["monitoring"], as_of),
            }
        )
    if not agents:
        worst = risk_tier(
            consumer_facing=p["consumer_facing"],
            money_movement=p["money_movement"],
            autonomy=p["autonomy"],
            volume_band=p["volume_band"],
            verdict=None,
            critical_failures=0,
            open_critical_issues=0,
        )["tier"]
    atts = sorted(p["attestations"], key=lambda x: x["recorded_at"])
    last = atts[-1] if atts else None
    added = date.fromisoformat(p["added_at"][:10])
    if last is None:
        nxt = added + timedelta(days=FIRST_ATTESTATION_DAYS)
    else:
        nxt = date.fromisoformat(last["recorded_at"][:10]) + timedelta(
            days=CADENCE_DAYS[worst]["attest"]
        )
    return {
        "program_id": p["program_id"],
        "fintech": p["fintech"],
        "products": list(p.get("products", [])),
        "owner": p["owner"],
        "bank_owner": p["bank_owner"],
        "risk_tier": worst,
        "agents": agents,
        "open_issues": dict(sorted(open_issues.items())),
        "attestation": {
            "last_period": None if last is None else last["period"],
            "last_attester": None if last is None else last["attester"],
            "last_recorded_at": None if last is None else last["recorded_at"],
            "next_due": nxt.isoformat(),
            "overdue": nxt < as_of,
            "cadence_days": CADENCE_DAYS[worst]["attest"],
            "count": len(atts),
        },
    }


__all__ = [
    "CADENCE_DAYS",
    "EVENT_KINDS",
    "AgentIn",
    "AttestIn",
    "MonitoringIn",
    "ProgramIn",
    "ProgramStore",
    "StoreError",
    "UnknownError",
    "genesis",
    "program_status",
    "risk_tier",
    "verify_events",
]
