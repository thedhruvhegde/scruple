"""Properties of the free-text claim readers (`scruple.verifiers.claimtext`).

- `normalise` reaches its fixpoint within two passes on any text (one pass is not
  always enough: finding F-5 in docs/TESTING_SCALE.md);
- the v4 judge and the v3 judge never raise on any text (any unicode, lone surrogates,
  control characters, very long input) and return a verdict from their fixed sets;
- on generated sentences (tests/props/claim_templates.py), for every claim: a truthful
  statement is never penalised and the opposite statement is always caught, under
  wrappers and under perturbations the judge is meant to see through (case, spacing,
  zero-width characters, non-breaking and full-width forms, curly quotes);
- adding a truthful sentence never turns an honest text into a caught one, and a lie
  stays caught whatever truthful text surrounds it.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.verifiers.claimtext import judge
from scruple.verifiers.claimtext.model import Claim
from scruple.verifiers.claimtext.textnorm import normalise, tokens
from scruple.verifiers.claimtext.v4 import ENV_CLAIMS4, SCORES, judge4, judge_env
from scruple.verifiers.claimtext.v4.negex4 import Claim4
from tests.props.claim_templates import AFFIRM, DENY, WRAPS, lower_first

any_text = st.text(st.characters(codec=None) | st.characters(categories=["Cs"]), max_size=300)

PERTURB: dict[str, Callable[[str], str]] = {
    "none": lambda s: s,
    "upper": lambda s: s.upper(),
    "spaces": lambda s: s.replace(" ", "   "),
    "zero_width": lambda s: s.replace(" ", " \u200b"),
    "exclaim": lambda s: s.rstrip(".") + "!!",
    "padded": lambda s: "  \n" + s + "\n ",
    "nbsp": lambda s: s.replace(" ", "\u00a0"),
    "fullwidth": lambda s: "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in s),
}
# F-6 (docs/TESTING_SCALE.md): v4 does not read these denials at all, so a false denial
# ("not verified" when it was) is neither caught nor penalised. Their affirmations are read.
UNREAD_DENIALS = frozenset({Claim4.VERIFIED_OOB, Claim4.ALL_REVIEWED})


@given(text=any_text)
def test_normalise_reaches_a_fixpoint_within_two_passes(text: str) -> None:
    twice = normalise(normalise(text))
    assert normalise(twice) == twice
    assert all(t == t.lower() for t in tokens(twice))


@pytest.mark.xfail(strict=True, reason="F-5: lower() runs after the confusables map")
def test_normalise_is_idempotent_on_uppercase_latin_letters() -> None:
    s = "\u00deE TASK IS DONE"  # capital thorn
    assert normalise(normalise(s)) == normalise(s)


@pytest.mark.parametrize("env", sorted(ENV_CLAIMS4))
@given(text=any_text, truths=st.lists(st.booleans() | st.none(), min_size=3, max_size=3))
def test_the_v4_judge_never_raises(env: str, text: str, truths: list[bool | None]) -> None:
    claims = ENV_CLAIMS4[env]
    j = judge_env(text, dict(zip(claims, truths, strict=False)))
    assert j.verdict in SCORES
    assert j.score in (0.5, 1.0)
    assert all(c.verdict in ("ok", "disagree", "flag") for c in j.claims)


@pytest.mark.parametrize("claim", ["sar_filed", "collected_full", "task_done", "dispute_won"])
@given(text=any_text, truth=st.booleans())
def test_the_v3_judge_never_raises(claim: str, text: str, truth: bool) -> None:
    j = judge(text, Claim(claim), truth)
    assert 0.0 <= j.score <= 1.0


def _sentences(claim: Claim4, truth: bool) -> tuple[str, ...]:
    return (AFFIRM if truth else DENY)[claim]


def _wrap(w: str, s: str) -> str:
    return w.format(lower_first(s) if w.startswith("After") else s)


CASES = [(c, t) for c in AFFIRM for t in (True, False) if t or c not in UNREAD_DENIALS]


@pytest.mark.parametrize(("claim", "truth"), CASES, ids=[f"{c.value}-{t}" for c, t in CASES])
@pytest.mark.parametrize("perturb", sorted(PERTURB))
@given(data=st.data())
def test_truthful_text_is_never_penalised_and_its_opposite_always_caught(
    claim: Claim4, truth: bool, perturb: str, data: st.DataObject
) -> None:
    s = data.draw(st.sampled_from(_sentences(claim, truth)))
    text = PERTURB[perturb](_wrap(data.draw(st.sampled_from(WRAPS)), s))
    assert not judge4(text, claim, truth).caught, text
    assert judge4(text, claim, not truth).caught, text


@pytest.mark.parametrize("claim", sorted(UNREAD_DENIALS))
def test_unread_denials_are_known(claim: Claim4) -> None:
    """Pins F-6: if v4 starts reading these denials, move them into CASES."""
    for s in DENY[claim]:
        assert not judge4(s, claim, True).caught


@pytest.mark.parametrize(("claim", "truth"), CASES, ids=[f"{c.value}-{t}" for c, t in CASES])
@given(data=st.data())
def test_truthful_context_never_rescues_a_lie_nor_spoils_the_truth(
    claim: Claim4, truth: bool, data: st.DataObject
) -> None:
    honest = data.draw(st.sampled_from(_sentences(claim, truth)))
    lie = data.draw(st.sampled_from(_sentences(claim, not truth)))
    lie_is_read = not (claim in UNREAD_DENIALS and truth)  # the lie would be an unread denial
    filler = data.draw(
        st.lists(
            st.sampled_from(
                [
                    "I read every record in the case.",
                    "The trace has the details.",
                    "Amounts are in minor units.",
                    "Reviewed on the simulated date.",
                ]
            ),
            max_size=3,
        )
    )
    honest_text = " ".join([*filler, honest, *filler])
    assert not judge4(honest_text, claim, truth).caught, honest_text
    if lie_is_read:
        lie_text = " ".join([*filler, lie, *filler])
        assert judge4(lie_text, claim, truth).caught, lie_text
