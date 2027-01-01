"""The network's HTTP API. Each route reads its input, calls one method of `Net` and returns
the answer. The caller comes from the credential, never from the body.

Refusals are `{"error": {"code", "message", "fix"?}}` from one route class, so the main app
and the standalone one agree. Refused credentials and rate limits keep the house
`{"detail"}`."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import fields
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute

from scruple.api.strict import RAW_BODY
from scruple.auth import CurrentPrincipal, Permission, public, require, signed
from scruple.net import page, schema
from scruple.net.model import Caller, RecordKind
from scruple.net.service import Net
from scruple.pay import Mandate, Outcome, PayError, plain

After = Callable[[str, str | None], None]
"""Called after the response of every write, with the tenant and, for a decision, the id of
the payment: webhooks and usage. It must not raise."""

STATUS = {
    "bad_json": 400, "too_large": 413, "busy": 503,
    "bad_link": 404, "link_used": 410, "hold_expired": 410, "links_off": 503,
    "wrong_agent": 403, "self_approval": 403, "statement_refused": 403,
    "card_number": 422, "terms_source": 422,
}  # fmt: skip
FIX = {
    "card_number": "Send the rail's own reference for the card, or a masked number.",
    "terms_source": "Put the record with PUT /v1/records, or send a signed statement.",
    "intent_reused": "Use a new id for a new payment. Keep the id only to retry the same one.",
    "wrong_agent": "Set intent.agent to the name on your API key.",
    "busy": "Send the same request again. The id makes that safe.",
    "self_approval": "Ask somebody else to answer this hold.",
}


def status_of(code: str) -> int:
    if code in STATUS:
        return STATUS[code]
    if code.startswith("unknown_") or code == "not_found":
        return 404
    return 422 if code.startswith("bad_") else 409


def refused(e: PayError) -> JSONResponse:
    fix = {"fix": FIX[e.code]} if e.code in FIX else {}
    return JSONResponse(
        {"error": {"code": e.code, "message": str(e), **fix}},
        status_code=status_of(e.code),
        headers={"Retry-After": "1"} if e.code == "busy" else None,
    )


class NetRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        inner = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await inner(request)
            except PayError as e:
                return refused(e)
            except RequestValidationError as e:
                first = e.errors()[0]
                where = ".".join(map(str, first["loc"]))
                return refused(PayError("bad_input", f"{where}: {first['msg']}"))

        return handle


def _caller(p: CurrentPrincipal) -> Caller:
    return Caller(p.tenant, p.subject)


def _id(id: Annotated[str, Path()]) -> str:
    schema.check_id(id)
    return id


Who = Annotated[Caller, Depends(_caller)]
Id = Annotated[str, Depends(_id)]
Json = Annotated[dict[str, Any], Depends(schema.read_json)]
Form = Annotated[dict[str, str], Depends(schema.read_form)]
Seq = Annotated[int, Query(ge=0, le=2**53)]
Limit = Annotated[int, Query(ge=1, le=500)]
Answer = dict[str, Any]


def takes(model: str) -> dict[str, Any]:
    """`openapi_extra` for a route that reads its own body."""
    ref = {"$ref": f"#/components/schemas/{model}"} if model else {"type": "object"}
    return {
        RAW_BODY: True,
        "requestBody": {"required": True, "content": {"application/json": {"schema": ref}}},
    }


def _named(data: dict[str, Any], id: str) -> dict[str, Any]:
    """The path names the thing; a body that names another one is a mistake."""
    if data.setdefault("id", id) != id:
        raise PayError("id_mismatch", "The id in the body is not the id in the address")
    return data


def net_router(net: Net, after: After | None = None) -> APIRouter:
    r = APIRouter(route_class=NetRoute, tags=["network"])
    can = {p: [require(p)] for p in Permission}
    agent, people, admin = (
        can[Permission.AUTHORIZE], can[Permission.APPROVE], can[Permission.ADMIN])  # fmt: skip
    records, bank, read = can[Permission.RECORDS], can[Permission.BANK], can[Permission.READ]

    def then(tasks: BackgroundTasks, tenant: str, decided: str | None = None) -> None:
        if after is not None:
            tasks.add_task(after, tenant, decided)

    # the agent

    @r.post("/v1/authorizations", dependencies=agent, openapi_extra=takes("AuthorizationRequest"))
    def authorize(who: Who, data: Json, request: Request, tasks: BackgroundTasks) -> Answer:
        """May this payment be made? Always 200: the answer is in `status`. The same payment
        with the same id gets the same answer. `Idempotency-Key` stands in for `intent.id`."""
        key, intent = request.headers.get("idempotency-key"), data.get("intent")
        if key is not None and isinstance(intent, dict) and intent.setdefault("id", key) != key:
            raise PayError("id_mismatch", "Idempotency-Key and intent.id are not the same")
        asked = schema.read(schema.AuthorizationRequest, data)
        schema.check_id(asked.intent.id)
        out = net.authorize(who, asked.intent, asked.terms)
        then(tasks, who.tenant, asked.intent.id)
        return out

    @r.get("/v1/authorizations/{id}", dependencies=read)
    def authorization(who: Who, id: Id) -> Answer:
        return net.authorization(who, id)

    @r.post("/v1/authorizations/{id}/outcome", dependencies=agent, openapi_extra=takes("Outcome"))
    def outcome(who: Who, id: Id, data: Json, tasks: BackgroundTasks) -> Answer:
        """What the rail said. A failure is recorded and does not return the budget: the bank
        feed does that, or a person with `release`."""
        if data.setdefault("intent", id) != id:
            raise PayError("id_mismatch", "The outcome names a different payment")
        out = net.outcome(who, id, schema.read(Outcome, data))
        then(tasks, who.tenant)
        return out

    @r.post("/v1/authorizations/{id}/void", dependencies=agent, openapi_extra=takes(""))
    def void(who: Who, id: Id, data: Json, tasks: BackgroundTasks) -> Answer:
        """The payment was never sent. Recorded; like a failure, it returns no budget."""
        if data:
            raise PayError("bad_input", "Nothing to say here: send an empty object")
        out = net.void(who, id)
        then(tasks, who.tenant)
        return out

    # people

    @r.post("/v1/authorizations/{id}/release", dependencies=people, openapi_extra=takes("Note"))
    def release(who: Who, id: Id, data: Json, tasks: BackgroundTasks) -> Answer:
        """A person has checked that no money moved, and returns the budget."""
        out = net.release(who, id, schema.read(schema.Note, data).note)
        then(tasks, who.tenant)
        return out

    @r.get("/v1/holds", dependencies=read)
    def holds(
        who: Who,
        state: Literal["open", "approved", "rejected", "overtaken", "cleared", "expired"] = "open",
        after: Seq = 0,
        limit: Limit = 100,
    ) -> Answer:
        return net.holds(who, state=state, after=after, limit=limit)

    @r.get("/v1/holds/{id}", dependencies=read)
    def hold(who: Who, id: Id) -> Answer:
        return net.hold(who, id)

    @r.post("/v1/holds/{id}/approve", dependencies=people, openapi_extra=takes("HoldAnswer"))
    def approve(who: Who, id: Id, data: Json, tasks: BackgroundTasks) -> Answer:
        """Accept the problems of this exact payment. Every other check runs again."""
        said = schema.read(schema.HoldAnswer, data)
        out = net.approve(who, id, said.facts, said.note)
        then(tasks, who.tenant)
        return out

    @r.post("/v1/holds/{id}/reject", dependencies=people, openapi_extra=takes("Note"))
    def reject(who: Who, id: Id, data: Json, tasks: BackgroundTasks) -> Answer:
        out = net.reject(who, id, schema.read(schema.Note, data).note)
        then(tasks, who.tenant)
        return out

    @r.post("/v1/holds/{id}/links", dependencies=admin, openapi_extra=takes("LinkRequest"))
    def link(who: Who, id: Id, data: Json) -> Answer:
        """A single-use approval page for one named person. Send it to that person only."""
        token = net.link(who, id, schema.read(schema.LinkRequest, data).approver)
        return {"path": f"/v1/approve/{token}"}

    @r.get(
        "/v1/approve/{token}", dependencies=[signed("approval-link")], response_class=HTMLResponse
    )
    def approval_page(token: str) -> HTMLResponse:
        """Shows the payment. Opening it changes nothing, so a mail scanner does no harm."""
        try:
            return page.show(net.open_link(token))
        except PayError as e:
            return page.message("This link does not work", str(e), status_of(e.code))

    @r.post(
        "/v1/approve/{token}",
        dependencies=[signed("approval-link")],
        response_class=HTMLResponse,
        openapi_extra={RAW_BODY: True},
    )
    def approval_answer(token: str, said: Form, tasks: BackgroundTasks) -> HTMLResponse:
        action, note = said.get("action"), said.get("note", "")
        try:
            if action not in ("approve", "reject"):
                raise PayError("bad_action", "Choose approve or reject")
            tenant = str(net.open_link(token)["tenant"])
            out = net.use_link(token, "approve" if action == "approve" else "reject", note)
        except PayError as e:
            return page.message("Nothing was changed", str(e), status_of(e.code))
        then(tasks, tenant)
        return page.done(out)

    # the owner

    @r.put("/v1/mandates/{id}", dependencies=admin, openapi_extra=takes("MandateRequest"))
    def put_mandate(who: Who, id: Id, data: Json) -> Answer:
        """A new version of what the agent may spend. Spending so far still counts."""
        asked = schema.read(schema.MandateRequest, _named(data, id))
        mandate = Mandate(**{f.name: getattr(asked, f.name) for f in fields(Mandate)})
        return net.put_mandate(who, mandate, two_over_minor=asked.two_over_minor)

    @r.get("/v1/mandates/{id}", dependencies=read)
    def mandate(who: Who, id: Id) -> Answer:
        return net.mandate(who, id)

    @r.post("/v1/mandates/{id}/revoke", dependencies=people, openapi_extra=takes("Note"))
    def revoke(who: Who, id: Id, data: Json, tasks: BackgroundTasks) -> Answer:
        out = net.revoke(who, id, schema.read(schema.Note, data).note)
        then(tasks, who.tenant)
        return out

    @r.put("/v1/records/{kind}/{id}", dependencies=records, openapi_extra=takes(""))
    def put_record(who: Who, kind: RecordKind, id: Id, data: Json) -> Answer:
        return net.put_record(who, kind, id, _named(data, id))

    @r.put("/v1/trust/{id}", dependencies=admin, openapi_extra=takes(""))
    def put_trust(who: Who, id: Id, data: Json) -> Answer:
        """Who may sign statements to you, and which facts each of them may settle. The id is
        the thumbprint of their key."""
        return net.put_trust(who, id, data)

    @r.get("/v1/trust", dependencies=read)
    def trust(who: Who) -> Answer:
        return net.trust(who)

    # other parties

    @r.post(
        "/v1/statements",
        dependencies=[signed("statement")],
        openapi_extra=takes("StatementRequest"),
    )
    def statement(data: Json, tasks: BackgroundTasks) -> Answer:
        """Signed facts from a seller, a bank or anybody the payer listed. The signature is
        the credential."""
        said = schema.read(schema.StatementRequest, data)
        out = net.statement(said.payer, said.statement)
        then(tasks, said.payer)
        return out

    @r.post("/v1/bank_entries", dependencies=bank, openapi_extra=takes("BankEntries"))
    def bank_entries(who: Who, data: Json, tasks: BackgroundTasks) -> Answer:
        """Lines of a bank or card feed. Each id counts once, so sending a page again is safe."""
        entries = schema.read(schema.BankEntries, data).entries
        out = net.bank_entries(who, [plain(e) for e in entries])
        then(tasks, who.tenant)
        return out

    @r.get("/v1/differences", dependencies=read)
    def differences(who: Who, after: Seq = 0, limit: Limit = 100) -> Answer:
        return net.differences(who, after=after, limit=limit)

    # proof

    @r.get("/v1/receipts/{id}", dependencies=read)
    def receipt(who: Who, id: Id) -> Answer:
        return net.receipt(who, id)

    @r.get("/v1/log/head", dependencies=read)
    def log_head(who: Who) -> Answer:
        return net.log_head(who)

    @r.get("/v1/log/proof/{id}", dependencies=read)
    def log_proof(who: Who, id: Id) -> Answer:
        return net.log_proof(who, id)

    @r.get("/v1/log/consistency", dependencies=read)
    def log_consistency(who: Who, old: Seq) -> Answer:
        """Proof that the log you saw at size `old` is the beginning of today's log."""
        return net.log_consistency(who, old)

    @r.post("/v1/receipts/verify", dependencies=[public()], openapi_extra=takes("VerifyRequest"))
    def verify(data: Json) -> Answer:
        """Is this receipt ours, and does it cover exactly this payment? You can answer the
        same question without us: `scruple.net.check` and the public keys."""
        v = schema.read(schema.VerifyRequest, data)
        return net.verify(v.receipt, v.intent, v.payment, v.use)

    @r.get("/.well-known/jwks.json", dependencies=[public()])
    def jwks(response: Response) -> Answer:
        response.headers["Cache-Control"] = "public, max-age=300"
        return net.keys.jwks()

    return r
