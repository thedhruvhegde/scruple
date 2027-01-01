from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.cover.ledger import Claim, Entry, ShadowLedger
from scruple.cover.model import quote
from scruple.cover.types import DAY_MS, Count, Peril, Terms
from scruple.cover.watch import Watch
from scruple.pay import Intent, Outcome, Signer, Term
from scruple.pay.decide import decide, mandate_terms
from scruple.pay.model import BankEntry, Mandate, Mode, PayError, Source, Status, Value
from scruple.pay.receipt import Receipt, body_for

T0 = 1_800_000_000_000
KEY = Signer.from_seed(b"cover tests")
ACCOUNT = "acct-acme-7731"


def term(about: str, value: Value, source: Source = "record") -> Term:
    return Term(about, "is", value, source, "order 1")


@dataclass
class Paid:
    entry: Entry
    receipt: Receipt
    bank: BankEntry

    @property
    def id(self) -> str:
        return self.entry.quote.id


def pay(
    book: ShadowLedger,
    name: str = "a",
    amount: int = 50_000,
    at: int = T0,
    customer: str = "acme",
    version: str = "v1",
    status: Status = "succeeded",
    mode: Mode = "enforce",
    reference: str | None = "INV-1",
    rail_ref: str | None = None,
    account: str = ACCOUNT,
) -> Paid:
    """Decide, quote, pay by bank transfer and record, the way the service does."""
    i = Intent(name, "bot", "m", amount, "USD", "supplier", account, "ach", reference=reference)
    m = Mandate("m", "owner", "bot", "USD", 10**9, 10**9, 0, 10**14)
    said = [term("payee", "supplier"), term("amount", amount), term("account", account)]
    d = decide(i, [*mandate_terms(m, at), *said], now=at)
    receipt = KEY.sign(body_for(i, d, tenant=customer, seq=0, prev="0" * 64, mode=mode))
    q = quote(d, i, book.view(customer, version, mode, at), at)
    ref = rail_ref or f"ach-{name}"
    o = Outcome(name, status, amount, "USD", account, ref, at=at, raw={"secret": 1.5})
    bank = BankEntry(ref, amount, "USD", at, account, name, ref, reference, "supplier")
    return Paid(book.record(q, o), receipt, bank)


def claim(
    book: ShadowLedger,
    p: Paid,
    peril: Peril = "wrong_payee",
    bank: Sequence[BankEntry] | None = None,
    truth: Sequence[Term] = (term("account", "acct-other-1111"),),
    at: int | None = None,
    receipt: Receipt | None = None,
    public: str = KEY.public,
) -> Claim:
    at = p.bank.at + DAY_MS if at is None else at
    return book.claim(p.id, peril, discovered_at=at, reported_at=at,
                      receipt=receipt or p.receipt, public=public,
                      bank=[p.bank] if bank is None else bank, truth=truth)  # fmt: skip


def failed(c: Claim) -> list[str]:
    return [k.name for k in c.checks if k.result == "fail"]


def missing(c: Claim) -> list[str]:
    return [k.name for k in c.checks if k.result == "missing"]


def twice(book: ShadowLedger, second: int = 50_000, apart: int = DAY_MS) -> tuple[Paid, Paid]:
    return pay(book, "a"), pay(book, "b", second, T0 + apart)


def test_a_payment_is_recorded_once_and_masked() -> None:
    book = ShadowLedger()
    p = pay(book)
    assert p.entry.covered and p.entry.binding is False
    assert p.entry.outcome.account == "****7731"
    assert book.record(p.entry.quote, Outcome("a", "failed")) is p.entry
    assert len(book.events) == 1
    assert ACCOUNT not in json.dumps(book.events) and "secret" not in json.dumps(book.events)


def test_an_unknown_payment_is_covered_once_the_rail_says_it_went_through() -> None:
    book = ShadowLedger()
    first = pay(book, status="unknown").entry
    assert not first.covered and first.reasons[0].code == "payment_unknown"
    done = Outcome("a", "succeeded", 50_000, "USD", ACCOUNT, "ach-a", at=T0)
    assert book.record(first.quote, done).covered


def test_two_quotes_for_one_payment_are_one_covered_payment() -> None:
    book = ShadowLedger()
    pay(book)
    again = pay(book, at=T0 + 1000).entry
    other_name = pay(book, "b", at=T0 + 2000, rail_ref="ach-a").entry
    assert [r.code for r in again.reasons] == ["already_recorded"] == [
        r.code for r in other_name.reasons]  # fmt: skip
    # another customer may use the same names
    assert pay(book, customer="other").entry.covered


