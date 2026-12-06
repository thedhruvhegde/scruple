"""Shared types for the agent-payment protocol adapters.

An adapter turns one protocol object (an AP2 mandate chain, a Visa TAP-signed request, a
Verifiable Intent chain, an ACP delegated payment, an x402 payment payload, a KYAPay
token) into a protocol-neutral `Normalised`: what the protocol's own authorisation
allows (`Constraints`), the payment being attempted (`PaymentFacts`) and the result of
every protocol-level check (`Check`, ids `P-*`). `scruple.guard.protocols.preflight`
then intersects the constraints with the user's Guard policy and runs the Guard.

Protocol check ids (all deny on failure):

| id        | checks                                                                      |
|-----------|-----------------------------------------------------------------------------|
| P-STRUCT  | the object parses and has the fields and types the format requires          |
| P-VER     | the protocol version / type is one we support                               |
| P-ALG     | the algorithm is allowed (never none or a MAC; no downgrade; key type fits) |
| P-KEY     | the key is in the trust store, for this role and protocol                   |
| P-SIG     | every signature verifies                                                    |
| P-CHAIN   | delegation chain integrity: disclosures, sd_hash, key binding (cnf)         |
| P-BIND    | the payment is bound to what was authorised (hashes, ids, audience, terms)  |
| P-FRESH   | timestamps: not before / not after, clock skew, maximum lifetime            |
| P-NONCE   | the nonce / token id has not been used (replay)                             |
| P-CONSTR  | every constraint is understood and well formed                              |
| P-ASSET   | x402: scheme, network and asset are accepted                                |

Preflight adds P-AMOUNT (minimum amount), P-PAYEE (allowed payees), P-BUDGET
(protocol budget), P-RECUR (agent recurrence) and P-WINDOW (empty validity window).
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Literal

from scruple.guard.mandate import CartLine, IntentItem
from scruple.guard.protocols.jose import JoseError, KeyRecord
from scruple.guard.rules import RuleResult, Verdict

PROTOCOL_RULES = (
    "P-STRUCT",
    "P-VER",
    "P-ALG",
    "P-KEY",
    "P-SIG",
    "P-CHAIN",
    "P-BIND",
    "P-FRESH",
    "P-NONCE",
    "P-CONSTR",
    "P-ASSET",
    "P-AMOUNT",
    "P-PAYEE",
    "P-BUDGET",
    "P-RECUR",
    "P-WINDOW",
)

# Which rule ids say the same thing across the protocol and the Guard layers: used to
# compare decisions across formats (cross-protocol equivalence).
REASON_CLASS: dict[str, str] = {
    "P-STRUCT": "structure",
    "P-VER": "structure",
    "P-ALG": "crypto",
    "P-KEY": "crypto",
    "P-SIG": "crypto",
    "P-CHAIN": "crypto",
    "P-BIND": "binding",
    "P-FRESH": "time",
    "P-NONCE": "replay",
    "P-CONSTR": "structure",
    "P-ASSET": "currency",
    "P-AMOUNT": "per_txn",
    "P-PAYEE": "payee",
    "P-BUDGET": "cumulative",
    "P-RECUR": "recurrence",
    "P-WINDOW": "time",
    "G-SIG": "crypto",
    "G-BIND": "binding",
    "G-TIME": "time",
    "G-CUR": "currency",
    "G-CART": "cart",
    "G-TXN": "per_txn",
    "G-CUM": "cumulative",
    "G-MER": "merchant",
    "G-BEN": "payee",
    "G-REC": "recurrence",
    "G-DUP": "duplicate",
    "G-STEP": "step_up",
}


class ProtocolError(ValueError):
    """A protocol object that fails a check before it can be normalised."""

    def __init__(self, rule: str, code: str, detail: str) -> None:
        self.rule = rule
        self.code = code
        self.detail = detail
        super().__init__(f"{rule}/{code}: {detail}")


def check(rule: str, ok: bool, detail: str, code: str = "", fail: Verdict = "deny") -> RuleResult:
    return RuleResult(
        rule=rule, outcome="allow" if ok else fail, detail=detail if ok else f"{code}: {detail}"
    )


def jose_rule(err: JoseError) -> str:
    """The protocol rule a JOSE error belongs to."""
    return {
        "alg_forbidden": "P-ALG",
        "alg_not_allowed": "P-ALG",
        "alg_key_mismatch": "P-ALG",
        "embedded_key": "P-KEY",
        "unknown_key": "P-KEY",
        "bad_key": "P-KEY",
        "bad_signature": "P-SIG",
        "crit_unknown": "P-STRUCT",
        "typ_mismatch": "P-VER",
        "sd_alg": "P-ALG",
        "sd_hash": "P-CHAIN",
        "bad_disclosure": "P-CHAIN",
        "httpsig_syntax": "P-STRUCT",
        "httpsig_component": "P-BIND",
    }.get(err.code, "P-STRUCT")


def as_protocol_error(err: JoseError) -> ProtocolError:
    return ProtocolError(jose_rule(err), err.code, err.detail)


# --- normalised output ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentRecurrence:
    """An open authorisation the agent may use more than once."""

    max_occurrences: int | None
    min_interval: timedelta
    not_before: datetime | None = None
    not_after: datetime | None = None


@dataclass(frozen=True)
class Constraints:
    """What the protocol's own authorisation allows. `None` means the format did not
    express that limit (the user's policy alone applies)."""

    ref: str  # stable id of the authorisation (budgets and reuse are counted per ref)
    principal: str
    currency: str | None = None
    per_txn_max: int | None = None  # canonical micro-units
    per_txn_min: int | None = None
    budget_max: int | None = None
    merchants: tuple[str, ...] | None = None
    payees: tuple[str, ...] | None = None
    not_before: datetime | None = None
    not_after: datetime | None = None
    items: tuple[IntentItem, ...] | None = None
    recurring_allowed: bool | None = None
    agent_recurrence: AgentRecurrence | None = None
    single_use: bool = False  # one successful payment per ref


@dataclass(frozen=True)
class PaymentFacts:
    """The payment the protocol object would make, in canonical micro-units."""

    request_id: str
    agent: str  # the authenticated presenter (key owner, wallet owner)
    merchant_id: str
    payee: str
    currency: str
    amount: int
    lines: tuple[CartLine, ...] = ()
    shipping: int = 0
    tax: int = 0
    recurring: bool = False
    idempotency_key: str = ""
    replay_keys: tuple[str, ...] = ()  # protocol nonces this payment consumes
    mcc: str | None = None


@dataclass(frozen=True)
class Normalised:
    protocol: str
    version: str
    constraints: Constraints
    payment: PaymentFacts
    checks: tuple[RuleResult, ...]
    meta: Mapping[str, Any] = field(default_factory=dict)

    @property
    def protocol_ok(self) -> bool:
        return all(c.outcome == "allow" for c in self.checks)


# --- trust and replay ----------------------------------------------------------------------------


class TrustStore:
    """Keys a verifier trusts, by protocol and key id, each for a set of roles."""

    def __init__(self, records: Iterable[tuple[str, KeyRecord]] = ()) -> None:
        self._by: dict[tuple[str, str], KeyRecord] = {}
        self._revoked: set[tuple[str, str]] = set()
        for proto, rec in records:
            self.add(proto, rec)

    def add(self, protocol: str, rec: KeyRecord) -> None:
        self._by[(protocol, rec.kid)] = rec

    def revoke(self, protocol: str, kid: str) -> None:
        self._revoked.add((protocol, kid))

    def records(self, protocol: str | None = None) -> list[tuple[str, KeyRecord]]:
        return [(p, r) for (p, _k), r in self._by.items() if protocol is None or p == protocol]

    def get(self, protocol: str, kid: object, role: str) -> KeyRecord:
        if not isinstance(kid, str) or not kid:
            raise ProtocolError("P-KEY", "no_kid", "no key id")
        rec = self._by.get((protocol, kid))
        if rec is None:
            raise ProtocolError("P-KEY", "unknown_key", f"no trusted {protocol} key {kid!r}")
        if (protocol, kid) in self._revoked:
            raise ProtocolError("P-KEY", "revoked_key", f"key {kid!r} is revoked")
        if role not in rec.roles:
            raise ProtocolError(
                "P-KEY",
                "wrong_role",
                f"key {kid!r} is trusted as {sorted(rec.roles)}, not {role} (key confusion)",
            )
        return rec

    def owner_of_thumbprint(self, protocol: str, jkt: str) -> str | None:
        from scruple.guard.protocols.jose import thumbprint

        for (p, _), rec in self._by.items():
            if p == protocol and thumbprint(rec.key) == jkt:
                return rec.owner or None
        return None


class NonceStore:
    """Protocol nonces seen, with expiry (a nonce only needs to be remembered while the
    object carrying it could still be accepted). Bounded: when full, the oldest entries
    go first, and a nonce evicted early is still refused by the freshness window as long
    as `capacity` exceeds the number of payments inside one window (the default holds a
    million). Thread-safe."""

    def __init__(self, capacity: int = 1_000_000) -> None:
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._cap = capacity
        self._lock = threading.Lock()

    def seen(self, key: str, now: float) -> bool:
        """Is `key` live at `now` (the decision time, seconds since the epoch)?"""
        with self._lock:
            exp = self._seen.get(key)
            return exp is not None and exp >= now

    def consume(self, keys: Iterable[str], until: float, now: float) -> bool:
        """Record every key until `until`; False (and nothing recorded) if any key is
        already live at `now`. Times are the decision clock, never the wall clock, so a
        simulated or replayed decision stream behaves like a live one."""
        ks = list(keys)
        with self._lock:
            if any(self._seen.get(k, -1.0) >= now for k in ks):
                return False
            for k in ks:
                self._seen[k] = max(until, now + 1)
                self._seen.move_to_end(k)
            while len(self._seen) > self._cap:
                self._seen.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._seen)


