"""The Guard kit facade: verdicts, reasons, the in-mandate alternative, state, metering,
and parity with the Guard rules and the protocol pre-flight it wraps."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from scruple.guard.kit import Guard, MemoryUsageStore, ProtocolPayment
from scruple.guard.kit.guard import in_mandate_alternative
from scruple.guard.mandate import RecurrenceTerms
from scruple.guard.protocols import ADAPTERS, ENCODERS, NAMES
from scruple.guard.protocols.intent import POLICY_KEY, Intent, generate
from scruple.guard.protocols.preflight import evaluate
from scruple.guard.rules import GuardState, authorize
from tests.guard_kit._support import KEY, REGISTRY, guard, mandate, request


def _strip(d: Any) -> dict[str, Any]:
    out: dict[str, Any] = d.to_dict()
    for k in ("latency_ms", "usage", "metered"):
        out.pop(k)
    return out


def test_allow_records_spend() -> None:
    g = guard()
    d = g.check(request(1, 20_00))
    assert d.allowed and d.reasons == () and d.recorded
    assert d.protocol == "native" and d.amount_minor == 20_00 and d.currency == "USD"
    assert d.alternative_amount_minor is None and d.latency_ms > 0
    assert g.state.spent_minor == 20_00


def test_deny_over_cap_offers_alternative() -> None:
    g = guard()
    d = g.check(request(1, 70_00))
    assert d.verdict == "deny" and not d.recorded
    assert [r.rule for r in d.reasons] == ["G-TXN", "G-STEP"]
    assert "per-payment cap 5000" in d.reasons[0].detail
    # the most allowed without a step-up: the step-up threshold, below the 50.00 cap
    assert d.alternative_amount_minor == 30_00
    assert g.state.spent_minor == 0


def test_alternative_is_allowed_when_retried() -> None:
    """The alternative is the largest amount the same Guard then allows outright."""
    g = guard()
    g.check(request(1, 25_00))
    d = g.check(request(2, 20_00, hours=1))  # split purchase: 25 + 20 > 30 in 24h
    assert d.verdict == "step_up" and [r.rule for r in d.reasons] == ["G-STEP"]
    alt = d.alternative_amount_minor
    assert alt == 5_00
    assert g.check(request(3, alt + 1, hours=1), record=False).verdict == "step_up"
    assert g.check(request(4, alt, hours=1)).verdict == "allow"


def test_cumulative_cap_alternative() -> None:
    g = guard(mandate(step_up_above_minor=None, cumulative_cap_minor=60_00))
    assert g.check(request(1, 45_00)).allowed
    d = g.check(request(2, 30_00, merchant="shop-2"))
    assert [r.rule for r in d.reasons] == ["G-CUM"] and d.alternative_amount_minor == 15_00
    assert g.check(request(3, 15_00, merchant="shop-2")).allowed
    # nothing left: no alternative
    d = g.check(request(4, 1_00, merchant="shop-2"))
    assert d.verdict == "deny" and d.alternative_amount_minor is None


def test_no_alternative_for_non_amount_reasons() -> None:
    g = guard()
    bad = request(1, 10_00).model_copy(update={"payee_account": "acct-attacker"})
    d = g.check(bad)
    assert d.verdict == "step_up" and [r.rule for r in d.reasons] == ["G-BEN"]
    assert d.alternative_amount_minor is None
    d = g.check(request(2, 99_00).model_copy(update={"currency": "EUR"}))
    assert d.verdict == "deny" and d.alternative_amount_minor is None


def test_recurring_alternative_respects_terms() -> None:
    terms = RecurrenceTerms(
        merchant_id="shop-1", max_amount_minor=20_00, min_interval_days=28, max_occurrences=12
    )
    m = mandate(recurrence=terms, step_up_above_minor=None)
    st = GuardState(mandate_id=m.mandate_id)
    req = request(1, 60_00).model_copy(update={"recurring": True})
    d = authorize(m, req, st, REGISTRY, key=KEY)
    assert in_mandate_alternative(m, req, st, d.rules) is None  # G-REC failed too
    rules = tuple(r for r in d.rules if r.rule != "G-REC")
    assert in_mandate_alternative(m, req, st, rules) == 20_00


def test_record_false_leaves_state() -> None:
    g = guard()
    d = g.check(request(1, 10_00), record=False)
    assert d.allowed and not d.recorded and g.state.payments == ()
    assert g.check(request(1, 10_00)).allowed  # same idempotency key still fresh


def test_replay_is_denied() -> None:
    g = guard()
    assert g.check(request(1, 10_00)).allowed
    d = g.check(request(1, 10_00, hours=2))
    assert d.verdict == "deny" and "G-DUP" in {r.rule for r in d.reasons}


def test_signature_checked_with_key_or_upstream_without() -> None:
    forged = mandate().model_copy(update={"per_txn_cap_minor": 100_00})  # signature stale
    d = guard(forged).check(request(1, 10_00))
    assert d.verdict == "deny" and [r.rule for r in d.reasons] == ["G-SIG"]
    d = guard(forged, key=None).check(request(1, 10_00))
    assert d.allowed and d.rules[0].detail == "policy verified upstream"


def test_native_matches_authorize() -> None:
    g = guard()
    st = GuardState(mandate_id="m-kit")
    for n, amount in enumerate((10_00, 35_00, 60_00, 5_00)):
        req = request(n, amount, hours=n * 30)
        expected = authorize(mandate(), req, st, REGISTRY, key=KEY)
        d = g.check(req)
        assert d.guard_decision == expected
        if expected.verdict == "allow":
            st = st.after(req)


def test_deterministic_across_instances() -> None:
    reqs = [request(n, a, hours=n) for n, a in enumerate((25_00, 20_00, 70_00, 5_00, 25_00))]
    a, b = guard(), guard()
    assert [_strip(a.check(r)) for r in reqs] == [_strip(b.check(r)) for r in reqs]


def test_over_free_tier_never_changes_the_verdict() -> None:
    g = guard(free=2)
    ds = [g.check(request(n, 1_00, hours=n * 25)) for n in range(4)]
    assert [d.metered for d in ds] == ["free_tier", "free_tier", "over_free_tier", "over_free_tier"]
    assert all(d.allowed for d in ds)
    assert [d.usage.checks for d in ds] == [1, 2, 3, 4]
    key = "scr_0123456789abcdef_" + "B" * 43
    g2 = guard(free=1, api_key=key)
    assert [g2.check(request(n, 1_00, hours=n * 25)).metered for n in range(2)] == [
        "free_tier",
        "metered",
    ]


def test_bad_inputs() -> None:
    g = guard()
    with pytest.raises(ValueError, match="unknown protocol"):
        g.check(ProtocolPayment("swift-mt103", {}))
    with pytest.raises(TypeError):
        g.check({"amount": 1})  # type: ignore[arg-type]
    d = g.check(ProtocolPayment("ap2", {"not": "an ap2 object"}))
    assert d.verdict == "deny" and d.amount_minor is None and d.alternative_amount_minor is None


# --- protocol objects ---------------------------------------------------------------


def _protocol_guard(i: Intent, protocol: str) -> Guard:
    return Guard(
        i.policy(),
        registry=i.registry_for(protocol),
        key=POLICY_KEY,
        context=i.keyring.context(i.now),
        usage_store=MemoryUsageStore(),
        api_key=None,
    )


@pytest.mark.parametrize("protocol", NAMES)
@pytest.mark.parametrize("seed", [3, 11])
def test_protocol_parity_with_preflight(protocol: str, seed: int) -> None:
    i = generate(seed).with_(items=())
    payload = ENCODERS[protocol](i)
    expected = evaluate(
        ADAPTERS[protocol],
        payload,
        i.keyring.context(i.now),
        policy=i.policy(),
        registry=i.registry_for(protocol),
        policy_key=POLICY_KEY,
    )
    g = _protocol_guard(i, protocol)
    d = g.check(ProtocolPayment(protocol, payload), now=i.now)
    assert d.verdict == expected.verdict == "allow", d.reasons
    assert d.rules == expected.decision.rules
    assert d.amount_minor == i.amount and d.protocol == protocol
    # the allowed object was recorded: presenting it again is a replay
    again = g.check(ProtocolPayment(protocol, payload), now=i.now + timedelta(seconds=1))
    assert again.verdict == "deny" and "P-NONCE" in {r.rule for r in again.reasons}


@pytest.mark.parametrize("protocol", ["ap2", "acp", "visa"])
def test_protocol_over_cap_offers_alternative(protocol: str) -> None:
    i = generate(5).with_(items=())
    tight = i.policy().model_copy(
        update={"per_txn_cap_minor": i.amount - i.unit, "step_up_above_minor": None}
    )
    from scruple.guard.mandate import sign_mandate

    g = Guard(
        sign_mandate(tight, POLICY_KEY),
        registry=i.registry_for(protocol),
        key=POLICY_KEY,
        context=i.keyring.context(i.now),
        usage_store=MemoryUsageStore(),
        api_key=None,
    )
    d = g.check(ProtocolPayment(protocol, ENCODERS[protocol](i)), now=i.now)
    assert d.verdict == "deny" and {r.rule for r in d.reasons} == {"G-TXN"}
    assert d.alternative_amount_minor == i.amount - i.unit