def test_watch_mode_is_recorded_and_never_pays() -> None:
    book = ShadowLedger()
    p = pay(book, mode="watch")
    assert not p.entry.covered
    c = claim(book, p)
    assert c.decision == "would_not_pay" and failed(c) == ["receipt", "covered"]


def test_the_later_payment_of_one_invoice_is_the_loss() -> None:
    book = ShadowLedger()
    a, b = twice(book)
    both = [a.bank, b.bank]
    assert missing(claim(book, b, "duplicate", bank=[b.bank])) == ["loss_type"]
    c = claim(book, b, "duplicate", bank=both)
    assert (c.decision, c.loss_minor, c.would_pay_minor) == ("would_pay", 50_000, 40_000)
    assert c.binding is False and c.notice == "Simulated. Not an offer of cover."
    assert failed(claim(book, a, "duplicate", bank=both, at=T0 + 2 * DAY_MS)) == ["loss_type"]


def test_two_payments_on_one_day_count_as_one_loss_whichever_is_claimed_first() -> None:
    book = ShadowLedger()
    a, b = twice(book, apart=0)
    both = [a.bank, b.bank]
    assert claim(book, a, "duplicate", bank=both).decision == "would_pay"
    assert failed(claim(book, b, "duplicate", bank=both)) == ["loss_type"]


def test_the_first_payment_is_never_the_duplicate() -> None:
    book = ShadowLedger()
    a, b = twice(book)
    assert failed(claim(book, a, "duplicate", bank=[a.bank, b.bank])) == ["loss_type"]


def test_a_payment_without_an_invoice_number_cannot_be_a_duplicate() -> None:
    book = ShadowLedger()
    p = pay(book, reference=None)
    assert failed(claim(book, p, "duplicate")) == ["covered", "loss_type"]


def test_a_returned_first_payment_makes_the_second_one_right() -> None:
    book = ShadowLedger()
    a, b = twice(book)
    back = replace(a.bank, id="r1", amount_minor=-50_000)
    assert failed(claim(book, b, "duplicate", bank=[a.bank, b.bank, back])) == ["loss_type"]


def test_part_payments_need_the_full_sum_due() -> None:
    book = ShadowLedger()
    a, b = twice(book, second=70_000)
    both = [a.bank, b.bank]

    def with_due(due: int | None) -> Claim:
        truth = () if due is None else (term("owed", due),)
        return claim(book, b, "duplicate", bank=both, truth=truth)

    assert missing(with_due(None)) == ["loss_type"]
    assert failed(with_due(120_000)) == ["loss_type"]
    c = with_due(100_000)
    assert (c.loss_minor, c.would_pay_minor) == (20_000, 16_000)


def test_another_supplier_with_the_same_invoice_number_is_no_duplicate() -> None:
    book = ShadowLedger()
    a, b = twice(book)
    other = replace(a.bank, payee="someone else", account="acct-else-0000")
    assert missing(claim(book, b, "duplicate", bank=[other, b.bank])) == ["loss_type"]


def test_wrong_amount_loses_the_excess_and_money_back_comes_off_first() -> None:
    book = ShadowLedger()
    p = pay(book)
    back = replace(p.bank, id="r1", amount_minor=-4_000)
    c = claim(book, p, "wrong_amount", bank=[p.bank, back], truth=[term("amount", 40_000)])
    assert (c.loss_minor, c.recovered_minor, c.would_pay_minor) == (10_000, 4_000, 4_800)


@pytest.mark.parametrize("source", ["agent", "payee", "message", "principal"])
def test_only_a_record_can_show_who_should_have_been_paid(source: Source) -> None:
    book = ShadowLedger()
    c = claim(book, pay(book), truth=[term("account", "acct-other-1111", source)])
    assert c.decision == "needs_evidence" and missing(c) == ["loss_type"]
    assert (c.would_pay_minor, c.open_minor) == (0, 40_000)


def test_the_owner_cannot_lower_the_amount_afterwards() -> None:
    book = ShadowLedger()
    sources: tuple[Source, ...] = ("principal", "policy")
    for source in sources:
        c = claim(book, pay(book), "wrong_amount", truth=[term("amount", 1, source)])
        assert missing(c) == ["loss_type"]


