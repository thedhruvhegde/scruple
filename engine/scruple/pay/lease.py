"""Budget leases: spend locally, thousands of times a second, and never pass the budget.

An authority reserves a slice of a mandate's budget once, in its store, and signs a `Lease`.
The holder then decides each payment in memory. Money already reserved cannot be spent
twice, so whatever happens to the holder the mandate's total holds, as long as
(A1) a lease is live in one process, (A2) the rail takes no more than was approved, and
(A3) one approval leads to at most one charge.

Amounts inside a lease are integer *units*: one minor unit is `10 ** scale` units, so a
payment of 0.0001 USD is 1 unit at scale 2. Totals go back to the mandate rounded up.

Call order: `spend` for each payment, `tick` (or `start`) for the slow work, `close` at the
end. Use the ticket's id as the rail's idempotency key. A holder remembers ids for its
current lease and the one before; an older retry is recognised only by the rail.

Use a new `Signer()` in every process and never save its key, so a restarted process cannot
carry on with an old lease. A fork voids the child's copy. A virtual machine snapshot or a
cloned container is not noticed until the copies close: with k copies of a lease of size g,
at most (k - 1) * g is overspent.

This library runs inside the agent's process and is not a security boundary. Put the same
limit on the rail as well: see `lease_rails`."""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from json.encoder import encode_basestring
from typing import Any, Literal, NoReturn, Protocol
from weakref import WeakKeyDictionary, WeakSet

from .canon import BIG, canonical, card_number, digest, plain
from .client import Scrumple, clock
from .decide import decide, places
from .log import Batcher
from .model import Facts, Intent, Mandate, PayError, Policy
from .receipt import Receipt, Signer, thumbprint, verify
from .state import Store

LEASE_SCHEMA = "scrumple.lease/1"
CLOSING_SCHEMA = "scrumple.lease_closing/1"
# answers to a closing that sending it again will not change
FINAL = ("bad_closing", "bad_lease", "unknown_lease", "lease_cloned", "lease_reclaimed")
RETRY_MS = 250  # wait after a refused refill, so an empty budget is not asked every tick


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


@dataclass(frozen=True, slots=True)
class Ticket:
    """A local yes. `fresh` is False when this id was approved before: ask the rail what
    happened to it, do not charge again. Provisional until its batch is signed."""

    id: str
    lease: str
    payee: str
    account: str
    amount: int  # units
    position: int  # in the holder's log; `Batch.proof(position)` proves it
    head: bytes  # chain head after this record; a payee who keeps it can spot a cut tail
    fresh: bool = True


RefusalCode = Literal[
    "forked", "closed", "revoked", "not_yet", "expired", "payee", "amount", "over_cap",
    "over_count", "empty", "bad_id", "id_reused", "needs_full_check",
]  # fmt: skip


@dataclass(frozen=True, slots=True)
class Refusal:
    """The lease does not cover this payment. `full`: put it through the full decision, with
    the same id. `never`: the request itself is wrong and must change."""

    code: RefusalCode
    message: str
    then: Literal["full", "never"] = "full"


REFUSED: Mapping[RefusalCode, Refusal] = {
    r.code: r
    for r in (
        Refusal("forked", "This process is a copy of the one that holds the lease"),
        Refusal("closed", "This lease has been closed"),
        Refusal("revoked", "The owner has stopped spending under this mandate"),
        Refusal("not_yet", "The lease has not started; check this machine's clock"),
        Refusal("expired", "The lease has run out of time and no new one has arrived"),
        Refusal("payee", "The lease does not cover this payee and account"),
        Refusal("amount", "The amount must be a whole number of units above zero", "never"),
        Refusal("over_cap", "The payment is larger than the lease allows for one payment"),
        Refusal("over_count", "The lease has made all the payments it allows"),
        Refusal("empty", "The lease does not have enough left for this payment"),
        Refusal("bad_id", "The id must be 1 to 128 characters and not a card number", "never"),
        Refusal("id_reused", "This id was used for a different payment", "never"),
        Refusal("needs_full_check", "The payment has details a lease does not check"),
    )
}


