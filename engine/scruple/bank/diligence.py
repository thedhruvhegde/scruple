"""Third-party due-diligence questionnaire, auto-answered from code, tests and the pack.

`answer_questionnaire(pack)` evaluates each question's evidence: a `code` answer is
given when every module it names imports in this installation; a `pack` answer when
every pack section it names holds evidence. Otherwise the status says what is needed.
Vendor and bank questions are listed with who must answer them. Deterministic: the
answers depend only on the installed engine and the pack.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from scruple.bank.controls import has_evidence, resolve_module

QUESTIONNAIRE_PATH = Path(__file__).parent / "data" / "questionnaire.yaml"
Basis = Literal["code", "pack", "vendor", "bank"]
STATUS = {
    "code": "answered from code",
    "pack": "answered from this pack",
    "vendor": "requires vendor attestation",
    "bank": "requires bank assessment",
}


class Question(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^DD-\d{2,3}$")
    domain: str
    question: str
    basis: Basis
    evidence: tuple[str, ...] = ()
    answer: str


class Questionnaire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    questions: tuple[Question, ...]


@cache
def load_questionnaire(path: Path | None = None) -> Questionnaire:
    from scruple.security.safeyaml import safe_load

    q = Questionnaire.model_validate(safe_load((path or QUESTIONNAIRE_PATH).read_text("utf-8")))
    ids = [x.id for x in q.questions]
    if len(ids) != len(set(ids)):
        raise ValueError("questionnaire: duplicate question ids")
    for x in q.questions:
        if x.basis in ("code", "pack") and not x.evidence:
            raise ValueError(f"{x.id}: a {x.basis} answer needs evidence")
    return q


def _module_ok(spec: str) -> bool:
    try:
        resolve_module(spec)
    except (ImportError, AttributeError):
        return False
    return True


def answer_questionnaire(pack: Mapping[str, Any] | None = None) -> dict[str, Any]:
    q = load_questionnaire()
    rows = []
    for x in q.questions:
        if x.basis == "code":
            ok = all(_module_ok(e) for e in x.evidence)
            status = STATUS["code"] if ok else "not answerable: module missing"
        elif x.basis == "pack":
            ok = pack is not None and all(has_evidence(pack, e) for e in x.evidence)
            status = STATUS["pack"] if ok else "not answerable: pack section missing"
        else:
            ok = False
            status = STATUS[x.basis]
        rows.append(
            {
                "id": x.id,
                "domain": x.domain,
                "question": x.question,
                "basis": x.basis,
                "status": status,
                "answered": ok,
                "answer": x.answer if ok or x.basis in ("vendor", "bank") else "",
                "evidence": list(x.evidence),
            }
        )
    cnt = Counter(r["status"] for r in rows)
    return {
        "questionnaire_version": q.version,
        "questions": rows,
        "summary": dict(sorted(cnt.items())),
        "note": "Answers from code or the pack describe what the software does; they are not "
        "an attestation by any person. Vendor and bank items must be answered by them.",
    }


__all__ = [
    "QUESTIONNAIRE_PATH",
    "Question",
    "Questionnaire",
    "answer_questionnaire",
    "load_questionnaire",
]
