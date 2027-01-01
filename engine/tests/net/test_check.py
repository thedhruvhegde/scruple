from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from typing import Any

import pytest

from scruple.net.check import Check, Payment, check
from scruple.net.keys import Keyring
from scruple.pay import Intent, Mandate, Receipt, Scrumple, Signer, Term
from tests.net.test_keys import key_db, seed

NOW = 1_800_000_000_000
MINUTE = 60_000
KEYS = Keyring(key_db(), [seed("network")], 0)
JWKS = KEYS.jwks()
MANDATE = Mandate("m1", "Birch Ltd", "buyer-1", "USD", 100_000, 500_000, 0, NOW * 2)
INTENT = Intent("pay-1", "buyer-1", "m1", 4_200, "USD", "oak", account="DE89370400440532013000",
                rail="sepa", reference="INV-1", purpose="chairs", made_at=NOW)  # fmt: skip
PAYMENT = Payment("birch", 4_200, "USD", "oak", "DE89370400440532013000", "sepa")


def receipt(
    intent: Intent = INTENT,
    signer: Signer = KEYS.signer,
    mode: Any = "enforce",
    known: bool = True,
    now: int = NOW,
) -> dict[str, Any]:
    """A receipt as the service makes it, after a trip through JSON."""
    terms = (
        Term("payee", "is", "oak", "record"),
        Term("account", "is", "DE89370400440532013000", "record"),
    )
    s = Scrumple(MANDATE, signer=signer, mode=mode, tenant="birch", now=lambda: now)
    r: Receipt = s.authorize(intent, terms if known else ()).receipt
    out: dict[str, Any] = json.loads(json.dumps(r.to_dict()))
    return out


def ask(r: Any = None, i: Intent = INTENT, p: Payment = PAYMENT, now: int = NOW, **k: Any) -> Check:
    return check(receipt() if r is None else r, i, p, k.pop("jwks", JWKS), now=now, **k)


def test_a_receipt_covers_its_own_payment_and_says_reuse_was_not_checked() -> None:
    got = ask()
    assert (got.ok, got.reasons, got.reuse_checked) == (True, (), False)
    # a framework that runs the tool call again may change these two
    assert ask(i=replace(INTENT, made_at=5, purpose="other words")).ok


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"payer": "mallory"}, "belongs to birch, not mallory"),
        ({"amount_minor": 4_201}, "42.01 USD; 42.00 USD was approved"),
        ({"currency": "EUR"}, "42.00 EUR; 42.00 USD was approved"),
        ({"scale": 3}, "4.200 USD; 42.00 USD was approved"),
        ({"payee": "elm"}, "to elm; oak was approved"),
        ({"account": "DE89370400440532013001"}, "account that was not approved"),
        ({"account": None}, "account that was not approved"),
        ({"rail": "wire"}, "by wire; sepa was approved"),
    ],
)
def test_any_other_payment_is_refused(change: dict[str, Any], says: str) -> None:
    got = ask(p=replace(PAYMENT, **change))
    assert not got.ok and len(got.reasons) == 1 and says in got.reasons[0]


def test_an_intent_changed_to_fit_the_payment_is_refused() -> None:
    """The receipt masks the account, so the intent has to bring it, and cannot lie."""
    other = "GB33BUKB20201555553000"
    got = ask(i=replace(INTENT, account=other), p=replace(PAYMENT, account=other))
    assert got.reasons == ("The receipt is for a different intent",)
    assert "440532013000" not in json.dumps(receipt())


def test_only_a_fresh_enforced_approval_counts() -> None:
    assert ask(now=NOW + 10 * MINUTE + 29_999).ok
    assert "expired" in ask(now=NOW + 10 * MINUTE + 30_000).reasons[0]
    assert ask(now=NOW - 30_000).ok
    assert "future" in ask(now=NOW - 30_001).reasons[0]
    assert "watched" in ask(receipt(mode="watch")).reasons[0]
    assert "hold, not approve" in ask(receipt(known=False)).reasons[0]


def test_a_payment_decided_twice_can_be_used_once() -> None:
    seen: set[str] = set()

    def used(key: str) -> bool:
        was = key in seen
        seen.add(key)
        return was

    wrong = ask(p=replace(PAYMENT, amount_minor=1), used=used)
    assert not wrong.ok and not wrong.reuse_checked and not seen  # a bad try burns nothing
    first = ask(used=used)
    assert first.ok and first.reuse_checked
    later = NOW + 11 * MINUTE
    second = ask(receipt(now=later), now=later, used=used)
    assert second.digest != first.digest and second.key == first.key
    assert second.reasons == ("This payment was already made with a receipt",)
    assert second.reuse_checked


def test_a_stolen_retired_key_cannot_make_new_receipts() -> None:
    db = key_db()
    old = Keyring(db, [seed("old")], 0)
    jwks = Keyring(db, [seed("new")], NOW).jwks()
    assert ask(receipt(signer=old.signer), jwks=jwks).ok
    late = NOW + 5 * MINUTE
    got = ask(receipt(signer=old.signer, now=late), now=late, jwks=jwks)
    assert got.reasons == ("The receipt is dated after its signing key was retired",)


def test_forged_changed_and_malformed_receipts() -> None:
    good = receipt()
    changed = {**good, "body": {**good["body"], "tenant": "mallory"}}
    assert "signature is wrong" in ask(changed).reasons[0]
    stranger = Signer.from_seed(seed("stranger"))
    assert "unknown" in ask(receipt(signer=stranger)).reasons[0]
    claimed = {**receipt(signer=stranger), "kid": KEYS.signer.kid}
    assert "signature is wrong" in ask(claimed).reasons[0]
    junks: list[Any] = [{}, [], "x", {"kid": KEYS.signer.kid}, {**good, "body": None},
                        {**good, "signature": 7}, {**good, "body": {"a": 1.5}}]  # fmt: skip
    for junk in junks:
        assert not ask(junk).ok
    assert not ask(jwks={}).ok
    head = KEYS.signer.sign({"schema": "scrumple.log_head/1", "size": 1}).to_dict()
    assert ask(head).reasons == ("This is not a receipt for a decision",)


def test_it_loads_without_the_web_framework_or_a_database() -> None:
    code = (
        "import sys, scruple.net.check\n"
        "heavy = {'fastapi', 'pydantic', 'sqlalchemy', 'psycopg', 'numpy'}\n"
        "print(sorted(heavy & set(sys.modules)))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