@dataclass(frozen=True, slots=True)
class Closing:
    """The holder's signed last word: what was used, and the chain head it ended on. It is
    only as honest as the holder, so compare it with the rail's own total."""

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
    `PayError` is an answer. Any other exception means the authority was not reached."""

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

    Budgets live in the store. Revocations, mandates and the list of live leases live in
    memory. So after a restart it vouches for no earlier lease: `live` is False and `renew`
    is refused, while `close` and `reclaim` still work with the same signer. Keep revocations
    yourself too, and never pass a revoked mandate to `grant` after a restart."""

    def __init__(
        self,
        store: Store,
        signer: Signer | None = None,
        *,
        facts: Sequence[Facts] = (),
        policy: Policy | None = None,
        now: Callable[[], int] = clock,
        skew_ms: int = 2_000,
        rail_ms: int = 30_000,
    ) -> None:
        self.store, self.signer = store, signer or Signer()
        self.facts, self.policy, self.now = tuple(facts), policy or Policy(), now
        self.skew_ms, self.rail_ms = skew_ms, rail_ms
        self._lock = threading.Lock()
        self._mandates: dict[str, Mandate] = {}
        self._live: dict[str, Lease] = {}
        self._settled: dict[str, tuple[int, int, str] | None] = {}  # None: reclaimed
        self._revoked: set[str] = set()

    def grant(
        self,
        mandate: Mandate,
        *,
        holder_key: str,
        payees: Mapping[str, str],
        limit_minor: int,
        per_payment: int,
        rail: str = "stablecoin",
        scale: int = 0,
        ttl_ms: int = 60_000,
        max_count: int = 1_000_000,
        id: str | None = None,
    ) -> Lease:
        """Reserve, then sign. Runs the full `decide` for each payee on the smallest and the
        largest payment the lease allows, so every risk but the running total is settled
        here. `payees` maps each payee to its account, or to "" when the rail needs none."""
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
        if not payees or not 1 <= len(id) <= 128:
            raise PayError("lease_terms", "A lease needs at least one payee and a short id")
        if card_number((id, payees)):
            raise PayError("card_number", "Card numbers are not accepted; use a reference")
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
            max_count, self.signer.kid,
        )  # fmt: skip
        with self._lock:
            if mandate.id in self._revoked:
                raise PayError("revoked", "The owner has stopped spending under this mandate")
            known = self._mandates.get(mandate.id)
            if known is not None and known.version > mandate.version:
                raise PayError("old_mandate", f"Version {known.version} replaced this mandate")
            hold = Intent(
                id, mandate.agent, mandate.id, limit_minor, mandate.currency,
                f"lease:{thumbprint(holder_key)}", rail=rail, reference=id, scale=mandate.scale,
            )  # fmt: skip
            if not self.store.reserve(mandate, hold, digest(hold.bound()), now).fresh:
                raise PayError("lease_exists", "This lease was already issued; ask for a new one")
            self._mandates[mandate.id] = mandate
            self._live[id] = lease = replace(
                lease, signature=self.signer.sign(lease.body()).signature
            )
            return lease

    def renew(self, lease: Lease) -> Lease:
        """A new lease on the same terms, for the newest version of the same mandate."""
        self._check(lease)
        mandate = self._mandates.get(lease.mandate)
        if mandate is None:
            raise PayError("unknown_mandate", "Grant a lease under this mandate first")
        return self.grant(
            mandate, holder_key=lease.holder_key, payees=dict(lease.payees),
            limit_minor=lease.limit_minor, per_payment=lease.per_payment, rail=lease.rail,
            scale=lease.scale, ttl_ms=lease.not_after - lease.not_before,
            max_count=lease.max_count,
        )  # fmt: skip

    def close(self, closing: Closing) -> int:
        """Return what was not used. Gives back the minor units that were freed. The same
        closing may be sent again and gets the same answer. A different one for the same
        lease means two copies were spending it, and stops the mandate. (After a restart, the
        late closing of a reclaimed lease looks the same, so it stops the mandate too.)"""
        lease = closing.lease
        self._check(lease)
        if (
            not verify_lease(closing, lease.holder_key)
            or type(closing.used) is not int
            or not 0 <= closing.used <= lease.limit
        ):
            raise PayError("bad_closing", "The holder did not sign this closing, or it is wrong")
        used, said = _up(closing.used, lease.scale), (closing.used, closing.count, closing.head)
        with self._lock:
            settled = self._amount(lease)
            if settled is None:
                self._settle(lease, used)
                self._settled[lease.id] = said
            elif lease.id in self._settled and self._settled[lease.id] is None:
                raise PayError("lease_reclaimed", "This lease was settled without its holder")
            elif settled != used or self._settled.get(lease.id, said) != said:
                self._revoked.add(lease.mandate)
                raise PayError("lease_cloned", "Two different closings for one lease: a copy of "
                               "the holder was running. The mandate is stopped.")  # fmt: skip
        return lease.limit_minor - used

    def reclaim(self, lease: Lease, charged_minor: int | None = None) -> int:
        """Settle a lease whose holder is gone. Only after `not_after + skew + rail` time.
        Without the rail's own total the whole lease counts as spent. A total above the
        lease means copies were spending it: it is counted in full, the answer is negative
        and the mandate is stopped."""
        self._check(lease)
        used = lease.limit_minor if charged_minor is None else charged_minor
        if type(used) is not int or used < 0:
            raise PayError("bad_amount", "The rail's total must be a whole number, 0 or more")
        with self._lock:
            if self.now() < lease.not_after + self.skew_ms + self.rail_ms:
                raise PayError("too_early", "The last payments may still be on their way")
            if self._amount(lease) is not None:
                raise PayError("already_settled", "This lease has been settled")
            if used > lease.limit_minor:
                self._revoked.add(lease.mandate)
            self._settle(lease, used)
            self._settled[lease.id] = None
        return lease.limit_minor - used

    def revoke(self, mandate_id: str) -> int:
        """No more leases under this mandate. Returns what live leases could still spend.
        A holder stops at its next `tick`, or at the end of its lease if it cannot reach us."""
        with self._lock:
            self._revoked.add(mandate_id)
        return self.exposure(mandate_id)

    def live(self, lease: Lease) -> bool:
        with self._lock:
            return lease.id in self._live and lease.mandate not in self._revoked

    def exposure(self, mandate_id: str) -> int:
        """The most that live leases can still spend, in minor units. Payments already made
        under them are included until the lease closes, because only the holder knows them."""
        now = self.now()
        with self._lock:
            return sum(x.limit_minor for x in self._live.values()
                       if x.mandate == mandate_id and now < x.not_after + self.skew_ms)  # fmt: skip

    def _check(self, lease: Lease) -> None:
        if not verify_lease(lease, self.signer.public):
            raise PayError("bad_lease", "This lease was not signed here, or was changed")

    def _amount(self, lease: Lease) -> int | None:
        """What a settled lease was settled for. None while it is open."""
        spend = self.store.get(lease.id)
        if spend is None:
            raise PayError("unknown_lease", "Nothing is reserved for this lease")
        return spend.amount_minor if spend.state == "spent" else None

    def _settle(self, lease: Lease, used: int) -> None:
        # Dated now, not at the grant: in a rolling period the money must count from when it
        # was spent, and this is the earliest moment known to be after that.
        self.store.commit(lease.id, used, self.now())
        self._live.pop(lease.id, None)


