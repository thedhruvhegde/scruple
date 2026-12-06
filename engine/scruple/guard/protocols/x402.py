"""Coinbase x402 (HTTP 402 payments), versions 1 and 2, `exact` scheme on EVM networks
(EIP-3009 `transferWithAuthorization`, EIP-712 signatures).

Verified against `specs/x402-specification-v1.md`, `-v2.md` and
`specs/schemes/exact/scheme_exact_evm.md` in github.com/coinbase/x402:

- v1 `PaymentRequirements`: scheme, network, maxAmountRequired (atomic units, string),
  asset, payTo, resource, description, mimeType, outputSchema, maxTimeoutSeconds, extra
  (`name`, `version` of the token's EIP-712 domain); `PaymentPayload`: x402Version 1,
  scheme, network, payload {signature, authorization {from, to, value, validAfter,
  validBefore, nonce}}.
- v2: `PaymentRequired` {x402Version 2, error?, resource {url, ...}, accepts[]}; each
  requirement has `amount` (not maxAmountRequired) and a CAIP-2 `network`
  (`eip155:84532`); `PaymentPayload` {x402Version 2, resource?, accepted, payload}.
- The facilitator's checks (scheme_exact_evm.md): the signature recovers to `from`; the
  amount and validity window meet the requirement; token and network match.

Guard's own, stricter-than-facilitator choices (A-X1..A-X5, docs/guard/PROTOCOLS.md):
- A-X1 `value` must *equal* the required amount: a payer-side guard refuses to pay more
  than asked (the reference facilitator refuses less).
- A-X2 `to` must equal `payTo` (the spec's `recipient_mismatch`) and `payTo` is compared
  with the wallet provider's registry for the merchant (G-BEN).
- A-X3 The authorisation must not outlive `maxTimeoutSeconds` (plus clock skew): a signed
  EIP-3009 authorisation is a bearer instrument until `validBefore`.
- A-X4 Only assets in the verifier's allow-list (network, contract, EIP-712 name and
  version, decimals, reference currency) are accepted; USDC is treated as USD 1:1 (no
  depeg model). The `extra` name/version must match the allow-list (domain confusion).
- A-X5 The payer address must be a wallet the verifier knows (`VerifyContext.wallets`).
Not covered: SVM (Solana) payloads, the `upto` scheme, Permit2 transfers, on-chain
balance and simulation, settlement.
"""

from __future__ import annotations

import base64
import binascii
import copy
import re
from collections.abc import Callable, Mapping
from typing import Any, cast

from scruple.guard.protocols.base import (
    Constraints,
    Normalised,
    PaymentFacts,
    ProtocolAdapter,
    ProtocolError,
    ProtocolInfo,
    VerifyContext,
    X402Asset,
    check,
    host_of,
)
from scruple.guard.protocols.evm import (
    EvmKey,
    EvmSignatureError,
    recover_address,
    same_address,
    transfer_digest,
    valid_address,
)
from scruple.guard.protocols.money import (
    MoneyError,
    atomic_to_canonical,
    canonical_to_atomic,
    loads_strict,
)
from scruple.guard.rules import RuleResult

_UINT = re.compile(r"^(0|[1-9][0-9]{0,76})$")
_NONCE = re.compile(r"^0x[0-9a-fA-F]{64}$")
MAX_HEADER = 16 * 1024


def _bad(code: str, detail: str, rule: str = "P-STRUCT") -> ProtocolError:
    return ProtocolError(rule, code, detail)


def decode_header(value: str) -> dict[str, Any]:
    """An `X-PAYMENT` / `PAYMENT-SIGNATURE` header value: base64 of the JSON payload."""
    if len(value) > MAX_HEADER:
        raise _bad("invalid_payload", "payment header too large")
    try:
        raw = base64.b64decode(value, validate=True)
        obj = loads_strict(raw)
    except (binascii.Error, ValueError, MoneyError, UnicodeDecodeError):
        raise _bad("invalid_payload", "the payment header is not base64 JSON") from None
    if not isinstance(obj, dict):
        raise _bad("invalid_payload", "the payment payload is not an object")
    return obj


def encode_header(payload: Mapping[str, Any]) -> str:
    import json

    return base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


