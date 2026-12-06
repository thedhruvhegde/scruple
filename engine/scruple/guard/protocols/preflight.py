"""Pre-flight: one protocol object, checked against the protocol's rules and the user's
Guard policy, with one verdict (allow / step_up / deny) and one evidence record.

    adapter.normalise(payload, ctx)            # P-* checks, Constraints, PaymentFacts
    effective = intersect(policy, constraints) # never wider than either
    authorize(effective, request, state, ...)  # the Guard's G-* rules, unchanged
    + P-AMOUNT, P-PAYEE, P-BUDGET, P-RECUR, P-WINDOW, P-NONCE
    verdict = the worst outcome of every rule

**Intersection** (`effective_mandate`): per-payment cap = the smaller; validity window =
the overlap (empty: P-WINDOW denies); merchant allow-lists intersect (an empty
intersection allows no merchant); intent items intersect by category (smaller quantity
and unit price; a category in only one side is not allowed); the currency, cumulative
cap, step-up threshold, MCC lists, blocked merchants and duplicate window are the
policy's. A protocol limit the policy does not have (an AP2 budget, an x402 single
payment) is checked as its own P-* rule over the per-authorisation ledger. Tightening
either side can only remove allows: tests/guard_protocols/test_properties.py checks it.

The user's policy is a Guard `Mandate`. When the caller passes the policy key, G-SIG
checks the policy's own signature; otherwise the policy is taken as already verified by
the caller (the service signs the effective mandate with an internal key so the Guard's
G-SIG rule reads "verified upstream").

State: `GuardState` per policy (the Guard's cumulative cap, duplicates, recurrence),
`ProtocolLedger` per protocol authorisation (budgets and reuse counts) and the
`NonceStore` (replay). `commit` updates all three only for an allowed payment, so a
denied or stepped-up attempt costs nothing.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from scruple.guard.mandate import (
    CartLine,
    IntentItem,
    Mandate,
    MerchantRecord,
    PaymentRequest,
    sign_mandate,
    signature_ok,
)
from scruple.guard.protocols.base import (
    Constraints,
    Normalised,
    PaymentFacts,
    ProtocolAdapter,
    ProtocolError,
    VerifyContext,
    check,
)
from scruple.guard.rules import RANK, Decision, GuardState, RuleResult, Verdict, authorize
from scruple.hashing import content_hash

BIG = 10**30
NO_MERCHANT = "__no_merchant_allowed__"
NO_CATEGORY = "__no_category_allowed__"
PROTOCOL_ONLY = "protocol-only"
UNCATEGORISED = "uncategorised"


class ProtocolLedger:
    """Payments made under each protocol authorisation (`Constraints.ref`)."""

    def __init__(self) -> None:
        self._by: dict[str, list[tuple[int, datetime]]] = {}
        self._lock = threading.Lock()

    def spent(self, ref: str) -> int:
        with self._lock:
            return sum(a for a, _ in self._by.get(ref, ()))

    def count(self, ref: str) -> int:
        with self._lock:
            return len(self._by.get(ref, ()))

    def last(self, ref: str) -> datetime | None:
        with self._lock:
            xs = self._by.get(ref)
            return xs[-1][1] if xs else None

    def add(self, ref: str, amount: int, at: datetime) -> None:
        with self._lock:
            self._by.setdefault(ref, []).append((amount, at))


@dataclass(frozen=True)
class PreflightResult:
    protocol: str
    version: str
    verdict: Verdict
    decision: Decision
    normalised: Normalised | None
    request: PaymentRequest | None
    effective: Mandate | None

    @property
    def reasons(self) -> tuple[RuleResult, ...]:
        return self.decision.reasons

    def rule(self, rule_id: str) -> RuleResult | None:
        return next((r for r in self.decision.rules if r.rule == rule_id), None)

    def failed(self) -> tuple[str, ...]:
        return tuple(r.rule for r in self.decision.rules if r.outcome != "allow")

    def summary(self) -> dict[str, Any]:
        n = self.normalised
        return {
            "protocol": self.protocol,
            "version": self.version,
            "verdict": self.verdict,
            "reasons": [r.model_dump() for r in self.decision.reasons],
            "request_digest": self.decision.request_digest,
            "mandate_digest": self.decision.mandate_digest,
            "payment": None
            if n is None
            else {
                "merchant_id": n.payment.merchant_id,
                "payee": n.payment.payee,
                "currency": n.payment.currency,
                "amount_micro": n.payment.amount,
                "agent": n.payment.agent,
                "authorisation_ref": n.constraints.ref,
            },
        }


def _items(
    policy: tuple[IntentItem, ...], proto: tuple[IntentItem, ...] | None
) -> tuple[IntentItem, ...]:
    if proto is None:
        return policy
    if not policy:
        return proto
    pmap = {i.category: i for i in policy}
    out = []
    for it in proto:
        p = pmap.get(it.category)
        if p is not None:
            out.append(
                IntentItem(
                    category=it.category,
                    max_quantity=min(p.max_quantity, it.max_quantity),
                    max_unit_minor=min(p.max_unit_minor, it.max_unit_minor),
                )
            )
    return tuple(out) or (IntentItem(category=NO_CATEGORY, max_quantity=1, max_unit_minor=1),)


def effective_mandate(
    policy: Mandate | None, c: Constraints, p: PaymentFacts, now: datetime
) -> tuple[Mandate, bool]:
    """The intersection of the policy and the protocol's constraints, and whether the
    validity window is non-empty."""
    if policy is None:
        policy = Mandate(
            mandate_id=PROTOCOL_ONLY,
            principal_id=c.principal[:64] or "unknown",
            agent_id=p.agent[:64],
            currency=c.currency or p.currency,
            issued_at=now - timedelta(days=36500),
            expires_at=now + timedelta(days=36500),
            per_txn_cap_minor=BIG,
            cumulative_cap_minor=BIG,
            duplicate_window_hours=24,
        )
    start = max(policy.issued_at, c.not_before) if c.not_before else policy.issued_at
    end = min(policy.expires_at, c.not_after) if c.not_after else policy.expires_at
    window_ok = end > start
    if not window_ok:
        end = start + timedelta(microseconds=1)
    per_txn = policy.per_txn_cap_minor
    if c.per_txn_max is not None:
        per_txn = min(per_txn, max(c.per_txn_max, 1))
    per_txn = min(per_txn, policy.cumulative_cap_minor)
    merchants = policy.allowed_merchants
    if c.merchants is not None:
        merchants = (
            tuple(m for m in merchants if m in c.merchants) if merchants else tuple(c.merchants)
        ) or (NO_MERCHANT,)
    eff = policy.model_copy(
        update={
            "issued_at": start,
            "expires_at": end,
            "per_txn_cap_minor": per_txn,
            "allowed_merchants": merchants,
            "items": _items(policy.items, c.items),
            "signature": "",
        }
    )
    return Mandate.model_validate(eff.model_dump()), window_ok


def to_request(
    n: Normalised, policy_id: str, now: datetime, registry: Mapping[str, MerchantRecord]
) -> PaymentRequest:
    p = n.payment
    rec = registry.get(p.merchant_id)
    lines = p.lines
    rest = p.amount - p.shipping - p.tax
    if not lines and rest > 0:
        # a format without cart lines (x402, KYAPay): one opaque, uncategorised line, so
        # the amount still equals the cart and an itemised policy cannot be satisfied
        lines = (
            CartLine(
                sku=f"opaque:{n.protocol}:{p.payee}"[:64],
                category=UNCATEGORISED,
                quantity=1,
                unit_minor=rest,
            ),
        )
    return PaymentRequest(
        request_id=p.request_id[:64],
        mandate_id=policy_id,
        agent_id=p.agent[:64],
        merchant_id=p.merchant_id[:64],
        mcc=(p.mcc or (rec.mcc if rec else "0000"))[:8],
        payee_account=p.payee[:64],
        currency=p.currency,
        amount_minor=max(p.amount, 1),  # P-AMOUNT denies a non-positive amount
        lines=lines,
        shipping_minor=p.shipping,
        tax_minor=p.tax,
        recurring=p.recurring,
        idempotency_key=(p.idempotency_key or p.request_id)[:128],
        at=now,
    )


def _protocol_rules(
    n: Normalised, ctx: VerifyContext, ledger: ProtocolLedger, window_ok: bool
) -> list[RuleResult]:
    c, p = n.constraints, n.payment
    out: list[RuleResult] = []
    out.append(
        check(
            "P-WINDOW",
            window_ok,
            "the policy and the protocol authorisation overlap in time"
            if window_ok
            else "the policy's validity and the protocol authorisation's do not overlap",
            "empty_window",
        )
    )
    if c.currency is not None:
        out.append(
            check(
                "P-ASSET",
                p.currency == c.currency,
                f"payment in {p.currency}, authorisation in {c.currency}",
                "currency_mismatch",
            )
        )
    if p.amount <= 0:
        out.append(check("P-AMOUNT", False, "the amount is not positive", "non_positive"))
    elif c.per_txn_min is not None:
        out.append(
            check(
                "P-AMOUNT",
                p.amount >= c.per_txn_min,
                f"amount {p.amount} against the authorisation's minimum {c.per_txn_min}",
                "below_minimum",
            )
        )
    if c.payees is not None:
        out.append(
            check(
                "P-PAYEE",
                p.payee in c.payees,
                f"payee {p.payee} against the authorised payees {list(c.payees)}",
                "payee_not_allowed",
            )
        )
    if c.budget_max is not None:
        spent = ledger.spent(c.ref)
        out.append(
            check(
                "P-BUDGET",
                spent + p.amount <= c.budget_max,
                f"spent {spent} + {p.amount} under this authorisation, budget {c.budget_max}",
                "budget_exceeded",
            )
        )
    count = ledger.count(c.ref)
    rec_problems: list[str] = []
    if p.recurring and c.recurring_allowed is False:
        rec_problems.append("the authorisation is for a one-time payment")
    ar = c.agent_recurrence
    if ar is not None:
        if ar.max_occurrences is not None and count >= ar.max_occurrences:
            rec_problems.append(f"used {count} times (max {ar.max_occurrences})")
        last = ledger.last(c.ref)
        if last is not None and ctx.now - last < ar.min_interval:
            rec_problems.append(f"less than {ar.min_interval} since the last use")
        if ar.not_before is not None and ctx.now < ar.not_before:
            rec_problems.append("before the recurrence start")
        if ar.not_after is not None and ctx.now > ar.not_after:
            rec_problems.append("after the recurrence end")
    elif c.single_use and count >= 1:
        rec_problems.append("a single-use authorisation was already used")
    out.append(
        check(
            "P-RECUR",
            not rec_problems,
            "; ".join(rec_problems) or "use of the authorisation allowed",
            "reuse",
        )
    )
    t = ctx.now.timestamp()
    used = [k for k in p.replay_keys if ctx.nonces.seen(k, t)]
    out.append(
        check(
            "P-NONCE",
            not used,
            f"already used: {used}" if used else "nonces unused",
            "replay",
        )
    )
    return out


def _worst(rules: tuple[RuleResult, ...]) -> Verdict:
    v: Verdict = "allow"
    for r in rules:
        if RANK[r.outcome] > RANK[v]:
            v = r.outcome
    return v


SERVICE_KEY = secrets.token_bytes(32)


def _payload_digest(payload: Any) -> str:
    """sha256 of the object as received (a Decimal from strict JSON parsing is tagged,
    anything else unserialisable is named by type: hostile input never raises here)."""
    if isinstance(payload, bytes):
        return hashlib.sha256(payload).hexdigest()
    if isinstance(payload, str):
        return hashlib.sha256(payload.encode("utf-8", "surrogatepass")).hexdigest()

    def tag(o: object) -> object:
        return {"$decimal": str(o)} if isinstance(o, Decimal) else {"$type": type(o).__name__}

    try:
        text = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), default=tag, ensure_ascii=True
        )
    except (ValueError, RecursionError):
        text = repr(type(payload))
    return hashlib.sha256(text.encode()).hexdigest()


def evaluate(
    adapter: ProtocolAdapter,
    payload: Any,
    ctx: VerifyContext,
    *,
    policy: Mandate | None,
    state: GuardState | None = None,
    ledger: ProtocolLedger | None = None,
    registry: Mapping[str, MerchantRecord] | None = None,
    policy_key: str | bytes | None = None,
) -> PreflightResult:
    """Check one protocol object. Pure apart from reading `ctx.nonces` and `ledger`."""
    ledger = ledger if ledger is not None else ProtocolLedger()
    registry = registry or {}
    name, version = adapter.info.name, adapter.info.versions[0]
    payload_digest = _payload_digest(payload)
    try:
        n = adapter.normalise(payload, ctx)
    except ProtocolError as err:
        refused = (check(err.rule, False, err.detail, err.code),)
        d = Decision(
            verdict="deny",
            rules=refused,
            request_id="unparsed",
            request_digest=payload_digest,
            mandate_id=policy.mandate_id if policy else "none",
            mandate_digest=policy.digest() if policy else "none",
            state_digest=state.digest() if state else "none",
            at=ctx.now,
        )
        return PreflightResult(name, version, "deny", d, None, None, None)
    version = n.version
    eff, window_ok = effective_mandate(policy, n.constraints, n.payment, ctx.now)
    st = state if state is not None else GuardState(mandate_id=eff.mandate_id)
    req = to_request(n, eff.mandate_id, ctx.now, registry)
    g = authorize(sign_mandate(eff, SERVICE_KEY), req, st, registry, key=SERVICE_KEY)
    g_rules = list(g.rules)
    if policy is not None and policy_key is not None:
        ok = signature_ok(policy, policy_key)
        g_rules[0] = check(
            "G-SIG",
            ok,
            "the policy's signature verifies" if ok else "the policy signature does not verify",
            "bad_policy_signature",
        )
    else:
        g_rules[0] = check("G-SIG", True, "policy verified upstream")
    rules = (*n.checks, *_protocol_rules(n, ctx, ledger, window_ok), *g_rules)
    d = g.model_copy(
        update={
            "verdict": _worst(rules),
            "rules": rules,
            "mandate_id": eff.mandate_id,
            "mandate_digest": eff.digest(),
        }
    )
    return PreflightResult(name, version, d.verdict, d, n, req, eff)


def commit(
    res: PreflightResult,
    ctx: VerifyContext,
    *,
    state: GuardState,
    ledger: ProtocolLedger,
    retention: timedelta = timedelta(days=2),
) -> GuardState:
    """Record an allowed payment: Guard state, protocol ledger, nonces. Returns the new
    state (unchanged if the payment was not allowed or a nonce raced)."""
    if res.verdict != "allow" or res.normalised is None or res.request is None:
        return state
    n = res.normalised
    t = ctx.now.timestamp()
    if not ctx.nonces.consume(n.payment.replay_keys, (ctx.now + retention).timestamp(), t):
        return state
    ledger.add(n.constraints.ref, n.payment.amount, ctx.now)
    return state.after(res.request)


@dataclass
class Session:
    """A policy, its spend state and ledger: what a wallet keeps per user mandate."""

    policy: Mandate | None
    ctx: VerifyContext
    registry: Mapping[str, MerchantRecord]
    state: GuardState = field(init=False)
    ledger: ProtocolLedger = field(default_factory=ProtocolLedger)
    policy_key: str | bytes | None = None

    def __post_init__(self) -> None:
        mid = self.policy.mandate_id if self.policy else PROTOCOL_ONLY
        self.state = GuardState(mandate_id=mid)

    def check(
        self,
        adapter: ProtocolAdapter,
        payload: Any,
        now: datetime | None = None,
        *,
        commit_: bool = True,
    ) -> PreflightResult:
        ctx = self.ctx if now is None else self.ctx.at(now)
        res = evaluate(
            adapter,
            payload,
            ctx,
            policy=self.policy,
            state=self.state,
            ledger=self.ledger,
            registry=self.registry,
            policy_key=self.policy_key,
        )
        if commit_ and res.verdict == "allow":
            self.state = commit(res, ctx, state=self.state, ledger=self.ledger)
        return res


def digest_of(obj: Any) -> str:
    return content_hash(obj)


__all__ = [
    "BIG",
    "NO_CATEGORY",
    "NO_MERCHANT",
    "PreflightResult",
    "ProtocolLedger",
    "Session",
    "commit",
    "effective_mandate",
    "evaluate",
    "to_request",
]