_HOLDERS: WeakSet[LocalSpender] = WeakSet()
_OPENED: WeakKeyDictionary[Signer, dict[str, object]] = WeakKeyDictionary()


class LocalSpender:
    """Spends a lease in this process. `spend` touches no disk, network or signature.

    `error` holds the last thing that went wrong in `tick`: a refill that was refused, an
    authority that did not answer, a log that could not be written."""

    def __init__(
        self,
        lease: Lease,
        signer: Signer,
        *,
        authority_key: str,
        source: Source | None = None,
        log: Batcher | None = None,
        refill_at: int | None = None,  # units left when a new lease is fetched; None: 30%
        now: Callable[[], int] = clock,
    ) -> None:
        self.error: Exception | None = None
        self._signer, self._authority_key, self._source = signer, authority_key, source
        self._log, self._now, self._refill_at = log, now, refill_at
        self._pid = os.getpid()
        self._lock = threading.Lock()  # held by every spend, never across slow work
        self._slow = threading.RLock()  # held by tick and close
        self._ended: list[Closing] = []  # unsigned, until the authority has taken them
        self._seen: dict[str, Ticket] = {}
        self._standby: Lease | None = None
        self._stopped: RefusalCode | None = None
        self._at = self._retry = self._total = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._accept(lease)
        self._load(lease)
        _HOLDERS.add(self)

    def _accept(self, lease: Lease) -> None:
        if not verify_lease(lease, self._authority_key):
            raise PayError("bad_lease", "The authority did not sign this lease")
        if lease.holder_key != self._signer.public:
            raise PayError("wrong_holder", "This lease was issued to another key")
        me = object()
        if _OPENED.setdefault(self._signer, {}).setdefault(lease.id, me) is not me:
            raise PayError("lease_open", "This lease has been used here; ask for a new one")

    def _load(self, lease: Lease) -> None:
        """Compile a lease into what `spend` needs, so that a payment costs a few lookups."""
        q, decimals = encode_basestring, lease.decimals + lease.scale
        self._lease, self._open = lease, True
        self._left, self._count, self._max = lease.limit, 0, lease.max_count
        self._cap = min(lease.per_payment, lease.limit)  # so a payment always fits a full lease
        self._from, self._until = lease.not_before, lease.not_after
        self._head = hashlib.sha256(canonical(lease.body())).digest()
        self._before, self._seen = self._seen, {}
        self._middle = f',"currency":{q(lease.currency)},"id":'
        self._payees = {
            p: (a, f'{{"account":{q(a)},"amount":', f',"payee":{q(p)},"scale":{decimals}}}')
            for p, a in lease.payees
        }  # fmt: skip
        self._then = f',"lease":{q(lease.id)},"n":'

    def spend(self, payee: str, amount: int, id: str) -> Ticket | Refusal:
        """Approve one payment in memory. `amount` is in units of the lease's scale. Charge
        the rail only for a `Ticket` with `fresh` True, and use `id` as its idempotency key."""
        if self._pid != os.getpid():
            return REFUSED["forked"]
        with self._lock:
            if type(id) is not str:
                return REFUSED["bad_id"]
            old = self._seen.get(id) or self._before.get(id)
            if old is not None:
                if old.payee == payee and old.amount == amount:
                    return replace(old, fresh=False)
                return REFUSED["id_reused"]
            if self._stopped is not None:
                return REFUSED[self._stopped]
            at = self._time()
            if at >= self._until and not self._switch(at):
                return REFUSED["expired"]
            if at < self._from:
                return REFUSED["not_yet"]
            known = self._payees.get(payee)
            if known is None:
                return REFUSED["payee"]
            if type(amount) is not int or amount < 1:
                return REFUSED["amount"]
            if amount > self._cap:
                return REFUSED["over_cap"]
            if (self._count >= self._max or amount > self._left) and not self._switch(at):
                return REFUSED["over_count" if self._count >= self._max else "empty"]
            if not 1 <= len(id) <= 128 or card_number(id):
                return REFUSED["bad_id"]
            account, start, end = known
            try:
                # the bytes of canonical({account, amount, at, currency, id, lease, n, ...})
                record = (
                    f'{start}{amount},"at":{at}{self._middle}{encode_basestring(id)}'
                    f"{self._then}{self._count + 1}{end}"
                ).encode()
            except UnicodeEncodeError:
                return REFUSED["bad_id"]
            self._left -= amount
            self._count += 1
            self._head = head = hashlib.sha256(self._head + record).digest()
            position = self._total if self._log is None else self._log.append(record)
            self._total += 1
            t = self._seen[id] = Ticket(id, self._lease.id, payee, account, amount, position, head)
            return t

    def spend_intent(self, intent: Intent) -> Ticket | Refusal:
        """`spend` for a full `Intent`; anything that needs a global check is refused. Only
        the details that the grant itself checked may be present."""
        x = self._lease
        if type(intent.amount_minor) is not int:
            return REFUSED["amount"]
        checked = Intent(
            intent.id, x.agent, x.mandate, intent.amount_minor, x.currency, intent.payee,
            dict(x.payees).get(intent.payee) or None, x.rail,
        )  # fmt: skip
        if (
            replace(intent, scale=None).bound() != checked
            or places(intent.currency, intent.scale) != x.decimals
        ):
            with self._lock:
                known = intent.id in self._seen or intent.id in self._before
            return REFUSED["id_reused" if known else "needs_full_check"]
        return self.spend(intent.payee, intent.amount_minor * int(10**x.scale), intent.id)

    def tick(self) -> None:
        """The slow work: notice a revocation, fetch a refill, close used leases, sign the
        batch. Call it every few milliseconds, or let `start` do so. It does not raise; see
        `error`."""
        if self._pid != os.getpid():
            return
        with self._slow:
            self._flush()
            self._ask()
            self._send()

    def start(self, every_ms: int = 5) -> None:
        """Run `tick` in a background thread until `close`."""
        if self._thread is None and self._stopped is None:
            self._thread = threading.Thread(target=self._run, args=(every_ms / 1000,), daemon=True)
            self._thread.start()

    def close(self) -> tuple[Closing, ...]:
        """Stop spending, sign the last batch, and hand back what is left. Returns the signed
        closings. With a `source` they have been sent; without one, or when `error` is set,
        give each to `LeaseAuthority.close`, or call `tick` later. Twice is harmless."""
        if self._pid != os.getpid():
            return ()
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        with self._slow:
            self.error = None
            self._end("closed")
            self._flush()
            closings = tuple(self._signed(c) for c in self._ended)
            self._send()
        return closings

    @property
    def left(self) -> int:
        """Units that can still be spent without a refill."""
        with self._lock:
            return self._left + (self._standby.limit if self._standby else 0)

    def __reduce__(self) -> NoReturn:
        raise TypeError("a lease must not be copied: two copies could spend it twice")

    # Called with `_lock` held, and quick.

    def _time(self) -> int:
        self._at = at = max(self._now(), self._at)  # a clock set back must not extend a lease
        return at

    def _retire(self, lease: Lease, used: int, count: int, head: bytes) -> None:
        self._ended.append(Closing(lease, used, count, head.hex(), self._at, self._signer.kid))

    def _retire_current(self) -> None:
        if self._open:
            self._retire(self._lease, self._lease.limit - self._left, self._count, self._head)
            self._open, self._left = False, 0

    def _retire_standby(self) -> None:
        if (x := self._standby) is not None:
            self._retire(x, 0, 0, hashlib.sha256(canonical(x.body())).digest())
            self._standby = None

    def _switch(self, at: int) -> bool:
        x = self._standby
        if x is None or not x.not_before <= at < x.not_after:
            return False
        self._retire_current()
        self._load(x)
        self._standby = None
        return True

    # Called with `_slow` held.

    def _end(self, why: RefusalCode) -> None:
        with self._lock:
            self._stopped = self._stopped or why
            self._time()
            self._retire_current()
            self._retire_standby()

    def _flush(self) -> None:
        if self._log is not None:
            try:
                self._log.flush(self._now())
            except Exception as e:  # the log keeps the batch and offers it again
                self.error = e

    def _ask(self) -> None:
        """Ask the authority whether we may go on, and for the next lease if we need one."""
        with self._lock:
            if self._stopped is not None:
                return
            at = self._time()
            if self._standby is not None and at >= self._standby.not_after:
                self._retire_standby()
            if at >= self._until and not self._switch(at):
                self._retire_current()
            x, is_open = self._lease, self._open
            low = x.limit * 3 // 10 if self._refill_at is None else self._refill_at
            need = self._standby is None and at >= self._retry and (
                self._left <= low
                or self._max - self._count <= self._max * 3 // 10
                or self._until - at <= (self._until - self._from) * 3 // 10
            )  # fmt: skip
        if self._source is None:
            return
        try:
            if is_open and not self._source.live(x):
                return self._end("revoked")
            if not need:
                return
            new = self._source.renew(x)
            self._accept(new)
            if replace(new, **_VARIES) != replace(x, **_VARIES):
                raise PayError("lease_changed", "The new lease has other terms")
            with self._lock:
                self._standby = new
        except Exception as e:  # keep spending what we hold, until it runs out or expires
            self.error, self._retry = e, at + RETRY_MS

    def _signed(self, c: Closing) -> Closing:
        return replace(c, signature=self._signer.sign(c.body()).signature)

    def _send(self) -> None:
        if self._source is None:
            return
        for c in tuple(self._ended):
            try:
                self._source.close(self._signed(c))
            except Exception as e:
                self.error = e
                if not isinstance(e, PayError) or e.code not in FINAL:
                    continue  # not reached, or busy: send it again next time
            self._ended.remove(c)

    def _run(self, every_s: float) -> None:
        while not self._stop.wait(every_s):
            self.tick()


# what may differ between a lease and its renewal
_VARIES: dict[str, Any] = {
    "id": "", "mandate_version": 0, "policy": "", "not_before": 0, "not_after": 0,
    "kid": "", "signature": "",
}  # fmt: skip


def _void_in_child() -> None:
    for s in _HOLDERS:
        s._lock, s._slow = threading.Lock(), threading.RLock()
        s._stopped, s._left, s._standby, s._ended = "forked", 0, None, []


with suppress(AttributeError):  # Windows has no fork
    os.register_at_fork(after_in_child=_void_in_child)