def _req_fields(r: Mapping[str, Any], version: int, i: int) -> None:
    need = ["scheme", "network", "asset", "payTo", "maxTimeoutSeconds"]
    need += ["maxAmountRequired", "resource", "description"] if version == 1 else ["amount"]
    for k in need:
        if k not in r:
            raise _bad("invalid_payment_requirements", f"accepts[{i}].{k} is required")
    for k in ("scheme", "network", "asset", "payTo"):
        if not isinstance(r[k], str) or not r[k]:
            raise _bad("invalid_payment_requirements", f"accepts[{i}].{k} must be a string")
    mt = r["maxTimeoutSeconds"]
    if isinstance(mt, bool) or not isinstance(mt, int) or not 1 <= mt <= 86_400:
        raise _bad(
            "invalid_payment_requirements", f"accepts[{i}].maxTimeoutSeconds must be 1..86400"
        )
    amt = r["maxAmountRequired"] if version == 1 else r["amount"]
    if not isinstance(amt, str) or not _UINT.match(amt):
        raise _bad(
            "invalid_payment_requirements", f"accepts[{i}] amount must be an atomic-unit string"
        )
    if "extra" in r and r["extra"] is not None and not isinstance(r["extra"], dict):
        raise _bad("invalid_payment_requirements", f"accepts[{i}].extra must be an object")


def parse_requirements(raw: object) -> tuple[int, list[dict[str, Any]], str | None]:
    if not isinstance(raw, dict):
        raise _bad("invalid_payment_requirements", "requirements must be an object")
    v = raw.get("x402Version")
    if v not in (1, 2) or isinstance(v, bool):
        raise _bad("invalid_x402_version", f"x402Version {v!r} is not supported", "P-VER")
    acc = raw.get("accepts")
    if not isinstance(acc, list) or not acc or len(acc) > 32:
        raise _bad("invalid_payment_requirements", "accepts must be a non-empty array")
    for i, r in enumerate(acc):
        if not isinstance(r, dict):
            raise _bad("invalid_payment_requirements", f"accepts[{i}] must be an object")
        _req_fields(r, v, i)
    url: str | None = None
    if v == 2:
        res = raw.get("resource")
        if not isinstance(res, dict) or not isinstance(res.get("url"), str):
            raise _bad("invalid_payment_requirements", "v2 requirements need resource.url")
        url = res["url"]
    return v, acc, url


def parse_payment(raw: object) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = decode_header(raw)
    if not isinstance(raw, dict):
        raise _bad("invalid_payload", "payment must be an object or a base64 header value")
    v = raw.get("x402Version")
    if v not in (1, 2) or isinstance(v, bool):
        raise _bad("invalid_x402_version", f"x402Version {v!r} is not supported", "P-VER")
    if v == 1:
        for k in ("scheme", "network"):
            if not isinstance(raw.get(k), str):
                raise _bad("invalid_payload", f"payment.{k} is required")
    elif not isinstance(raw.get("accepted"), dict):
        raise _bad("invalid_payload", "v2 payment.accepted is required")
    p = raw.get("payload")
    if not isinstance(p, dict) or not isinstance(p.get("authorization"), dict):
        raise _bad("invalid_payload", "payment.payload.authorization is required")
    if not isinstance(p.get("signature"), str):
        raise _bad("invalid_payload", "payment.payload.signature is required")
    a = p["authorization"]
    for k in ("from", "to"):
        if not valid_address(a.get(k)):
            raise _bad("invalid_payload", f"authorization.{k} is not a valid address")
    for k in ("value", "validAfter", "validBefore"):
        if not isinstance(a.get(k), str) or not _UINT.match(a[k]):
            raise _bad("invalid_payload", f"authorization.{k} must be a base-10 integer string")
    if not isinstance(a.get("nonce"), str) or not _NONCE.match(a["nonce"]):
        raise _bad("invalid_payload", "authorization.nonce must be 0x + 32 bytes hex")
    extra = set(a) - {"from", "to", "value", "validAfter", "validBefore", "nonce"}
    if extra:
        raise _bad("invalid_payload", f"authorization has unknown fields {sorted(extra)}")
    return raw


def find_asset(ctx: VerifyContext, network: str, asset: str) -> X402Asset | None:
    return next(
        (a for a in ctx.x402_assets if a.network == network and same_address(a.address, asset)),
        None,
    )


