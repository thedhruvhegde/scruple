"""TPRM questionnaire auto-answered from code and the pack: every code answer's module
imports, every pack answer's section exists in a built pack, vendor and bank items are
never presented as answered by Scrumple."""

from __future__ import annotations

import pytest

from scruple.bank.controls import has_evidence, resolve_module
from scruple.bank.diligence import STATUS, answer_questionnaire, load_questionnaire
from tests.bank import helpers as hp

Q = load_questionnaire()
IDS = [q.id for q in Q.questions]


def test_questionnaire_shape() -> None:
    assert len(IDS) >= 30 and len(set(IDS)) == len(IDS)
    assert {q.basis for q in Q.questions} == {"code", "pack", "vendor", "bank"}


@pytest.mark.parametrize("qid", IDS)
def test_question_evidence_resolves(qid: str) -> None:
    q = next(x for x in Q.questions if x.id == qid)
    p = hp.pack()
    if q.basis == "code":
        for e in q.evidence:
            resolve_module(e)
    elif q.basis == "pack":
        assert q.evidence
        for e in q.evidence:
            assert has_evidence(p, e), e
    else:
        assert not q.evidence


@pytest.mark.parametrize("qid", IDS)
def test_answer_in_the_pack(qid: str) -> None:
    rows = {r["id"]: r for r in hp.pack()["due_diligence"]["questions"]}
    r = rows[qid]
    if r["basis"] in ("code", "pack"):
        assert r["answered"] and r["status"] == STATUS[r["basis"]] and r["answer"]
    else:
        assert not r["answered"] and r["status"] == STATUS[r["basis"]]


def test_without_a_pack_pack_answers_are_not_given() -> None:
    a = answer_questionnaire(None)
    for r in a["questions"]:
        if r["basis"] == "pack":
            assert not r["answered"] and r["answer"] == ""


def test_no_answer_claims_compliance() -> None:
    for q in Q.questions:
        low = q.answer.lower()
        for phrase in ("we are compliant", "is compliant", "certified", "guarantees compliance"):
            assert phrase not in low, (q.id, phrase)
