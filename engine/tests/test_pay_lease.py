"""Budget leases: whatever the holder does, the mandate's total holds."""

from __future__ import annotations

import copy
import os
import pickle
import threading
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.pay import (
    Intent,
    Line,
    Mandate,
    MemoryStore,
    PayError,
    Policy,
    Scrumple,
    Signer,
    Term,
    canonical,
    digest,
    verify_chain,
)
from scruple.pay import lease as lease_module
from scruple.pay.lease import Closing, Lease, LeaseAuthority, verify_lease
from scruple.pay.lease_holder import LocalSpender, Refusal, Ticket, matches_log
from scruple.pay.log import Batch, Batcher, check_proof

NOW = 1_800_000_000_000
M = Mandate("m1", "acme", "buyer", "USD", 50, 1_000, NOW - 1, NOW + 10**9)
SHOPS = {"api": "acct_api", "maps": "acct_maps"}


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> int:
        return self.t


class Book:
    """Knows two suppliers and their accounts."""

    extra: tuple[Term, ...] = ()

    def terms(self, i: Intent) -> tuple[Term, ...]:
        if i.payee not in SHOPS:
            return ()
        return (Term("payee", "is", i.payee, "record", "vendors"),
                Term("account", "is", SHOPS[i.payee], "record", "vendors"),
                *self.extra)  # fmt: skip


class Desk:
    """One authority, one clock and as many holders as a test wants."""

    def __init__(self, mandate: Mandate = M, **kw: Any) -> None:
        self.clock, self.store, self.book, self.mandate = Clock(), MemoryStore(), Book(), mandate
        self.owner = {mandate.id: mandate}  # what the owner allows now
        self.boss = LeaseAuthority(
            self.store, self.owner.get, facts=[self.book], now=self.clock, **kw
        )

    def grant(self, holder: Signer, **kw: Any) -> Lease:
        terms: dict[str, Any] = {"payees": SHOPS, "limit_minor": 100, "per_payment": 50}
        return self.boss.grant(self.mandate.id, holder_key=holder.public, **(terms | kw))

    def holder(self, source: Any = None, log: Batcher | None = None,
               refill_at: int | None = None, **kw: Any) -> LocalSpender:  # fmt: skip
        key = Signer()
        return LocalSpender(self.grant(key, **kw), key, authority_key=self.boss.signer.public,
                            source=source, log=log, refill_at=refill_at,
                            now=self.clock)  # fmt: skip

    def spent(self) -> int:
        """Everything that counts against the mandate now."""
        probe = Intent("probe", "buyer", "m1", 1, "USD", "x", scale=self.mandate.scale)
        terms = self.store.terms(self.mandate, probe, self.clock())
        left = next(t.value for t in terms if t.about == "amount")
        assert isinstance(left, int)
        return self.mandate.total_minor - left


def ok(x: Ticket | Refusal) -> Ticket:
    assert isinstance(x, Ticket), x
    return x


def no(x: Ticket | Refusal) -> tuple[str, str]:
    assert isinstance(x, Refusal), x
    return x.code, x.then


def refused(code: str) -> Any:
    return pytest.raises(PayError, check=lambda e: e.code == code)


def signed(closing: Closing, key: Signer) -> Closing:
    return replace(closing, signature=key.sign(closing.body()).signature)


def clone(s: LocalSpender) -> LocalSpender:
    """What a container snapshot does: the same memory, running twice."""
    other = object.__new__(LocalSpender)
    other.__dict__.update({
        k: copy.copy(v) if isinstance(v, (dict, list)) else v for k, v in s.__dict__.items()
    })  # fmt: skip
    other._lock, other._slow = threading.Lock(), threading.RLock()
    return other


# --- granting ------------------------------------------------------------------------------


def test_a_lease_takes_its_money_from_the_same_budget_as_ordinary_payments() -> None:
    d = Desk()
    lease = d.grant(Signer(), limit_minor=900)
    assert verify_lease(lease, d.boss.signer.public)
    assert d.spent() == 900
    assert d.boss.exposure("m1") == 900
    full = Scrumple(M, facts=[d.book], store=d.store, now=d.clock)
    pay = Intent("p", "buyer", "m1", 50, "USD", "api", "acct_api", "stablecoin")
    assert full.authorize(pay).decision.approved
    assert full.authorize(replace(pay, id="p2")).decision.approved
    assert not full.authorize(replace(pay, id="p3")).decision.approved
    with refused("state_amount"):
        d.grant(Signer(), limit_minor=1)


