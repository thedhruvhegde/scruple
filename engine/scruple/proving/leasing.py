"""A lease against the full decision. Whatever a lease approves, the full decision must approve
too, for the same records at the same moment."""

from __future__ import annotations

from dataclasses import replace

from scruple.pay import Intent, Outcome, PayError, Scrumple, Signer
from scruple.pay.lease import Lease, LeaseAuthority
from scruple.pay.lease_holder import LocalSpender, Ticket
from scruple.world.types import DAY, HOUR, MINUTE, START

from .bank import Bank
from .trace import BOOK, MANDATE, Pick, room

SIGNER, HOLDER = Signer.from_seed(b"proving"), Signer.from_seed(b"holder")
PAYEES = {"oak": "US1000200", "zinc": "GB3000400"}


def lease_run(pick: Pick) -> tuple[int, list[str]]:
    """Spend one budget through a lease, and through full decisions beside it. Each payment that
    gets a yes is also put to `full`, which decides everything from a store of its own, in the
    lease's finer units. How many it was asked about, and each yes that it did not share."""
    scale = pick(3)
    fine = int(10**scale)
    m = replace(
        MANDATE,
        total_minor=(300, 1_000, 5_000)[pick(3)],
        per_payment_minor=(40, 400)[pick(2)],
        period_ms=(None, 10 * MINUTE, HOUR)[pick(3)],
        ask_over_minor=(None, 200)[pick(2)],
        valid_until=START + (HOUR if pick(4) == 0 else 60 * DAY),
        payees=((), ("oak",))[pick(2)],
    )
    at = [START]
    book = replace(BOOK, invoices=())  # a lease has no room for a reference
    shared = Scrumple(m, Bank(lambda: at[0]), [book], signer=SIGNER, now=lambda: at[0])
    source = LeaseAuthority(shared.store, {m.id: m}.get, SIGNER, facts=[book], now=lambda: at[0])
    ask = m.ask_over_minor
    full = Scrumple(
        replace(m, total_minor=m.total_minor * fine, per_payment_minor=m.per_payment_minor * fine,
                ask_over_minor=None if ask is None else ask * fine, scale=2 + scale),
        Bank(lambda: at[0]), [book], signer=SIGNER, now=lambda: at[0])  # fmt: skip

    def intent(n: int, payee: str, units: int) -> Intent:
        return Intent(f"p{n}", m.agent, m.id, units, "USD", payee, PAYEES[payee],
                      "stablecoin", scale=2 + scale)  # fmt: skip

    def granted() -> Lease:
        some = dict(list(PAYEES.items())[: 1 + pick(2)])
        return source.grant(
            m.id, holder_key=HOLDER.public, payees=some, limit_minor=(50, 300, 900)[pick(3)],
            per_payment=1 + pick(400 * fine), scale=scale, ttl_ms=(5_000, MINUTE)[pick(2)],
            max_count=(3, 1_000)[pick(2)])  # fmt: skip

    spender: LocalSpender | None = None
    asked, wrong = 0, []
    for n in range(5 + pick(40)):
        what = pick(8)
        if what == 0:
            at[0] += (1_000, 4_000, MINUTE, 11 * MINUTE, HOUR)[pick(5)]
        elif what == 1 and spender is not None:
            spender.tick()
        elif what == 2 and spender is not None and not pick(3):
            spender.close()
            spender = None
        elif spender is None:
            try:
                spender = LocalSpender(granted(), HOLDER, authority_key=SIGNER.public,
                                       source=source, now=lambda: at[0])  # fmt: skip
            except PayError:
                continue
        else:
            units = 1 + pick((5, 400 * fine)[pick(2)])
            i = intent(n, ("oak", "zinc")[pick(2)], units)
            if what == 3:  # beside the lease, out of the same budget
                whole = replace(i, amount_minor=max(units // fine, 1), scale=None, rail="ach")
                if not shared.pay(whole).paid:
                    continue
                i = replace(i, amount_minor=whole.amount_minor * fine, rail="ach")
            else:
                whole = replace(i, amount_minor=units // fine, scale=None)
                said = (spender.spend_intent(whole) if units % fine == 0 and pick(2)
                        else spender.spend(i.payee, units, i.id))  # fmt: skip
                if not (isinstance(said, Ticket) and said.fresh):
                    continue
            asked += 1
            r = full.authorize(i)
            full.settle(Outcome(i.id, "succeeded", i.amount_minor, "USD", at=at[0]))
            if not r.decision.approved:
                wrong.append(f"{i.id}: a yes for {units} units, and the full decision says "
                             f"{r.decision.verdict}: {'; '.join(r.decision.reasons)}")  # fmt: skip
    if spender is not None:
        spender.close()
    left, real = room(shared.store, m, at[0]), room(full.store, full.mandate, at[0])
    if left * fine > real:
        wrong.append(f"the shared budget has {left * fine} units left, and {real} are left")
    return asked, wrong
