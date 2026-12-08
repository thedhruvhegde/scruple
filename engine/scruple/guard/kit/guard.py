"""`Guard`: one call before each agent payment, `guard.check(payment) -> Decision`.

    guard = Guard(mandate=signed_mandate, registry=merchants, key=mandate_key)
    d = guard.check(payment_request)          # a native Guard PaymentRequest
    d = guard.check(ProtocolPayment("ap2", ap2_object))   # or any protocol adapter's object
    d = guard.check(refund_request)           # a RefundRequest (the mandate's refund terms)
    d.verdict                                 # "allow" | "step_up" | "deny"
    d.reasons                                 # the rules that did not allow, worst first
    d.alternative_amount_minor                # the most this mandate allows now, if any
    d.latency_ms, d.metered                   # local timing and the plan's meter

This is a thin, stable facade over the existing Guard. A native `PaymentRequest` goes
through `scruple.guard.rules.authorize` unchanged; a protocol object goes through
`scruple.guard.protocols.preflight.Session.check` (adapter normalisation, intersection
of the mandate with the protocol's own limits, the P-* and G-* rules). Spend state (the
cumulative cap, duplicates, recurrence, protocol budgets and nonces) is the preflight
`Session`'s and is shared by both paths; an allowed payment is recorded unless
`record=False`.

Units: amounts are compared in the mandate's units. For native requests that is the
currency's minor units (cents). Protocol adapters normalise amounts onto canonical
micro-units (`scruple.guard.protocols.money`, USD 1.00 = 1_000_000), so a mandate used
with protocol objects is written in micro-units, as everywhere in
`scruple.guard.protocols`. `Decision.amount_minor` and `alternative_amount_minor` are
in those same units.

Refunds: a `RefundRequest` is checked by `scruple.guard.rules.authorize_refund` (G-RFND,
G-RORIG, G-RDEST, G-RCAP, G-RRATE, G-RDUP) against the same spend state, so a refund must
name a payment this Guard let through; an allowed refund is recorded the same way.

Alerting: `on_decision` (e.g. `scruple.guard.kit.notify.WebhookNotifier`) is called with
every `Decision` after it is made, outside the Guard's lock; whatever it does or raises
never changes or delays the verdict.

Decisions are deterministic in (mandate, state, payment, decision time); only
`latency_ms` and the meter reading depend on the machine and the month. Billing never
changes a verdict (`scruple.guard.kit.metering`).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from scruple.guard.kit.metering import _ENV, Meter, MeterStatus, Usage, UsageStore, _Unset
from scruple.guard.kit.plans import Plan
from scruple.guard.mandate import (
    Mandate,
    MerchantRecord,
    PaymentRequest,
    RefundRequest,
    sign_mandate,
)
from scruple.guard.protocols import get_adapter
from scruple.guard.protocols.base import TrustStore, VerifyContext, check
from scruple.guard.protocols.preflight import SERVICE_KEY, PreflightResult, Session, commit
from scruple.guard.rules import (
    SPLIT_WINDOW,
    GuardState,
    RuleResult,
    Verdict,
    authorize,
    authorize_refund,
)
from scruple.guard.rules import Decision as GuardDecision

NATIVE: Final = "native"
REFUND_AMOUNT_RULES: Final = frozenset({"G-RCAP"})
log = logging.getLogger(__name__)
# rules whose failure an amount alone can cure: the per-payment and cumulative caps, the
# step-up threshold and a protocol authorisation's budget
AMOUNT_RULES: Final = frozenset({"G-TXN", "G-CUM", "G-STEP", "P-BUDGET"})


@dataclass(frozen=True)
class ProtocolPayment:
    """A payment as an agent-payment protocol object (`protocol` is an adapter name from
    `scruple.guard.protocols.NAMES`: ap2, mastercard, visa, acp, x402, kyapay)."""

    protocol: str
    payload: Any


Payment = PaymentRequest | ProtocolPayment | RefundRequest


@dataclass(frozen=True)
class Decision:
    """One pre-flight decision.

    `alternative_amount_minor` is set when the payment was not allowed only because of
    its amount (rules in `AMOUNT_RULES`): the largest amount the mandate would allow
    right now without a step-up, all else equal (an itemised cart must still match the
    intent). `metered` is the plan's meter status for this check; it never changes the
    verdict."""

    verdict: Verdict
    reasons: tuple[RuleResult, ...]
    protocol: str
    request_id: str
    currency: str | None
    amount_minor: int | None
    alternative_amount_minor: int | None
    latency_ms: float
    metered: MeterStatus
    usage: Usage
    recorded: bool
    guard_decision: GuardDecision
    # what was checked: the native request or refund, or the protocol pre-flight result
    # (kept so a step-up can be committed once the user approves)
    request: PaymentRequest | RefundRequest | None = None
    preflight: PreflightResult | None = None

    @property
    def kind(self) -> str:
        return "refund" if isinstance(self.request, RefundRequest) else "payment"

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"

    @property
    def rules(self) -> tuple[RuleResult, ...]:
        """Every rule that ran, in order."""
        return self.guard_decision.rules

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form (the HTTP API returns this)."""
        g = self.guard_decision
        return {
            "verdict": self.verdict,
            "kind": self.kind,
            "reasons": [r.model_dump() for r in self.reasons],
            "protocol": self.protocol,
            "request_id": self.request_id,
            "currency": self.currency,
            "amount_minor": self.amount_minor,
            "alternative_amount_minor": self.alternative_amount_minor,
            "latency_ms": round(self.latency_ms, 3),
            "metered": self.metered,
            "usage": {
                "month": self.usage.month,
                "checks": self.usage.checks,
                "plan": self.usage.plan,
                "free_checks_per_month": self.usage.free_checks_per_month,
            },
            "recorded": self.recorded,
            "rules": [{"rule": r.rule, "outcome": r.outcome} for r in g.rules],
            "request_digest": g.request_digest,
            "mandate_id": g.mandate_id,
            "mandate_digest": g.mandate_digest,
        }


