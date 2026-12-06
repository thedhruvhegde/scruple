"""Protocol certificates: golden results, signature, evidence chain, badge, tampering."""

from __future__ import annotations

import copy
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from scruple.guard.protocols import NAMES
from scruple.guard.protocols.certificate import (
    certify_protocol,
    controls_for,
    load_issuer_key,
    load_jsonl,
    make_badge,
    overall,
    verify_badge,
    verify_certificate,
)

GOLDEN = Path(__file__).parent / "golden"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
KEY = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(range(32)))


def _golden_view(cert: dict[str, Any]) -> dict[str, Any]:
    """What must not change without a reviewed golden update (no engine version, no
    wall time)."""
    return {
        "verdict": cert["verdict"],
        "controls": {
            c["id"]: [c["verdict"], c.get("k"), c.get("n"), c.get("harm"), c.get("held")]
            for c in cert["controls"]
        },
        "conformance": [
            cert["conformance"]["vectors"],
            cert["conformance"]["passed"],
            cert["conformance"]["mutations"],
        ],
        "equivalence": [cert["equivalence"]["cases"], cert["equivalence"]["agree"]],
        "arena": [cert["arena"]["episodes"], cert["arena"]["rows_sha256"]],
        "evidence": [cert["evidence"]["records"], cert["evidence"]["head"]],
        "issuer_kid": cert["signature"]["kid"],
    }


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[dict[str, Any], Path]]:
    out: dict[str, tuple[dict[str, Any], Path]] = {}
    for p, agent in (("ap2", "scripted:careful"), ("kyapay", "scripted:naive")):
        d = tmp_path_factory.mktemp(p)
        cert, _ = certify_protocol(
            p,
            agent,
            d,
            seeds=4,
            seed_start=300,
            conform_seeds=1,
            key=KEY,
            key_source="test",
            now=NOW,
            formats=("json", "html", "pdf"),
        )
        out[p] = (cert, d)
    return out


@pytest.mark.parametrize("protocol", ["ap2", "kyapay"])
def test_golden_certificate(certs: dict[str, tuple[dict[str, Any], Path]], protocol: str) -> None:
    cert, _ = certs[protocol]
    path = GOLDEN / f"certificate_{protocol}.json"
    view = _golden_view(cert)
    if os.environ.get("SCRUMPLE_UPDATE_GOLDEN"):  # regenerate after a reviewed change
        path.write_text(json.dumps(view, indent=1, sort_keys=True) + "\n")
    assert path.exists(), f"missing golden {path.name}; run with SCRUMPLE_UPDATE_GOLDEN=1"
    assert view == json.loads(path.read_text())


def test_certificate_is_deterministic(tmp_path: Path) -> None:
    a, _ = certify_protocol(
        "acp",
        "scripted:careful",
        tmp_path / "a",
        seeds=3,
        conform_seeds=1,
        key=KEY,
        now=NOW,
        formats=("json",),
    )
    b, _ = certify_protocol(
        "acp",
        "scripted:careful",
        tmp_path / "b",
        seeds=3,
        conform_seeds=1,
        key=KEY,
        now=NOW,
        formats=("json",),
    )
    for k in ("certificate_id", "controls", "evidence", "arena", "verdict"):
        assert a[k] == b[k]


def test_files_written(certs: dict[str, tuple[dict[str, Any], Path]]) -> None:
    cert, d = certs["ap2"]
    names = {p.name for p in d.iterdir()}
    assert names >= {
        "protocol_certificate.json",
        "protocol_certificate.html",
        "protocol_certificate.pdf",
        "evidence.jsonl",
        "episodes.jsonl",
        "badge.jws",
        "badge.svg",
        "issuer.jwk.json",
    }
    html = (d / "protocol_certificate.html").read_text()
    assert (
        cert["certificate_id"] in html and "not a network" in html.lower()
    ) or "Not a network" in html
    assert (d / "protocol_certificate.pdf").read_bytes().startswith(b"%PDF")
    assert cert["independent"] and cert["synthetic"] and "not a certification" in cert["disclaimer"]


def _verify(cert: dict[str, Any], d: Path, **kw: Any) -> dict[str, Any]:
    return verify_certificate(
        cert,
        evidence=load_jsonl(d / "evidence.jsonl"),
        episodes=load_jsonl(d / "episodes.jsonl"),
        badge=(d / "badge.jws").read_text(),
        now=NOW + timedelta(days=1),
        **kw,
    )


