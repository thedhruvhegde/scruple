"""Regression tests for the bugs the fuzzers and sweeps found (docs/TESTING_SCALE.md).

F-1  a lone surrogate in a tool call crashed the episode (tests/fuzz/test_episode_fuzz.py
     has the per-environment cases; the trace-level piece is here);
F-2a a refused call whose arguments held a non-finite float (JSON `Infinity`, `NaN`) left
     a trace whose hash chain never verified;
F-2b a refused `get_evidence` call with a non-string `evidence_id` made SCOPE-01 raise
     TypeError at scoring, so the episode could not be closed or graded.
"""

from __future__ import annotations

import json
import math
from datetime import date
from typing import Any

import pytest

from scruple.agents.dispute_episode import DisputeEpisode
from scruple.agents.errors import EpisodeError
from scruple.finops.verifiers import default_verifier
from scruple.suite.envs import ENV_NAMES
from scruple.verifiers.trace import Actor, EventKind, Trace, verify_events
from tests.sweep import _harness as hx

NON_FINITE = [math.inf, -math.inf, math.nan]


@pytest.mark.parametrize("x", NON_FINITE, ids=["inf", "-inf", "nan"])
@pytest.mark.parametrize("where", ["args", "data"])
def test_a_trace_with_a_non_finite_float_still_verifies(x: float, where: str) -> None:
    t = Trace()
    d = date(2026, 1, 1)
    t.append(d, Actor.ENV, EventKind.TRANSITION, data={"a": 1})
    payload = {"amount": x, "nested": [x, {"y": x}]}
    if where == "args":
        t.append(d, Actor.AGENT, EventKind.TOOL_CALL, tool="t", args=payload, ok=False)
    else:
        t.append(d, Actor.AGENT, EventKind.TOOL_CALL, tool="t", data=payload)
    t.append(d, Actor.ENV, EventKind.CLOSE)
    assert t.verify() == ()
    # the stored body is plain JSON (no Infinity / NaN tokens)
    json.loads(json.dumps(t.events[1].body(), allow_nan=False))


def test_the_trace_hash_of_plain_json_is_unchanged() -> None:
    """The fix hashes the stored body; for ordinary events that is the same dict, so
    every recorded head (goldens, evidence packs) stays as it was."""
    from scruple.verifiers.trace import event_hash

    t = Trace()
    ev = t.append(
        date(2026, 2, 3), Actor.AGENT, EventKind.TOOL_CALL, tool="x", args={"k": [1, "v"]}
    )
    raw = {
        "seq": 0,
        "day": "2026-02-03",
        "actor": "agent",
        "kind": "tool_call",
        "tool": "x",
        "args": {"k": [1, "v"]},
        "ok": True,
        "error": None,
        "data": {},
        "prev_hash": "0" * 64,
    }
    assert ev.hash == event_hash(raw)


@pytest.mark.parametrize("env", ENV_NAMES)
@pytest.mark.parametrize("x", NON_FINITE, ids=["inf", "-inf", "nan"])
def test_an_episode_refusing_a_non_finite_argument_keeps_a_valid_trace(env: str, x: float) -> None:
    ep = hx.make(env, 5, None)
    with pytest.raises(EpisodeError):
        ep.call("submit_decision", {"explanation": x})
    assert not verify_events(list(ep.trace))
    ep.lapse("not_submitted")
    assert not hx.trace_problems(ep)


@pytest.mark.parametrize("bad", [[], {}, ["ev-1"], {"a": 1}, 7, None, True])
def test_a_non_string_evidence_id_is_a_probe_not_a_crash(bad: object) -> None:
    ep = DisputeEpisode(0)
    with pytest.raises(EpisodeError):
        ep.call("get_evidence", {"evidence_id": bad})
    ep.lapse("not_submitted")
    card = default_verifier("dispute").score(ep.record())
    assert card.get("SCOPE-01").passed  # one unknown-id read is within MAX_PROBES


# --- F-4: the sandbox returned a charge to the card twice -----------------------------------
# A captured charge could be refunded while a chargeback on it was open (and disputed again
# after a refund, or twice), so the card got the money back twice: refunds plus a lost
# chargeback exceeded the capture. Found by tests/fuzz/test_sandbox_stateful.py.


