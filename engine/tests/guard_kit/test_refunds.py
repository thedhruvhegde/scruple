"""Refund rules: `authorize_refund` and `Guard.check(RefundRequest)` (synthetic data)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from scruple.guard.kit import Decision, Guard
from scruple.guard.mandate import RefundRequest, RefundTerms
from scruple.guard.rules import (
    REFUND_RULE_IDS,
    GuardState,
    approval_prompt,
    authorize_refund,
    finalize,
)
from tests.guard_kit._support import KEY, T0, guard, mandate, request

TERMS = RefundTerms(max_per_refund_minor=15_00, max_refunds_per_period=2, period_hours=24)


def refund(
    n: int, amount: int, *, payment: str = "req-1", dest: str = "original", hours: int = 2,
    merchant: str = "shop-1",
) -> RefundRequest:  # fmt: skip
    return RefundRequest(
        request_id=f"rf-{n}",
        mandate_id="m-kit",
        agent_id="agent-1",
        payment_id=payment,
        merchant_id=merchant,
        currency="USD",
        amount_minor=amount,
        destination=dest,
        idempotency_key=f"rfk-{n}",
        at=T0 + timedelta(hours=hours),
    )


def _paid(terms: RefundTerms | None = TERMS) -> Guard:
    g = guard(mandate(refunds=terms))
    assert g.check(request(1, 20_00)).allowed
    return g


def _rules(d: Decision) -> list[str]:
    return [r.rule for r in d.reasons]


def test_old_mandates_and_states_keep_their_digests() -> None:
    m = mandate()
    assert "refunds" not in m.body()
    assert "refunds" in mandate(refunds=TERMS).body()
    assert mandate(refunds=TERMS).digest() != m.digest()
    st = GuardState(mandate_id="m-kit")
    assert st.digest() == GuardState.model_validate({"mandate_id": "m-kit"}).digest()
    assert "refunds" not in st.model_dump(exclude={"refunds"})


def test_refund_to_the_original_method_is_allowed_and_recorded() -> None:
    g = _paid()
    d = g.check(refund(1, 10_00))
    assert d.allowed and d.recorded and d.kind == "refund" and d.amount_minor == 10_00
    assert [r.rule for r in d.rules] == list(REFUND_RULE_IDS)
    assert g.state.refunded("req-1") == 10_00
    assert g.state.spent_minor == 20_00  # a refund does not restore headroom (A-G4)
    assert g.check(refund(2, 5_00, dest="original:req-1")).allowed


@pytest.mark.parametrize(
    ("rf", "rule"),
    [
        (refund(1, 10_00, dest="acct-attacker"), "G-RDEST"),
        (refund(1, 10_00, payment="req-unknown"), "G-RORIG"),
        (refund(1, 10_00, merchant="shop-2"), "G-RORIG"),
        (refund(1, 10_00).model_copy(update={"currency": "EUR"}), "G-CUR"),
        (refund(1, 10_00).model_copy(update={"agent_id": "agent-2"}), "G-BIND"),
        (refund(1, 10_00, hours=24 * 40), "G-TIME"),
    ],
)
def test_refunds_that_are_denied(rf: RefundRequest, rule: str) -> None:
    g = _paid()
    d = g.check(rf)
    assert d.verdict == "deny" and rule in _rules(d) and not d.recorded
    assert g.state.refunds == ()


def test_never_more_than_was_captured() -> None:
    g = _paid(RefundTerms(max_per_refund_minor=100_00, max_refunds_per_period=5))
    assert g.check(refund(1, 15_00)).allowed
    d = g.check(refund(2, 6_00))
    assert d.verdict == "deny" and _rules(d) == ["G-RORIG"]
    assert "refunded 1500 + 600 above the captured 2000" in d.reasons[0].detail
    assert g.check(refund(3, 5_00)).allowed


def test_without_refund_terms_no_refund_is_allowed() -> None:
    g = _paid(None)
    d = g.check(refund(1, 1_00))
    assert d.verdict == "deny" and _rules(d) == ["G-RFND"]


def test_per_refund_maximum_steps_up_with_an_alternative() -> None:
    g = _paid()
    d = g.check(refund(1, 18_00))
    assert d.verdict == "step_up" and _rules(d) == ["G-RCAP"]
    assert d.alternative_amount_minor == 15_00
    assert g.check(refund(2, 15_00)).allowed
    # the alternative is also bounded by what is left of the captured payment
    d = g.check(refund(3, 16_00, hours=3))
    assert set(_rules(d)) == {"G-RCAP", "G-RORIG"} and d.alternative_amount_minor is None


def test_refund_rate_per_period() -> None:
    g = guard(mandate(refunds=TERMS, step_up_above_minor=None))
    assert g.check(request(1, 20_00)).allowed
    assert g.check(request(2, 20_00, merchant="shop-2")).allowed
    assert g.check(refund(1, 1_00)).allowed
    assert g.check(refund(2, 1_00, payment="req-2", merchant="shop-2")).allowed
    d = g.check(refund(3, 1_00, hours=3))
    assert d.verdict == "step_up" and _rules(d) == ["G-RRATE"]
    assert g.check(refund(4, 1_00, hours=27)).allowed  # the window rolled on


def test_replayed_refund_key() -> None:
    g = _paid()
    assert g.check(refund(1, 1_00)).allowed
    d = g.check(refund(1, 1_00).model_copy(update={"request_id": "rf-x"}))
    assert d.verdict == "deny" and _rules(d) == ["G-RDUP"]


def test_relaxed_terms() -> None:
    terms = RefundTerms(max_per_refund_minor=50_00, original_method_only=False, captured_only=False)
    g = guard(mandate(refunds=terms))
    assert g.check(refund(1, 10_00, payment="req-unknown", dest="acct-new")).allowed


def test_refund_rules_are_pure_and_prompted() -> None:
    m = mandate(refunds=TERMS)
    st = GuardState(mandate_id="m-kit").after(request(1, 20_00))
    rf = refund(1, 18_00)
    d1 = authorize_refund(m, rf, st, key=KEY)
    assert d1 == authorize_refund(m, rf, st, key=KEY)
    assert d1.verdict == "step_up" and finalize(d1, None, key="k") == "deny"
    p = approval_prompt(rf, d1)
    assert p["kind"] == "refund" and p["destination"] == "original" and p["why"]
    assert authorize_refund(m, rf, st, key="wrong").verdict == "deny"
    with pytest.raises(ValueError):
        authorize_refund(m, rf, GuardState(mandate_id="other"), key=KEY)


def test_record_false_and_key_less_guard() -> None:
    g = _paid()
    assert not g.check(refund(1, 1_00), record=False).recorded
    assert g.state.refunds == ()
    g2 = guard(mandate(refunds=TERMS), key=None)
    assert g2.check(request(1, 20_00)).allowed
    d = g2.check(refund(1, 1_00))
    assert d.allowed and d.rules[0].detail == "policy verified upstream"