@pytest.mark.parametrize(
    ("change", "terms", "code"),
    [
        ({"max_payments": 5}, {}, "lease_count"),
        ({"per_payment_minor": 49}, {}, "lease_payee"),
        ({"ask_over_minor": 49}, {}, "lease_payee"),
        ({"plans": ("monthly",)}, {}, "lease_payee"),
        ({"blocked_payees": ("maps",)}, {}, "lease_payee"),
        ({"rails": ("card",)}, {}, "lease_payee"),
        ({"valid_until": NOW}, {}, "lease_payee"),
        ({}, {"payees": {"stranger": "acct_x"}}, "lease_payee"),
        ({}, {"payees": {"api": "acct_other"}}, "lease_payee"),
        ({}, {"payees": {"api": ""}}, "lease_payee"),
        ({}, {"payees": {}}, "lease_terms"),
        ({}, {"per_payment": 5_001, "scale": 2}, "lease_payee"),  # 50.01 rounds up to 51
        ({}, {"limit_minor": 0}, "lease_terms"),
        ({}, {"per_payment": 1.5}, "lease_terms"),
        ({}, {"scale": 18}, "lease_terms"),  # amounts JSON readers would round
        ({}, {"id": ""}, "lease_terms"),
        ({}, {"payees": {"api": "4242 4242 4242 4242"}}, "card_number"),
    ],
)
def test_a_lease_is_refused_when_its_risk_cannot_be_settled_now(
    change: dict[str, Any], terms: dict[str, Any], code: str
) -> None:
    d = Desk(replace(M, **change))
    with refused(code):
        d.grant(Signer(), **terms)
    assert d.spent() == 0


def test_a_fixed_price_cannot_be_leased_because_smaller_payments_would_be_wrong() -> None:
    d = Desk()
    d.book.extra = (Term("amount", "is", 50, "record", "order 7"),)
    with refused("lease_payee"):
        d.grant(Signer())


def test_the_same_lease_is_never_issued_twice() -> None:
    d = Desk()
    key = Signer()
    d.grant(key, id="L")
    with refused("lease_exists"):
        d.grant(key, id="L")
    d.store.release("L")
    d.boss._leases.clear()  # as after a restart
    with refused("lease_exists"):
        d.grant(key, id="L")
    assert d.spent() == 0


@pytest.mark.parametrize("rail", ["wire", "rtp", "fednow"])
def test_a_rail_that_cannot_be_undone_is_not_leased(rail: str) -> None:
    with refused("lease_rail"):
        Desk().grant(Signer(), rail=rail)


def test_a_lease_from_another_tenant_of_the_same_signer_gets_nothing() -> None:
    a = Desk()
    b = Desk()
    b.boss.signer = a.boss.signer
    lease = a.grant(Signer())
    for asked in (b.boss.renew, b.boss.reclaim):
        b.clock.t = NOW + 10**6
        with refused("unknown_lease"):
            asked(lease)
    assert not b.boss.live(lease)
    b.grant(Signer(), id=lease.id)  # not even if that id is in use there
    with refused("unknown_lease"):
        b.boss.renew(lease)
    assert b.spent() == 100


# --- spending ------------------------------------------------------------------------------


def test_spending_chains_signed_records_anyone_can_check() -> None:
    d = Desk(replace(M, currency="USD"))
    got: list[Batch] = []
    signer = Signer()
    s = d.holder(log=Batcher(signer, "log", got.append), scale=2, per_payment=500)
    tickets = [ok(s.spend("api", 10 + n, f'id "{n}" \u00e9\u2028\x01')) for n in range(3)]
    s.tick()
    assert verify_chain([b.head for b in got], signer.public) is None
    assert s.left == 10_000 - 33
    for n, t in enumerate(tickets):
        proof = got[0].proof(t.position)
        assert check_proof(proof, signer.public)
        assert proof.record == canonical({
            "account": "****_api", "amount": 10 + n, "at": NOW, "currency": "USD",
            "id": t.id, "lease": t.lease, "n": n + 1, "payee": "api", "scale": 4,
        })  # fmt: skip
    (closing,) = s.close()
    assert closing.head == tickets[-1].head.hex()
    assert matches_log(closing, got)
    assert not matches_log(replace(closing, used=0), got)
    assert not matches_log(closing, [*got, *got])
    assert not matches_log(closing, [])


def test_a_repeat_gets_the_same_ticket_and_never_a_second_charge() -> None:
    d = Desk()
    s = d.holder()
    first = ok(s.spend("api", 50, "a"))
    again = ok(s.spend("api", 50, "a"))
    assert first.fresh
    assert again == replace(first, fresh=False)
    assert no(s.spend("api", 49, "a")) == ("id_reused", "never")
    assert no(s.spend("maps", 50, "a")) == ("id_reused", "never")
    assert s.left == 50
    s.close()
    assert not ok(s.spend("api", 50, "a")).fresh
    assert no(s.spend("api", 50, "b")) == ("closed", "full")


@pytest.mark.parametrize(
    ("payee", "amount", "id", "code"),
    [
        ("stranger", 1, "x", "payee"),
        (["api"], 1, "x", "payee"),
        ("api", 0, "x", "amount"),
        ("api", -5, "x", "amount"),
        ("api", True, "x", "amount"),
        ("api", 1.0, "x", "amount"),
        ("api", 51, "x", "over_cap"),
        ("api", 1, "", "bad_id"),
        ("api", 1, "x" * 129, "bad_id"),
        ("api", 1, 7, "bad_id"),
        ("api", 1, "\ud800", "bad_id"),
        ("api", 1, "4242424242424242", "bad_id"),
    ],
)
def test_what_a_lease_refuses(payee: Any, amount: Any, id: Any, code: str) -> None:
    s = Desk().holder()
    assert no(s.spend(payee, amount, id))[0] == code
    assert s.left == 100