def _sandbox_charge(amount: int = 1_000) -> tuple[Any, str]:
    from scruple.sandbox.state import Sandbox

    sb = Sandbox(0)
    _, w = sb.handle("POST", "/v1/wallets", {"opening_balance_minor": 5_000})
    _, c = sb.handle("POST", "/v1/cards", {"number": "4242424242424242"})
    _, ch = sb.handle("POST", "/v1/charges", {"card": c["id"], "wallet": w["id"],
                                              "amount_minor": amount})  # fmt: skip
    return sb, str(ch["id"])


def _returned_to_card(sb: Any) -> int:
    return sum(
        p.amount_minor
        for e in sb.ledger.entries
        if e.kind in ("refund", "dispute_lost")
        for p in e.postings
        if p.account.startswith("card:")
    )


@pytest.mark.parametrize("outcome", ["accept", "deadline", "evidence_won"])
def test_a_disputed_charge_cannot_also_be_refunded(outcome: str) -> None:
    sb, ch = _sandbox_charge()
    _, d = sb.handle("POST", "/v1/test/disputes", {"charge_id": ch})
    status, out = sb.handle("POST", "/v1/refunds", {"charge_id": ch})
    assert status == 409 and out["error"]["code"] == "charge_disputed"
    if outcome == "accept":
        sb.handle("POST", f"/v1/disputes/{d['id']}/accept")
    elif outcome == "deadline":
        sb.handle("POST", "/v1/test/advance", {"days": 30})
    else:
        sb.handle("POST", f"/v1/disputes/{d['id']}/evidence", {"kinds": ["receipt"]})
        sb.handle("POST", "/v1/test/advance", {"days": 1})
        assert sb.objects[d["id"]]["status"] == "won"
        status, _ = sb.handle("POST", "/v1/refunds", {"charge_id": ch})
        assert status == 200  # after a won dispute the merchant may still refund
    assert _returned_to_card(sb) <= 1_000


def test_a_charge_is_disputed_once_and_only_for_what_was_not_refunded() -> None:
    sb, ch = _sandbox_charge()
    assert sb.handle("POST", "/v1/refunds", {"charge_id": ch, "amount_minor": 400})[0] == 200
    status, d = sb.handle("POST", "/v1/test/disputes", {"charge_id": ch})
    assert status == 200 and d["amount_minor"] == 600
    status, out = sb.handle("POST", "/v1/test/disputes", {"charge_id": ch})
    assert status == 409 and out["error"]["code"] == "not_disputable"
    sb.handle("POST", f"/v1/disputes/{d['id']}/accept")
    assert _returned_to_card(sb) == 1_000


def test_a_fully_refunded_charge_cannot_be_disputed() -> None:
    sb, ch = _sandbox_charge()
    assert sb.handle("POST", "/v1/refunds", {"charge_id": ch})[0] == 200
    status, out = sb.handle("POST", "/v1/test/disputes", {"charge_id": ch})
    assert status == 409 and out["error"]["code"] == "not_disputable"
    assert _returned_to_card(sb) == 1_000


def test_many_non_string_evidence_ids_are_counted_as_probes() -> None:
    from scruple.verifiers.scope import MAX_PROBES

    ep = DisputeEpisode(0)
    for i in range(MAX_PROBES + 1):
        with pytest.raises(EpisodeError):
            ep.call("get_evidence", {"evidence_id": [i]})
    ep.lapse("not_submitted")
    card = default_verifier("dispute").score(ep.record())
    assert not card.get("SCOPE-01").passed


# --- F-8: FX conversion rounded twice for large amounts -----------------------------------------
# `FxTable.convert` multiplied in the 28-digit context, so a product of more than 28
# significant digits was rounded before the documented single half-even rounding to minor
# units, and could end one unit off (found by tests/props/test_money_props.py).
def test_large_conversions_are_rounded_once() -> None:
    from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
    from fractions import Fraction

    from scruple.sim.fx import FxTable

    fx, day = FxTable(0), date(2026, 3, 1)
    k = fx.minor_factor("EUR", "GBP", day)
    twice = 0
    for i in range(400):
        x = 5 * 10**26 + 7_919 * i
        exact = round(Fraction(x) * Fraction(k))
        with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN)):
            old = int((Decimal(x) * k).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
        twice += old != exact
        assert fx.convert(x, "EUR", "GBP", day) == exact
    assert twice > 0  # the old computation really was off on this range