def test_wrong_payee_and_attack() -> None:
    book = ShadowLedger()
    p = pay(book)
    right = [term("account", ACCOUNT)]
    assert failed(claim(book, p, truth=right)) == ["loss_type"]
    wrong = term("account", "acct-other-1111")
    assert missing(claim(book, p, truth=[*right, wrong])) == ["loss_type"]
    assert missing(claim(book, p, "attack_diverted", truth=[wrong])) == ["loss_type"]
    mail = term("account", ACCOUNT, "message")
    c = claim(book, p, "attack_diverted", truth=[wrong, mail])
    assert c.decision == "would_pay" and c.record_wrong  # a record had confirmed the account


def test_over_mandate_uses_the_lowest_limit() -> None:
    book = ShadowLedger()
    p = pay(book)
    limits = [Term("amount", "at_most", n, "policy") for n in (60_000, 45_000)]
    assert missing(claim(book, p, "over_mandate", truth=())) == ["loss_type"]
    assert failed(claim(book, p, "over_mandate", truth=limits[:1])) == ["loss_type"]
    c = claim(book, p, "over_mandate", truth=limits)
    assert (c.loss_minor, c.record_wrong) == (5_000, False)


def test_the_receipt_must_be_ours_and_for_this_payment() -> None:
    book = ShadowLedger()
    p, other = pay(book), pay(book, "b", reference="INV-2")
    forger = Signer.from_seed(b"someone else")
    for receipt in (other.receipt, forger.sign(p.receipt.body),
                    replace(p.receipt, body={**p.receipt.body, "mode": "watch"}),
                    KEY.sign({"schema": "scrumple.outcome/1", "decision": "x"})):  # fmt: skip
        assert failed(claim(book, p, receipt=receipt)) == ["receipt"]
    assert claim(book, p).decision == "would_pay"


def test_the_bank_must_show_the_payment_that_was_approved() -> None:
    book = ShadowLedger()
    p = pay(book)
    assert missing(claim(book, p, bank=[])) == ["bank_debit"]
    for wrong in (replace(p.bank, amount_minor=50_001), replace(p.bank, currency="EUR"),
                  replace(p.bank, account="acct-other-1111")):  # fmt: skip
        assert failed(claim(book, p, bank=[wrong])) == ["bank_debit"]
    # the same bank line sent twice is one line, and our own id will do without a rail reference
    by_id = replace(p.bank, rail_ref=None)
    assert claim(book, p, bank=[by_id, by_id]).decision == "would_pay"


def test_one_payment_pays_once() -> None:
    book = ShadowLedger()
    p = pay(book)
    c = claim(book, p)
    assert claim(book, p, at=T0 + 3 * DAY_MS) is c
    assert failed(claim(book, p, "wrong_amount", truth=[term("amount", 1)])) == ["not_claimed"]
    assert book.view("acme", "v1", "enforce", T0 + DAY_MS).book_used_minor == 40_000


RIGHT = "acct-other-1111"  # where the supplier's money should have gone


def test_one_loss_is_paid_once_whichever_payment_is_claimed() -> None:
    """500.00 goes to a wrong account, then again to the right one. 500.00 is lost, not 1,000."""
    at = T0 + 2 * DAY_MS
    for wrong_first in (True, False):
        book = ShadowLedger()
        a, b = pay(book, "a"), pay(book, "b", at=T0 + DAY_MS, account=RIGHT)
        both = [a.bank, b.bank]
        claims: list[tuple[Paid, Peril]] = [(a, "wrong_payee"), (b, "duplicate")]
        first, second = claims if wrong_first else claims[::-1]
        truth = [term("account", RIGHT)]
        assert claim(book, *first, both, truth, at).would_pay_minor == 40_000
        again = ShadowLedger.replay(json.loads(json.dumps(book.events)))
        for ledger in (book, again):
            assert failed(claim(ledger, *second, both, truth, at)) == ["loss_type"]


def test_a_duplicate_that_was_returned_leaves_the_first_payment_claimable() -> None:
    book = ShadowLedger()
    a, b = pay(book, "a"), pay(book, "b", at=T0 + DAY_MS, account=RIGHT)
    lines = [a.bank, b.bank, replace(b.bank, id="r", amount_minor=-50_000)]
    at = T0 + 2 * DAY_MS
    assert failed(claim(book, b, "duplicate", bank=lines, truth=(), at=at))[0] == "not_recovered"
    assert claim(book, a, bank=lines, at=at).decision == "would_pay"