@dataclass(frozen=True)
class X402Asset:
    network: str  # v1 name ("base") or CAIP-2 ("eip155:8453")
    address: str
    currency: str
    decimals: int
    eip712_name: str
    eip712_version: str
    chain_id: int


@dataclass
class VerifyContext:
    """What a verifier knows beside the object: the time, its trust store, nonces seen,
    the merchants it serves and protocol settings."""

    now: datetime
    trust: TrustStore
    nonces: NonceStore = field(default_factory=NonceStore)
    skew: timedelta = timedelta(seconds=30)
    wallets: dict[str, str] = field(default_factory=dict)  # x402 address (lower) -> owner
    x402_assets: tuple[X402Asset, ...] = ()
    acp_api_versions: tuple[str, ...] = ("2026-04-17", "2026-01-30", "2026-01-16")
    tap_max_window: timedelta = timedelta(minutes=8)
    kyapay_issuers: tuple[str, ...] = ()
    audiences: dict[str, str] = field(default_factory=dict)  # protocol -> our audience id

    def __post_init__(self) -> None:
        if self.now.tzinfo is None:
            raise ValueError("VerifyContext.now must be timezone-aware")

    def at(self, now: datetime) -> VerifyContext:
        return replace(self, now=now)


def parse_time(raw: object, where: str) -> datetime:
    """RFC 3339 date-time with an explicit offset (`Z` or +hh:mm)."""
    if not isinstance(raw, str) or len(raw) > 40:
        raise ProtocolError("P-STRUCT", "bad_time", f"{where} must be an RFC 3339 string")
    s = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        raise ProtocolError("P-STRUCT", "bad_time", f"{where} {raw!r} is not RFC 3339") from None
    if t.tzinfo is None or "T" not in raw:
        raise ProtocolError("P-STRUCT", "bad_time", f"{where} {raw!r} has no time zone")
    return t.astimezone(UTC)