def in_mandate_alternative(
    mandate: Mandate,
    request: PaymentRequest,
    state: GuardState,
    rules: tuple[RuleResult, ...],
    *,
    budget_left: int | None = None,
) -> int | None:
    """The largest amount below the requested one that `mandate` allows now without a
    step-up, when only amount rules failed; else None. Mirrors G-TXN, G-CUM, G-STEP
    (including the 24-hour split window) and a protocol budget (P-BUDGET)."""
    failed = {r.rule for r in rules if r.outcome != "allow"}
    if not failed or not failed <= AMOUNT_RULES:
        return None
    limits = [mandate.per_txn_cap_minor, mandate.cumulative_cap_minor - state.spent_minor]
    if budget_left is not None:
        limits.append(budget_left)
    if mandate.step_up_above_minor is not None:
        recent = sum(
            p.amount_minor
            for p in state.payments
            if p.merchant_id == request.merchant_id
            and timedelta(0) <= request.at - p.at <= SPLIT_WINDOW
        )
        limits.append(mandate.step_up_above_minor - recent)
    if request.recurring and mandate.recurrence is not None:
        limits.append(mandate.recurrence.max_amount_minor)
    alt = min(limits)
    return alt if 0 < alt < request.amount_minor else None


def _refund_alternative(
    mandate: Mandate | None,
    refund: RefundRequest,
    state: GuardState,
    rules: tuple[RuleResult, ...],
) -> int | None:
    """For a refund stopped only by the per-refund maximum (G-RCAP): the most that may be
    refunded now, also bounded by what is left of the captured payment."""
    failed = {r.rule for r in rules if r.outcome != "allow"}
    if (
        mandate is None
        or mandate.refunds is None
        or not failed
        or not failed <= REFUND_AMOUNT_RULES
    ):
        return None
    limits = [mandate.refunds.max_per_refund_minor]
    paid = next((p for p in state.payments if p.request_id == refund.payment_id), None)
    if paid is not None:
        limits.append(paid.amount_minor - state.refunded(refund.payment_id))
    alt = min(limits)
    return alt if 0 < alt < refund.amount_minor else None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Guard:
    """Pre-flight checks of agent payments against one user mandate.

    - `mandate`: the user's signed Guard `Mandate`.
    - `plan`: a `Plan` or plan name (`scruple.guard.kit.plans.PLANS`).
    - `registry`: the merchants the wallet knows (`merchant_id -> MerchantRecord`);
      `registries` overrides it per protocol (an x402 payee is an address) or for
      `"native"`.
    - `key`: the mandate's signing key; with it G-SIG verifies the signature, without
      it the mandate is taken as verified upstream (as the pre-flight service does).
    - `context`: protocol verification context (trusted keys, nonces, settings); only
      needed for protocol objects.
    - `meter` / `usage_store` / `api_key`: local metering; by default a file store
      (`~/.scrumple/guard-usage.json`) and `$SCRUMPLE_API_KEY`.
    - `clock`: decision time for protocol objects and the meter's month.
    - `on_decision`: called with every `Decision` (alerting, e.g. a `WebhookNotifier`);
      exceptions are logged and swallowed, the verdict is never changed.
    """

    def __init__(
        self,
        mandate: Mandate,
        plan: Plan | str = "developer",
        *,
        registry: Mapping[str, MerchantRecord],
        registries: Mapping[str, Mapping[str, MerchantRecord]] | None = None,
        key: str | bytes | None = None,
        context: VerifyContext | None = None,
        meter: Meter | None = None,
        usage_store: UsageStore | None = None,
        api_key: str | _Unset | None = _ENV,
        clock: Callable[[], datetime] | None = None,
        on_decision: Callable[[Decision], object] | None = None,
    ) -> None:
        clk = clock or _utc_now
        ctx = context or VerifyContext(now=clk(), trust=TrustStore())
        session = Session(policy=mandate, ctx=ctx, registry=dict(registry), policy_key=key)
        self._setup(
            session,
            meter or Meter(plan, usage_store, api_key=api_key, clock=clk),
            registries=registries,
            clock=clk,
            on_decision=on_decision,
        )

    def _setup(
        self,
        session: Session,
        meter: Meter,
        *,
        registries: Mapping[str, Mapping[str, MerchantRecord]] | None,
        clock: Callable[[], datetime],
        on_decision: Callable[[Decision], object] | None = None,
    ) -> None:
        self.session = session
        self.on_decision = on_decision
        self.meter = meter
        self._registry = dict(session.registry)
        self._registries = {p: dict(r) for p, r in (registries or {}).items()}
        self._clock = clock
        self._lock = threading.Lock()

    @classmethod
    def attach(
        cls,
        session: Session,
        meter: Meter,
        *,
        registries: Mapping[str, Mapping[str, MerchantRecord]] | None = None,
        clock: Callable[[], datetime] | None = None,
        on_decision: Callable[[Decision], object] | None = None,
    ) -> Guard:
        """A Guard over an existing pre-flight `Session` (its mandate, key and spend
        state), e.g. the HTTP service's session for a registered mandate."""
        g = cls.__new__(cls)
        g._setup(
            session, meter, registries=registries, clock=clock or _utc_now, on_decision=on_decision
        )
        return g

    @property
    def mandate(self) -> Mandate | None:
        return self.session.policy

    @property
    def state(self) -> GuardState:
        """Spend history under the mandate (allowed payments, oldest first)."""
        return self.session.state

    def usage(self) -> Usage:
        """This month's metered checks, without counting one."""
        return self.meter.usage()

    def _registry_for(self, protocol: str) -> dict[str, MerchantRecord]:
        return self._registries.get(protocol, self._registry)

    def _native(self, req: PaymentRequest) -> GuardDecision:
        m = self.session.policy
        if m is None:
            raise ValueError("a native PaymentRequest needs a Guard with a mandate")
        reg = self._registry_for(NATIVE)
        key = self.session.policy_key
        if key is not None:
            return authorize(m, req, self.session.state, reg, key=key)
        # verified upstream: the same convention as preflight.evaluate
        d = authorize(sign_mandate(m, SERVICE_KEY), req, self.session.state, reg, key=SERVICE_KEY)
        rules = (check("G-SIG", True, "policy verified upstream"), *d.rules[1:])
        return d.model_copy(update={"rules": rules})

    def _refund(self, req: RefundRequest) -> GuardDecision:
        m = self.session.policy
        if m is None:
            raise ValueError("a RefundRequest needs a Guard with a mandate")
        key = self.session.policy_key
        if key is not None:
            return authorize_refund(m, req, self.session.state, key=key)
        d = authorize_refund(sign_mandate(m, SERVICE_KEY), req, self.session.state, key=SERVICE_KEY)
        rules = (check("G-SIG", True, "policy verified upstream"), *d.rules[1:])
        return d.model_copy(update={"rules": rules})

    def _notify(self, d: Decision) -> None:
        if self.on_decision is None:
            return
        try:
            self.on_decision(d)
        except Exception:  # alerting never changes or blocks a decision
            log.exception("on_decision callback failed for %s", d.request_id)

    def check(
        self, payment: Payment, *, now: datetime | None = None, record: bool = True
    ) -> Decision:
        """Check one payment. `now` is the decision time (default: a native request's
        own `at`, else the clock). With `record`, an allowed payment is added to the
        spend state. Raises ValueError only for an unknown protocol name or a native
        request without a mandate; a malformed protocol object is a `deny`."""
        t0 = time.perf_counter_ns()
        res: PreflightResult | None = None
        refund: RefundRequest | None = None
        eff: Mandate | None = None
        request: PaymentRequest | None = None
        with self._lock:
            sess = self.session
            if isinstance(payment, RefundRequest):
                refund = payment if now is None else payment.model_copy(update={"at": now})
                state = sess.state
                gd = self._refund(refund)
                protocol, verdict = NATIVE, gd.verdict
                budget_left = None
                if record and verdict == "allow":
                    sess.state = state.after_refund(refund)
            elif isinstance(payment, PaymentRequest):
                req = payment if now is None else payment.model_copy(update={"at": now})
                state = sess.state
                gd = self._native(req)
                protocol, verdict = NATIVE, gd.verdict
                eff = sess.policy
                budget_left = None
                request = req
                if record and verdict == "allow":
                    sess.state = state.after(req)
            elif isinstance(payment, ProtocolPayment):
                adapter = get_adapter(payment.protocol)
                sess.registry = self._registry_for(payment.protocol)
                state = sess.state
                when = now or self._clock()
                res = sess.check(adapter, payment.payload, when, commit_=False)
                gd, protocol, verdict = res.decision, payment.protocol, res.verdict
                eff, request = res.effective, res.request
                budget_left = None
                c = res.normalised.constraints if res.normalised is not None else None
                if c is not None and c.budget_max is not None:
                    budget_left = c.budget_max - sess.ledger.spent(c.ref)
                if record and verdict == "allow":
                    ctx = sess.ctx.at(when)
                    sess.state = commit(res, ctx, state=state, ledger=sess.ledger)
            else:
                raise TypeError(f"not a payment: {type(payment).__name__}")
            alt = None
            if verdict != "allow" and eff is not None and request is not None:
                alt = in_mandate_alternative(eff, request, state, gd.rules, budget_left=budget_left)
            if verdict != "allow" and refund is not None:
                alt = _refund_alternative(sess.policy, refund, state, gd.rules)
            recorded = record and verdict == "allow" and sess.state is not state
        usage = self.meter.record()
        latency = (time.perf_counter_ns() - t0) / 1e6
        checked: PaymentRequest | RefundRequest | None = refund or request
        d = Decision(
            verdict=verdict,
            reasons=gd.reasons,
            protocol=protocol,
            request_id=gd.request_id,
            currency=checked.currency if checked is not None else None,
            amount_minor=checked.amount_minor if checked is not None else None,
            alternative_amount_minor=alt,
            latency_ms=latency,
            metered=usage.status,
            usage=usage,
            recorded=recorded,
            guard_decision=gd,
            request=checked,
            preflight=res,
        )
        self._notify(d)
        return d


__all__ = [
    "AMOUNT_RULES",
    "NATIVE",
    "REFUND_AMOUNT_RULES",
    "Decision",
    "Guard",
    "Payment",
    "ProtocolPayment",
    "in_mandate_alternative",
]
