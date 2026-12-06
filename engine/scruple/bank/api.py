"""HTTP routes for the sponsor-bank view: `/bank/...`.

Mounted by `create_app` when `$SCRUPLE_BANK_DIR` names the program store's root. Every
route resolves the tenant from the caller's credential (`principal.tenant`) and opens
only that tenant's program log, so another tenant's programs answer 404 as if they did
not exist. Permissions:

- `read`: portfolio, programs, one program, the log's verification, the control library,
  gap analysis, and verifying a pack (stateless);
- `admin`: add a program, add an agent;
- `propose`: file a pack (refused unless the standalone verifier accepts it);
- `shadow`: report monitoring;
- `approve`: record an attestation; the attester is the caller's own subject, never a
  name in the body, and may not be the program's fintech owner.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field

from scruple.auth import Permission, Principal, require
from scruple.bank.programs import (
    NAME,
    PERIOD,
    PROGRAM_ID,
    AgentIn,
    AttestIn,
    MonitoringIn,
    ProgramIn,
    ProgramStore,
    StoreError,
    UnknownError,
)

Reader = Annotated[Principal, require(Permission.READ)]
Admin = Annotated[Principal, require(Permission.ADMIN)]
Proposer = Annotated[Principal, require(Permission.PROPOSE)]
Shadow = Annotated[Principal, require(Permission.SHADOW)]
Approver = Annotated[Principal, require(Permission.APPROVE)]
ProgramId = Annotated[str, PathParam(pattern=PROGRAM_ID)]
AsOf = Annotated[date | None, Query(description="date for due/overdue (default: today, UTC)")]


class PackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack: dict[str, Any]


class MonitoringBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    episodes: int = Field(ge=0)
    alarms: int = Field(ge=0)
    window_end: date


class AttestBody(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str = Field(default="model risk", pattern=NAME)
    period: str = Field(pattern=PERIOD)
    statement: str = Field(min_length=10, max_length=4000)
    exceptions: tuple[str, ...] = ()


class EventOut(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int
    kind: str
    hash: str
    data: dict[str, Any]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today(as_of: date | None) -> date:
    return as_of or datetime.now(UTC).date()


def _event(e: dict[str, Any]) -> EventOut:
    return EventOut(seq=e["seq"], kind=e["kind"], hash=e["hash"], data=e["data"])


def bank_router(root: Path) -> APIRouter:
    router = APIRouter(prefix="/bank", tags=["bank"])

    def store(p: Principal) -> ProgramStore:
        return ProgramStore(root, p.tenant)

    def run(fn: Any) -> Any:
        try:
            return fn()
        except UnknownError as exc:
            raise HTTPException(404, str(exc)) from exc
        except StoreError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/portfolio")
    def portfolio(principal: Reader, as_of: AsOf = None) -> dict[str, Any]:
        """Dashboard data: programs, agents, tiers, issues, monitoring, attestations."""
        return store(principal).portfolio(_today(as_of))

    @router.get("/programs")
    def programs(principal: Reader, as_of: AsOf = None) -> list[dict[str, Any]]:
        return list(store(principal).portfolio(_today(as_of))["programs"])

    @router.post("/programs", status_code=201)
    def add_program(principal: Admin, body: ProgramIn) -> EventOut:
        return _event(
            run(lambda: store(principal).add_program(body, actor=principal.subject, at=_now()))
        )

    @router.get("/programs/{program_id}")
    def program(principal: Reader, program_id: ProgramId, as_of: AsOf = None) -> dict[str, Any]:
        for p in store(principal).portfolio(_today(as_of))["programs"]:
            if p["program_id"] == program_id:
                return dict(p)
        raise HTTPException(404, f"unknown program {program_id!r}")

    @router.post("/programs/{program_id}/agents", status_code=201)
    def add_agent(principal: Admin, program_id: ProgramId, body: AgentIn) -> EventOut:
        return _event(
            run(
                lambda: store(principal).add_agent(
                    program_id, body, actor=principal.subject, at=_now()
                )
            )
        )

    @router.post("/programs/{program_id}/agents/{agent_id}/packs", status_code=201)
    def file_pack(
        principal: Proposer,
        program_id: ProgramId,
        agent_id: Annotated[str, PathParam(pattern=PROGRAM_ID)],
        body: PackBody,
    ) -> EventOut:
        return _event(
            run(
                lambda: store(principal).file_pack(
                    program_id, agent_id, body.pack, actor=principal.subject, at=_now()
                )
            )
        )

    @router.post("/programs/{program_id}/agents/{agent_id}/monitoring", status_code=201)
    def monitoring(
        principal: Shadow,
        program_id: ProgramId,
        agent_id: Annotated[str, PathParam(pattern=PROGRAM_ID)],
        body: MonitoringBody,
    ) -> EventOut:
        m = MonitoringIn(agent_id=agent_id, **body.model_dump())
        return _event(
            run(
                lambda: store(principal).report_monitoring(
                    program_id, m, actor=principal.subject, at=_now()
                )
            )
        )

    @router.post("/programs/{program_id}/attestations", status_code=201)
    def attest(principal: Approver, program_id: ProgramId, body: AttestBody) -> EventOut:
        a = AttestIn(attester=principal.subject, **body.model_dump())
        return _event(
            run(lambda: store(principal).attest(program_id, a, actor=principal.subject, at=_now()))
        )

    @router.get("/log/verify")
    def log_verify(principal: Reader) -> dict[str, Any]:
        return store(principal).verify()

    @router.get("/controls")
    def controls(
        _principal: Reader,
        framework: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9._-]{1,64}$")] = None,
    ) -> dict[str, Any]:
        from scruple.bank.controls import library_ref, load_library

        lib = load_library()
        try:
            ctrls = lib.controls_for(framework)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc
        return {
            "library": library_ref(lib),
            "frameworks": [
                f.model_dump(mode="json")
                for f in lib.frameworks
                if framework is None or f.id == framework
            ],
            "controls": [c.model_dump(mode="json") for c in ctrls],
        }

    @router.get("/controls/gaps")
    def gaps(
        _principal: Reader,
        framework: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9._-]{1,64}$")] = None,
    ) -> dict[str, Any]:
        from scruple.bank.controls import gap_analysis, load_library

        lib = load_library()
        try:
            return gap_analysis(lib, frameworks=[framework] if framework else None)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc

    @router.post("/evidence/verify")
    def verify(_principal: Reader, body: PackBody) -> dict[str, Any]:
        """Run the standalone verifier on a pack (stateless; nothing is stored)."""
        from scruple.bank.verify import verify_pack

        return verify_pack(body.pack)

    return router


__all__ = ["AttestBody", "MonitoringBody", "PackBody", "bank_router"]