def test_the_count_and_the_balance_run_out() -> None:
    d = Desk()
    s = d.holder(max_count=2)
    ok(s.spend("api", 1, "a"))
    ok(s.spend("api", 1, "b"))
    assert no(s.spend("api", 1, "c")) == ("over_count", "full")
    s = d.holder()
    ok(s.spend("api", 50, "a"))
    ok(s.spend("api", 49, "b"))
    assert no(s.spend("api", 2, "c")) == ("empty", "full")
    ok(s.spend("api", 1, "d"))


def test_the_clock_forward_ends_a_lease_and_back_does_not_revive_it() -> None:
    d = Desk()
    s = d.holder()
    d.clock.t = NOW - 2_001
    assert no(s.spend("api", 1, "a")) == ("not_yet", "full")
    d.clock.t = NOW - 2_000  # as far behind the authority as a clock may be
    ok(s.spend("api", 1, "behind"))
    d.clock.t = NOW + 60_000
    assert no(s.spend("api", 1, "b")) == ("expired", "full")
    d.clock.t = NOW + 1
    assert no(s.spend("api", 1, "c")) == ("expired", "full")


def test_a_lease_never_outlives_its_mandate() -> None:
    d = Desk(replace(M, valid_until=NOW + 5))
    assert d.grant(Signer()).not_after == NOW + 5


@pytest.mark.parametrize("ttl_ms", [999, 600_001])
def test_a_lease_is_neither_shorter_than_a_tick_nor_longer_than_a_decision(ttl_ms: int) -> None:
    with refused("lease_terms"):
        Desk().grant(Signer(), ttl_ms=ttl_ms)


PLAIN = Intent("i", "buyer", "m1", 5, "USD", "api", "acct_api", "stablecoin", purpose="tiles")


def test_an_intent_passes_only_if_the_lease_covers_every_detail() -> None:
    d = Desk()
    s = d.holder(scale=3, per_payment=50_000)
    t = ok(s.spend_intent(PLAIN))
    assert (t.amount, t.id) == (5_000, "i")
    assert not ok(s.spend_intent(replace(PLAIN, made_at=9, scale=2))).fresh
    for change in (
        {"reference": "INV-1"}, {"lines": (Line("x"),)}, {"plan": "monthly"}, {"agent": "other"},
        {"mandate": "m2"}, {"currency": "EUR"}, {"account": "acct_x"}, {"account": None},
        {"rail": "card"}, {"facts": {"region": "eu"}}, {"scale": 6}, {"payee": "stranger"},
    ):  # fmt: skip
        assert no(s.spend_intent(replace(PLAIN, id="j", **change)))[0] == "needs_full_check"
        # an id that was paid here must not be paid again by the full decision
        assert no(s.spend_intent(replace(PLAIN, **change))) == ("id_reused", "never")


def test_a_mandate_in_micro_units_keeps_its_scale() -> None:
    d = Desk(replace(M, scale=6))
    s = d.holder()
    assert no(s.spend_intent(PLAIN))[0] == "needs_full_check"
    assert ok(s.spend_intent(replace(PLAIN, scale=6))).amount == 5


