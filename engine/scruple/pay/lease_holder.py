"""The holder's side of a lease: `LocalSpender` decides each payment in memory.

Call order: `spend` for each payment, `tick` (or `start`) for the slow work, `close` at the
end. Use the ticket's id as the rail's idempotency key, always. Ids are remembered for the
current lease and the one before, in one process. So an id comes back as new, and only the
rail stops a second charge, when it is repeated (1) two leases later, which is seconds at high
speed, (2) at another holder, (3) after a restart, or (4) through the full decision.

Use a new `Signer()` in every process and never save its key, so a restarted process cannot
carry on with an old lease. A fork voids the child's copy. A virtual machine snapshot or a
cloned container is not noticed until the copies close: with k copies of a lease of size g,
at most (k - 1) * g is overspent."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from json.encoder import encode_basestring
from typing import Any, Literal, NoReturn
from weakref import WeakKeyDictionary, WeakSet

from .canon import canonical, card_number
from .client import clock
from .lease import Closing, Lease, Source, verify_lease
from .log import Batch, Batcher
from .model import Intent, PayError
from .receipt import Signer, mask

# answers to a closing that sending it again will not change
ANSWERED = ("bad_closing", "bad_lease", "unknown_lease", "lease_cloned", "lease_reclaimed")
OVER = ("revoked", "lease_cloned")  # answers to a refill that no later one will change
RETRY_MS = 250  # wait after a refused refill, so an empty budget is not asked every tick
MAX_WAITING = 50_000  # records not yet signed and written, before payments stop


@dataclass(frozen=True, slots=True)
class Ticket:
    """A local yes. `fresh` is False when this id was approved before: ask the rail what
    happened to it, do not charge again. Until its batch is signed, nothing proves it."""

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
    "over_count", "empty", "bad_id", "id_reused", "needs_full_check", "log_full",
]  # fmt: skip


@dataclass(frozen=True, slots=True)
class Refusal:
    """The lease does not cover this payment. `full`: put it through the full decision, with
    the same id. `never`: do not pay it another way, because the request is wrong or may
    have been paid already."""

    code: RefusalCode
    message: str
    then: Literal["full", "never"] = "full"


REFUSED: Mapping[RefusalCode, Refusal] = {
    r.code: r
    for r in (
        Refusal("forked", "This process is a copy of the one that holds the lease", "never"),
        Refusal("closed", "This lease has been closed"),
        Refusal("revoked", "This mandate gets no more leases"),
        Refusal("not_yet", "The lease has not started; check this machine's clock"),
        Refusal("expired", "The lease has run out of time and no new one has arrived"),
        Refusal("payee", "The lease does not cover this payee and account"),
        Refusal("amount", "The amount must be a whole number of units above zero", "never"),
        Refusal("over_cap", "The payment is larger than the lease allows for one payment"),
        Refusal("over_count", "The lease has made all the payments it allows"),
        Refusal("empty", "The lease does not have enough left for this payment"),
        Refusal("bad_id", "The id must be 1 to 128 characters and not a card number", "never"),
        Refusal("id_reused", "This id was used for a different payment", "never"),
        Refusal("needs_full_check", "The lease does not settle every detail of this payment"),
        Refusal("log_full", "Too many payments are waiting to be written to the log"),
    )
}


def matches_log(closing: Closing, batches: Iterable[Batch]) -> bool:
    """True if the holder's log tells the same story as its closing: the same records in the
    same order, and the same sum. Check the batches themselves with `verify_chain`."""
    lease, used, count = closing.lease, 0, 0
    head = _start(lease)
    for record in (r for b in batches for r in b.records):
        x = json.loads(record)
        if x["lease"] == lease.id:
            used, count = used + x["amount"], count + 1
            head = hashlib.sha256(head + record).digest()
    return (used, count, head.hex()) == (closing.used, closing.count, closing.head)


def _start(lease: Lease) -> bytes:
    """The head of a lease's chain before its first record."""
    return hashlib.sha256(canonical(lease.body())).digest()


_HOLDERS: WeakSet[LocalSpender] = WeakSet()
_OPENED: WeakKeyDictionary[Signer, dict[str, object]] = WeakKeyDictionary()