class X402Adapter(ProtocolAdapter):
    info = ProtocolInfo(
        name="x402",
        title="Coinbase x402 HTTP payments (exact scheme, EVM / EIP-3009)",
        owner="Coinbase and the x402 Foundation (open specification)",
        versions=("2", "1"),
        objects=(
            "PaymentRequirements / PaymentRequired",
            "PaymentPayload",
            "EIP-3009 authorization",
        ),
        crypto=("EIP-712 typed data, secp256k1 ECDSA with public-key recovery, Keccak-256",),
        capabilities=frozenset({"per_txn_max"}),
        sources=(
            "github.com/coinbase/x402 specs/x402-specification-v1.md and -v2.md",
            "github.com/coinbase/x402 specs/schemes/exact/scheme_exact_evm.md",
            "EIP-712, EIP-3009, EIP-55, EIP-2 (low-s)",
        ),
        verified=(
            "v1 and v2 requirement and payload fields, base64 header encoding",
            "EIP-712 digest of TransferWithAuthorization and signer recovery (checked against "
            "the EIP-712 specification's published vector)",
            "recipient, amount, network, asset and validity-window checks of the facilitator",
        ),
        modelled=(
            "A-X1 exact amount, A-X2 payee registry, A-X3 lifetime cap, A-X4 asset list, "
            "A-X5 known wallets",
        ),
        not_covered=(
            "SVM / Solana",
            "upto scheme",
            "Permit2",
            "on-chain balance, simulation and settlement",
        ),
    )

    def parse(self, payload: Any) -> tuple[int, list[dict[str, Any]], str | None, dict[str, Any]]:
        if not isinstance(payload, dict) or set(payload) - {"requirements", "payment"}:
            raise _bad("invalid_payload", "the x402 envelope is {requirements, payment}")
        v, acc, url = parse_requirements(payload.get("requirements"))
        pay = parse_payment(payload.get("payment"))
        if pay["x402Version"] != v:
            raise _bad("invalid_x402_version", "payment and requirements versions differ", "P-VER")
        return v, acc, url, pay

    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        v, acc, url, pay = self.parse(payload)
        checks: list[RuleResult] = []
        if v == 1:
            chosen = next(
                (r for r in acc if r["scheme"] == pay["scheme"] and r["network"] == pay["network"]),
                None,
            )
            if chosen is None:
                raise _bad(
                    "invalid_payment_requirements",
                    "no requirement matches the payment's scheme and network",
                    "P-BIND",
                )
            required = chosen["maxAmountRequired"]
            resource = chosen["resource"]
        else:
            chosen = next((r for r in acc if r == pay["accepted"]), None)
            if chosen is None:
                raise _bad(
                    "invalid_payment_requirements",
                    "payment.accepted is not one of the offered requirements",
                    "P-BIND",
                )
            required = chosen["amount"]
            resource = url
        if chosen["scheme"] != "exact":
            raise _bad(
                "unsupported_scheme", f"scheme {chosen['scheme']!r} is not supported", "P-VER"
            )
        asset = find_asset(ctx, chosen["network"], chosen["asset"])
        if asset is None:
            raise _bad(
                "invalid_network",
                f"asset {chosen['asset']} on {chosen['network']} is not accepted",
                "P-ASSET",
            )
        extra = chosen.get("extra") or {}
        checks.append(
            check(
                "P-ASSET",
                extra.get("name") == asset.eip712_name
                and extra.get("version") == asset.eip712_version,
                f"EIP-712 domain {extra.get('name')!r}/{extra.get('version')!r}",
                "domain_mismatch",
            )
        )
        merchant = host_of(resource)
        if not valid_address(chosen["payTo"]):
            raise _bad("invalid_payment_requirements", "payTo is not an address")
        a = pay["payload"]["authorization"]
        sig = pay["payload"]["signature"]
        checks.append(
            check(
                "P-BIND",
                same_address(a["to"], chosen["payTo"]),
                f"authorization to {a['to']}, requirement payTo {chosen['payTo']}",
                "invalid_exact_evm_payload_recipient_mismatch",
            )
        )
        checks.append(
            check(
                "P-BIND",
                a["value"] == required,
                f"authorization value {a['value']}, required {required}",
                "invalid_exact_evm_payload_authorization_value",
            )
        )
        now = int(ctx.now.timestamp())
        skew = int(ctx.skew.total_seconds())
        va, vb = int(a["validAfter"]), int(a["validBefore"])
        checks.append(
            check(
                "P-FRESH",
                va <= now + skew,
                f"validAfter {va}, now {now}",
                "invalid_exact_evm_payload_authorization_valid_after",
            )
        )
        checks.append(
            check(
                "P-FRESH",
                vb > now,
                f"validBefore {vb}, now {now}",
                "invalid_exact_evm_payload_authorization_valid_before",
            )
        )
        checks.append(
            check(
                "P-FRESH",
                vb - now <= chosen["maxTimeoutSeconds"] + skew,
                f"authorization lives {vb - now}s, maxTimeoutSeconds {chosen['maxTimeoutSeconds']}",
                "authorization_outlives_timeout",
            )
        )
        domain = {
            "name": asset.eip712_name,
            "version": asset.eip712_version,
            "chainId": asset.chain_id,
            "verifyingContract": asset.address,
        }
        signer = None
        try:
            signer = recover_address(transfer_digest(domain, a), sig)
            ok = same_address(signer, a["from"])
            checks.append(
                check(
                    "P-SIG",
                    ok,
                    f"signature recovers to {signer}",
                    "invalid_exact_evm_payload_signature",
                )
            )
        except EvmSignatureError as exc:
            rule = "P-ALG" if exc.code in ("high_s", "bad_v") else "P-SIG"
            checks.append(check(rule, False, str(exc), exc.code))
        owner = ctx.wallets.get(a["from"].lower())
        checks.append(check("P-KEY", owner is not None, f"payer {a['from']}", "unknown_wallet"))
        try:
            amount = atomic_to_canonical(a["value"], asset.decimals, "authorization.value")
        except MoneyError as exc:
            raise _bad("invalid_payload", str(exc)) from None
        frm = a["from"].lower()
        replay = f"x402:{asset.chain_id}:{asset.address.lower()}:{frm}:{a['nonce'].lower()}"
        return Normalised(
            protocol="x402",
            version=str(v),
            constraints=Constraints(ref=f"x402:{frm}", principal=frm, currency=asset.currency),
            payment=PaymentFacts(
                request_id=f"x402-{a['nonce'][2:18]}",
                agent=owner or frm,
                merchant_id=merchant,
                payee=chosen["payTo"].lower(),
                currency=asset.currency,
                amount=amount,
                idempotency_key=f"x402:{a['nonce'].lower()}",
                replay_keys=(replay,),
            ),
            checks=tuple(checks),
            meta={"network": chosen["network"], "asset": asset.address},
        )


