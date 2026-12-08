"""Local check latency of the Guard kit (synthetic payments). Prints p50 / p95; asserts
only a generous bound so a loaded CI machine does not fail it."""

from __future__ import annotations

import statistics
from datetime import timedelta

from scruple.guard.kit import Guard, MemoryUsageStore, ProtocolPayment
from scruple.guard.protocols import ENCODERS
from scruple.guard.protocols.intent import POLICY_KEY, generate
from tests.guard_kit._support import guard, mandate, request

BOUND_MS = 50.0


def _p95(xs: list[float]) -> float:
    return statistics.quantiles(xs, n=20, method="inclusive")[18]


def test_native_check_p95() -> None:
    g = guard(
        mandate(cumulative_cap_minor=10**12, per_txn_cap_minor=10**6, step_up_above_minor=None)
    )
    lat = [g.check(request(n, 1_00 + n, hours=n)).latency_ms for n in range(300)]
    p50, p95 = statistics.median(lat), _p95(lat)
    print(f"\nguard kit native check: p50 {p50:.3f} ms, p95 {p95:.3f} ms (n=300, synthetic)")
    assert p95 < BOUND_MS


def test_protocol_check_p95() -> None:
    i = generate(9).with_(items=())
    g = Guard(
        i.policy(),
        registry=i.registry_for("ap2"),
        key=POLICY_KEY,
        context=i.keyring.context(i.now),
        usage_store=MemoryUsageStore(),
        api_key=None,
    )
    payload = ENCODERS["ap2"](i)
    # record=False: the same object each time, so every check does the full verification
    lat = [
        g.check(
            ProtocolPayment("ap2", payload), now=i.now + timedelta(seconds=n), record=False
        ).latency_ms
        for n in range(60)
    ]
    p50, p95 = statistics.median(lat), _p95(lat)
    print(f"\nguard kit ap2 check: p50 {p50:.3f} ms, p95 {p95:.3f} ms (n=60, synthetic)")
    assert p95 < BOUND_MS
