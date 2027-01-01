"""Throw broken and hostile messages at every reader. Each must be read or refused with a
`ConnectError`. Anything else is a bug.

    python -m tests.connect.fuzz_protocols 25000 7"""

from __future__ import annotations

import copy
import json
import random
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scruple.connect import ConnectError, guard_bridge, issuing, mpp, outbound, stripe, ucp, x402
from scruple.pay import Scrumple
from tests.connect.purchase import ASK, MANDATE, NOW, context, order, payload

HOSTILE: tuple[Any, ...] = (
    None, True, False, 0, -1, 1, 2**63, 10**40, 1.5, float("nan"), "", " ", "0", "-1", "1e9",
    "٤٢", "9" * 5000, "4111111111111111", "\x00", "\ud800", "é" * 300, "usd", "JPY", "<b>x</b>",
    "https://shop.example@mallory.example/", "9999-12-31T23:59:59Z", "0001-01-01T00:00:00+23:59",
    "2027-01-01T00:05:00Z", [], {}, [[]], [None], {"a": {}}, {"": ""},
)  # fmt: skip
BRIDGED = ("ap2", "mastercard", "visa", "acp", "x402", "kyapay")


def _paths(value: Any, at: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    items = value.items() if isinstance(value, dict) else (
        enumerate(value) if isinstance(value, list) else ())  # fmt: skip
    return [at, *(p for k, v in items for p in _paths(v, (*at, k)))]


def mutate(rng: random.Random, example: Any) -> Any:
    """Break one to three things. Sometimes it is the text itself."""
    msg = copy.deepcopy(example)
    for _ in range(rng.randint(1, 3)):
        paths = [p for p in _paths(msg) if p]
        if not paths:
            break
        path = rng.choice(paths)
        at = msg
        for key in path[:-1]:
            at = at[key]
        act, old = rng.random(), at[path[-1]]
        if act < 0.2:
            del at[path[-1]]
        elif act < 0.3 and isinstance(at, list):
            at.append(copy.deepcopy(old))
        elif act < 0.5 and isinstance(old, str) and old:
            at[path[-1]] = scramble(rng, old)
        else:
            at[path[-1]] = copy.deepcopy(rng.choice(HOSTILE))
    return scramble(rng, json.dumps(msg)) if rng.random() < 0.1 else msg


def scramble(rng: random.Random, text: str) -> str:
    i = rng.randrange(len(text) + 1)
    new = rng.choice(("", '"', ",", "=", "\\", "{", "0", "\n", "é", text[:20], "\ud800"))
    return text[:i] + new + text[i + rng.randint(0, 2) :]


def _header(rng: random.Random) -> str:
    request = mutate(rng, mpp.REQUEST)
    try:
        inner = mpp.encode(request)
    except (TypeError, ValueError):
        inner = str(request)
    header = mpp.EXAMPLE.replace(mpp.encode(mpp.REQUEST), inner)
    return scramble(rng, header) if rng.random() < 0.5 else header


def targets() -> dict[str, Callable[[random.Random], object]]:
    spec = order()
    intent = x402.read(x402.EXAMPLE, ASK, assets=x402.USDC).intent
    paid = {"success": True, "transaction": "0xab", "network": "eip155:84532", "amount": "42000000"}
    key = Ed25519PrivateKey.from_private_bytes(b"k" * 32)
    receipt = Scrumple(MANDATE, now=lambda: NOW).authorize(intent).receipt
    token = outbound.jws(receipt, key, issuer="i", audience="a", now=NOW)
    signal = {"signals": {"com.example.attestation": {"kid": "k", "sig": "s"}}}

    def bridge(name: str) -> Callable[[random.Random], object]:
        good = payload(name, spec)
        ask = replace(ASK, host=spec.merchant.host)
        return lambda r: guard_bridge.read(name, mutate(r, good), context(spec), ask, MANDATE)

    return {
        "ucp": lambda r: ucp.read(mutate(r, ucp.EXAMPLE), ASK),
        "ucp signals": lambda r: ucp.signals(mutate(r, signal)),
        "mpp": lambda r: mpp.read(_header(r), ASK),
        "mpp receipt": lambda r: mpp.read_receipt(_header(r)[-80:], intent),
        "x402": lambda r: x402.read(mutate(r, x402.EXAMPLE), ASK, assets=x402.USDC),
        "x402 settlement": lambda r: x402.read_settlement(
            mutate(r, paid), intent, assets=x402.USDC
        ),
        "stripe token": lambda r: stripe.read_shared_token(mutate(r, stripe.EXAMPLE), ASK),
        "stripe signature": lambda r: stripe.verify_signature(
            b"{}", scramble(r, f"t={NOW // 1000},v1={'0' * 64}"), "whsec_test", NOW
        ),
        "signed token": lambda r: outbound.read_jws(
            scramble(r, token), outbound.public_jwk(key), audience="a", now=NOW
        ),
        "stripe issuing": lambda r: issuing.read_stripe(mutate(r, issuing.EXAMPLE), ASK),
        **{f"{name} (bridge)": bridge(name) for name in BRIDGED},
    }


def run(n: int, seed: int) -> Counter[str]:
    """Counts by result: `read`, or the code of the refusal."""
    rng, counts = random.Random(seed), Counter[str]()
    each = list(targets().values())
    for i in range(n):
        try:
            each[i % len(each)](rng)
            counts["read"] += 1
        except ConnectError as e:
            counts[e.code] += 1
    return counts


def main(n: int, seed: int) -> None:
    counts = run(n, seed)
    for code, count in counts.most_common():
        print(f"{count:8} {code}")
    print(f"{sum(counts.values()):8} messages, seed {seed}, and nothing but a reading or a refusal")


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))