def parse_epoch(raw: object, where: str) -> datetime:
    """A NumericDate (integer seconds); floats and bools are refused."""
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw < 2**34:
        raise ProtocolError("P-STRUCT", "bad_time", f"{where} must be integer seconds")
    return datetime.fromtimestamp(raw, UTC)


def iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def req_str(obj: Mapping[str, Any], key: str, where: str, max_len: int = 512) -> str:
    v = obj.get(key)
    if not isinstance(v, str) or not v or len(v) > max_len:
        raise ProtocolError(
            "P-STRUCT", "missing_field", f"{where}.{key} must be a non-empty string"
        )
    return v


def req_obj(obj: Mapping[str, Any], key: str, where: str) -> dict[str, Any]:
    v = obj.get(key)
    if not isinstance(v, dict):
        raise ProtocolError("P-STRUCT", "missing_field", f"{where}.{key} must be an object")
    return v


def req_list(obj: Mapping[str, Any], key: str, where: str) -> list[Any]:
    v = obj.get(key)
    if not isinstance(v, list):
        raise ProtocolError("P-STRUCT", "missing_field", f"{where}.{key} must be an array")
    return v


def host_of(url: object) -> str:
    """The lower-case host of an https URL (merchant and payee identities)."""
    from urllib.parse import urlsplit

    if not isinstance(url, str) or len(url) > 2048:
        raise ProtocolError("P-STRUCT", "bad_url", "a URL must be a string")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ProtocolError("P-STRUCT", "bad_url", f"{url!r} is not an https URL")
    return parts.hostname.lower()


@dataclass(frozen=True)
class ProtocolInfo:
    name: str
    title: str
    owner: str
    versions: tuple[str, ...]
    objects: tuple[str, ...]
    crypto: tuple[str, ...]
    capabilities: frozenset[str]
    sources: tuple[str, ...]
    verified: tuple[str, ...]
    modelled: tuple[str, ...]
    not_covered: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "owner": self.owner,
            "versions": list(self.versions),
            "objects": list(self.objects),
            "crypto": list(self.crypto),
            "capabilities": sorted(self.capabilities),
            "sources": list(self.sources),
            "verified": list(self.verified),
            "modelled": list(self.modelled),
            "not_covered": list(self.not_covered),
        }


class ProtocolAdapter(ABC):
    """One agent-payment format."""

    info: ClassVar[ProtocolInfo]

    @abstractmethod
    def parse(self, payload: Any) -> Any:
        """Structural parse; raises `ProtocolError` (P-STRUCT / P-VER)."""

    @abstractmethod
    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        """Parse, verify and normalise. Raises `ProtocolError` only when nothing can be
        normalised; otherwise failing checks are in `Normalised.checks`."""


Capability = Literal[
    "per_txn_max",
    "budget",
    "merchant_allowlist",
    "payee_allowlist",
    "expiry",
    "cart_lines",
    "agent_recurrence",
    "min_amount",
]


__all__ = [
    "PROTOCOL_RULES",
    "REASON_CLASS",
    "AgentRecurrence",
    "Constraints",
    "NonceStore",
    "Normalised",
    "PaymentFacts",
    "ProtocolAdapter",
    "ProtocolError",
    "ProtocolInfo",
    "TrustStore",
    "VerifyContext",
    "X402Asset",
    "as_protocol_error",
    "check",
    "host_of",
    "iso",
    "jose_rule",
    "parse_epoch",
    "parse_time",
    "req_list",
    "req_obj",
    "req_str",
]