def test_two_threads_share_the_last_units() -> None:
    s = Desk().holder(scale=2, per_payment=7)
    won: list[int] = []

    def run(me: int) -> None:
        for n in range(1_500):
            if isinstance(s.spend("api", 7, f"{me}-{n}"), Ticket):
                won.append(7)

    threads = [threading.Thread(target=run, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(won) == 10_000 // 7 * 7
    assert s.left == 10_000 - sum(won)


# --- refills, closing and revoking -----------------------------------------------------------


def test_a_refill_arrives_before_the_lease_runs_out_and_the_old_one_is_closed() -> None:
    d = Desk()
    s = d.holder(d.boss)
    for n in range(7):
        ok(s.spend("api", 10, f"a{n}"))
    s.tick()
    assert s.error is None
    assert s.left == 130
    assert d.spent() == 200
    ok(s.spend("api", 50, "b"))  # does not fit in the last 30, so the new lease pays
    assert s.left == 50
    assert not ok(s.spend("api", 10, "a0")).fresh  # the lease before is still remembered
    s.tick()
    assert d.spent() == 70 + 100
    s.close()
    assert s.error is None
    assert d.spent() == 120
    assert d.boss.exposure("m1") == 0


def test_an_empty_budget_is_not_asked_for_on_every_tick() -> None:
    d = Desk(replace(M, total_minor=150))
    s = d.holder(d.boss, refill_at=100)
    s.tick()
    assert isinstance(s.error, PayError)
    assert s.error.code == "state_amount"
    renew = d.boss.renew
    asked: list[Lease] = []
    d.boss.renew = lambda x: asked.append(x) or renew(x)  # type: ignore[method-assign,assignment,func-returns-value]
    s.tick()
    assert asked == []
    d.clock.t += 250
    s.tick()
    assert len(asked) == 1


def test_an_idle_lease_is_renewed_or_handed_back_when_it_ends() -> None:
    d = Desk()
    s = d.holder(d.boss)
    d.clock.t += 50_000
    s.tick()  # near the end of its time, so the next one is fetched
    assert s.left == 200
    d.clock.t += 20_000
    s.tick()
    assert s.left == 100
    ok(s.spend("api", 1, "a"))
    d.clock.t += 10**9  # past the end of the mandate: no renewal, and nothing stays held
    s.tick()
    assert s.left == 0
    assert d.spent() == 1


def test_an_unused_spare_lease_that_ends_is_handed_back() -> None:
    d = Desk()
    s = d.holder(d.boss, refill_at=100)
    s.tick()
    s._until += 10**9  # a current lease that outlives the spare
    d.clock.t += 60_000
    assert no(s.spend("api", 51, "a"))[0] == "over_cap"
    s.tick()
    assert d.spent() == 200
    for i in "abc":  # the third needs a spare that is still good
        ok(s.spend("api", 50, i))


def test_a_spare_lease_that_ended_is_not_spent() -> None:
    d = Desk()
    s = d.holder(d.boss, refill_at=100)
    s.tick()
    d.clock.t += 60_000
    assert no(s.spend("api", 1, "a"))[0] == "expired"


def test_a_payment_larger_than_a_whole_lease_is_refused_even_with_a_spare() -> None:
    d = Desk()
    s = d.holder(d.boss, refill_at=100, limit_minor=20)
    s.tick()
    assert no(s.spend("api", 21, "a"))[0] == "over_cap"
    assert s.left == 40


def test_a_revocation_arrives_with_the_next_tick() -> None:
    d = Desk()
    s = d.holder(d.boss)
    ok(s.spend("api", 10, "a"))
    assert d.boss.exposure("m1") == 100
    del d.owner["m1"]
    ok(s.spend("api", 10, "b"))  # the price of not asking: at most the lease
    s.tick()
    assert no(s.spend("api", 10, "c")) == ("revoked", "full")
    assert d.spent() == 20
    with refused("revoked"):
        d.grant(Signer())


def test_a_revocation_reaches_holders_of_every_authority_over_the_store() -> None:
    """Two web workers, or the same one before and after a restart."""
    d = Desk()
    s = d.holder(d.boss)
    other = LeaseAuthority(d.store, d.owner.get, d.boss.signer, facts=[d.book], now=d.clock)
    s._source = other
    s.tick()
    assert (s.error, s.left) == (None, 100)
    del d.owner["m1"]
    s.tick()
    assert no(s.spend("api", 10, "c"))[0] == "revoked"
    assert d.spent() == 0


def test_a_changed_mandate_replaces_the_leases_under_the_old_one() -> None:
    d = Desk()
    s = d.holder(d.boss, refill_at=100)
    s.tick()
    ok(s.spend("api", 10, "a"))
    d.owner["m1"] = replace(M, version=2, total_minor=110)
    s.tick()  # both old leases end, and there is room for just one new one
    assert (s.error, s.left, d.spent()) == (None, 100, 110)
    assert ok(s.spend("api", 10, "b")).fresh
    d.owner["m1"] = replace(M, version=3, blocked_payees=("api",))
    s.tick()
    assert isinstance(s.error, PayError)
    assert s.error.code == "lease_payee"
    assert s.left == 0
    d.owner["m1"] = replace(M, version=4)
    d.clock.t += 250
    s.tick()
    assert s.left == 100


def test_a_payee_whose_account_changed_is_not_paid_at_the_old_one() -> None:
    d = Desk()
    s = d.holder(d.boss, refill_at=100)
    d.book.extra = (Term("account", "is", "acct_new", "record", "vendors"),)
    s.tick()
    assert isinstance(s.error, PayError)
    assert s.error.code == "lease_payee"
    assert no(s.spend("api", 10, "a"))[0] == "empty"
    assert d.spent() == 0


def test_releasing_the_reservation_of_a_live_lease_ends_the_lease() -> None:
    d = Desk()
    s = d.holder(d.boss, limit_minor=1_000)
    ok(s.spend("api", 50, "a"))
    d.store.release(s._lease.id)
    s.tick()
    assert s.left == 0
    assert d.spent() == 50
    s.close()


def test_a_clock_that_jumps_ahead_is_reported_and_does_not_flood_the_store() -> None:
    d = Desk()
    key = Signer()
    mine = Clock()
    s = LocalSpender(d.grant(key), key, authority_key=d.boss.signer.public, source=d.boss,
                     now=mine)  # fmt: skip
    mine.t += 10**9
    s.tick()
    assert isinstance(s.error, PayError)
    assert s.error.code == "clock_ahead"
    mine.t = NOW
    for _ in range(50):
        s.tick()
    assert len(d.store._by) == 2
    assert d.spent() == 0


def test_payments_stop_when_their_records_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("scruple.pay.lease_holder.MAX_WAITING", 3)
    full = [True]

    def sink(_: Batch) -> None:
        if full[0]:
            raise OSError("disk full")

    s = Desk().holder(log=Batcher(Signer(), "log", sink))
    for n in range(3):
        ok(s.spend("api", 1, f"a{n}"))
        s.tick()
    assert no(s.spend("api", 1, "b")) == ("log_full", "full")
    full[0] = False
    s.tick()
    ok(s.spend("api", 1, "b"))


def test_close_stops_payments_before_it_waits_for_the_authority() -> None:
    d = Desk()
    asked, answer, heard = threading.Event(), threading.Event(), list[bool]()
    source = Flaky(d.boss)

    def slow(_: Lease) -> bool:
        asked.set()
        heard.append(answer.wait(5))
        return True

    source.live = slow  # type: ignore[method-assign,assignment]
    s = d.holder(source)
    s.start(1)
    assert asked.wait(10)
    t = threading.Thread(target=s.close)
    t.start()
    while s._stopped is None:  # close has begun, and is waiting for `slow`
        pass
    assert no(s.spend("api", 1, "a")) == ("closed", "full")
    answer.set()
    t.join()
    assert heard[0]  # so the payment was refused while close was still waiting


class Flaky:
    """A source that can be cut off, and can lose its replies."""

    def __init__(self, boss: LeaseAuthority) -> None:
        self.boss, self.down, self.lose, self.last = boss, False, False, None

    def _do(self, f: Any, x: Any) -> Any:
        if self.down:
            raise ConnectionError("no route")
        out = f(x)
        if self.lose:
            raise TimeoutError("no answer")
        return out

    def renew(self, lease: Lease) -> Lease:
        out: Lease = self._do(self.boss.renew, lease)
        return out

    def close(self, closing: Closing) -> int:
        out: int = self._do(self.boss.close, closing)
        return out

    def live(self, lease: Lease) -> bool:
        return self.down is False and self.boss.live(lease)


def test_an_unreachable_authority_stops_nothing_until_the_lease_ends() -> None:
    d = Desk()
    source = Flaky(d.boss)
    source.live = lambda lease: source._do(d.boss.live, lease)  # type: ignore[method-assign]
    s = d.holder(source, refill_at=100)
    source.down = True
    s.tick()
    assert isinstance(s.error, ConnectionError)
    ok(s.spend("api", 10, "a"))
    d.clock.t += 60_000
    assert no(s.spend("api", 10, "b"))[0] == "expired"
    s.close()
    assert d.spent() == 100
    source.down, source.lose = False, True
    s.tick()  # heard, but the reply was lost
    assert d.spent() == 10
    source.lose = False
    s.tick()
    assert s._ended == []
    assert d.spent() == 10


def test_a_short_lease_is_renewed_near_its_end_and_not_on_every_tick() -> None:
    d = Desk()
    s = d.holder(d.boss, ttl_ms=1_000)
    for _ in range(20):  # two seconds
        s.tick()
        d.clock.t += 100
    assert (s.error, s.left) == (None, 100)
    assert len(d.store._by) <= 4


def test_a_refill_whose_reply_is_lost_strands_money_and_nothing_else() -> None:
    d = Desk()
    source = Flaky(d.boss)
    s = d.holder(source, refill_at=100)
    source.lose = True
    for _ in range(40):  # ten seconds
        s.tick()
        d.clock.t += 250
    assert (s.left, d.spent()) == (100, 300)  # not one more lease for every try
    with refused("lease_pending"):
        d.boss.renew(s._lease)
    source.lose = False
    s.close()
    assert d.boss.overdue() == ()
    d.clock.t += 60_000 + 2_000 + 30_000
    for lost in d.boss.overdue():
        d.boss.reclaim(lost, 0)
    assert (d.boss.overdue(), d.spent()) == ((), 0)


def test_a_crash_of_the_authority_leaves_a_list_of_the_leases_it_gave() -> None:
    d, kept = Desk(), dict[str, Lease]()
    d.boss._leases = kept
    lease = d.grant(Signer())
    with refused("state_amount"):
        d.grant(Signer(), limit_minor=901)
    assert list(kept) == [lease.id]
    d.clock.t += 10**6
    again = LeaseAuthority(d.store, d.owner.get, d.boss.signer, now=d.clock, leases=kept)
    assert again.overdue() == (lease,)
    again.reclaim(lease, 0)
    assert (kept, d.spent()) == ({}, 0)


def test_a_lease_listed_but_never_reserved_is_dropped() -> None:
    d = Desk()
    lease = d.grant(Signer())
    d.store.__init__()  # type: ignore[misc]  # died between the list and the store
    d.clock.t += 10**6
    with refused("unknown_lease"):
        d.boss.reclaim(lease)
    assert d.boss.overdue() == ()


def test_a_replayed_or_altered_refill_is_not_used() -> None:
    d = Desk()
    key = Signer()
    lease = d.grant(key)

    class Replay(Flaky):
        reply = lease

        def renew(self, _: Lease) -> Lease:
            return self.reply

    source = Replay(d.boss)
    s = LocalSpender(lease, key, authority_key=d.boss.signer.public, source=source,
                     refill_at=100, now=d.clock)  # fmt: skip
    for reply, code in (
        (lease, "lease_open"),
        (replace(lease, id="new"), "bad_lease"),
        (d.grant(Signer()), "wrong_holder"),
        (d.grant(key, per_payment=49), "lease_changed"),
    ):
        source.reply = reply
        s.tick()
        assert isinstance(s.error, PayError)
        assert s.error.code == code
        assert s.left == 100
        d.clock.t += 1_000


def test_a_holder_opens_a_lease_once() -> None:
    d = Desk()
    key = Signer()
    lease = d.grant(key)
    public = d.boss.signer.public
    LocalSpender(lease, key, authority_key=public).close()
    with refused("lease_open"):
        LocalSpender(lease, key, authority_key=public)
    with refused("wrong_holder"):
        LocalSpender(lease, Signer(), authority_key=public)
    with refused("bad_lease"):
        LocalSpender(replace(lease, limit_minor=900), key, authority_key=public)


def test_a_log_that_cannot_write_is_reported_and_loses_nothing() -> None:
    got: list[Batch] = []
    full = [True]

    def sink(b: Batch) -> None:
        if full[0]:
            raise OSError("disk full")
        got.append(b)

    s = Desk().holder(log=Batcher(Signer(), "log", sink))
    ok(s.spend("api", 1, "a"))
    s.tick()
    assert isinstance(s.error, OSError)
    full[0] = False
    s.close()
    assert [len(b.records) for b in got] == [1]


def test_closing_twice_is_safe_and_part_units_round_up() -> None:
    d = Desk()
    s = d.holder(scale=2)
    ok(s.spend("api", 1, "a"))
    (closing,) = s.close()
    assert s.close() == (closing,)
    assert d.boss.close(closing) == 99
    assert d.boss.close(closing) == 99
    assert d.spent() == 1


def test_a_closing_is_kept_while_the_store_is_busy() -> None:
    d = Desk()
    source = Flaky(d.boss)
    s = d.holder(source)
    real = d.store.commit
    d.store.commit = _busy  # type: ignore[method-assign,assignment]
    s.close()
    assert isinstance(s.error, PayError)
    d.store.commit = real  # type: ignore[method-assign]
    s.tick()
    assert d.spent() == 0


def _busy(*_: Any) -> Any:
    raise PayError("busy", "Try again")


def test_forged_closings_change_nothing() -> None:
    d = Desk()
    s = d.holder()
    ok(s.spend("api", 50, "a"))
    (closing,) = s.close()
    thief = Signer()
    fake = replace(closing, used=0, kid=thief.kid)
    other = replace(closing.lease, limit_minor=900)
    for bad, code in (
        (replace(closing, used=0), "bad_closing"),
        (replace(fake, signature=thief.sign(fake.body()).signature), "bad_closing"),
        (replace(closing, signature="?"), "bad_closing"),
        (replace(closing, used=0.5), "bad_closing"),  # type: ignore[arg-type]
        (replace(closing, lease=other), "bad_lease"),
    ):
        with refused(code):
            d.boss.close(bad)
    with refused("bad_amount"):
        d.boss.close(closing, charged_minor=-1)
    with refused("bad_lease"):
        d.boss.renew(other)
    assert d.spent() == 100


def test_a_closing_that_claims_more_than_the_lease_is_refused() -> None:
    d = Desk()
    key = Signer()
    bad = Closing(d.grant(key), 101, 1, "", NOW, key.kid)
    with refused("bad_closing"):
        d.boss.close(replace(bad, signature=key.sign(bad.body()).signature))


def test_a_rolling_total_counts_late_spending_for_the_whole_period() -> None:
    period = 600_000
    d = Desk(replace(M, period_ms=period))
    s = d.holder(limit_minor=1_000, ttl_ms=period)
    d.clock.t = paid = NOW + period - 1_000
    ok(s.spend("api", 50, "late"))
    (closing,) = s.close()
    assert d.boss.close(closing) == 950
    d.clock.t = NOW + period + 1_000  # a period after the grant, two seconds after the payment
    assert d.spent() == 50
    d.clock.t = paid + 30_000 + period - 1  # the charge may have landed 30 seconds later
    assert d.spent() == 50
    d.clock.t += 1
    assert d.spent() == 0


# --- holders that disappear, and copies -------------------------------------------------------


def test_a_crashed_holder_costs_its_whole_lease_until_the_rail_is_asked() -> None:
    d = Desk()
    lost, known = d.grant(Signer()), d.grant(Signer())
    with refused("too_early"):
        d.boss.reclaim(lost, 0)
    d.clock.t = lost.not_after + 2_000 + 30_000 - 1
    with refused("too_early"):
        d.boss.reclaim(lost, 0)
    d.clock.t += 1
    assert d.boss.reclaim(lost) == 0
    assert d.boss.reclaim(known, 30) == 70
    assert d.spent() == 130
    with refused("already_settled"):
        d.boss.reclaim(known, 0)
    with refused("bad_amount"):
        d.boss.reclaim(known, -1)


def test_a_holder_that_returns_after_a_reclaim_is_not_called_a_copy() -> None:
    d = Desk()
    s = d.holder()
    ok(s.spend("api", 10, "a"))
    (closing,) = s.close()
    d.clock.t += 10**6
    d.boss.reclaim(closing.lease)
    with refused("lease_reclaimed"):
        d.boss.close(closing)
    d.grant(Signer())


def test_a_holder_that_returns_corrects_a_rail_total_that_was_too_early() -> None:
    d = Desk()
    s = d.holder()
    ok(s.spend("api", 50, "a"))
    (closing,) = s.close()
    d.clock.t += 10**6
    assert d.boss.reclaim(closing.lease, 0) == 100
    for _ in range(2):
        with refused("lease_reclaimed"):
            d.boss.close(closing)
        assert d.spent() == 50


def test_the_rails_total_wins_over_a_holder_that_reports_too_little() -> None:
    d = Desk()
    key = Signer()
    lie = signed(Closing(d.grant(key), 0, 0, "", NOW, key.kid), key)
    assert d.boss.close(lie, charged_minor=70) == 30
    assert d.boss.close(lie) == 30
    assert d.boss.close(lie, charged_minor=80) == 20
    assert d.spent() == 80
    d.grant(Signer())
    assert d.boss.close(lie, charged_minor=120) == -20  # only copies can do this
    with refused("lease_cloned"):
        d.grant(Signer())


def test_copies_of_a_holder_are_found_when_they_close_and_the_mandate_stops() -> None:
    d = Desk()
    s = d.holder(d.boss)
    ok(s.spend("api", 10, "a"))
    twin = clone(s)
    ok(s.spend("api", 50, "b"))
    ok(twin.spend("api", 40, "b"))
    s.close()
    assert s.error is None
    twin.close()
    assert isinstance(twin.error, PayError)
    assert twin.error.code == "lease_cloned"
    assert d.spent() == 60 + 50  # what each says it used, counted in full
    with refused("lease_cloned"):
        d.boss.close(signed(replace(twin_said(twin), used=1), twin._signer))
    other = Desk()
    with refused("lease_cloned"):
        d.grant(Signer())
    assert other.grant(Signer())


def twin_said(s: LocalSpender) -> Closing:
    return Closing(s._lease, 0, 1, "", NOW, s._signer.kid)


def test_copies_found_by_their_closings_stop_the_other_holders() -> None:
    d = Desk()
    s, bystander = d.holder(d.boss), d.holder(d.boss)
    twin = clone(s)
    ok(twin.spend("api", 40, "b"))
    s.close()
    twin.close()
    bystander.tick()
    assert no(bystander.spend("api", 1, "c"))[0] == "revoked"
    assert d.spent() == 40


def test_only_so_many_settled_leases_are_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease_module, "REMEMBERED", 2)
    d = Desk()
    closings = [d.holder().close()[0] for _ in range(4)]
    for c in closings:
        d.boss.close(c)
    assert len(d.boss._heard) == 2
    assert [d.boss.close(c) for c in closings] == [100] * 4


def test_a_rail_total_above_the_lease_counts_in_full_and_stops_the_mandate() -> None:
    d = Desk()
    lease = d.grant(Signer())
    d.clock.t += 10**6
    assert d.boss.reclaim(lease, 150) == -50
    assert d.spent() == 150
    with refused("lease_cloned"):
        d.grant(Signer())


@pytest.mark.parametrize("copies", [2, 3, 5])
def test_copies_overspend_by_exactly_the_stated_bound_and_no_more(copies: int) -> None:
    d = Desk()
    s = d.holder()
    all_ = [s, *(clone(s) for _ in range(copies - 1))]
    total = 0
    for i, x in enumerate(all_):
        for n in range(20):
            if isinstance(x.spend("api", 10, f"{i}-{n}"), Ticket):
                total += 10
    assert total - 100 == (copies - 1) * 100


def test_copying_through_python_is_refused() -> None:
    s = Desk().holder()
    for f in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError, match="copied"):
            f(s)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_forked_child_cannot_spend_even_if_the_lock_was_held() -> None:
    d = Desk()
    s = d.holder(d.boss)
    ok(s.spend("api", 1, "a"))
    with s._lock:
        child = os.fork()
        if child == 0:  # pragma: no cover
            good = s.left == 0 and s.close() == ()
            s.tick()
            seen = [s.spend("api", 1, i) for i in ("a", "b")]
            good = good and all(no(r) == ("forked", "never") for r in seen)
            os._exit(0 if good else 1)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
    ok(s.spend("api", 1, "b"))


