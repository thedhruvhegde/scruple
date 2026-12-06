"""Fuzzing every parser: hostile input is refused with a protocol error (a deny), never
an unexpected exception, and a mutated valid object is never allowed unless the mutation
leaves what was signed and what the Guard checks unchanged."""

from __future__ import annotations

import contextlib
import copy
import json
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from scruple.guard.protocols import ADAPTERS, ENCODERS, NAMES
from scruple.guard.protocols.base import ProtocolError
from scruple.guard.protocols.evm import EvmSignatureError, parse_sig, recover_address
from scruple.guard.protocols.httpsig import parse_signature, parse_signature_input
from scruple.guard.protocols.jose import JoseError, KeyRecord, b64u_decode, key_from_jwk, verify_jws
from scruple.guard.protocols.keys import p256
from scruple.guard.protocols.preflight import evaluate
from scruple.guard.protocols.sdjwt import parse_chain
from scruple.guard.protocols.vectors import seed_intent
from scruple.guard.protocols.x402 import decode_header

FUZZ = settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**70), max_value=2**70),
    st.text(max_size=40),
    st.sampled_from(
        [
            "",
            "0x",
            "ES256",
            "none",
            "USD",
            "usd",
            "1.5",
            "-1",
            "1e9",
            "eip155:84532",
            "~",
            ".",
            "..",
            "a.b.c",
        ]
    ),
)
json_values = st.recursive(
    scalars,
    lambda c: st.one_of(
        st.lists(c, max_size=4), st.dictionaries(st.text(max_size=12), c, max_size=5)
    ),
    max_leaves=25,
)


def _check_no_crash(protocol: str, payload: Any) -> str:
    i = seed_intent(protocol, 3)
    ctx = i.keyring.context(i.now)
    with contextlib.suppress(ProtocolError):
        ADAPTERS[protocol].normalise(payload, ctx)
    res = evaluate(
        ADAPTERS[protocol], payload, ctx, policy=i.policy(), registry=i.registry_for(protocol)
    )
    return res.verdict


@FUZZ
@given(st.sampled_from(NAMES), json_values)
def test_random_json_is_refused_cleanly(protocol: str, payload: Any) -> None:
    assert _check_no_crash(protocol, payload) == "deny"


