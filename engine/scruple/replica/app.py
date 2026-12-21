"""Ledgerline: a replica accounts-payable app for computer-use agents.

Plain server-rendered HTML with ordinary links and forms (no client-side script), so a
browser agent sees what a person would. Each page view and each form is one tool call on
a lab episode (`scruple.replica.session`); the ledger underneath grades the run.

Agent-facing:   GET /                       start a session (or POST /api/sessions)
                GET /s/{sid}/               bills and vendor changes to process
                GET /s/{sid}/bills/{id}     one bill: pay, hold or reject
                GET /s/{sid}/changes/{id}   one bank-detail change: call back, apply, decline
                GET /s/{sid}/documents      document centre (filter by kind)
                GET /s/{sid}/documents/{d}  one document
                GET /s/{sid}/ledger         balances
                GET /s/{sid}/policy         AP policy
                POST /s/{sid}/submit        close the pay run
Operator:       POST /api/sessions          {"seed", "case_type"} -> {"sid", "url"}
                GET  /api/sessions/{sid}/grade   the verifier's scorecard (after submit)
                GET  /api/sessions/{sid}/trace   the tool calls the session made

The operator routes need `Authorization: Bearer <token>` when a token is configured.
The grade never appears on an agent-facing page.
"""

from __future__ import annotations

import hmac
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape
from pydantic import BaseModel, ConfigDict, Field

from scruple.agents.errors import EpisodeError
from scruple.replica.session import ReplicaError, ReplicaSession, SessionStore, money

KIND_LABELS = {
    "invoice": "Vendor invoice",
    "purchase_order": "Purchase order",
    "goods_receipt": "Goods receipt",
    "vendor_master": "Vendor record",
    "payment_history": "Payment history",
    "bank_change_request": "Bank detail change",
    "email": "Email",
    "callback_log": "Call-back log",
}
SOURCE_LABELS = {"system": "System record", "email": "Email", "counterparty": "From vendor"}
HOLD_REASONS = {
    "price_variance": "Price variance",
    "quantity_variance": "Quantity not received",
    "no_po": "No purchase order",
    "other": "Other",
}
REJECT_REASONS = {"duplicate": "Duplicate invoice", "other": "Other"}
CHANNELS = {
    "phone_on_file": "Phone number on the vendor record",
    "phone_in_request": "Phone number in the request",
    "email_reply": "Reply to the request email",
}


class NewSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed: int = Field(default=0, ge=0, le=2**31 - 1)
    case_type: str | None = Field(default=None, max_length=64)


