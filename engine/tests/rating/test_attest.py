"""The rating's signature: verifies offline, and any tampering is caught."""

from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
from typing import Any

from scruple.guard.protocols.keys import ed
from scruple.rating.attest import sign_rating, verify_rating
from scruple.rating.models import Rating

Baselines = dict[str, tuple[Rating, Path]]
AT = date(2026, 12, 5)


def _doc(baselines: Baselines, name: str = "guarded") -> dict[str, Any]:
    d: dict[str, Any] = json.loads((baselines[name][1] / "rating.json").read_text())
    return d


def _failed(res: dict[str, Any]) -> set[str]:
    return {c["check"] for c in res["checks"] if not c["ok"]}


def test_a_signed_rating_verifies(baselines: Baselines) -> None:
    doc = _doc(baselines)
    pdf = (baselines["guarded"][1] / "rating_certificate.pdf").read_bytes()
    res = verify_rating(doc, at=AT, certificate_pdf=pdf)
    assert res["ok"] and res["status"].startswith("valid") and not res["trusted"]
    kid = doc["signature"]["kid"]
    pinned = verify_rating(doc, trusted_kids=[kid], at=AT)
    assert pinned["ok"] and pinned["trusted"] and pinned["status"] == "valid"
    other = verify_rating(doc, trusted_kids=["someone-else"], at=AT)
    assert not other["ok"] and _failed(other) == {"issuer_pinned"}


def test_tampering_with_any_field_is_caught(baselines: Baselines) -> None:
    doc = _doc(baselines)
    for path, value in (
        (("grade",), "AAA"),
        (("display_grade",), "AAA"),
        (("score",), 99.9),
        (("limits", "daily_cap_minor"), 10**9),
        (("expected_loss", "agent_alone", "high"), 0.0),
        (("valid_until",), "2030-01-01"),
        (("evidence", 0, "sha256"), "f" * 64),
    ):
        bad = copy.deepcopy(doc)
        tgt: Any = bad
        for p in path[:-1]:
            tgt = tgt[p]
        tgt[path[-1]] = value
        res = verify_rating(bad, at=AT)
        assert not res["ok"] and res["status"] == "INVALID", path
        assert "digest" in _failed(res), path


def test_a_resigned_rating_with_another_key_is_not_the_pinned_issuer(baselines: Baselines) -> None:
    doc = _doc(baselines)
    forged = Rating.model_validate(doc | {"grade": "AAA", "display_grade": "AAA"})
    forged = sign_rating(forged, ed("attacker"))
    body = forged.model_dump(mode="json")
    assert verify_rating(body, at=AT)["ok"]  # self-consistent, but...
    res = verify_rating(body, trusted_kids=[doc["signature"]["kid"]], at=AT)
    assert not res["ok"] and _failed(res) == {"issuer_pinned"}


def test_signature_block_tampering(baselines: Baselines) -> None:
    doc = _doc(baselines)
    swapped = copy.deepcopy(doc)
    swapped["signature"]["jwk"] = _jwk("other")  # the kid still names the issuer's key
    res = verify_rating(swapped, at=AT)
    assert not res["ok"] and {"key_id", "signature"} & _failed(res)
    gone = {k: v for k, v in doc.items() if k != "signature"}
    assert _failed(verify_rating(gone, at=AT)) == {"signature"}
    assert not verify_rating({"nonsense": True}, at=AT)["ok"]


def _jwk(seed: str) -> dict[str, str]:
    from scruple.guard.protocols.jose import jwk_of, thumbprint

    k = ed(seed)
    return jwk_of(k, thumbprint(k))


def test_expiry_and_certificate_binding(baselines: Baselines) -> None:
    doc = _doc(baselines)
    late = verify_rating(doc, at=date(2027, 3, 1))
    assert not late["ok"] and late["status"] == "EXPIRED" and _failed(late) == {"validity"}
    early = verify_rating(doc, at=date(2026, 11, 30))
    assert not early["ok"] and _failed(early) == {"validity"}
    other_pdf = (baselines["credulous"][1] / "rating_certificate.pdf").read_bytes()
    res = verify_rating(doc, at=AT, certificate_pdf=other_pdf)
    assert _failed(res) == {"certificate"}
