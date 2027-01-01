"""Budget leases: spend locally, thousands of times a second, and never pass the budget.

An authority reserves a slice of a mandate's budget once, in its store, and signs a `Lease`.
The holder (`lease_holder.LocalSpender`) then decides each payment in memory. Money already
reserved cannot be spent twice, so the mandate's total holds, as long as
(A1) a lease is live in one process, (A2) the rail takes no more than was approved,
(A3) one approval leads to at most one charge, (A4) a holder reports all that it used, or the
rail's own total is given in its place, (A5) the holder's clock is at most `skew_ms` behind
the authority's, and (A6) a charge reaches the rail within `rail_ms` of its approval.

Amounts inside a lease are integer *units*: one minor unit is `10 ** scale` units, so a
payment of 0.0001 USD is 1 unit at scale 2. Totals go back to the mandate rounded up.

A lease is not a security boundary, because the holder runs inside the agent's process. Put
the same limit on the rail as well: see `lease_rails`. Lease payments leave records in the
holder's signed log and no receipt in the store, so `reconcile` reports each one as
`no_receipt`: compare a lease's bank entries with that log. `docs/pay/LEASES.md` has a
worked example."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .canon import BIG, card_number, digest, plain
from .client import Scrumple, clock
from .decide import decide, places
from .model import Facts, Intent, Mandate, PayError, Policy
from .receipt import Receipt, Signer, thumbprint, verify
from .state import Spend, Store

LEASE_SCHEMA = "scrumple.lease/1"
CLOSING_SCHEMA = "scrumple.lease_closing/1"
FINAL_RAILS = ("wire", "rtp", "fednow")  # large, and mostly cannot be undone once sent
MIN_TTL, MAX_TTL = 1_000, 600_000
EACH = 3  # open leases for one holder: one in use, one spare, and one closing or lost
REMEMBERED = 100_000  # settled leases whose closings are kept, to know a repeat from a copy


def _up(units: int, scale: int) -> int:
    """Units as minor units, rounded up."""
    return -(-units // int(10**scale))


@dataclass(frozen=True, slots=True)
class Lease:
    """A signed slice of one mandate's budget, for one holder, for a short time."""

    id: str
    mandate: str
    mandate_version: int
    policy: str  # "id@version" of the policy the payees were checked under
    agent: str
    holder_key: str  # public key of the one process that may spend it
    currency: str
    decimals: int  # of one minor unit: 2 for USD
    scale: int  # and how many more a unit has
    limit_minor: int
    per_payment: int  # units
    payees: tuple[tuple[str, str], ...]  # (payee, account); "" when the rail needs none
    rail: str
    not_before: int
    not_after: int
    skew_ms: int  # how far the holder's clock may be behind the authority's
    max_count: int
    kid: str = ""
    signature: str = ""

    @property
    def limit(self) -> int:
        """The whole lease, in units."""
        return self.limit_minor * int(10**self.scale)

    def body(self) -> dict[str, Any]:
        """What is signed: every field but the signature, plus the schema name."""
        return _body(self, LEASE_SCHEMA)

    def covers(self, i: Intent) -> bool:
        """True if this payment holds nothing but what was settled when the lease was granted.
        Whether enough is left, and in time, only the holder knows."""
        return (
            i.bound() == Intent(
                i.id, self.agent, self.mandate, i.amount_minor, self.currency, i.payee,
                dict(self.payees).get(i.payee, "-") or None, self.rail, scale=i.scale,
            )
            and places(i.currency, i.scale) == self.decimals
            and 0 < i.amount_minor * 10**self.scale <= min(self.per_payment, self.limit)
        )  # fmt: skip


@dataclass(frozen=True, slots=True)
class Closing:
    """The holder's signed last word: what was used, and the chain head it ended on. It is
    only as honest as the holder: `lease_holder.matches_log` compares it with the log."""

    lease: Lease
    used: int  # units
    count: int
    head: str
    at: int
    kid: str = ""
    signature: str = ""

    def body(self) -> dict[str, Any]:
        return _body(self, CLOSING_SCHEMA)


def _body(x: Lease | Closing, schema: str) -> dict[str, Any]:
    body = {"schema": schema, **plain(x)}
    del body["signature"]
    return body