class LocalSpender:
    """Spends a lease in this process. `spend` touches no disk, network or signature.

    `error` holds the last thing that went wrong in `tick`: a refill that was refused, an
    authority that did not answer, a log that could not be written. With `clock_ahead` this
    machine's clock has jumped; time never runs back here, so make a new holder."""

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
        # id: (payee, amount, account, position, head, lease). Plain tuples, because Python's
        # garbage collector stops looking at those, and 80,000 tickets cost it 10 ms
        self._seen: dict[str, tuple[str, int, str, int, bytes, str]] = {}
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
        self._from, self._until = lease.not_before - lease.skew_ms, lease.not_after
        self._head = _start(lease)
        self._before, self._seen = self._seen, {}
        self._middle = f',"currency":{q(lease.currency)},"id":'
        self._payees = {
            p: (
                a,
                f'{{"account":{q(mask(a) if a else a)},"amount":',
                f',"payee":{q(p)},"scale":{decimals}}}',
            )
            for p, a in lease.payees
        }  # fmt: skip
        self._then = f',"lease":{q(lease.id)},"n":'

    def spend(self, payee: str, amount: int, id: str) -> Ticket | Refusal:
        """Approve one payment in memory. `amount` is in units of the lease's scale. Charge
        the rail only for a `Ticket` with `fresh` True, and use `id` as its idempotency key.
        The signed record holds the account masked, as receipts do."""
        if self._pid != os.getpid():
            return REFUSED["forked"]
        with self._lock:
            if type(id) is not str:
                return REFUSED["bad_id"]
            if type(payee) is not str:
                return REFUSED["payee"]
            old = self._seen.get(id) or self._before.get(id)
            if old is not None:
                if old[0] == payee and old[1] == amount:
                    _, _, account, position, head, lease = old
                    return Ticket(id, lease, payee, account, amount, position, head, fresh=False)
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
            log = self._log
            if log is not None and log.waiting >= MAX_WAITING:
                return REFUSED["log_full"]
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
            position = self._total if log is None else log.append(record)
            self._total += 1
            self._seen[id] = (payee, amount, account, position, head, self._lease.id)
            return Ticket(id, self._lease.id, payee, account, amount, position, head)

    def spend_intent(self, intent: Intent) -> Ticket | Refusal:
        """`spend` for a full `Intent`, the same one to give the rail. One that holds anything
        the grant did not settle is refused."""
        x = self._lease
        if not x.covers(intent):
            with self._lock:
                known = intent.id in self._seen or intent.id in self._before
            return REFUSED["id_reused" if known else "needs_full_check"]
        return self.spend(intent.payee, intent.amount_minor * int(10**x.scale), intent.id)

    def tick(self) -> None:
        """The slow work: notice a changed mandate, fetch a refill, close used leases, sign the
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
        give each to `LeaseAuthority.close`, or call `tick` later. Twice is harmless. Payments
        stop at once, but this waits for a call to the `source` that is still running."""
        if self._pid != os.getpid():
            return ()
        self._stop.set()
        with self._lock:
            self._stopped = self._stopped or "closed"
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
            self._retire(x, 0, 0, _start(x))
            self._standby = None

    def _switch(self, at: int) -> bool:
        x = self._standby
        if x is None or not x.not_before - x.skew_ms <= at < x.not_after:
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
                or self._until - at <= (x.not_after - x.not_before) * 3 // 10
            )  # fmt: skip
        if self._source is None:
            return
        try:
            if is_open and not self._source.live(x):  # a new one may still be had
                self._let_go()
                self._send()
                need = True
            if not need:
                return
            new = self._source.renew(x)
            self._accept(new)
            if replace(new, **_VARIES) != replace(x, **_VARIES):
                raise PayError("lease_changed", "The new lease has other terms")
            with self._lock:
                self._standby = new
                if ahead := new.not_after <= self._time():
                    self._retire_standby()
            if ahead:
                raise PayError("clock_ahead", "A new lease is over already by this machine's clock")
        except Exception as e:  # keep spending what we hold, until it runs out or expires
            self.error, self._retry = e, at + RETRY_MS
            code = e.code if isinstance(e, PayError) else ""
            if code in OVER:
                self._end("revoked")
            elif code == "lease_payee":  # no longer a payment the owner's records allow
                self._let_go()

    def _let_go(self) -> None:
        """Give up what we hold, but go on asking for more."""
        with self._lock:
            self._retire_current()
            self._retire_standby()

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
                if not isinstance(e, PayError) or e.code not in ANSWERED:
                    continue  # not reached, or busy: send it again next time
            self._ended.remove(c)

    def _run(self, every_s: float) -> None:
        while not self._stop.wait(every_s):
            self.tick()


# what may differ between a lease and its renewal
_VARIES: dict[str, Any] = {
    "id": "", "mandate_version": 0, "policy": "", "not_before": 0, "not_after": 0,
    "skew_ms": 0, "kid": "", "signature": "",
}  # fmt: skip


def _void_in_child() -> None:
    for s in _HOLDERS:
        s._lock, s._slow = threading.Lock(), threading.RLock()
        s._stopped, s._left, s._standby, s._ended = "forked", 0, None, []


with suppress(AttributeError):  # Windows has no fork
    os.register_at_fork(after_in_child=_void_in_child)
