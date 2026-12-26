"""Server-signed key verification (`scruple.accounts.signing`): the server signs what a
client acts on, the client accepts only a signature from a trusted key, for its own
key id, before expiry; it caches the signed token, so a forged plan does not survive
a cache edit. Rotation: several trusted keys at once."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from pathlib import Path

import pytest

from scruple.accounts.plans import PlanName
from scruple.accounts.remote import KeyCache, KeyVerifier
from scruple.accounts.signing import (
    PINNED_KEYS,
    SIGNING_KEY_ENV,
    TRUST_ENV,
    TYP,
    ResponseSigner,
    SignatureError,
    TrustedKeys,
    verify_signed,
)
from scruple.guard.protocols.jose import b64u, b64u_json
from tests.accounts._support import (
    SIGNING_SEED,
    T0,
    Server,
    failing_factory,
    jwks,
    signer,
)

KEY_ID = "scr_growth_0123456789abcdef"


def _token(s: ResponseSigner | None = None, **over: object) -> str:
    claims: dict[str, object] = {
        "account_id": "acme",
        "key_id": KEY_ID,
        "plan": "growth",
        "remaining": {"ci_cases": 5},
        "issued_at": T0,
    }
    claims.update(over)
    return (s or signer()).sign(**claims)  # type: ignore[arg-type]


def _trust(*signers: ResponseSigner) -> TrustedKeys:
    return TrustedKeys.from_jwks(json.loads(jwks(*signers)))


def _payload(token: str) -> dict[str, object]:
    p = token.split(".")[1]
    out: dict[str, object] = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    return out


def test_round_trip() -> None:
    token = _token()
    sv = verify_signed(token, _trust(signer()), key_id=KEY_ID, now=T0)
    assert (sv.account_id, sv.plan, sv.remaining) == ("acme", "growth", {"ci_cases": 5})
    assert sv.issued_at == T0 and sv.expires_at == T0 + timedelta(days=35)
    header = json.loads(base64.urlsafe_b64decode(token.split(".")[0] + "=="))
    assert header == {"alg": "EdDSA", "kid": "test-keys-1", "typ": TYP}


def test_tampered_payload_or_signature_fails() -> None:
    token = _token()
    h, _p, sig = token.split(".")
    claims = _payload(token)
    claims["plan"] = "enterprise"
    forged = f"{h}.{b64u_json(claims)}.{sig}"
    with pytest.raises(SignatureError) as e:
        verify_signed(forged, _trust(signer()), key_id=KEY_ID, now=T0)
    assert e.value.code == "bad_signature"
    flipped = token[:-2] + ("A" if token[-2] != "A" else "B") + token[-1]
    with pytest.raises(SignatureError):
        verify_signed(flipped, _trust(signer()), key_id=KEY_ID, now=T0)


def test_wrong_key_unknown_kid_and_alg_none_fail() -> None:
    other = signer("11" * 32, "test-keys-1")  # same kid, different key
    with pytest.raises(SignatureError) as e:
        verify_signed(_token(other), _trust(signer()), key_id=KEY_ID, now=T0)
    assert e.value.code == "bad_signature"
    stranger = signer("22" * 32, "nobody")
    with pytest.raises(SignatureError) as e:
        verify_signed(_token(stranger), _trust(signer()), key_id=KEY_ID, now=T0)
    assert e.value.code == "unknown_key"
    claims = _payload(_token())
    unsigned = f"{b64u_json({'alg': 'none', 'kid': 'test-keys-1', 'typ': TYP})}."
    unsigned += f"{b64u_json(claims)}.{b64u(b'')}"
    with pytest.raises(SignatureError) as e:
        verify_signed(unsigned, _trust(signer()), key_id=KEY_ID, now=T0)
    assert e.value.code == "alg_forbidden"
    with pytest.raises(SignatureError) as e:
        verify_signed(None, _trust(signer()), key_id=KEY_ID, now=T0)
    assert e.value.code == "unsigned"


def test_another_keys_answer_and_expiry_fail() -> None:
    with pytest.raises(SignatureError) as e:
        verify_signed(_token(), _trust(signer()), key_id="scr_free_aaaaaaaaaaaaaaaa", now=T0)
    assert e.value.code == "wrong_key"
    late = T0 + timedelta(days=35)
    with pytest.raises(SignatureError) as e:
        verify_signed(_token(), _trust(signer()), key_id=KEY_ID, now=late)
    assert e.value.code == "expired"
    verify_signed(_token(), _trust(signer()), key_id=KEY_ID, now=late - timedelta(seconds=1))


def test_rotation_trusts_every_listed_key() -> None:
    old, new = signer(), signer("33" * 32, "test-keys-2")
    both = _trust(old, new)
    assert both.kids == ("test-keys-1", "test-keys-2")
    for s in (old, new):
        assert verify_signed(_token(s), both, key_id=KEY_ID, now=T0).plan == "growth"
    with pytest.raises(SignatureError):  # the old key, once dropped from the set
        verify_signed(_token(old), _trust(new), key_id=KEY_ID, now=T0)


def test_trust_from_env_and_the_pinned_set(tmp_path: Path) -> None:
    pinned = TrustedKeys.pinned()
    assert pinned.kids and all(k.startswith("scrumple-keys-") for k in pinned.kids)
    doc = json.loads(PINNED_KEYS.read_text())
    assert all("d" not in k for k in doc["keys"])  # public keys only
    assert TrustedKeys.from_env({}).kids == pinned.kids
    assert TrustedKeys.from_env({TRUST_ENV: jwks()}).kids == ("test-keys-1",)
    f = tmp_path / "jwks.json"
    f.write_text(jwks(signer("44" * 32, "self-hosted")))
    assert TrustedKeys.from_env({TRUST_ENV: str(f)}).kids == ("self-hosted",)
    with pytest.raises(ValueError):
        TrustedKeys.from_jwks({"keys": [{"kty": "EC", "kid": "x"}]})


def test_a_pinned_key_signs_under_its_pinned_kid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scruple.accounts.signing as signing

    pinned = tmp_path / "verify_keys.json"
    doc = json.loads(jwks(signer()))
    doc["keys"][0]["kid"] = "scrumple-keys-test"
    pinned.write_text(json.dumps(doc))
    monkeypatch.setattr(signing, "PINNED_KEYS", pinned)
    s = ResponseSigner.from_env({SIGNING_KEY_ENV: SIGNING_SEED})
    assert s.kid == "scrumple-keys-test"
    assert verify_signed(_token(s), TrustedKeys.pinned(), key_id=KEY_ID, now=T0).plan == "growth"
    assert ResponseSigner.from_env({SIGNING_KEY_ENV: "77" * 32}).kid != "scrumple-keys-test"


def test_server_key_from_env() -> None:
    s = ResponseSigner.from_env({SIGNING_KEY_ENV: "55" * 32})
    assert s.kid == ResponseSigner.from_env({SIGNING_KEY_ENV: "55" * 32}).kid  # thumbprint
    with pytest.raises(ValueError):
        ResponseSigner.from_env({SIGNING_KEY_ENV: "not a key"})
    eph = ResponseSigner.from_env({})
    assert eph.kid != s.kid  # a fresh key per process when unset


# --- end to end: the API signs, the client verifies and caches the token ----------------


def test_the_api_signs_and_serves_its_jwks(server: Server) -> None:
    secret = server.issue("acme", "growth")
    out = server.client().verify_account_key(secret)
    assert out.signature is not None
    sv = verify_signed(out.signature, _trust(signer()), key_id=out.key_id, now=T0)
    assert (sv.plan, sv.account_id) == ("growth", "acme")
    assert sv.remaining["ci_cases"] == out.usage.meter("ci_cases").remaining
    keys = server.client().signing_keys().keys
    assert [k["kid"] for k in keys] == ["test-keys-1"] and "d" not in keys[0]
    assert server.http.get("/v1/keys/jwks").status_code == 200  # public


def test_client_refuses_an_answer_from_an_untrusted_server(server: Server, tmp_path: Path) -> None:
    secret = server.issue("acme", "growth")
    env = {"SCRUMPLE_API_URL": "https://api.test", TRUST_ENV: jwks(signer("66" * 32, "x"))}
    v = KeyVerifier(env=env, client_factory=server.client, cache=KeyCache(tmp_path / "c.json"))
    s = v.verify(secret)
    assert (s.plan, s.source) == (PlanName.STARTUP, "fallback")
    assert "unverified signature: unknown_key" in s.note
    assert v.cache.get(secret) is None  # nothing unverified is cached


def test_cached_signed_plan_expires_offline(server: Server, tmp_path: Path) -> None:
    secret = server.issue("acme", "growth")
    cache = KeyCache(tmp_path / "c.json")

    class Clock:
        t = T0

        def __call__(self):  # type: ignore[no-untyped-def]
            return self.t

    clock = Clock()
    env = {"SCRUMPLE_API_URL": "https://api.test", TRUST_ENV: jwks()}
    KeyVerifier(env=env, client_factory=server.client, cache=cache, clock=clock).verify(secret)
    down = KeyVerifier(
        env=env, client_factory=failing_factory(ConnectionError("x")), cache=cache, clock=clock
    )
    clock.t = T0 + timedelta(days=34)
    s = down.verify(secret)
    assert (s.plan, s.source) == (PlanName.GROWTH, "stale-cache") and "valid until" in s.note
    clock.t = T0 + timedelta(days=36)  # past the signature's expiry
    s = down.verify(secret)
    assert (s.plan, s.source) == (PlanName.STARTUP, "fallback")