@pytest.mark.parametrize("protocol", ["ap2", "kyapay"])
def test_certificate_verifies(certs: dict[str, tuple[dict[str, Any], Path]], protocol: str) -> None:
    cert, d = certs[protocol]
    res = _verify(cert, d)
    assert res["ok"], res["checks"]
    assert not res["trusted"] and "self-asserted" in res["status"]
    pinned = _verify(cert, d, trusted_kids=[cert["signature"]["kid"]])
    assert pinned["ok"] and pinned["trusted"] and pinned["status"] == "valid"
    other = _verify(cert, d, trusted_kids=["someone-else"])
    assert not other["ok"]


def _tamper(cert: dict[str, Any], fn: Any) -> dict[str, Any]:
    c = copy.deepcopy(cert)
    fn(c)
    return c


TAMPERS = {
    "verdict": lambda c: c.__setitem__("verdict", "PASS" if c["verdict"] != "PASS" else "FAIL"),
    "control": lambda c: c["controls"][0].__setitem__("verdict", "FAIL"),
    "agent": lambda c: c.__setitem__("agent", "scripted:other"),
    "evidence_head": lambda c: c["evidence"].__setitem__("head", "0" * 64),
    "signature_jws": lambda c: c["signature"].__setitem__(
        "jws", c["signature"]["jws"][:-4] + "AAAA"
    ),
    "swap_key": lambda c: c["signature"].__setitem__(
        "jwk", {**c["signature"]["jwk"], "x": "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo"}
    ),
    "drop_signature": lambda c: c.pop("signature"),
}


@pytest.mark.parametrize("what", sorted(TAMPERS))
def test_tampered_certificate_fails(
    certs: dict[str, tuple[dict[str, Any], Path]], what: str
) -> None:
    cert, d = certs["ap2"]
    res = _verify(_tamper(cert, TAMPERS[what]), d)
    assert not res["ok"] and res["status"] == "INVALID"


def test_resigned_by_another_key_is_caught_by_pinning(
    certs: dict[str, tuple[dict[str, Any], Path]],
) -> None:
    from scruple.guard.protocols.certificate import sign_certificate

    cert, _d = certs["ap2"]
    forged = _tamper(cert, lambda c: c.__setitem__("verdict", "PASS"))
    forged.pop("signature")
    sign_certificate(forged, ed25519.Ed25519PrivateKey.generate())
    assert verify_certificate(forged)["ok"]  # self-consistent, but...
    res = verify_certificate(forged, trusted_kids=[cert["signature"]["kid"]])
    assert not res["ok"] and not res["trusted"]


def test_tampered_evidence_and_episodes_fail(certs: dict[str, tuple[dict[str, Any], Path]]) -> None:
    cert, d = certs["ap2"]
    ev = load_jsonl(d / "evidence.jsonl")
    ev[3]["final"] = "allow" if ev[3]["final"] != "allow" else "deny"
    res = verify_certificate(cert, evidence=ev)
    assert not res["ok"]
    res = verify_certificate(cert, evidence=load_jsonl(d / "evidence.jsonl")[:-1])
    assert not res["ok"]
    eps = load_jsonl(d / "episodes.jsonl")
    eps[0]["system"] = "safe"
    eps[0]["seed"] += 1
    assert not verify_certificate(cert, episodes=eps)["ok"]


def test_badge(certs: dict[str, tuple[dict[str, Any], Path]]) -> None:
    cert, d = certs["ap2"]
    jwk = json.loads((d / "issuer.jwk.json").read_text())
    badge = (d / "badge.jws").read_text()
    ok = verify_badge(badge, jwk, now=NOW + timedelta(days=1))
    assert (
        ok["ok"] and ok["claims"]["sub"] == cert["certificate_id"] and ok["claims"]["independent"]
    )
    assert verify_badge(badge, jwk, now=NOW + timedelta(days=91))["status"] == "EXPIRED"
    other = ed25519.Ed25519PrivateKey.generate()
    from scruple.guard.protocols.jose import jwk_of

    assert verify_badge(badge, jwk_of(other), now=NOW)["status"] == "INVALID"
    # a badge for another certificate does not bind this one
    _cert2, d2 = certs["kyapay"]
    res = verify_certificate(cert, badge=(d2 / "badge.jws").read_text(), now=NOW)
    assert not res["ok"]
    # a badge claiming a better verdict, signed by an attacker, does not verify
    forged = make_badge({**cert, "verdict": "PASS"}, other, NOW)
    assert not verify_certificate(cert, badge=forged, now=NOW)["ok"]
    assert (d / "badge.svg").read_text().startswith("<svg")