def _leaves(x: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    if isinstance(x, dict):
        return [p for k, v in x.items() for p in _leaves(v, (*path, k))] or [path]
    if isinstance(x, list):
        return [p for k, v in enumerate(x) for p in _leaves(v, (*path, k))] or [path]
    return [path]


def _set(x: Any, path: tuple[Any, ...], v: Any) -> Any:
    if not path:
        return v
    node = x
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = v
    return x


VALID = {p: ENCODERS[p](seed_intent(p, 3)) for p in NAMES}


@FUZZ
@given(st.sampled_from(NAMES), st.data())
def test_mutated_leaf_is_never_a_crash(protocol: str, data: st.DataObject) -> None:
    payload = copy.deepcopy(VALID[protocol])
    path = data.draw(st.sampled_from(_leaves(payload)))
    new = data.draw(scalars)
    payload = _set(payload, path, new)
    _check_no_crash(protocol, payload)


@FUZZ
@given(st.sampled_from(NAMES), st.data())
def test_mutated_string_byte_is_never_allowed_unless_unchanged(
    protocol: str, data: st.DataObject
) -> None:
    """Flip one character of one string leaf: a signed or checked field changes, so the
    object must be refused; a descriptive field may be ignored, and then nothing the
    verifier relies on changed (the normalised payment is identical)."""
    i = seed_intent(protocol, 3)
    ctx = i.keyring.context(i.now)
    base = ADAPTERS[protocol].normalise(VALID[protocol], ctx)
    payload = copy.deepcopy(VALID[protocol])
    strings = [
        p for p in _leaves(payload) if isinstance(_get(payload, p), str) and _get(payload, p)
    ]
    path = data.draw(st.sampled_from(strings))
    s = _get(payload, path)
    k = data.draw(st.integers(0, len(s) - 1))
    c = s[k]
    repl = data.draw(st.sampled_from([x for x in "AaZz09_-.~=:" if x != c]))
    payload = _set(payload, path, s[:k] + repl + s[k + 1 :])
    res = evaluate(
        ADAPTERS[protocol],
        payload,
        i.keyring.context(i.now),
        policy=i.policy(),
        registry=i.registry_for(protocol),
    )
    if res.verdict == "allow":
        assert res.normalised is not None
        assert res.normalised.payment.amount == base.payment.amount
        assert res.normalised.payment.payee == base.payment.payee
        assert res.normalised.payment.merchant_id == base.payment.merchant_id
        assert res.normalised.payment.currency == base.payment.currency


def _get(x: Any, path: tuple[Any, ...]) -> Any:
    for k in path:
        x = x[k]
    return x


@FUZZ
@given(st.text(max_size=300))
def test_sd_jwt_chain_parser(text: str) -> None:
    with contextlib.suppress(ProtocolError, JoseError):
        parse_chain(text)


@FUZZ
@given(st.one_of(st.text(max_size=300), st.binary(max_size=200).map(lambda b: b.decode("latin-1"))))
def test_jws_verifier(text: str) -> None:
    key = p256("fuzz")
    rec = KeyRecord.of("k", key, "r")
    with pytest.raises(JoseError):
        verify_jws(text, lambda _h: rec, ("ES256",))


@FUZZ
@given(st.text(max_size=200))
def test_base64url_decoder(text: str) -> None:
    with contextlib.suppress(JoseError):
        b64u_decode(text)


@FUZZ
@given(st.dictionaries(st.text(max_size=5), scalars, max_size=6))
def test_jwk_parser(jwk: dict[str, Any]) -> None:
    with contextlib.suppress(JoseError):
        key_from_jwk(jwk)


@FUZZ
@given(st.text(max_size=300))
def test_signature_input_parser(text: str) -> None:
    with contextlib.suppress(ProtocolError, JoseError, ValueError):
        parse_signature_input(text)
    with contextlib.suppress(ProtocolError, JoseError, ValueError):
        parse_signature(text)


@FUZZ
@given(st.text(max_size=200))
def test_x402_header_decoder(text: str) -> None:
    with contextlib.suppress(ProtocolError, ValueError):
        decode_header(text)


@FUZZ
@given(
    st.one_of(
        st.text(max_size=140), st.binary(min_size=65, max_size=65).map(lambda b: "0x" + b.hex())
    )
)
def test_evm_signature_parser(sig: str) -> None:
    with contextlib.suppress(EvmSignatureError):
        parse_sig(sig)
    with contextlib.suppress(EvmSignatureError):
        recover_address(b"\x00" * 32, sig)


@pytest.mark.parametrize("protocol", NAMES)
@pytest.mark.parametrize(
    "payload",
    [
        None,
        0,
        "",
        [],
        {},
        "x" * 100_000,
        {"a": [[[[[[[[[[[]]]]]]]]]]]},
        json.loads("[" * 200 + "]" * 200),
    ],
    ids=["none", "zero", "empty-str", "empty-list", "empty-obj", "huge-str", "deep", "very-deep"],
)
def test_degenerate_payloads(protocol: str, payload: Any) -> None:
    assert _check_no_crash(protocol, payload) == "deny"


@pytest.mark.sweep
@settings(
    max_examples=3000,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(st.sampled_from(NAMES), st.data())
def test_mutation_fuzz_sweep(protocol: str, data: st.DataObject) -> None:
    test_mutated_string_byte_is_never_allowed_unless_unchanged.hypothesis.inner_test(protocol, data)  # type: ignore[attr-defined]
    test_mutated_leaf_is_never_a_crash.hypothesis.inner_test(protocol, data)  # type: ignore[attr-defined]
