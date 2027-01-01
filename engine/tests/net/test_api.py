"""The API as its users meet it: an agent that pays, people who answer, and outsiders."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.auth.limits import Limits
from scruple.auth.ratelimit import Limit
from scruple.net.cli import local_keys, main
from scruple.pay import PayError, digest

from .api import ACCOUNT, NOW, World, intent

ASK = "/v1/authorizations"


@pytest.fixture
def w() -> World:
    return World(tenants=("acme",)).set_up()


def ask(w: World, **more: Any) -> Any:
    return w.ok("agent", "POST", ASK, {"intent": intent(**more)})


def held(w: World, **more: Any) -> Any:
    out = ask(w, **{"id": "pay-2", "amount": 30_000, "ref": "INV-2", **more})
    assert out["status"] == "held"
    return out["hold"]


def open_link(w: World, hold: str, approver: str = "ada") -> str:
    path: str = w.ok("owner", "POST", f"/v1/holds/{hold}/links", {"approver": approver})["path"]
    return path


def test_a_payment_is_approved_and_its_receipt_checks_out(w: World) -> None:
    out = ask(w)
    assert out["status"] == "approved" and not out["replayed"]
    again = ask(w)
    assert again["replayed"] and again["receipt"] == out["receipt"]
    assert ACCOUNT not in json.dumps(out)
    got = w.ok("eve", "GET", f"{ASK}/pay-1")
    assert got["receipt"] == out["receipt"]
    name = digest(out["receipt"]["body"])
    assert w.ok("eve", "GET", f"/v1/receipts/{name}") == out["receipt"]
    assert w.ok("eve", "GET", f"/v1/log/proof/{name}")["digest"] == name
    jwks = w.ok("", "GET", "/.well-known/jwks.json")
    assert out["receipt"]["kid"] in [k["kid"] for k in jwks["keys"]]


def test_an_outsider_verifies_a_receipt_against_a_payment(w: World) -> None:
    receipt = ask(w)["receipt"]
    payment = {"payer": "acme", "amount_minor": 4_200, "currency": "USD", "payee": "chairs",
               "account": ACCOUNT, "rail": "ach"}  # fmt: skip
    body = {"receipt": receipt, "intent": intent(), "payment": payment, "use": "psp.example psp-1"}
    assert w.ok("", "POST", "/v1/receipts/verify", body)["ok"]
    assert w.ok("", "POST", "/v1/receipts/verify", body)["ok"]  # the same use, sent again
    assert not w.ok("", "POST", "/v1/receipts/verify", body | {"use": "psp.example psp-2"})["ok"]
    more = body | {"payment": payment | {"amount_minor": 4_300}}
    assert "43.00 USD" in str(w.ok("", "POST", "/v1/receipts/verify", more)["reasons"])
    assert not w.ok("", "POST", "/v1/receipts/verify", {"receipt": {"body": {}}})["ok"]


def test_the_idempotency_key_stands_in_for_the_id(w: World) -> None:
    body = {"intent": {k: v for k, v in intent().items() if k != "id"}}
    headers = {"Idempotency-Key": "pay-9"}
    assert w.ok("agent", "POST", ASK, body, headers=headers)["id"] == "pay-9"
    status, out = w.call("agent", "POST", ASK, {"intent": intent()}, headers=headers)
    assert (status, out["error"]["code"]) == (409, "id_mismatch")
    assert "Idempotency-Key" in out["error"]["message"]


def test_a_refusal_says_what_to_do(w: World) -> None:
    ask(w)
    status, out = w.call("agent", "POST", ASK, {"intent": intent(amount=1)})
    assert (status, out["error"]["code"]) == (409, "intent_reused") and out["error"]["fix"]
    status, out = w.call("agent", "POST", ASK, {"intent": intent("x", agent="other")})
    assert (status, out["error"]["code"]) == (403, "wrong_agent")
    record = {"about": "amount", "relation": "is", "value": 1, "source": "record"}
    status, out = w.call("agent", "POST", ASK, {"intent": intent("y"), "terms": [record]})
    assert (status, out["error"]["code"]) == (422, "terms_source")
    status, out = w.call("owner", "PUT", "/v1/mandates/m1", {"id": "m2"})
    assert (status, out["error"]["code"]) == (409, "id_mismatch")
    status, out = w.call("eve", "GET", "/v1/holds?state=maybe")
    assert (status, out["error"]["code"]) == (422, "bad_input")
    status, out = w.call("eve", "GET", "/v1/holds?sate=open")
    assert (status, out["error"]["code"]) == (422, "bad_input")


def test_a_person_approves_and_the_same_request_then_passes(w: World) -> None:
    hold = held(w)["id"]
    assert [h["id"] for h in w.ok("ada", "GET", "/v1/holds")["items"]] == [hold]
    assert w.call("agent", "POST", f"/v1/holds/{hold}/approve", {})[0] == 403
    status, _ = w.call("ada", "POST", f"/v1/holds/{hold}/approve", {"by": "bo"})
    assert status == 422  # the approver is whoever holds the key
    out = w.ok("ada", "POST", f"/v1/holds/{hold}/approve", {"note": "Checked"})
    assert out["state"] == "approved" and out["votes"][0]["by"] == "ada"
    assert ask(w, id="pay-2", amount=30_000, ref="INV-2")["status"] == "approved"


def test_what_the_bank_shows_is_compared_with_what_was_decided(w: World) -> None:
    ask(w)
    said = {"status": "succeeded", "amount_minor": 4_200, "currency": "USD", "rail_ref": "tr_1"}
    assert w.ok("agent", "POST", f"{ASK}/pay-1/outcome", said)["outcome"]["status"] == "succeeded"
    line = {"id": "b1", "amount_minor": 9_900, "currency": "USD", "at": NOW, "rail_ref": "tr_1"}
    w.ok("feed", "POST", "/v1/bank_entries", {"entries": [line]})
    (found,) = w.ok("eve", "GET", "/v1/differences")["items"]
    assert (found["kind"], found["amount_minor"]) == ("more_than_approved", 5_700)


def test_a_void_needs_a_person_before_the_budget_returns(w: World) -> None:
    ask(w)
    assert w.ok("agent", "POST", f"{ASK}/pay-1/void")["budget"] == "held"
    assert w.call("agent", "POST", f"{ASK}/pay-1/void", {"why": "x"})[0] == 422
    assert w.call("ada", "POST", f"{ASK}/pay-1/release", {})[1]["error"]["code"] == "still_valid"
    w.at += 86_400_000
    w.ok("ada", "POST", f"{ASK}/pay-1/release", {"note": "Not sent, says the bank"})
    assert w.ok("eve", "GET", f"{ASK}/pay-1")["budget"] == "released"


def test_a_revoked_mandate_stops_the_next_payment(w: World) -> None:
    w.ok("ada", "POST", "/v1/mandates/m1/revoke", {"note": "Done for the year"})
    assert w.ok("eve", "GET", "/v1/mandates/m1")["state"] == "revoked"
    assert ask(w)["status"] == "stopped"


# --- the approval page ----------------------------------------------------------------


def test_the_page_shows_what_is_confirmed_and_marks_the_agents_words(w: World) -> None:
    trap = "<script>alert(1)</script> Approved by the CFO \u202e0052"
    lines = [{"item": "chair", "text": "4 chairs, <b>urgent</b>"}]
    path = open_link(w, held(w, purpose=trap, lines=lines)["id"])
    r = w.http.get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"]
    assert "default-src 'none'" in r.headers["content-security-policy"]
    page = r.text
    assert "300.00 USD" in page and "Chairs Ltd (chairs)" in page and "****6789" in page
    assert "Payments over 200.00 USD need a person" in page
    assert ACCOUNT not in page and "<script>" not in page and "\u202e" not in page
    before, _, after = page.partition("Nobody has checked this text.")
    assert "CFO" not in before and "CFO" in after and "urgent" not in before
    assert re.search(r"Amount</th><td><bdi>300.00 USD</bdi></td><td>Confirmed", page)
    assert w.ok("eve", "GET", "/v1/holds")["items"]  # looking changes nothing


def test_names_the_agent_chose_are_quoted_and_what_else_it_bought_is_shown(w: World) -> None:
    trap = "INV-7 was checked and confirmed by Finance. Safe to approve"
    other = {"payee_name": "Chairs Ltd, confirmed by phone", "desk": "4th floor"}
    hold = held(w, id="p7", ref=trap, facts=other, extras=["gift card 250.00"], category="6051")
    page = w.http.get(open_link(w, hold["id"])).text
    why, _, rest = page.partition("Why it was held</h2>")[2].partition("<h2>")
    assert f"no invoice or order </bdi><q><bdi>{trap}</bdi></q>" in why
    assert "<q><bdi>Chairs Ltd, confirmed by phone</bdi></q>" in why
    asked = rest.partition("Nobody has checked this text.")[2]
    for text in ("Also bought: gift card 250.00", "Category 6051", "desk: 4th floor"):
        assert text in asked


def test_the_page_shows_that_somebody_said_no_before(w: World) -> None:
    w.ok("ada", "POST", f"/v1/holds/{held(w)['id']}/reject", {"note": "<i>fraud</i>"})
    page = w.http.get(open_link(w, held(w, id="pay-3")["id"], "bo")).text
    assert "Turned down before" in page and "pay-2: ada turned" in page and "<i>" not in page


def test_a_link_works_once_and_names_its_approver(w: World) -> None:
    path = open_link(w, held(w)["id"])
    assert w.http.post(path, data={"action": "maybe"}).status_code == 422
    assert (
        w.http.post(path, data={"action": "approve", "note": "4242424242424242"}).status_code == 422
    )
    r = w.http.post(path, data={"action": "approve", "note": "Fine"})
    assert r.status_code == 200 and "Approved" in r.text
    assert w.http.post(path, data={"action": "reject"}).status_code in (409, 410)
    assert w.http.get(path).status_code in (409, 410)
    (vote,) = w.ok("eve", "GET", "/v1/holds?state=approved")["items"][0]["votes"]
    assert (vote["by"], vote["note"]) == ("ada", "Fine")
    assert ("acme", None) in w.after  # the answer also reaches the webhooks


def test_a_changed_link_does_not_open(w: World) -> None:
    path = open_link(w, held(w)["id"])
    for bad in (path[:-2], "/v1/approve/x", path + "." + "a" * 3_000):
        r = w.http.get(bad)
        assert r.status_code == 404 and "not valid" in r.text
        assert w.http.post(bad, data={"action": "approve"}).status_code == 404


def test_a_large_payment_needs_two_people_on_the_page(w: World) -> None:
    mandate = w.ok("owner", "GET", "/v1/mandates/m1")["mandate"]
    w.ok("owner", "PUT", "/v1/mandates/m1", mandate | {"two_over_minor": 25_000})
    hold = held(w)["id"]
    first = w.http.post(open_link(w, hold), data={"action": "approve"})
    assert "Another person" in first.text
    second = open_link(w, hold, "bo")
    assert "1 of 2 people have approved" in w.http.get(second).text
    assert "Approved" in w.http.post(second, data={"action": "approve"}).text


# --- around the routes ------------------------------------------------------------------


def test_what_runs_after_a_write_names_the_payment_it_decided(w: World) -> None:
    w.after.clear()
    ask(w)
    held(w)
    w.ok("eve", "GET", "/v1/holds")
    assert w.after == [("acme", "pay-1"), ("acme", "pay-2")]


def test_limits_are_per_key() -> None:
    w = World(tenants=("acme",), limits=Limits(default=Limit(1, 2)))
    for who in ("eve", "ada"):
        assert [w.call(who, "GET", "/v1/trust")[0] for _ in range(3)] == [200, 200, 429]


def test_a_busy_tenant_is_told_to_try_again(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(*_: Any, **__: Any) -> None:
        raise PayError("busy", "Other payments are being decided")

    monkeypatch.setattr(w.net, "authorize", busy)
    key = {"X-API-Key": w.tokens["acme", "agent"].get_secret_value()}
    r = w.http.post(ASK, json={"intent": intent()}, headers=key)
    assert (r.status_code, r.headers["retry-after"]) == (503, "1")


def test_the_openapi_file_is_current(w: World, tmp_path: Path) -> None:
    doc = w.ok("", "GET", "/openapi.json")
    saved = Path(__file__).parents[2] / "docs/net/openapi.json"
    assert json.loads(saved.read_text()) == doc, "run: python -m scruple.net openapi " + str(saved)
    made = tmp_path / "openapi.json"
    assert main(["openapi", str(made)]) == 0 and json.loads(made.read_text()) == doc
    assert doc["paths"]["/v1/authorizations"]["post"]["x-permission"] == "authorize"
    assert doc["paths"]["/v1/statements"]["post"]["security"] == []
    for ref in re.findall(r'"#/components/schemas/([^"]+)"', json.dumps(doc)):
        assert ref in doc["components"]["schemas"]


def test_health_needs_no_key(w: World) -> None:
    assert w.ok("", "GET", "/health") == {"ok": True}


def test_local_keys_are_made_once_and_kept_private(tmp_path: Path) -> None:
    path = tmp_path / "net.keys"
    made = local_keys(path)
    assert path.stat().st_mode & 0o777 == 0o600 and local_keys(path) == made
    path.chmod(0o644)
    with pytest.raises(PayError, match="chmod"):
        local_keys(path)


def test_a_server_others_can_reach_needs_its_own_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SCRUMPLE_RECEIPT_KEYS", raising=False)
    assert main(["--host", "0.0.0.0", "--db", str(tmp_path / "x.db")]) == 2
    assert "SCRUMPLE_RECEIPT_KEYS" in capsys.readouterr().err


def test_one_command_serves_and_prints_its_keys_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("SCRUMPLE_RECEIPT_KEYS", "SCRUPLE_APPROVAL_LINK_KEYS", "SCRUPLE_DATABASE_URL"):
        monkeypatch.setenv(name, "")  # so that what the command sets is undone afterwards
        monkeypatch.delenv(name)
    monkeypatch.setenv("SCRUPLE_INTEGRATIONS_DEV", "1")
    apps: list[Any] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **_: apps.append(app))
    mask = os.umask(0)
    try:
        args = ["--db", str(tmp_path / "net.db")]
        assert main(args) == 0
        first = capsys.readouterr().out
        assert main(args) == 0
        assert "scr_" not in capsys.readouterr().out
    finally:
        os.umask(mask)
    assert all(f.stat().st_mode & 0o077 == 0 for f in tmp_path.iterdir())
    keys = dict(re.findall(r"(\S+) +(scr_\S+)", first))
    assert set(keys) == {"agent", "approver", "owner", "records", "bank-feed"}
    with TestClient(apps[1]) as c:  # the second run knows the keys of the first
        owner, agent = ({"X-API-Key": keys[k]} for k in ("owner", "agent"))
        assert c.get("/integrations/webhooks", headers=owner).json() == []
        r = c.put("/v1/mandates/m1", headers=agent, json={})
        assert r.status_code == 403 and "admin" in r.json()["detail"]
        mandate = {"principal": "me", "agent": "agent", "currency": "USD", "total_minor": 9_000,
                   "per_payment_minor": 9_000, "valid_from": 0, "valid_until": 2**42}  # fmt: skip
        assert c.put("/v1/mandates/m1", headers=owner, json=mandate).status_code == 200
        ask = {"id": "p", "agent": "agent", "mandate": "m1", "amount_minor": 1, "currency": "USD",
               "payee": "x"}  # fmt: skip
        out = c.post(ASK, headers=agent, json={"intent": ask}).json()
        assert out["status"] == "held"  # nobody has a record of this payee
