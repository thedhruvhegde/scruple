"""Every route, tried by another company with this company's ids. Nothing may be read, and
nothing may change. A new route fails here until it has a row in `CALLS`."""

from __future__ import annotations

import json
from typing import Any, get_args

import pytest

from scruple.auth.deps import iter_routes, protection_of
from scruple.auth.models import Permission
from scruple.auth.rbac import ROLE_PERMISSIONS, Role
from scruple.net.model import Kind
from scruple.pay import Signer, Term, digest
from scruple.pay.statement import Subject, sign

from .api import NOW, ROLES, World, intent

SECRET = "only-acme-knows"
SELLER = Signer.from_seed(b"seller")
TRUST = {"public": SELLER.public, "source": "payee", "facts": ["amount"], "name": SECRET}
# (method, path): (path values, body). `hold`, `receipt`, `bank` are filled in from acme's data.
CALLS: dict[tuple[str, str], tuple[dict[str, str], Any]] = {
    ("POST", "/v1/authorizations"): ({}, {"intent": intent("pay-1")}),
    ("GET", "/v1/authorizations/{id}"): ({"id": "pay-1"}, None),
    ("POST", "/v1/authorizations/{id}/outcome"): ({"id": "pay-1"}, {"status": "failed"}),
    ("POST", "/v1/authorizations/{id}/void"): ({"id": "pay-1"}, {}),
    ("POST", "/v1/authorizations/{id}/release"): ({"id": "pay-1"}, {"note": "x"}),
    ("GET", "/v1/holds"): ({}, None),
    ("GET", "/v1/holds/{id}"): ({"id": "hold"}, None),
    ("POST", "/v1/holds/{id}/approve"): ({"id": "hold"}, {}),
    ("POST", "/v1/holds/{id}/reject"): ({"id": "hold"}, {}),
    ("POST", "/v1/holds/{id}/links"): ({"id": "hold"}, {"approver": "ada"}),
    ("PUT", "/v1/mandates/{id}"): ({"id": "m1"}, {}),
    ("GET", "/v1/mandates/{id}"): ({"id": "m1"}, None),
    ("POST", "/v1/mandates/{id}/revoke"): ({"id": "m1"}, {}),
    ("PUT", "/v1/records/{kind}/{id}"): ({"kind": "payee", "id": "chairs"}, {"name": "Mine"}),
    ("PUT", "/v1/trust/{id}"): ({"id": SELLER.kid}, TRUST | {"name": "mine"}),
    ("GET", "/v1/trust"): ({}, None),
    ("POST", "/v1/bank_entries"): (
        {},
        {"entries": [{"id": "line-1", "amount_minor": 1, "currency": "USD", "at": NOW,
                      "intent": "pay-1"}]},
    ),
    ("GET", "/v1/differences"): ({}, None),
    ("GET", "/v1/receipts/{id}"): ({"id": "receipt"}, None),
    ("GET", "/v1/log/head"): ({}, None),
    ("GET", "/v1/log/proof/{id}"): ({"id": "receipt"}, None),
    ("GET", "/v1/log/consistency"): ({}, None),
}  # fmt: skip


def acme() -> tuple[World, dict[str, str]]:
    """Acme with one payment approved and overcharged, one held, and a trusted seller."""
    w = World().set_up()
    w.ok("erp", "PUT", "/v1/records/payee/spy", {"name": SECRET})
    w.ok("owner", "PUT", f"/v1/trust/{SELLER.kid}", TRUST)
    paid = w.ok("agent", "POST", "/v1/authorizations", {"intent": intent(purpose=SECRET)})
    assert paid["status"] == "approved", paid
    held = w.ok("agent", "POST", "/v1/authorizations",
                {"intent": intent("pay-2", 30_000, "INV-2", purpose=SECRET)})  # fmt: skip
    assert held["status"] == "held", held
    line = {"id": "line-1", "amount_minor": 9_900, "currency": "USD", "at": NOW, "intent": "pay-1",
            "text": SECRET}  # fmt: skip
    w.ok("feed", "POST", "/v1/bank_entries", {"entries": [line]})
    receipt = digest(paid["receipt"]["body"])
    return w, {"hold": held["hold"]["id"], "receipt": receipt}