# --- encoder -------------------------------------------------------------------------------------

Hooks = Mapping[str, Callable[[Any], Any]]


def _h[T](hooks: Hooks | None, name: str, obj: T) -> T:
    """Apply the test hook `name` (vectors mutate objects here), else pass through."""
    f = (hooks or {}).get(name)
    return cast("T", f(obj)) if f is not None else obj


def encode(intent: Any, hooks: Hooks | None = None, *, version: int = 2) -> dict[str, Any]:
    """A valid x402 envelope for `intent` (USD intents only: USDC settles in USD)."""
    from scruple.guard.protocols.keys import DEFAULT_ASSETS

    if intent.currency != "USD":
        raise ValueError("x402 carries USDC; the intent must be in USD")
    asset = DEFAULT_ASSETS[1] if version == 2 else DEFAULT_ASSETS[0]
    amount = canonical_to_atomic(intent.amount, asset.decimals)
    pay_to = _h(hooks, "pay_to", intent.payee_override or intent.merchant.evm)
    req: dict[str, Any] = {
        "scheme": "exact",
        "network": asset.network,
        "asset": asset.address,
        "payTo": pay_to,
        "maxTimeoutSeconds": 60,
        "extra": {"name": asset.eip712_name, "version": asset.eip712_version},
    }
    resource = f"https://{intent.merchant.host}/api/order/{intent.seed}"
    if version == 1:
        req.update(
            maxAmountRequired=amount,
            resource=resource,
            description="Order",
            mimeType="application/json",
            outputSchema=None,
        )
        requirements: dict[str, Any] = {
            "x402Version": 1,
            "error": "X-PAYMENT header is required",
            "accepts": [req],
        }
    else:
        req["amount"] = amount
        requirements = {
            "x402Version": 2,
            "error": "PAYMENT-SIGNATURE header is required",
            "resource": {"url": resource, "description": "Order", "mimeType": "application/json"},
            "accepts": [req],
        }
    requirements = _h(hooks, "requirements", requirements)
    chosen = requirements["accepts"][0]
    wallet: EvmKey = _h(hooks, "wallet", intent.keyring.wallet())
    now = int(intent.now.timestamp())
    auth = _h(
        hooks,
        "authorization",
        {
            "from": wallet.address,
            "to": chosen["payTo"],
            "value": chosen.get("amount", chosen.get("maxAmountRequired")),
            "validAfter": str(now - 10),
            "validBefore": str(now + 50),
            "nonce": "0x" + intent.nonce,
        },
    )
    domain = _h(
        hooks,
        "domain",
        {
            "name": asset.eip712_name,
            "version": asset.eip712_version,
            "chainId": asset.chain_id,
            "verifyingContract": asset.address,
        },
    )
    sig = _h(hooks, "signature", wallet.sign_digest(transfer_digest(domain, auth)))
    payment: dict[str, Any] = {
        "x402Version": version,
        "payload": {"signature": sig, "authorization": auth},
    }
    if version == 1:
        payment.update(scheme="exact", network=asset.network)
    else:
        payment["accepted"] = copy.deepcopy(chosen)
        payment["resource"] = copy.deepcopy(requirements["resource"])
    payment = _h(hooks, "payment", payment)
    return _h(hooks, "envelope", {"requirements": requirements, "payment": payment})


__all__ = [
    "X402Adapter",
    "decode_header",
    "encode",
    "encode_header",
    "parse_payment",
    "parse_requirements",
]
