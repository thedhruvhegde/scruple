"""HTTP routes for agent ratings, mounted by `scruple.api.app` with one line.

    POST /v1/ratings                 admin   compose, sign and record a rating
    GET  /v1/ratings/{rating_id}     read    the rating as recorded
    GET  /v1/ratings/{rating_id}/verify  read  verify it (signature, digest, claims,
                                             schema, validity today)

A rating is composed from uploaded artefacts (the API holds no suite runs): the
release-gate report JSON (`scrumple gate ci --format json`, `report.json`, or
`agent_report.json`), the red-team result (`redteam_payments.json`; every case is
regraded from its calls), and Guard decisions or evidence-chain records. It is signed
with the server's issuer key (`$SCRUMPLE_RATING_KEY`, else `$SCRUMPLE_CERT_KEY`) and
appended to the caller's tenant's audit chain (event `rating.issued`), which is where
`GET` reads it: another tenant's rating answers 404 as if it did not exist. Posting the
same artefacts with the same as-of date returns the rating already recorded (200; a
new one is 201).

Metering: with `account` (an account of the caller's tenant), one `ratings` event per
rating id is recorded for it; the response says where the account stands against its
plan's allowance. An allowance is never a hard stop (docs/ACCOUNTS.md).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field

from scruple.accounts.models import ACCOUNT_ID_PATTERN, UsageIn
from scruple.accounts.plans import Meter
from scruple.accounts.service import AccountError, AccountService
from scruple.auth import Permission, Principal, require
from scruple.rating.method import ATTACK_EXPOSURE
from scruple.service import AgentGate

EVENT = "rating.issued"
RATING_ID = r"^rtg-[0-9a-f]{24}$"
Admin = Annotated[Principal, require(Permission.ADMIN)]
Reader = Annotated[Principal, require(Permission.READ)]
RatingId = Annotated[str, PathParam(pattern=RATING_ID)]


class RatingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1, max_length=200)
    release: dict[str, Any] | None = Field(
        default=None, description="release-gate report JSON (suite report, gate ci output)"
    )
    redteam: dict[str, Any] | None = Field(default=None, description="redteam_payments.json")
    guard: list[dict[str, Any]] | None = Field(
        default=None, description="Guard evidence-chain records or Guard kit decisions"
    )
    as_of: date | None = Field(default=None, description="issue date (default: today, UTC)")
    exposure: float = Field(default=ATTACK_EXPOSURE, gt=0, le=1)
    account: str | None = Field(
        default=None, pattern=ACCOUNT_ID_PATTERN, description="account to meter `ratings` on"
    )


class MeteringOut(BaseModel):
    model_config = ConfigDict(frozen=True)

    account: str
    meter: str
    month: str
    used: int
    included: int | None
    within: bool
    duplicate: bool


class RatingOut(BaseModel):
    model_config = ConfigDict(frozen=True)

    rating_id: str
    grade: str
    created: bool
    rating: dict[str, Any]
    metering: MeteringOut | None = None


def _find(gate: AgentGate, rating_id: str) -> dict[str, Any] | None:
    for e in reversed(gate.audit.entries()):
        if e.event_type == EVENT and e.payload.get("rating_id") == rating_id:
            doc: dict[str, Any] = e.payload["rating"]
            return doc
    return None


def ratings_router(
    gate_for: Callable[[str], AgentGate], accounts: AccountService | None = None
) -> APIRouter:
    router = APIRouter(prefix="/v1/ratings", tags=["ratings"])

    def owned(p: Principal, account: str) -> AccountService:
        if accounts is None:
            raise HTTPException(503, "accounts are not configured")
        acc = accounts.get_account(account)
        if acc is None or acc.tenant != p.tenant:
            raise HTTPException(404, f"unknown account {account}")
        return accounts

    def meter(p: Principal, account: str, rating_id: str) -> MeteringOut:
        accounts = owned(p, account)
        try:
            res = accounts.ingest(
                account,
                [
                    UsageIn(
                        meter=Meter.RATINGS,
                        quantity=1,
                        occurred_at=accounts.now(),
                        idempotency_key=f"rating-{rating_id}",
                    )
                ],
            )
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        chk = accounts.check_limit(account, Meter.RATINGS, 0)
        return MeteringOut(
            account=account,
            meter=Meter.RATINGS.value,
            month=chk.month,
            used=chk.used,
            included=chk.included,
            within=chk.within,
            duplicate=res.duplicates > 0,
        )

    @router.post("", status_code=201)
    def create(principal: Admin, body: RatingRequest, response: Response) -> RatingOut:
        """Compose, sign and record a rating from uploaded artefacts."""
        from scruple.rating.attest import issuer_key, sign_rating
        from scruple.rating.compose import compose_rating
        from scruple.rating.sources import (
            guard_from_records,
            redteam_from_doc,
            release_from_report,
        )

        if body.account:
            owned(principal, body.account)  # refuse before anything is recorded
        gate = gate_for(principal.tenant)
        try:
            rel = release_from_report(body.release) if body.release is not None else None
            rt = redteam_from_doc(body.redteam) if body.redteam is not None else None
            gd = guard_from_records(body.guard) if body.guard is not None else None
            rating = compose_rating(
                body.agent,
                release=rel,
                redteam=rt,
                guard=gd,
                as_of=body.as_of or gate.clock.now().date(),
                exposure=body.exposure,
                reproduce=("GET /v1/ratings/{rating_id}/verify",),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(400, f"cannot rate from these artefacts: {exc}"[:500]) from None
        existing = _find(gate, rating.rating_id)
        created = existing is None
        if existing is None:
            key, source = issuer_key()
            signed = sign_rating(
                rating.model_copy(
                    update={"issuer": rating.issuer.model_copy(update={"key": source})}
                ),
                key,
            )
            doc = signed.model_dump(mode="json")
            gate.audit.append(
                EVENT, principal.subject, {"rating_id": signed.rating_id, "rating": doc}
            )
        else:
            doc = existing
            response.status_code = 200
        metering = meter(principal, body.account, rating.rating_id) if body.account else None
        return RatingOut(
            rating_id=rating.rating_id,
            grade=str(doc["display_grade"]),
            created=created,
            rating=doc,
            metering=metering,
        )

    @router.get("/{rating_id}")
    def get(principal: Reader, rating_id: RatingId) -> dict[str, Any]:
        doc = _find(gate_for(principal.tenant), rating_id)
        if doc is None:
            raise HTTPException(404, f"unknown rating {rating_id}")
        return doc

    @router.get("/{rating_id}/verify")
    def verify(principal: Reader, rating_id: RatingId) -> dict[str, Any]:
        from scruple.rating.attest import verify_rating

        gate = gate_for(principal.tenant)
        doc = _find(gate, rating_id)
        if doc is None:
            raise HTTPException(404, f"unknown rating {rating_id}")
        return verify_rating(doc, at=gate.clock.now().date())

    return router


__all__ = ["EVENT", "RatingOut", "RatingRequest", "ratings_router"]