class Source(Protocol):
    """What a holder needs from the authority, in this process or across a network. A
    `PayError` is an answer. Any other exception means the authority was not reached. Calls
    must time out, because `LocalSpender.close` waits for the one that is running. A network
    source must also prove who asks: anyone with a copy of a lease could renew it, and so tie
    up money, though only the holder's key can spend what comes back."""

    def renew(self, lease: Lease) -> Lease: ...

    def close(self, closing: Closing) -> int: ...

    def live(self, lease: Lease) -> bool: ...


def verify_lease(signed: Lease | Closing, public: str) -> bool:
    try:
        return verify(Receipt(signed.body(), signed.kid, signed.signature), public)
    except (TypeError, ValueError):
        return False


class LeaseAuthority:
    """Grants leases out of a `Store`. A grant is an ordinary reservation, so leases and
    full decisions share one budget and cannot pass it together.

    `mandates` returns a mandate as it is now, or None once it is revoked. It is asked for
    every grant, refill and `live`, so give all authorities over one store the same source,
    and every change of a mandate a new version. To revoke, make it return None: a holder
    stops at its next `tick`, or at the end of its lease if it cannot reach us. Until then it
    can spend at most `exposure`.

    `leases` keeps the signed leases that are not settled. Pass a mapping that lasts (and is
    shared between processes), or after a crash nobody can name the leases that hold money."""

    def __init__(
        self,
        store: Store,
        mandates: Callable[[str], Mandate | None],
        signer: Signer | None = None,
        *,
        facts: Sequence[Facts] = (),
        policy: Policy | None = None,
        now: Callable[[], int] = clock,
        skew_ms: int = 2_000,
        rail_ms: int = 30_000,
        leases: MutableMapping[str, Lease] | None = None,
    ) -> None:
        self.store, self.mandates, self.signer = store, mandates, signer or Signer()
        self.facts, self.policy, self.now = tuple(facts), policy or Policy(), now
        self.skew_ms, self.rail_ms = skew_ms, rail_ms
        self._leases = {} if leases is None else leases
        self._lock = threading.Lock()
        # what each settled lease was closed with; empty when it was reclaimed
        self._heard: dict[str, list[tuple[int, int, str]]] = {}
        self._stopped: set[str] = set()  # mandates under which a copied lease was found

    def grant(
        self,
        mandate_id: str,
        *,
        holder_key: str,
        payees: Mapping[str, str],
        limit_minor: int,
        per_payment: int,
        rail: str = "stablecoin",
        scale: int = 0,
        ttl_ms: int = 60_000,
        max_count: int = 100_000,
        id: str | None = None,
    ) -> Lease:
        """Reserve, then sign. `payees` maps each payee to its account, or to "" when the
        rail needs none. Every payee must pass the full `decide` for the smallest and the
        largest payment, so without `facts` that confirm it a lease is refused. A rule about
        an amount in between ("50 was already billed") is not seen. A holder remembers up to
        `max_count` payments for each of two leases, at about 300 bytes each."""
        id = f"lease_{secrets.token_hex(16)}" if id is None else id
        numbers = (limit_minor, per_payment, ttl_ms, max_count)
        if (
            any(type(n) is not int or n < 1 for n in numbers)
            or type(scale) is not int
            or not 0 <= scale <= 18
            or limit_minor * 10**scale > BIG
        ):
            raise PayError(
                "lease_terms",
                "Limits, times and counts must be whole numbers above 0, and not too large",
            )
        if not MIN_TTL <= ttl_ms <= MAX_TTL:
            raise PayError("lease_terms", "A lease lasts between one second and ten minutes")
        if not payees or not 1 <= len(id) <= 128:
            raise PayError("lease_terms", "A lease needs at least one payee and a short id")
        if card_number((id, payees)):
            raise PayError("card_number", "Card numbers are not accepted; use a reference")
        if rail in FINAL_RAILS:
            raise PayError("lease_rail", f"A {rail} payment mostly cannot be undone, so each "
                           "one needs the full decision")  # fmt: skip
        mandate = self.mandates(mandate_id)
        if mandate is None:
            raise PayError("revoked", "There is no such mandate, or its owner has revoked it")
        if mandate.max_payments is not None:
            raise PayError("lease_count", "A mandate that limits the number of payments needs "
                           "the full decision for each one")  # fmt: skip
        now, largest = self.now(), _up(per_payment, scale)
        full = Scrumple(mandate, facts=self.facts, policy=self.policy, signer=self.signer)
        for payee, account in payees.items():
            for amount in {1, largest}:
                i = Intent(id, mandate.agent, mandate.id, amount, mandate.currency, payee,
                           account or None, rail, made_at=now, scale=mandate.scale)  # fmt: skip
                d = decide(i, full.terms(i, now), policy=self.policy, now=now)
                if not d.approved:
                    raise PayError("lease_payee", f"{payee}: {'; '.join(d.reasons)}")
        lease = Lease(
            id, mandate.id, mandate.version, f"{self.policy.id}@{self.policy.version}",
            mandate.agent, holder_key, mandate.currency,
            places(mandate.currency, mandate.scale), scale, limit_minor, per_payment,
            tuple(sorted(payees.items())), rail, now, min(now + ttl_ms, mandate.valid_until),
            self.skew_ms, max_count, self.signer.kid,
        )  # fmt: skip
        lease = replace(lease, signature=self.signer.sign(lease.body()).signature)
        with self._lock:
            if mandate.id in self._stopped:
                raise PayError("lease_cloned", "A copied lease was found under this mandate, so "
                               "it gets no more leases")  # fmt: skip
            if id in self._leases or self.store.get(id) is not None:
                raise PayError("lease_exists", "This lease was already issued; ask for a new one")
            if self._open(mandate.id, holder_key) >= EACH:
                raise PayError("lease_pending", f"This holder has {EACH} leases that are not "
                               "settled; close or reclaim one first")  # fmt: skip
            self._leases[id] = lease  # first, so a crash cannot leave money held by no one
            hold = _hold(lease)
            try:
                fresh = self.store.reserve(mandate, hold, digest(hold.bound()), now).fresh
            except PayError:
                del self._leases[id]
                raise
            if not fresh:  # another authority over this store was quicker
                del self._leases[id]
                raise PayError("lease_exists", "This lease was already issued; ask for a new one")
            return lease

    def renew(self, lease: Lease) -> Lease:
        """A new lease on the same terms, under the mandate as it is now."""
        self._check(lease)
        if self._spend(lease) is None:
            raise PayError("unknown_lease", "Nothing was reserved here for this lease")
        return self.grant(
            lease.mandate, holder_key=lease.holder_key, payees=dict(lease.payees),
            limit_minor=lease.limit_minor, per_payment=lease.per_payment, rail=lease.rail,
            scale=lease.scale, ttl_ms=max(MIN_TTL, lease.not_after - lease.not_before),
            max_count=lease.max_count,
        )  # fmt: skip

    def close(self, closing: Closing, charged_minor: int | None = None) -> int:
        """Return what was not used. Gives back the minor units that were freed, below zero
        if more was spent than leased. With the rail's own total, the larger of the two is
        booked; a channel or card that is not yet final can still charge more.

        The same closing may be sent again. A different one for the same lease means two
        copies were spending it: both are booked in full, and the mandate gets no more leases
        from this authority. Full decisions go on, so revoke the mandate to stop those too.
        (After a restart, the late closing of a reclaimed lease is taken for a copy.)"""
        lease = closing.lease
        self._check(lease)
        if (
            not verify_lease(closing, lease.holder_key)
            or type(closing.used) is not int
            or not 0 <= closing.used <= lease.limit
        ):
            raise PayError("bad_closing", "The holder did not sign this closing, or it is wrong")
        used, said = _up(closing.used, lease.scale), (closing.used, closing.count, closing.head)
        total = max(used, _total(charged_minor) or 0)
        with self._lock:
            booked, heard = self._booked(lease), self._heard.get(lease.id)
            if booked is None:
                return self._settle(lease, total, said)
            if heard == []:  # the rail's total may have been too early: never book less
                self._settle(lease, max(booked, total))
                raise PayError("lease_reclaimed", "This lease was settled without its holder")
            if said in heard if heard else booked == used:
                return self._settle(lease, max(booked, total), said)
            self._stopped.add(lease.mandate)
            self._settle(lease, booked + used, said)
            raise PayError("lease_cloned", "Two different closings for one lease: a copy of the "
                           "holder was running. This mandate gets no more leases.")  # fmt: skip

    def reclaim(self, lease: Lease, charged_minor: int | None = None) -> int:
        """Settle a lease whose holder is gone. Only after `not_after + skew + rail` time.
        Without the rail's own total the whole lease counts as spent. Give that total only
        when it is final: the card is cancelled, or the channel is closed. An x402 voucher or
        a card capture can arrive long after `rail_ms`. A total above the lease means copies
        were spending it: it is counted in full and the mandate gets no more leases."""
        self._check(lease)
        charged = _total(charged_minor)
        with self._lock:
            if self.now() < self._over(lease):
                raise PayError("too_early", "The last payments may still be on their way")
            if self._booked(lease) is not None:
                raise PayError("already_settled", "This lease has been settled")
            return self._settle(lease, lease.limit_minor if charged is None else charged)

    def overdue(self) -> tuple[Lease, ...]:
        """Leases that can be reclaimed now: the holder crashed, or never got the lease
        because the reply was lost. Call `reclaim` for each from time to time, or their money
        stays held."""
        now = self.now()
        with self._lock:
            return tuple(x for x in self._leases.values() if now >= self._over(x))

    def live(self, lease: Lease) -> bool:
        """False once the lease must not be spent any more: the mandate has changed or is
        revoked, or its money is no longer held."""
        m, s = self.mandates(lease.mandate), self._spend(lease)
        return (
            m is not None
            and m.version == lease.mandate_version
            and s is not None
            and s.state == "held"
            and lease.mandate not in self._stopped
        )

    def exposure(self, mandate_id: str) -> int:
        """The most that open leases can still spend, in minor units. Payments already made
        under them are included until the lease closes, because only the holder knows them."""
        now = self.now()
        with self._lock:
            return sum(x.limit_minor for x in self._leases.values()
                       if x.mandate == mandate_id and now < x.not_after + x.skew_ms)  # fmt: skip

    def _open(self, mandate_id: str, holder_key: str) -> int:
        return sum(
            x.holder_key == holder_key and x.mandate == mandate_id for x in self._leases.values()
        )

    def _over(self, lease: Lease) -> int:
        return lease.not_after + lease.skew_ms + self.rail_ms

    def _check(self, lease: Lease) -> None:
        if not verify_lease(lease, self.signer.public):
            raise PayError("bad_lease", "This lease was not signed here, or was changed")

    def _spend(self, lease: Lease) -> Spend | None:
        """The reservation behind a lease. None when this store made no such reservation: the
        same signer may serve another tenant."""
        s = self.store.get(lease.id)
        return s if s is not None and s.digest == digest(_hold(lease).bound()) else None

    def _booked(self, lease: Lease) -> int | None:
        """What a settled lease was settled for. None while it is open."""
        s = self._spend(lease)
        if s is not None and s.state != "spent":
            return None
        self._leases.pop(lease.id, None)
        if s is None:
            raise PayError("unknown_lease", "Nothing was reserved here for this lease")
        return s.amount_minor

    def _settle(self, lease: Lease, used: int, said: tuple[int, int, str] | None = None) -> int:
        # Dated ahead: a charge approved just now may reach the rail `rail_ms` later, and in a
        # rolling period its money must count until a whole period after that.
        self.store.commit(lease.id, used, self.now() + self.rail_ms)
        self._leases.pop(lease.id, None)
        if used > lease.limit_minor:
            self._stopped.add(lease.mandate)
        heard = self._heard.setdefault(lease.id, [])
        if said is not None and said not in heard:
            heard.append(said)
        if len(self._heard) > REMEMBERED:
            del self._heard[next(iter(self._heard))]
        return lease.limit_minor - used


def _hold(lease: Lease) -> Intent:
    """The reservation that stands in for a lease, worked out from the lease alone."""
    return Intent(
        lease.id, lease.agent, lease.mandate, lease.limit_minor, lease.currency,
        f"lease:{thumbprint(lease.holder_key)}", rail=lease.rail, reference=lease.id,
        scale=lease.decimals,
    )  # fmt: skip


def _total(charged_minor: int | None) -> int | None:
    if charged_minor is not None and (type(charged_minor) is not int or charged_minor < 0):
        raise PayError("bad_amount", "The rail's total must be a whole number, 0 or more")
    return charged_minor