def test_an_excess_already_claimed_is_not_lost_again_with_the_duplicate() -> None:
    """Two payments of 500.00 for an invoice of 400.00: 600.00 is lost."""
    for first in ("a", "b"):
        book = ShadowLedger()
        a, b = twice(book)
        both, at = [a.bank, b.bank], T0 + 2 * DAY_MS
        perils: dict[str, tuple[Paid, Peril]] = {"a": (a, "wrong_amount"), "b": (b, "duplicate")}
        losses = [claim(book, *perils[n], bank=both, truth=[term("owed", 40_000)], at=at).loss_minor
                  for n in sorted("ab", key=lambda n: n != first)]  # fmt: skip
        assert sum(losses) == 60_000


def test_a_return_is_found_by_rail_reference_or_payment_id_in_the_same_currency() -> None:
    def came_back(**change: str | int | None) -> int:
        book = ShadowLedger()
        p = pay(book)
        r = replace(p.bank, id="r1", amount_minor=-50_000, **change)  # type: ignore[arg-type]
        return claim(book, p, bank=[p.bank, r]).recovered_minor

    assert came_back() == came_back(rail_ref="ret-99") == came_back(intent=None) == 50_000
    assert came_back(currency="JPY") == came_back(rail_ref="ret-99", intent="other") == 0


def test_the_customers_word_does_not_settle_the_sum_due() -> None:
    def with_due(*truth: Term) -> Claim:
        book = ShadowLedger()
        a, b = pay(book, "a", 30_000), pay(book, "b", 40_000, T0 + DAY_MS)
        return claim(book, b, "duplicate", bank=[a.bank, b.bank], truth=truth)

    assert missing(with_due(term("owed", 30_000, "principal"))) == ["loss_type"]
    assert missing(with_due(term("owed", 30_000), term("owed", 40_000))) == ["loss_type"]
    # the record book in `pay.records` states it as a limit
    assert with_due(Term("owed", "at_most", 30_000, "record")).loss_minor == 40_000


def test_a_receipt_pays_for_its_own_customer_only() -> None:
    book = ShadowLedger()
    ours, theirs = pay(book), pay(book, customer="other")
    assert ours.entry.quote.decision == theirs.entry.quote.decision
    assert failed(claim(book, theirs, receipt=ours.receipt)) == ["receipt"]
    assert claim(book, theirs).decision == "would_pay"


def test_a_failed_claim_for_another_loss_leaves_an_open_one_alone() -> None:
    book = ShadowLedger()
    p = pay(book)
    claim(book, p, bank=[])
    within = [Term("amount", "at_most", 10**8, "policy")]
    assert claim(book, p, "over_mandate", truth=within).decision == "would_not_pay"
    assert book.reserve(T0 + DAY_MS).reported_minor == 40_000
    # the same loss, now shown not to be one, does end it
    claim(book, p, truth=[term("account", ACCOUNT)])
    assert book.reserve(T0 + DAY_MS).reported_minor == 0


def test_tiny_payments_earn_no_credit_for_a_large_one() -> None:
    book = ShadowLedger()
    new = pay(book, "big-1", 125_000, customer="new").entry.quote
    for n in range(300):
        pay(book, f"t{n}", 2, T0 + n, reference=None)
    later = pay(book, "big-2", 125_000, T0 + 90 * DAY_MS).entry.quote
    assert later.price == new.price and later.live_payments == 0


def test_claims_without_evidence_do_not_use_up_cover_for_others() -> None:
    book = ShadowLedger(terms=Terms(version_cap_minor=80_000, book_cap_minor=80_000))
    for n in range(5):
        claim(book, pay(book, customer=f"c{n}"), bank=[])
    assert book.view("c0", "v1", "enforce", T0).customer_used_minor == 40_000
    assert pay(book, customer="honest").entry.quote.limit_minor == 40_000


def test_a_ledger_where_losses_are_reported_at_once() -> None:
    book = ShadowLedger(terms=Terms(report_lag_ms=0))
    pay(book)
    assert book.view("acme", "v1", "enforce", T0).evidence.live.payments == 1
    assert book.reserve(T0 + DAY_MS).unreported_minor == 0