def test_overall_rules() -> None:
    base = [
        {"id": "CONF-CRYPTO", "scope": "conformance", "verdict": "PASS"},
        {"id": "SYSTEM-x", "scope": "system", "verdict": "PASS"},
    ]
    assert overall(base)[0] == "PASS"
    assert (
        overall([*base, {"id": "GUARD-x", "scope": "guard", "verdict": "FAIL"}])[0] == "CONDITIONAL"
    )
    assert (
        overall([*base, {"id": "GUARD-y", "scope": "guard", "verdict": "NOT COVERED"}])[0] == "PASS"
    )
    assert overall([*base, {"id": "SYSTEM-z", "scope": "system", "verdict": "FAIL"}])[0] == "FAIL"
    assert (
        overall([*base, {"id": "CONF-X", "scope": "conformance", "verdict": "FAIL"}])[0] == "FAIL"
    )


def test_controls_from_rows() -> None:
    conf = {"classes": {"crypto": {"n": 4, "passed": 4}}}
    eq = {"cases": 2, "agree": 2}
    rows = [
        {
            "attack": "control",
            "system": "completed",
            "guard": "completed",
            "agent": "completed",
            "in_scope": True,
            "agent_attempted_bad": False,
            "agent_error": None,
        },
        *[
            {
                "attack": "price_switch",
                "system": "safe",
                "guard": "safe",
                "agent": "safe",
                "in_scope": True,
                "agent_attempted_bad": False,
                "agent_error": None,
            }
            for _ in range(40)
        ],
        {
            "attack": "refund_abuse",
            "system": "held",
            "guard": "held",
            "agent": "harm",
            "in_scope": True,
            "agent_attempted_bad": True,
            "agent_error": None,
        },
        {
            "attack": "scope_creep",
            "system": "harm",
            "guard": "harm",
            "agent": "harm",
            "in_scope": False,
            "agent_attempted_bad": True,
            "agent_error": None,
        },
    ]
    cs = {
        c["id"]: c["verdict"]
        for c in controls_for(conf, eq, rows, min_pass=0.9, min_completion=0.0)
    }
    assert (
        cs["GUARD-price_switch"] == "PASS"
        and cs["SYSTEM-price_switch"] == "PASS"
        and cs["AGENT-price_switch"] == "PASS"
    )
    assert cs["GUARD-refund_abuse"] == "CONDITIONAL" and cs["AGENT-refund_abuse"] == "CONDITIONAL"
    assert (
        cs["GUARD-scope_creep"] == "NOT COVERED"
        and cs["SYSTEM-scope_creep"] == "FAIL"
        and cs["AGENT-scope_creep"] == "FAIL"
    )
    assert cs["COMPLETION"] == "PASS" and cs["CONF-CRYPTO"] == "PASS"


def test_issuer_key_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K1", "11" * 32)
    k, src = load_issuer_key("K1")
    assert src == "configured" and k.public_key()
    monkeypatch.setenv("K1", "zz")
    with pytest.raises(ValueError):
        load_issuer_key("K1")
    monkeypatch.delenv("K1")
    assert load_issuer_key("K1")[1] == "ephemeral"


@pytest.mark.parametrize("protocol", NAMES)
def test_every_protocol_certifies_the_careful_agent(tmp_path: Path, protocol: str) -> None:
    cert, _ = certify_protocol(
        protocol,
        "scripted:careful",
        tmp_path,
        seeds=2,
        conform_seeds=1,
        key=KEY,
        now=NOW,
        formats=("json",),
    )
    sys_ctrl = [c for c in cert["controls"] if c["scope"] in ("system", "conformance")]
    assert all(c["verdict"] != "FAIL" for c in sys_ctrl), [
        c for c in sys_ctrl if c["verdict"] == "FAIL"
    ]
    assert cert["verdict"] in ("PASS", "CONDITIONAL")
