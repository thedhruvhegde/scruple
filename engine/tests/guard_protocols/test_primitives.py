"""Known-answer and negative tests of the cryptographic building blocks."""

from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from scruple.guard.protocols.evm import (
    EvmKey,
    EvmSignatureError,
    checksum,
    keccak256,
    parse_sig,
    recover_address,
    transfer_digest,
    typed_data_digest,
    valid_address,
)
from scruple.guard.protocols.httpsig import (
    HttpRequest,
    content_digest,
    parse_signature_input,
    sign_request,
    signature_base,
    verify_bytes,
)
from scruple.guard.protocols.jose import (
    JoseError,
    KeyRecord,
    b64u,
    b64u_decode,
    jwk_of,
    key_from_jwk,
    sign_detached,
    sign_jws,
    thumbprint,
    verify_jws,
)
from scruple.guard.protocols.keys import ed, p256, rsa_key
from scruple.guard.protocols.sdjwt import (
    Disclosures,
    Layer,
    issue,
    parse_chain,
    serialise_chain,
    verify_layer,
)

# --- Keccak-256 and EIP-712 ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "digest"),
    [
        (b"", "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"),
        (b"abc", "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"),
    ],
)
def test_keccak_known_answers(data: bytes, digest: str) -> None:
    assert keccak256(data).hex() == digest


MAIL_TYPES = {
    "Person": [("name", "string"), ("wallet", "address")],
    "Mail": [("from", "Person"), ("to", "Person"), ("contents", "string")],
}
MAIL_DOMAIN = {
    "name": "Ether Mail",
    "version": "1",
    "chainId": 1,
    "verifyingContract": "0xCcCCccccCCCCcCCCCCCcCcCccCcCCCcCcccccccC",
}
MAIL = {
    "from": {"name": "Cow", "wallet": "0xCD2a3d9F938E13CD947Ec05AbC7FE734Df8DD826"},
    "to": {"name": "Bob", "wallet": "0xbBbBBBBbbBBBbbbBbbBbbbbBBbBbbbbBbBbbBBbB"},
    "contents": "Hello, Bob!",
}


def test_eip712_mail_example() -> None:
    """The example in EIP-712 itself: digest, and the signature by keccak('cow')."""
    d = typed_data_digest(MAIL_DOMAIN, "Mail", MAIL_TYPES, MAIL)
    assert d.hex() == "be609aee343fb3c4b28e1df9e632fca64fcfaede20f02e86244efddf30957bd2"
    r = "4355c47d63924e8a72e509b65029052eb6c299d53a04e167c5775fd466751c9d"
    s = "07299936d304c153f6443dfa05f40ff007d72911b6f72307f996231605b91562"
    assert recover_address(d, "0x" + r + s + "1c").lower() == MAIL["from"]["wallet"].lower()  # type: ignore[index]
    key = EvmKey(int.from_bytes(keccak256(b"cow"), "big"))
    assert key.address == "0xCD2a3d9F938E13CD947Ec05AbC7FE734Df8DD826"
    assert recover_address(d, key.sign_digest(d)) == key.address


def test_eip55_checksum() -> None:
    for a in (
        "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
        "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359",
        "0xdbF03B407c01E7cD3CBea99509d93f8DDDC8C6FB",
    ):
        assert checksum(a.lower()) == a
        assert valid_address(a)
    assert not valid_address("0x5aaeb6053F3E94C9b9A09f33669435E7Ef1BeAed")  # one case changed


def test_evm_signature_rules() -> None:
    k = EvmKey.from_seed("t")
    d = keccak256(b"x")
    sig = k.sign_digest(d)
    _v, _r, s = parse_sig(sig)
    assert s <= 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141 // 2
    for bad in (sig[:-2] + "1d", sig[:-2] + "02", "0x" + "00" * 65, sig[:-4]):
        with pytest.raises(EvmSignatureError):
            recover_address(d, bad)