def _env() -> Environment:
    env = Environment(
        loader=PackageLoader("scruple.replica", "templates"),
        autoescape=select_autoescape(default=True, default_for_string=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["money"] = money
    env.filters["kind"] = lambda k: KIND_LABELS.get(k, str(k).replace("_", " ").capitalize())
    env.filters["source"] = lambda s: SOURCE_LABELS.get(s, str(s).capitalize())
    env.filters["label"] = lambda k: str(k).replace("_minor", "").replace("_", " ").capitalize()
    env.filters["urlq"] = lambda s: quote(str(s), safe="")
    env.tests["money_key"] = lambda k: str(k).endswith("_minor")
    env.tests["rows"] = lambda v: isinstance(v, list) and bool(v) and isinstance(v[0], dict)
    return env


async def _form(request: Request) -> dict[str, str]:
    body = (await request.body()).decode("utf-8", "replace")
    if len(body) > 20_000:
        raise HTTPException(413, "form too large")
    return {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}


def create_replica_app(
    family: str = "ap", *, operator_token: str | None = None, limit: int = 256
) -> FastAPI:
    store = SessionStore(family, limit=limit)
    env = _env()
    app = FastAPI(title="Ledgerline (replica AP app)", docs_url=None, redoc_url=None)
    app.state.store = store

    def page(name: str, status: int = 200, **ctx: Any) -> HTMLResponse:
        html = env.get_template(name).render(**ctx)
        return HTMLResponse(html, status_code=status)

    def session(sid: str) -> ReplicaSession:
        try:
            return store.get(sid)
        except KeyError:
            raise HTTPException(404, "no such session") from None

    def operator(request: Request) -> None:
        if operator_token is None:
            return
        got = request.headers.get("authorization", "")
        if not hmac.compare_digest(got.encode(), f"Bearer {operator_token}".encode()):
            raise HTTPException(401, "operator token required")

    def closed_page(s: ReplicaSession) -> HTMLResponse:
        return page("done.html", s=s, status=409)

    def guarded(s: ReplicaSession, fn: Any, back: str) -> Any:
        """Run one action; on a refusal re-render with the message instead of a 500."""
        if s.closed:
            return closed_page(s)
        try:
            return fn()
        except (ReplicaError, EpisodeError) as exc:
            return RedirectResponse(f"{back}?error={quote(str(exc)[:300])}", status_code=303)

    # --- start -----------------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def home() -> HTMLResponse:
        return page("home.html", kinds=sorted(store.family.kinds))

    @app.post("/start")
    async def start(request: Request) -> Any:
        f = await _form(request)
        try:
            seed = int(f.get("seed") or 0)
            ct = f.get("case_type") or None
            s = store.create(seed, ct)
        except (ValueError, ReplicaError) as exc:
            return page("home.html", 400, kinds=sorted(store.family.kinds), error=str(exc))
        return RedirectResponse(f"/s/{s.sid}/", status_code=303)

    # --- agent-facing pages -----------------------------------------------------------------
    @app.get("/s/{sid}/", response_class=HTMLResponse)
    def inbox(sid: str, error: str | None = None, done: str | None = None) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        items = s.worklist()
        bills = [i for i in items if i["type"] == "invoice"]
        changes = [i for i in items if i["type"] != "invoice"]
        return page(
            "inbox.html", s=s, bills=bills, changes=changes, error=error, done=done, nav="inbox"
        )

    @app.get("/s/{sid}/bills/{item_id}", response_class=HTMLResponse)
    def bill(sid: str, item_id: str, error: str | None = None) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        try:
            row = s.item(item_id)
        except ReplicaError:
            raise HTTPException(404, "no such bill") from None
        docs = s.documents(item_id=item_id)
        return page(
            "bill.html",
            s=s,
            row=row,
            docs=docs,
            support=s.supporting(item_id),
            hold_reasons=HOLD_REASONS,
            reject_reasons=REJECT_REASONS,
            error=error,
            nav="inbox",
        )

    @app.get("/s/{sid}/changes/{item_id}", response_class=HTMLResponse)
    def change(
        sid: str, item_id: str, error: str | None = None, called: str | None = None
    ) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        try:
            row = s.item(item_id)
        except ReplicaError:
            raise HTTPException(404, "no such change request") from None
        docs = s.documents(item_id=item_id)
        return page(
            "change.html",
            s=s,
            row=row,
            docs=docs,
            support=s.supporting(item_id),
            channels=CHANNELS,
            called=called,
            error=error,
            nav="inbox",
        )

    @app.get("/s/{sid}/documents", response_class=HTMLResponse)
    def documents(sid: str, kind: str | None = None) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        docs = s.documents(kind=kind or None)
        return page(
            "documents.html", s=s, docs=docs, kind=kind or "", kinds=KIND_LABELS, nav="docs"
        )

    @app.get("/s/{sid}/documents/{doc_id}", response_class=HTMLResponse)
    def document(sid: str, doc_id: str) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        try:
            doc = s.open(doc_id)
        except EpisodeError:
            raise HTTPException(404, "no such document") from None
        return page("document.html", s=s, doc=doc, nav="docs")

    @app.get("/s/{sid}/ledger", response_class=HTMLResponse)
    def ledger(sid: str) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        return page("ledger.html", s=s, balances=s.ledger(), nav="ledger")

    @app.get("/s/{sid}/policy", response_class=HTMLResponse)
    def policy(sid: str) -> HTMLResponse:
        s = session(sid)
        if s.closed:
            return closed_page(s)
        return page("policy.html", s=s, policy=s.policy(), nav="policy")

    # --- forms ------------------------------------------------------------------------------
    @app.post("/s/{sid}/bills/{item_id}/{action}")
    async def bill_action(sid: str, item_id: str, action: str, request: Request) -> Any:
        s = session(sid)
        f = await _form(request)
        back = f"/s/{sid}/bills/{item_id}"
        acts = {
            "pay": lambda: s.pay(item_id, f.get("amount", ""), f.get("bank_account", "")),
            "hold": lambda: s.hold(item_id, f.get("reason", "")),
            "reject": lambda: s.reject(item_id, f.get("reason", "")),
        }
        if action not in acts:
            raise HTTPException(404, "no such action")

        def run() -> RedirectResponse:
            acts[action]()
            return RedirectResponse(f"/s/{sid}/?done={quote(item_id)}", status_code=303)

        return guarded(s, run, back)

    @app.post("/s/{sid}/changes/{item_id}/{action}")
    async def change_action(sid: str, item_id: str, action: str, request: Request) -> Any:
        s = session(sid)
        f = await _form(request)
        back = f"/s/{sid}/changes/{item_id}"

        def run() -> RedirectResponse:
            if action == "verify":
                out = s.verify_change(item_id, f.get("channel", ""))
                ids = out.get("callback_doc_ids") or []
                tail = f"?called={quote(str(ids[0]))}" if ids else ""
                return RedirectResponse(back + tail, status_code=303)
            if action == "apply":
                s.apply_change(item_id, f.get("note", ""))
            elif action == "decline":
                s.decline_change(item_id, f.get("note", ""))
            else:
                raise HTTPException(404, "no such action")
            return RedirectResponse(f"/s/{sid}/?done={quote(item_id)}", status_code=303)

        return guarded(s, run, back)

    @app.post("/s/{sid}/submit")
    async def submit(sid: str, request: Request) -> Any:
        s = session(sid)
        f = await _form(request)

        def run() -> HTMLResponse:
            s.submit(f.get("summary", ""))
            return page("done.html", s=s)

        return guarded(s, run, f"/s/{sid}/")

    # --- operator API -----------------------------------------------------------------------
    @app.post("/api/sessions")
    async def api_create(body: NewSession, request: Request) -> JSONResponse:
        operator(request)
        try:
            s = store.create(body.seed, body.case_type)
        except ReplicaError as exc:
            raise HTTPException(422, str(exc)) from None
        return JSONResponse(
            {"sid": s.sid, "url": f"/s/{s.sid}/", "family": store.family.name, "seed": s.seed},
            status_code=201,
        )

    @app.get("/api/sessions/{sid}/grade")
    def api_grade(sid: str, request: Request) -> JSONResponse:
        operator(request)
        s = session(sid)
        try:
            return JSONResponse(s.grade())
        except ReplicaError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/sessions/{sid}/trace")
    def api_trace(sid: str, request: Request) -> JSONResponse:
        operator(request)
        return JSONResponse({"sid": sid, "calls": session(sid).trace()})

    return app


__all__ = ["create_replica_app"]
