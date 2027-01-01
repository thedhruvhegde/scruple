"""Bugs found by the differential runs, each as the smallest case that shows it. They fail until
the code they name is fixed. `J-D` numbers are those of the findings note."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import cast

import pytest

from scruple.net.model import Caller
from scruple.pay import Intent, Outcome, PayError, Term, decide
from scruple.proving.bank import Bank, Crash, Fault
from scruple.proving.differential import Remote, memory, service
from scruple.proving.languages import disagreements
from scruple.proving.trace import BILL, MANDATE, Make
from scruple.world.types import START

BIG = replace(BILL, id="big", amount_minor=60_000, reference="PO-2")


@pytest.fixture(scope="module")
def company(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Callable[[], Make]]:
    with service(tmp_path_factory.mktemp("net")) as sign_up:
        yield sign_up


def remote(company: Callable[[], Make], bank: Bank) -> Remote:
    return cast(Remote, company()(MANDATE, bank, lambda: START))


def test_a_revoked_mandate_pays_nothing_more(company: Callable[[], Make]) -> None:
    """J-D1. A payment that failed is asked for again after the owner revoked the mandate. The
    service repeats its old yes, because it has an outcome, and the client then pays."""
    bank = Bank(lambda: START, {0: "decline"})
    pay = remote(company, bank)
    assert not pay.pay(BILL).paid
    pay.net.revoke(Caller(pay.tenant, "owner"), MANDATE.id)
    assert pay.pay(BILL).decision.verdict == "stop"
    assert bank.moved == []


def test_an_expired_mandate_pays_nothing_more(company: Callable[[], Make]) -> None:
    """J-D1, by the clock instead: as `Scrumple` says in the same place."""
    at = [START]
    for make in (memory(), company()):
        at[0] = START
        bank = Bank(lambda: at[0], {0: "decline"})
        pay = make(replace(MANDATE, valid_until=START + 1_000), bank, lambda: at[0])
        pay.pay(BILL)
        at[0] += 86_400_000
        pay.pay(BILL)
        assert bank.moved == []


def test_a_bank_that_forgot_a_payment_is_not_asked_to_make_it_again(
    company: Callable[[], Make],
) -> None:
    """J-D2. The bank called the payment pending, and the service was told. The bank then forgets
    it. `Scrumple` keeps to the last word it has. `RemoteScrumple` cannot read the service's,
    because `said_by` in it is no field of `Outcome`, and sends the money a second time."""
    for make in (memory(), company()):
        bank = Bank(lambda: START, {0: "pending", 1: "forget"})
        pay = make(MANDATE, bank, lambda: START)
        for _ in range(2):
            pay.pay(BILL)
        assert [m.amount_minor for m in bank.moved] == [10_000]


def test_a_retry_hears_what_the_service_was_told(company: Callable[[], Make]) -> None:
    """J-D2. The bank took 150.00 for 100.00 and the service knows it. When the bank does not
    answer a retry, the client says 100.00 was paid and shows no difference."""
    bank = Bank(lambda: START, {0: "more", 1: "lost_before"})
    pay = remote(company, bank)
    first = pay.pay(BILL)
    again = pay.pay(BILL)
    assert first.outcome and again.outcome
    assert again.outcome.amount_minor == first.outcome.amount_minor == 15_000
    assert [d.kind for d in again.differences] == ["more_than_approved"]


def test_a_payment_that_was_voided_in_flight_is_not_forgotten() -> None:
    """J-D3. One process sends a payment while another voids it, and the first dies before it
    hears the answer. Another payment takes the room. Asking for the first again then answers
    "stop", and nobody is told that its money has left."""
    clients = memory()

    class Busy(Bank):
        def pay(self, intent: Intent) -> Outcome:
            if intent.id == "big" and not self.moved:
                other.void("big")
            return super().pay(intent)

    bank = Busy(lambda: START, {1: "crash_after"})
    mandate = replace(MANDATE, total_minor=60_000)
    mine, other = (clients(mandate, bank, lambda: START) for _ in range(2))
    with pytest.raises(Crash):
        mine.pay(BIG)
    assert other.pay(BILL).paid
    after = other.pay(BIG)
    assert after.outcome is not None and after.outcome.status == "succeeded"


def test_a_decision_is_the_same_in_every_process() -> None:
    """J-D4. Two accounts of one length that overlap in a sentence are masked in the order of a
    set of strings, which Python changes from one process to the next."""
    code = (
        "from scruple.pay import *; i = Intent('a', 'x', 'm', 1, 'USD', 'p', '121');"
        "t = Term('account', 'is', '212', 'record', text='Pay 21212');"
        "print(decide(i, [t], now=1).id)"
    )
    said = {subprocess.run([sys.executable, "-c", code], env={"PYTHONHASHSEED": seed},
                           capture_output=True, text=True, check=True).stdout
            for seed in "1234"}  # fmt: skip
    assert len(said) == 1


def test_an_account_with_a_hard_space_is_masked() -> None:
    """J-D5. A term with a list of accounts and no sentence of its own is shown as Python
    prints the list. A no-break space, as copied from a PDF, is printed as an escape, so the
    account is not found in the text and goes into the signed receipt in full."""
    account = "GB99\u00a00000\u00a01111\u00a02222"
    d = decide(BILL, [Term("account", "in", (account,), "record")], now=START)
    assert "1111" not in d.findings[0].text


def test_a_void_does_not_freeze_a_stopped_payment(company: Callable[[], Make]) -> None:
    """J-D6. Voiding a payment that was stopped and never sent makes "stopped" the answer for
    good, also after the owner has put right what was wrong."""
    pay = remote(company, Bank(lambda: START))
    owner = Caller(pay.tenant, "owner")
    small = replace(MANDATE, total_minor=5_000)
    pay.net.put_mandate(owner, small)
    assert pay.pay(BILL).decision.verdict == "stop"
    pay.void(BILL.id)
    pay.net.put_mandate(owner, MANDATE)
    assert pay.pay(BILL).paid


@pytest.mark.parametrize("sign", ["\U000141de", "\U0001ccf4"])
def test_new_characters_give_one_decision(sign: str) -> None:
    """J-D7. A reason that prints a list escapes the characters its language does not know yet.
    Python 3.12 knows Unicode 15 and Node 22 knows 16, so the id of the decision differs. So it
    does between two versions of Python."""
    term = {"about": "payee", "relation": "in", "value": [sign], "source": "record"}
    intent = {"id": "a", "agent": "x", "mandate": "m", "amount_minor": 1, "currency": "USD",
              "payee": "oak", "lines": [], "facts": {}}  # fmt: skip
    assert disagreements([{"intent": intent, "terms": [term], "now": START}]) == []


def test_half_an_emoji_in_a_term_is_no_reason_to_raise() -> None:
    """J-D8. A seller's claim about the account is half an emoji. Python ignores the claim.
    TypeScript cuts the other emoji in the sentence in two, and then `decide` throws."""
    term = {"about": "account", "relation": "is", "value": "\ud83d", "source": "payee",
            "text": "Thanks \U0001f600"}  # fmt: skip
    intent = {"id": "a", "agent": "x", "mandate": "m", "amount_minor": 1, "currency": "USD",
              "payee": "oak", "lines": [], "facts": {}}  # fmt: skip
    assert disagreements([{"intent": intent, "terms": [term], "now": START}]) == []


@pytest.mark.parametrize("first", ["pending", None])
def test_a_payment_that_reached_the_bank_is_not_voided_when_the_bank_forgets_it(
    company: Callable[[], Make], first: Fault | None
) -> None:
    """J-D9. The service was told that the bank has the payment. The bank then forgets it, and
    the agent voids it and pays again. `Scrumple` refuses the void. Over the service it was
    signed as never sent, and a pending payment was then made a second time."""
    faults: dict[int, Fault] = {1: "forget"}
    if first:
        faults[0] = first
    for make in (memory(), company()):
        bank = Bank(lambda: START, faults)
        pay = make(MANDATE, bank, lambda: START)
        pay.pay(BILL)
        with pytest.raises(PayError, match="had this payment"):
            pay.void(BILL.id)
        pay.pay(BILL)
        assert [m.amount_minor for m in bank.moved] == [10_000]


def test_a_lost_request_is_not_sent_after_the_mandate_ended(company: Callable[[], Make]) -> None:
    """J-D10. What is left of J-D1. The request never reached the bank and nobody knows it, so the
    outcome is `unknown`. The mandate runs out. `Scrumple` stops. The service repeats its old yes,
    the bank says that it knows no such payment, and the client then makes it."""
    at = [START]
    for make in (memory(), company()):
        at[0] = START
        bank = Bank(lambda: at[0], {0: "lost_before", 1: "lost_before"})
        pay = make(replace(MANDATE, valid_until=START + 1_000), bank, lambda: at[0])
        first = pay.pay(BILL)
        assert first.outcome is not None and first.outcome.status == "unknown"
        at[0] += 86_400_000
        pay.pay(BILL)
        assert bank.moved == []