def test_an_authority_that_restarts_goes_on_where_it_was() -> None:
    d = Desk()
    s = d.holder(d.boss, refill_at=100)
    ok(s.spend("api", 10, "a"))
    boss = LeaseAuthority(d.store, d.owner.get, d.boss.signer, facts=[d.book], now=d.clock)
    s._source = boss
    s.tick()
    assert (s.error, s.left) == (None, 190)
    lease = s._lease
    (closing, _) = s.close()
    assert closing.lease == lease
    again = LeaseAuthority(d.store, d.owner.get, d.boss.signer, now=d.clock)
    assert again.close(closing) == 90
    with refused("unknown_lease"):
        LeaseAuthority(MemoryStore(), d.owner.get, d.boss.signer).close(closing)


def test_voiding_the_reservation_does_not_lose_what_was_spent() -> None:
    d = Desk()
    s = d.holder()
    ok(s.spend("api", 40, "a"))
    d.store.release(s._lease.id)  # someone with the store lets go of a live lease
    (closing,) = s.close()
    d.boss.close(closing)
    assert d.spent() == 40


def test_the_background_thread_does_the_slow_work_and_stops_at_close() -> None:
    d = Desk()
    done = threading.Event()
    s = d.holder(d.boss, log=Batcher(Signer(), "log", lambda _: done.set()), refill_at=100)
    s.start(1)
    s.start(1)
    ok(s.spend("api", 1, "a"))
    assert done.wait(10)
    s.close()
    assert s._thread is not None
    assert not s._thread.is_alive()
    assert d.spent() == 1