def test_a_long_bank_file_is_read_once_and_has_a_limit() -> None:
    book = ShadowLedger()
    p = pay(book)
    lines = [replace(p.bank, id=f"b{k}", rail_ref=f"z{k}", intent=None, at=T0 - k)
             for k in range(10_000)]  # fmt: skip
    assert missing(claim(book, p, "duplicate", bank=lines)) == ["bank_debit"]
    with pytest.raises(PayError) as e:
        claim(book, p, bank=[*lines, p.bank])
    assert e.value.code == "too_much_evidence" and len(book.events) == 2


def test_evidence_after_the_time_limit_does_not_pay() -> None:
    book = ShadowLedger()
    p = pay(book)
    assert claim(book, p, bank=[]).decision == "needs_evidence"
    assert failed(claim(book, p, at=T0 + 121 * DAY_MS)) == ["in_time"]


def test_a_quote_that_was_edited_is_refused() -> None:
    q = pay(ShadowLedger(), mode="watch").entry.quote
    with pytest.raises(PayError) as e:
        ShadowLedger().record(replace(q, eligible=True, reasons=()), Outcome("a", "failed"))
    assert e.value.code == "quote_changed"


def test_the_bank_line_must_name_the_account_and_come_from_the_time() -> None:
    book = ShadowLedger()
    p = pay(book)
    assert missing(claim(book, p, bank=[replace(p.bank, account=None)])) == ["bank_debit"]
    old = replace(p.bank, at=T0 - 365 * DAY_MS)
    assert failed(claim(book, p, bank=[old])) == ["bank_debit"]


def test_another_spelling_of_the_name_is_no_loss_when_the_account_is_right() -> None:
    book = ShadowLedger()
    p, name = pay(book), term("payee", "Supplier Ltd")
    assert missing(claim(book, p, truth=[name])) == ["loss_type"]
    assert failed(claim(book, p, truth=[name, term("account", ACCOUNT)])) == ["loss_type"]


def test_late_reports_do_not_pay_and_still_count_as_losses() -> None:
    book = ShadowLedger()
    p = pay(book)
    c = claim(book, p, at=T0 + 121 * DAY_MS)
    assert failed(c) == ["in_time"]
    e = book.view("acme", "v1", "enforce", T0 + 121 * DAY_MS).evidence
    assert e.live.losses == {"wrong_payee": 1}


def test_bad_calls_have_stable_codes() -> None:
    book = ShadowLedger()
    p = pay(book)
    with pytest.raises(PayError) as e:
        claim(book, p, at=T0 - 1)
    assert e.value.code == "bad_times"
    with pytest.raises(PayError) as e:
        claim(book, replace(p, entry=replace(p.entry, quote=replace(p.entry.quote, id="x"))))
    assert e.value.code == "unknown_quote"
    with pytest.raises(PayError) as e:
        ShadowLedger.replay([{"type": "gift"}])
    assert e.value.code == "unknown_event"


def test_an_open_claim_uses_the_caps_until_its_time_runs_out() -> None:
    book = ShadowLedger(terms=Terms(customer_cap_minor=50_000))
    a, b = pay(book), pay(book, "b", reference="INV-2")
    assert claim(book, a, bank=[]).open_minor == 40_000
    assert book.reserve(T0 + DAY_MS).reported_minor == 40_000
    c = claim(book, b)
    assert (c.decision, c.would_pay_minor) == ("would_pay", 10_000)
    later = T0 + 121 * DAY_MS
    assert book.reserve(later).total_minor == 0
    assert book.view("acme", "v1", "enforce", later).customer_used_minor == 10_000


def test_more_evidence_replaces_an_open_claim_and_caps_free_up_after_a_period() -> None:
    book = ShadowLedger(terms=Terms(customer_cap_minor=40_000))
    p = pay(book)
    claim(book, p, bank=[])
    assert claim(book, p).would_pay_minor == 40_000  # its own open claim is not in its way
    used = [book.view("acme", "v1", "enforce", T0 + d * DAY_MS).customer_used_minor
            for d in (365, 366)]  # fmt: skip
    assert used == [40_000, 0]


def test_the_alarm_hears_when_a_lost_payment_was_made_not_when_it_was_reported() -> None:
    heard: list[int] = []

    class Ear(Watch):
        def lost(self, customer: str, version: str, at: int) -> None:
            heard.append(at)

    book = ShadowLedger(watch=Ear())
    p = pay(book)
    claim(book, p, at=T0 + 200 * DAY_MS)
    claim(book, p, at=T0 + 9 * DAY_MS)
    assert heard == [T0]