def test_transfer_digest_binds_every_field() -> None:
    dom = {
        "name": "USDC",
        "version": "2",
        "chainId": 84532,
        "verifyingContract": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    }
    a = {
        "from": "0x" + "1" * 40,
        "to": "0x" + "2" * 40,
        "value": "1",
        "validAfter": "0",
        "validBefore": "9",
        "nonce": "0x" + "ab" * 32,
    }
    base = transfer_digest(dom, a)
    for k, v in (
        ("to", "0x" + "3" * 40),
        ("value", "2"),
        ("validBefore", "10"),
        ("nonce", "0x" + "cd" * 32),
    ):
        assert transfer_digest(dom, {**a, k: v}) != base
    dom_changes: tuple[tuple[str, object], ...] = (
        ("chainId", 1),
        ("verifyingContract", "0x" + "4" * 40),
        ("name", "USD Coin"),
    )
    for dk, dv in dom_changes:
        assert transfer_digest({**dom, dk: dv}, a) != base


# --- JOSE ----------------------------------------------------------------------------------------


def test_rfc7638_thumbprint_example() -> None:
    jwk = {
        "kty": "RSA",
        "n": (
            "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1"
            "L6tSoc_BJECPebWKRXjBZCiFV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4"
            "QyQ5v-65YGjQR0_FDW2QvzqY368QQMicAtaSqzs8KJZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbO"
            "pbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_xBniIqbw0Ls1jF44-csF"
            "Cur-kEgU8awapJzKnqDKgw"
        ),
        "e": "AQAB",
        "alg": "RS256",
        "kid": "2011-04-29",
    }
    assert thumbprint(jwk) == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"


@pytest.mark.parametrize("key", [p256("j1"), ed("j2"), rsa_key()], ids=["ES256", "EdDSA", "PS256"])
def test_jws_round_trip_and_tamper(key: object) -> None:
    from scruple.guard.protocols.jose import key_alg

    alg = key_alg(key)  # type: ignore[arg-type]
    rec = KeyRecord.of("k1", key, "r")  # type: ignore[arg-type]
    tok = sign_jws({"alg": alg, "kid": "k1", "typ": "t"}, {"a": 1}, key)  # type: ignore[arg-type]
    assert verify_jws(tok, lambda _h: rec, (alg,), typ=("t",)).payload == {"a": 1}
    h, p, s = tok.split(".")
    for bad in (f"{h}.{b64u(b'{}')}.{s}", f"{h}.{p}.{s[:-2]}AA", f"{h}.{p}.", tok + ".x"):
        with pytest.raises(JoseError):
            verify_jws(bad, lambda _h: rec, (alg,))
    with pytest.raises(JoseError):
        verify_jws(tok, lambda _h: rec, ("ES384",))  # not allowed here
    with pytest.raises(JoseError):
        verify_jws(tok, lambda _h: rec, (alg,), typ=("other",))


def test_jws_refuses_embedded_keys_and_unknown_crit() -> None:
    k = p256("j3")
    rec = KeyRecord.of("k", k, "r")
    for extra in (
        {"jwk": jwk_of(k)},
        {"jku": "https://x.example/jwks"},
        {"x5u": "https://x"},
        {"crit": ["exp"], "exp": 1},
    ):
        tok = sign_jws({"alg": "ES256", "kid": "k", **extra}, {"a": 1}, k)
        with pytest.raises(JoseError):
            verify_jws(tok, lambda _h: rec, ("ES256",))


def test_jws_key_type_must_match_alg() -> None:
    k = p256("j4")
    rec = KeyRecord.of("k", ed("other"), "r")
    tok = sign_jws({"alg": "ES256", "kid": "k"}, {"a": 1}, k)
    with pytest.raises(JoseError):
        verify_jws(tok, lambda _h: rec, ("ES256", "EdDSA"))


def test_detached_jws() -> None:
    k = p256("j5")
    rec = KeyRecord.of("k", k, "r")
    tok = sign_detached({"alg": "ES256", "kid": "k"}, b"body", k)
    assert ".." in tok
    verify_jws(tok, lambda _h: rec, ("ES256",), detached_payload=b"body")
    with pytest.raises(JoseError):
        verify_jws(tok, lambda _h: rec, ("ES256",), detached_payload=b"bodY")