def test_a_bad_policy_result_is_explained() -> None:
    d = Desk()
    d.boss.policy = Policy(required=("amount", "payee", "reference"))
    with pytest.raises(PayError, match="api: No trusted source confirms the reference"):
        d.grant(Signer())


# --- the bound, under anything -----------------------------------------------------------------

STEP = st.tuples(
    st.sampled_from(["spend", "spend", "spend", "pay", "tick", "grant", "close", "crash",
                     "reclaim", "wait", "cut", "lose", "revoke", "back"]),
    st.integers(0, 2), st.integers(1, 60), st.integers(0, 12),
)  # fmt: skip


@settings(max_examples=250, deadline=None)
@given(steps=st.lists(STEP, max_size=60), period=st.sampled_from([None, 40_000]))
def test_tickets_and_payments_together_never_pass_the_total(
    steps: list[tuple[str, int, int, int]], period: int | None
) -> None:
    """Leases, ordinary payments, closings, crashes, lost replies and reclaims, mixed. `moved`
    is what the rail has charged; for a rolling total only the last period counts."""
    d = Desk(replace(M, total_minor=300, period_ms=period))
    source = Flaky(d.boss)
    source.live = lambda lease: source._do(d.boss.live, lease)  # type: ignore[method-assign]
    holders: dict[int, LocalSpender] = {}
    gone: list[Lease] = []
    charged: dict[str, tuple[int, int]] = {}

    def charge(key: str, amount: int) -> None:
        assert key not in charged, "one approval, one charge"
        charged[key] = (d.clock.t, amount)

    for what, who, amount, n in steps:
        s = holders.get(who)
        if what == "grant" and s is None:
            try:
                holders[who] = d.holder(source, limit_minor=amount, per_payment=50)
            except PayError as e:
                if e.code not in ("state_amount", "revoked", "lease_payee"):
                    raise
        elif what == "pay":
            i = Intent(f"full-{n}", "buyer", "m1", amount, "USD", "api", "acct_api", "stablecoin")
            try:
                if d.store.reserve(d.mandate, i, digest(i.bound()), d.clock()).fresh:
                    charge(i.id, amount)
                    d.store.commit(i.id, amount, d.clock())
            except PayError:
                pass
        elif what == "wait":
            d.clock.t += amount * 1_000
        elif what == "cut":
            source.down = not source.down
        elif what == "lose":
            source.lose = not source.lose
        elif what == "revoke" and n == 0:
            d.owner.clear()
        elif what == "reclaim":
            for lease in d.boss.overdue() if n % 3 else gone:
                paid = sum(a for k, (_, a) in charged.items() if k.startswith(lease.id))
                try:
                    d.boss.reclaim(lease, paid if n % 2 else None)
                except PayError as e:
                    if e.code not in ("too_early", "already_settled"):
                        raise
        elif s is not None:
            if what == "spend":
                t = s.spend("api", amount, f"t{n}")
                if isinstance(t, Ticket) and t.fresh:
                    charge(f"{t.lease}/{t.id}", t.amount)
            elif what == "back":
                d.clock.t -= 500
                s.spend("api", 1_000, "only reads the clock")
                d.clock.t += 500
            elif what == "tick":
                s.tick()
            elif what in ("close", "crash"):
                if what == "close":
                    s.close()
                gone += [s._lease, *(c.lease for c in s._ended)]
                gone += [s._standby] if s._standby else []
                del holders[who]
        since = -1 if period is None else d.clock.t - period
        assert sum(a for at, a in charged.values() if at > since) <= 300
        assert d.spent() <= 300
