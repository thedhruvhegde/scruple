"""Budget leases: spend locally, thousands of times a second, and never pass the budget.

An authority reserves a slice of a mandate's budget once, in its store, and signs a `Lease`.
The holder then decides each payment in memory. Money already reserved cannot be spent
twice, so whatever happens to the holder the mandate's total holds, as long as
(A1) a lease is live in one process, (A2) the rail takes no more than was approved, and
(A3) one approval leads to at most one charge.

Amounts inside a lease are integer *units*: one minor unit is `10 ** scale` units, so a
payment of 0.0001 USD is 1 unit at scale 2. Totals go back to the mandate rounded up.

This library runs inside the agent's process and is not a security boundary. Put the same
limit on the rail as well: see `lease_rails`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from .client import clock
from .log import Batcher
from .model import Facts, Intent, Mandate, Policy
from .receipt import Signer
from .state import Store

LEASE_SCHEMA = "scrumple.lease/1"
CLOSING_SCHEMA = "scrumple.lease_closing/1"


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
    scale: int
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
        raise NotImplementedError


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
    "over_count", "empty", "id_reused", "needs_full_check",
]  # fmt: skip


@dataclass(frozen=True, slots=True)
class Refusal:
    """The lease does not cover this payment. `full`: put it through the full decision.
    `never`: the request itself is wrong and must change."""

    code: RefusalCode
    message: str
    then: Literal["full", "never"] = "full"


@dataclass(frozen=True, slots=True)
class Closing:
    """The holder's signed last word: what was used, and the chain head it ended on."""

    lease: Lease
    used: int  # units
    count: int
    head: str
    at: int
    kid: str = ""
    signature: str = ""

    def body(self) -> dict[str, Any]:
        raise NotImplementedError


class Source(Protocol):
    """What a holder needs from the authority, in this process or across a network."""

    def renew(self, lease: Lease) -> Lease: ...

    def close(self, closing: Closing) -> int: ...

    def live(self, lease: Lease) -> bool: ...


def verify_lease(signed: Lease | Closing, public: str) -> bool:
    raise NotImplementedError


class LeaseAuthority:
    """Grants leases out of a `Store`. A grant is an ordinary reservation, so leases and
    full decisions share one budget and cannot pass it together."""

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
        raise NotImplementedError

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
        """Reserve, then sign. Runs the full `decide` once per payee on the largest payment
        the lease allows, so every risk but the running total is settled here."""
        raise NotImplementedError

    def renew(self, lease: Lease) -> Lease:
        """A new lease on the same terms, for the newest version of the same mandate."""
        raise NotImplementedError

    def close(self, closing: Closing) -> int:
        """Return what was not used. Gives back the minor units that were freed."""
        raise NotImplementedError

    def reclaim(self, lease: Lease, charged_minor: int | None = None) -> int:
        """Settle a lease whose holder is gone. Only after `not_after + skew + rail` time.
        Without the rail's own total the whole lease counts as spent."""
        raise NotImplementedError

    def revoke(self, mandate_id: str) -> int:
        """No more leases under this mandate. Returns what live leases could still spend."""
        raise NotImplementedError

    def live(self, lease: Lease) -> bool:
        raise NotImplementedError

    def exposure(self, mandate_id: str) -> int:
        """The most that live leases can still spend, in minor units."""
        raise NotImplementedError


class LocalSpender:
    """Spends a lease in this process. `spend` touches no disk, network or signature."""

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
        raise NotImplementedError

    def spend(self, payee: str, amount: int, id: str) -> Ticket | Refusal:
        raise NotImplementedError

    def spend_intent(self, intent: Intent) -> Ticket | Refusal:
        """`spend` for a full `Intent`; anything that needs a global check is refused."""
        raise NotImplementedError

    def tick(self) -> None:
        """The slow work: notice a revocation, fetch a refill, close used leases, sign the
        batch. Call it every few milliseconds, or let `start` do so."""
        raise NotImplementedError

    def start(self, every_ms: int = 5) -> None:
        raise NotImplementedError

    def close(self) -> tuple[Closing, ...]:
        """Stop spending, sign the last batch, and hand back what is left."""
        raise NotImplementedError

    @property
    def left(self) -> int:
        """Units that can still be spent without a refill."""
        raise NotImplementedError