def test_base64url_is_strict() -> None:
    assert b64u_decode(b64u(b"\xff\xfe")) == b"\xff\xfe"
    for bad in ("a=", "a+b", "a/b", "a b", "Zg=", "Zh"):  # padding, alphabet, non-canonical tail
        with pytest.raises(JoseError):
            b64u_decode(bad)


def test_jwk_round_trip_and_private_material_refused() -> None:
    for k in (p256("j6"), ed("j7"), rsa_key()):
        j = jwk_of(k)
        assert "d" not in j
        assert thumbprint(key_from_jwk(j)) == thumbprint(k)
    with pytest.raises(JoseError):
        key_from_jwk({**jwk_of(p256("j8")), "d": "AAAA"})


# --- SD-JWT --------------------------------------------------------------------------------------


def test_sd_jwt_issue_present_verify() -> None:
    k = p256("sd")
    d = Disclosures.new("seed")
    payload = {
        "iss": "i",
        "_sd_alg": "sha-256",
        "_sd": [d.claim("email", "a@b.example", "e")],
        "x": [d.element({"v": 1}, "x0")],
    }
    lay = issue({"alg": "ES256", "kid": "k", "typ": "sd+jwt"}, payload, k, d)
    text = serialise_chain([lay])
    (back,) = parse_chain(text)
    assert back == lay
    rec = KeyRecord.of("k", k, "r")
    v = verify_layer(back, rec, ("ES256",), typ=("sd+jwt",))
    assert v.claims["email"] == "a@b.example"
    assert v.claims["x"] == [{"v": 1}]
    # a withheld claim disclosure simply hides the claim
    v2 = verify_layer(
        Layer(
            lay.jwt,
            tuple(
                x
                for x in lay.disclosures
                if "email" not in json.loads(base64.urlsafe_b64decode(x + "=="))
            ),
        ),
        rec,
        ("ES256",),
    )
    assert "email" not in v2.claims


# --- RFC 9421 ------------------------------------------------------------------------------------


def test_rfc9530_content_digest_example() -> None:
    assert (
        content_digest(b'{"hello": "world"}')
        == "sha-256=:X48E9qOokqqrvdts8nOJRJN3OWDUoyWxBf7kbu9DBPE=:"
    )


@pytest.mark.parametrize("alg", ["ed25519", "rsa-pss-sha256"])
def test_http_signature_round_trip_and_tamper(alg: str) -> None:
    key = ed("h") if alg == "ed25519" else rsa_key()
    body = b'{"a":1}'
    req = HttpRequest(
        "POST", "shop-1.example", "/pay", "", {"Content-Digest": content_digest(body)}, body
    )
    hdrs = sign_request(
        req,
        key,
        alg=alg,
        label="sig1",
        components=["@method", "@authority", "@path", "content-digest"],
        params=[("created", 1), ("keyid", "k"), ("alg", alg)],
    )
    (sp,) = parse_signature_input(hdrs["Signature-Input"])
    sig = base64.b64decode(hdrs["Signature"].split(":")[1])
    pub = key.public_key()
    assert verify_bytes(alg, pub, signature_base(req, sp), sig)
    for other in (
        HttpRequest("POST", "shop-2.example", "/pay", "", req.headers, body),
        HttpRequest("GET", req.authority, "/pay", "", req.headers, body),
        HttpRequest("POST", req.authority, "/pay2", "", req.headers, body),
    ):
        assert not verify_bytes(alg, pub, signature_base(other, sp), sig)
    assert not verify_bytes(
        "ed25519" if alg != "ed25519" else "rsa-pss-sha256", pub, signature_base(req, sp), sig
    )


def test_ed25519_is_not_malleable_here() -> None:
    k = ed25519.Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
    sig = bytearray(k.sign(b"m"))
    sig[63] ^= 0x10
    assert not verify_bytes("ed25519", k.public_key(), b"m", bytes(sig))