def everything(w: World, tenant: str) -> str:
    """All a company has stored, in one comparable string."""
    with w.net.db.begin(tenant, write=False) as tx:
        docs = [
            (k, d.id, d.version, d.state, dict(d.body)) for k in get_args(Kind) for d in tx.docs(k)
        ]
        spends = [str(tx.get(i)) for i in ("pay-1", "pay-2")]
        return json.dumps([docs, spends, list(tx.receipt_digests(0))], sort_keys=True)


WORLD, IDS = acme()
ROUTES = [(m, r.path, protection_of(r)[0]) for r in iter_routes(WORLD.app)
          for m in r.methods]  # fmt: skip
CLOSED = {(m, path): need.permission for m, path, need in ROUTES if need.kind == "permission"}


def test_every_route_that_needs_a_key_is_tried_here() -> None:
    assert set(CLOSED) == set(CALLS)
    opened = {path for m, path, need in ROUTES if need.kind != "permission"}
    assert opened == {"/v1/statements", "/v1/approve/{token}", "/v1/receipts/verify",
                      "/.well-known/jwks.json", "/health", "/openapi.json"}  # fmt: skip


def who_may(permission: Permission | None) -> str:
    return next(w for w, role in ROLES.items() if permission in ROLE_PERMISSIONS[Role(role)])


@pytest.mark.parametrize("route", list(CALLS), ids=" ".join)
def test_another_company_reads_and_changes_nothing(route: tuple[str, str]) -> None:
    method, path = route
    values, body = CALLS[route]
    url = path.format(**{k: IDS.get(v, v) for k, v in values.items()})
    before = everything(WORLD, "acme")
    who = who_may(CLOSED[route])
    extra = {"params": {"old": 0}} if path.endswith("consistency") else {}
    status, out = WORLD.call(who, method, url, body, tenant="globex", **extra)
    assert status < 500
    assert SECRET not in json.dumps(out), out
    if values and method != "PUT":
        assert status == 404, out  # the same as for an id nobody has
        missing = path.format(**dict.fromkeys(values, "nobody-has-this"))
        assert WORLD.call(who, method, missing, body, tenant="globex") == (status, out)
    assert everything(WORLD, "acme") == before


@pytest.mark.parametrize("route", list(CALLS), ids=" ".join)
def test_a_route_refuses_every_key_without_its_permission(route: tuple[str, str]) -> None:
    method, path = route
    values, body = CALLS[route]
    url = path.format(**{k: IDS.get(v, v) for k, v in values.items()})
    need = CLOSED[route]
    before = everything(WORLD, "acme")
    assert WORLD.call("", method, url, body)[0] == 401
    for who, role in ROLES.items():
        if need not in ROLE_PERMISSIONS[Role(role)]:
            status, out = WORLD.call(who, method, url, body)
            assert status == 403 and need and need.value in out["detail"]
    assert everything(WORLD, "acme") == before


def test_a_statement_for_one_company_does_not_speak_to_another() -> None:
    w, _ = acme()
    term = Term("amount", "is", 4_200, "payee", text="The cart is 42.00")
    said = sign(SELLER, Subject("payee", "chairs"), [term], now=NOW, audience="acme").to_dict()
    body = {"payer": "globex-2", "statement": said}
    unknown_payer = w.call("", "POST", "/v1/statements", body)
    not_trusted = w.call("", "POST", "/v1/statements", body | {"payer": "globex"})
    assert unknown_payer == not_trusted and unknown_payer[0] in (403, 404)
    w.ok("", "POST", "/v1/statements", body | {"payer": "acme"})
    # globex trusts the same seller, and has a supplier with the same id
    w.ok("owner", "PUT", f"/v1/trust/{SELLER.kid}", TRUST, tenant="globex")
    replayed = w.call("", "POST", "/v1/statements", body | {"payer": "globex"})
    assert replayed == not_trusted