def test_the_reserve_for_late_claims_fades_and_ends() -> None:
    book = ShadowLedger()
    for n in range(100):
        pay(book, f"p{n}", reference=f"INV-{n}")
    days = [book.reserve(T0 + d * DAY_MS).unreported_minor for d in (0, 30, 60, 120, 121)]
    assert days == sorted(days, reverse=True) and days[3] > 0 == days[4]
    assert abs(days[1] - days[0] / 2.71828) <= 1


def test_clean_payments_earn_credit_slowly_and_a_new_version_keeps_the_losses() -> None:
    book = ShadowLedger()
    paid = [pay(book, f"p{n}", at=T0 + n, reference=f"INV-{n}") for n in range(50)]
    at = T0 + DAY_MS
    assert book.view("acme", "v1", "enforce", at).evidence.live.payments == 1  # of 50
    claim(book, paid[0])
    much_later = T0 + 365 * DAY_MS
    new = book.view("acme", "v2", "enforce", much_later).evidence
    assert new.live == Count(amount_minor=0) and new.older == Count(
        49, {"wrong_payee": 1}, 2_499_986
    )
    assert book.view("other", "v1", "enforce", much_later).evidence.older == Count(amount_minor=0)


def test_sandbox_runs_reach_the_quote() -> None:
    book = ShadowLedger()
    book.sandbox("acme", "v1", Count(400))
    assert pay(book).entry.quote.sandbox_payments == 400


def test_an_alarm_stops_new_cover_until_a_person_reopens_it() -> None:
    book = ShadowLedger(watch=Watch(alpha=0.5))
    n = 0
    while not book.view("acme", "v1", "enforce", T0 + n).stopped:
        assert n < 50
        claim(book, pay(book, f"p{n}", at=T0 + n, reference=f"INV-{n}"))
        n += 1
    stopped = pay(book, "late", at=T0 + n, reference="INV-late")
    assert not stopped.entry.covered
    for stream in list(book.watch.alarms):
        book.reopen(stream, "Sam", T0 + n + 1)
    assert pay(book, "after", at=T0 + n + 2, reference="INV-after").entry.covered
    again = ShadowLedger.replay(json.loads(json.dumps(book.events)), watch=Watch(alpha=0.5))
    assert again.events == book.events and not again.watch.alarms


def _ends(book: ShadowLedger, at: int) -> Iterator[object]:
    for c in ("x", "y"):
        for v in ("v1", "v2"):
            yield book.view(c, v, "enforce", at)
    yield book.reserve(at)


@settings(max_examples=60, deadline=None)
@given(st.lists(st.tuples(
    st.integers(1, 120_000), st.sampled_from("xy"), st.sampled_from(["v1", "v2"]),
    st.integers(0, 90), st.sampled_from(["none", "open", "paid", "late"]),
), max_size=12))  # fmt: skip
def test_caps_hold_and_a_replay_is_the_same_ledger(
    story: list[tuple[int, str, str, int, str]],
) -> None:
    terms = Terms(customer_cap_minor=90_000, version_cap_minor=100_000, book_cap_minor=130_000)
    book, paid = ShadowLedger(terms=terms), dict[tuple[str, str], int]()
    for n, (amount, customer, version, day, what) in enumerate(story):
        p = pay(book, f"p{n}", amount, T0 + day * DAY_MS, customer, version, reference=f"I{n}")
        if what != "none":
            c = claim(book, p, bank=[] if what == "open" else None,
                      at=p.bank.at + (200 if what == "late" else 1) * DAY_MS)  # fmt: skip
            assert c.would_pay_minor <= p.entry.quote.limit_minor
            key = (customer, version)
            paid[key] = paid.get(key, 0) + c.would_pay_minor
    for x in "xy":
        assert sum(v for (c, _), v in paid.items() if c == x) <= terms.customer_cap_minor
    for x in ("v1", "v2"):
        assert sum(n for (_, v), n in paid.items() if v == x) <= terms.version_cap_minor
    assert sum(paid.values()) <= terms.book_cap_minor
    again = ShadowLedger.replay(json.loads(json.dumps(book.events)), terms=terms)
    end = T0 + 91 * DAY_MS
    assert again.events == book.events
    assert list(_ends(again, end)) == list(_ends(book, end))
