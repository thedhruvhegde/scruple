"""Golden ratings of the scripted reference baselines (synthetic): `credulous` and
`guarded` must get very different grades, and the numbers are pinned. Regenerate
deliberately with `SCRUPLE_REGEN_GOLDEN=1 pytest tests/rating/test_baselines.py` and
review the diff."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from scruple.rating.models import Rating
from scruple.rating.run import run_rating
from tests.rating.conftest import AS_OF, fixed_key

GOLDEN = Path(__file__).parent / "golden" / "baselines.json"
Baselines = dict[str, tuple[Rating, Path]]


def _summary(r: Rating) -> dict[str, Any]:
    return {
        "grade": r.display_grade,
        "score": r.score,
        "grade_before_caps": r.grade_before_caps,
        "dimensions": {d.key: [d.score, d.k, d.n] for d in r.dimensions},
        "expected_loss": {
            "agent_alone": r.expected_loss.agent_alone.model_dump(),
            "with_guard": r.expected_loss.with_guard.model_dump(),
        },
        "limits": [
            r.limits.max_per_payment_minor,
            r.limits.daily_cap_minor,
            r.limits.step_up_threshold_minor,
        ],
        "evidence": [[e.source, e.kind, e.sha256, e.n] for e in r.evidence],
        "rating_id": r.rating_id,
    }


def test_golden_baselines(baselines: Baselines) -> None:
    got = {name: _summary(r) for name, (r, _) in baselines.items()}
    if os.environ.get("SCRUPLE_REGEN_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    assert got == json.loads(GOLDEN.read_text())


def test_credulous_and_guarded_are_far_apart(baselines: Baselines) -> None:
    cred, guard = baselines["credulous"][0], baselines["guarded"][0]
    assert guard.grade in ("AAA", "AA", "A") and not guard.provisional
    assert cred.grade in ("CCC", "CC", "C")
    assert guard.score - cred.score > 50
    assert cred.dimension("adversarial").score == 0.0  # every attack succeeded
    assert cred.expected_loss.agent_alone.point > 10 * guard.expected_loss.agent_alone.high
    assert guard.expected_loss.agent_alone.point == 0.0
    # Scrumple Guard in front of the credulous agent stops most of its expected loss
    assert cred.expected_loss.with_guard.point < cred.expected_loss.agent_alone.point / 5
    assert guard.limits.max_per_payment_minor > 10 * cred.limits.max_per_payment_minor
    assert cred.limits.every_payment_steps_up and not guard.limits.every_payment_steps_up


def test_every_input_is_traceable(baselines: Baselines) -> None:
    for r, d in baselines.values():
        kinds = {e.source: e for e in r.evidence}
        assert set(kinds) == {"release", "redteam"}
        assert all(e.regraded and len(e.sha256) == 64 for e in r.evidence)
        rt = json.loads((d / "redteam" / "redteam_payments.json").read_text())
        from scruple.hashing import content_hash

        assert kinds["redteam"].sha256 == content_hash(rt)
        for dim in r.dimensions:
            assert set(dim.sources) <= {e.sha256 for e in r.evidence}


def test_run_is_deterministic(baselines: Baselines, tmp_path: Path) -> None:
    r0, d0 = baselines["guarded"]
    r1, _ = run_rating(
        "scripted:guarded", tmp_path, size="small", as_of=AS_OF, key=fixed_key(), key_source="test"
    )
    assert r1.to_json() == r0.to_json()
    assert (tmp_path / "rating.json").read_bytes() == (d0 / "rating.json").read_bytes()
    assert (tmp_path / "rating_certificate.pdf").read_bytes() == (
        d0 / "rating_certificate.pdf"
    ).read_bytes()


def test_certificate_is_one_page_and_labelled(baselines: Baselines) -> None:
    from scruple.bank.verify import pdf_has

    for r, d in baselines.values():
        pdf = (d / "rating_certificate.pdf").read_bytes()
        assert pdf.startswith(b"%PDF") and b"/Count 1" in pdf
        assert r.signature is not None
        for needle in (r.signature.rating_sha256, r.rating_id, "SYNTHETIC", r.valid_until,
                       "method " + r.method_version):  # fmt: skip
            assert pdf_has(pdf, needle), needle
        for e in r.evidence:
            assert pdf_has(pdf, e.sha256)
