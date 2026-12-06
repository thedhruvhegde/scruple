"""SD-JWT (RFC 9901) and delegated SD-JWT chains, as AP2 v0.2 mandates and Mastercard's
Verifiable Intent use them.

An SD-JWT layer is ``<JWS>~<disclosure>~...~<disclosure>~``. A disclosure is the
base64url of a JSON array: ``[salt, name, value]`` for an object property (its digest goes
into the object's ``_sd`` array) or ``[salt, value]`` for an array element (the element is
written ``{"...": digest}``). Digests are ``B64U(SHA-256(ASCII(disclosure)))``.

A *delegation chain* is a sequence of layers. Each layer after the first is a key-binding
SD-JWT signed with the key named in the previous layer's (or the previous layer's
disclosed mandates') ``cnf.jwk`` and carries ``sd_hash``: the digest of the previous layer
exactly as presented. The verifier here enforces, per layer:

- the signature, with the key the *previous layer* binds (never a key the layer names);
- ``_sd_alg`` is ``sha-256`` when present;
- every presented disclosure is referenced exactly once (an unreferenced or duplicated
  disclosure is an injection attempt and fails the layer);
- a disclosed claim cannot overwrite a claim already in the clear, and ``_sd`` / ``...``
  cannot be disclosed as claim names;
- ``sd_hash`` equals the digest of the previous layer's serialisation.

Chain serialisation: layers are concatenated (``jwt~d~d~jwt~d~``); ``~~`` between layers
(the form one AP2 example uses) parses the same. JWTs are told from disclosures by
their two dots (a disclosure is a single base64url string).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from scruple.guard.protocols.jose import (
    JoseError,
    KeyRecord,
    PrivateKey,
    b64u,
    b64u_decode,
    json_object,
    sha256_b64u,
    sign_jws,
    verify_jws,
)
from scruple.guard.protocols.money import MoneyError, loads_strict

MAX_DISCLOSURES = 256
MAX_LAYERS = 4
MAX_DEPTH = 12


@dataclass(frozen=True)
class Layer:
    jwt: str
    disclosures: tuple[str, ...] = ()

    def serialise(self) -> str:
        return self.jwt + "~" + "".join(d + "~" for d in self.disclosures)


def serialise_chain(layers: Sequence[Layer]) -> str:
    return "".join(layer.serialise() for layer in layers)


def parse_chain(text: object) -> list[Layer]:
    if not isinstance(text, str) or not text or len(text) > 256 * 1024:
        raise JoseError("malformed", "an SD-JWT chain must be a non-empty string under 256 KiB")
    layers: list[Layer] = []
    cur_jwt: str | None = None
    cur: list[str] = []
    for part in text.split("~"):
        if part == "":
            continue
        if part.count(".") == 2:
            if cur_jwt is not None:
                layers.append(Layer(cur_jwt, tuple(cur)))
            cur_jwt, cur = part, []
        elif "." in part:
            raise JoseError("malformed", "a chain element is neither a JWT nor a disclosure")
        else:
            if cur_jwt is None:
                raise JoseError("malformed", "a disclosure before the first JWT")
            cur.append(part)
            if len(cur) > MAX_DISCLOSURES:
                raise JoseError("malformed", "too many disclosures")
    if cur_jwt is None:
        raise JoseError("malformed", "no JWT in the chain")
    layers.append(Layer(cur_jwt, tuple(cur)))
    if len(layers) > MAX_LAYERS:
        raise JoseError("malformed", f"more than {MAX_LAYERS} layers")
    return layers


# --- issuing -------------------------------------------------------------------------------------


def salt_for(seed: str, path: str) -> str:
    return b64u(hashlib.sha256(f"{seed}|{path}".encode()).digest()[:16])


def disclosure(salt: str, name: str | None, value: Any) -> str:
    arr: list[Any] = [salt, value] if name is None else [salt, name, value]
    return b64u(json.dumps(arr, separators=(",", ":"), ensure_ascii=False, default=str).encode())


def digest(disc: str) -> str:
    return sha256_b64u(disc)


@dataclass
class Disclosures:
    """Collects disclosures while a payload is built; salts are derived from a seed so
    test vectors are reproducible."""

    seed: str
    items: list[str]

    @classmethod
    def new(cls, seed: str) -> Disclosures:
        return cls(seed=seed, items=[])

    def element(self, value: Any, path: str) -> dict[str, str]:
        """An array element `{"...": digest}` whose disclosure is collected."""
        d = disclosure(salt_for(self.seed, path), None, value)
        self.items.append(d)
        return {"...": digest(d)}

    def claim(self, name: str, value: Any, path: str) -> str:
        """The digest of an object-property disclosure (goes into `_sd`)."""
        d = disclosure(salt_for(self.seed, path), name, value)
        self.items.append(d)
        return digest(d)


def issue(
    header: Mapping[str, Any],
    payload: Mapping[str, Any],
    key: PrivateKey,
    discs: Disclosures,
    present: Collection[int] | None = None,
) -> Layer:
    """Sign a layer; `present` chooses which collected disclosures are included (all by
    default)."""
    jwt = sign_jws(header, dict(payload), key)
    ds = tuple(d for i, d in enumerate(discs.items) if present is None or i in present)
    return Layer(jwt, ds)


# --- verifying -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedLayer:
    header: dict[str, Any]
    claims: dict[str, Any]  # with disclosures applied
    key: KeyRecord
    layer: Layer


def _decode_disclosure(d: str) -> list[Any]:
    try:
        arr = loads_strict(b64u_decode(d, "disclosure"))
    except (ValueError, MoneyError, UnicodeDecodeError) as exc:
        if isinstance(exc, JoseError):
            raise
        raise JoseError("bad_disclosure", f"disclosure is not JSON: {exc}") from None
    if not isinstance(arr, list) or len(arr) not in (2, 3) or not isinstance(arr[0], str):
        raise JoseError("bad_disclosure", "a disclosure is [salt, value] or [salt, name, value]")
    if len(arr[0]) < 16:
        raise JoseError("bad_disclosure", "disclosure salt shorter than 128 bits")
    if len(arr) == 3 and (not isinstance(arr[1], str) or arr[1] in ("_sd", "...", "_sd_alg")):
        raise JoseError("bad_disclosure", f"illegal disclosed claim name {arr[1]!r}")
    return arr


def resolve_disclosures(payload: dict[str, Any], discs: Sequence[str]) -> dict[str, Any]:
    by_digest: dict[str, list[Any]] = {}
    for d in discs:
        h = digest(d)
        if h in by_digest:
            raise JoseError("bad_disclosure", "the same disclosure is presented twice")
        by_digest[h] = _decode_disclosure(d)
    used: set[str] = set()

    def walk(node: Any, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise JoseError("malformed", "SD-JWT payload nested too deeply")
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            sd = node.get("_sd", [])
            if not isinstance(sd, list) or any(not isinstance(x, str) for x in sd):
                raise JoseError("malformed", "_sd must be a list of digests")
            if len(set(sd)) != len(sd):
                raise JoseError("bad_disclosure", "duplicate digest in _sd")
            for k, v in node.items():
                if k in ("_sd", "_sd_alg"):
                    continue
                out[k] = walk(v, depth + 1)
            for h in sd:
                arr = by_digest.get(h)
                if arr is None:
                    continue  # not disclosed
                if len(arr) != 3:
                    raise JoseError("bad_disclosure", "array-element disclosure used for a claim")
                if h in used:
                    raise JoseError("bad_disclosure", "a digest is referenced twice")
                used.add(h)
                if arr[1] in out:
                    raise JoseError("bad_disclosure", f"disclosed claim {arr[1]!r} already present")
                out[arr[1]] = walk(arr[2], depth + 1)
            return out
        if isinstance(node, list):
            res: list[Any] = []
            for el in node:
                if isinstance(el, dict) and set(el) == {"..."}:
                    h = el["..."]
                    arr = by_digest.get(h) if isinstance(h, str) else None
                    if arr is None:
                        continue
                    if len(arr) != 2:
                        raise JoseError(
                            "bad_disclosure", "claim disclosure used for an array element"
                        )
                    if h in used:
                        raise JoseError("bad_disclosure", "a digest is referenced twice")
                    used.add(h)
                    res.append(walk(arr[1], depth + 1))
                else:
                    res.append(walk(el, depth + 1))
            return res
        return node

    out = walk(payload, 0)
    if set(by_digest) - used:
        raise JoseError("bad_disclosure", "a presented disclosure is not referenced by the payload")
    assert isinstance(out, dict)
    return out


def verify_layer(
    layer: Layer,
    key: KeyRecord,
    allowed_algs: Collection[str],
    *,
    typ: Collection[str] | None = None,
    prev: Layer | None = None,
) -> VerifiedLayer:
    """Verify one layer with the key the caller (or the previous layer) binds."""
    vj = verify_jws(layer.jwt, lambda _h: key, allowed_algs, typ=typ)
    alg = vj.payload.get("_sd_alg", "sha-256")
    if alg != "sha-256":
        raise JoseError("sd_alg", f"_sd_alg {alg!r} is not sha-256")
    if prev is not None:
        want = sha256_b64u(prev.serialise())
        if vj.payload.get("sd_hash") != want:
            raise JoseError("sd_hash", "sd_hash does not bind the previous layer as presented")
    elif "sd_hash" in vj.payload:
        raise JoseError("sd_hash", "the first layer must not carry sd_hash")
    claims = resolve_disclosures(vj.payload, layer.disclosures)
    return VerifiedLayer(header=vj.header, claims=claims, key=key, layer=layer)


def peek_claims(layer: Layer) -> dict[str, Any]:
    """Unverified payload with disclosures applied (for encoders and mutation tools)."""
    _, p, _ = layer.jwt.split(".")
    return resolve_disclosures(json_object(b64u_decode(p), "payload"), layer.disclosures)


__all__ = [
    "Disclosures",
    "Layer",
    "VerifiedLayer",
    "digest",
    "disclosure",
    "issue",
    "parse_chain",
    "peek_claims",
    "resolve_disclosures",
    "salt_for",
    "serialise_chain",
    "verify_layer",
]
