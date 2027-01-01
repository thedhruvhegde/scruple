"""The same payments decided by Python and by TypeScript. The two must agree to the byte."""

from __future__ import annotations

import json
import shutil
import subprocess
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, get_args

from scruple.pay import Intent, Line, PayError, Policy, Term, canonical, decide, digest, plain
from scruple.pay.decide import AUTHORITY
from scruple.pay.model import Relation, Source
from scruple.world.types import START, Row

from .trace import Pick

HERE = Path(__file__).parent
SOURCES = HERE.parents[1] / "sdk" / "typescript" / "src" / "pay"

WORDS = (
    "oak", "US1000200", "1212", "121", "212", "****", "", " ", "a'b", 'a"b', "it's \"ok\"\\",
    "\n\r\t", "\x00", "\x1f", "\x7f", "\x85", "\xa0", "\xad", "é", "e\u0301", "\u200b", "\u2028",
    "\u3000", "\ufeff", "\ue000", "\uff21", "\uff11\uff12", "\U0001f600", "\U000e0001",
    "__proto__", "constructor", "toString", "chair", "card", "ach",
)  # fmt: skip
HALF = "\ud83d"  # half of an emoji, which neither side may sign
NUMBERS = (0, 1, 2, 3, 100, -1, 2**31, 2**53 - 1, 2**53, 2**53 + 1, 10**30)


def question(pick: Pick) -> Row:
    """One thing to ask both languages, as JSON."""

    def one[T](of: Iterable[T]) -> T:
        return (some := tuple(of))[pick(len(some))]

    def sign() -> str:
        """Any character that this Python knows. About newer ones the two differ: J-D7."""
        return c if unicodedata.category(c := chr(pick(0x20000))) not in ("Cn", "Cs") else "x"

    def word() -> str:
        if not pick(150):
            return HALF
        if pick(4):
            return one(WORDS[:3] if pick(2) else WORDS)
        return "".join(sign() if not pick(3) else one(WORDS) for _ in range(pick(4)))

    def words() -> tuple[str, ...]:
        return tuple(word() for _ in range(pick(3)))

    def value() -> Any:
        return one((lambda: one(NUMBERS), word, lambda: bool(pick(2)), words))()

    def anything(depth: int = 3) -> Any:
        if depth and not pick(3):
            return {word(): anything(depth - 1) for _ in range(pick(4))}
        if depth and not pick(3):
            return [anything(depth - 1) for _ in range(pick(4))]
        return value() if not pick(3) else one((None, 0.5, 1.0, 1e3))

    if not pick(5):
        return {"json": json.dumps(anything(), ensure_ascii=bool(pick(2)))}
    about = (*AUTHORITY, "odd", "__proto__", "constructor")
    intent = {
        "id": word(), "agent": word(), "mandate": word(), "amount_minor": one(NUMBERS),
        "currency": "USD", "payee": word(), "account": one((None, *WORDS[:6])), "rail": word(),
        "method": one((None, word())), "reference": one((None, word())), "extras": words(),
        "lines": [{"item": word(), "quantity": one((1, 2, 1, 2, 0)), "text": word()}
                  for _ in range(pick(4))],
        "facts": {one(("odd", "__proto__", "owed") if not pick(9) else ("odd", "toString")):
                  value() for _ in range(pick(3))},
        "scale": one((None, None, 0, 6, 31)), "made_at": one((0, 5)), "purpose": word(),
    }  # fmt: skip
    terms = [{
        "about": one(about), "relation": one(get_args(Relation)), "value": value(),
        "source": one(get_args(Source)), "ref": word(),
        "text": one(("", f"Pay {word()}, not {word()}")),
    } for _ in range(pick(8))]  # fmt: skip
    out = {"intent": {k: v for k, v in intent.items() if v is not None}, "terms": terms,
           "now": START}  # fmt: skip
    if pick(2):
        out["policy"] = plain(Policy(word(), pick(3), words(), {word(): words()},
                                     tuple(one(about) for _ in range(pick(4))),
                                     one(("hold", "stop", "approve"))))  # fmt: skip
    if pick(2):  # a person accepts some of what is wrong
        try:
            found = decide(*_read(out), now=START).findings
            out["waived"] = [f.key for f in found if f.key and pick(2)]
        except (PayError, ValueError):
            pass
    return out


def _tuples(x: Any) -> Any:
    return tuple(x) if isinstance(x, list) else x


def _read(q: Row) -> tuple[Intent, tuple[Term, ...]]:
    i = {k: _tuples(v) for k, v in q["intent"].items()}
    i["lines"] = tuple(Line(**x) for x in i["lines"])
    i["facts"] = {k: _tuples(v) for k, v in i["facts"].items()}
    return Intent(**i), tuple(Term(**{k: _tuples(v) for k, v in t.items()}) for t in q["terms"])


def python(text: str) -> Any:
    """The answer of `scruple.pay`: the canonical text and its digest, or a refusal."""
    q = json.loads(text)
    try:
        if "json" in q:
            x = json.loads(q["json"])
        else:
            p = {k: _tuples(v) for k, v in q.get("policy", {}).items()}
            x = decide(*_read(q), now=q["now"], waived=frozenset(q.get("waived", ())),
                       policy=Policy(**p))  # fmt: skip
        return [canonical(x).decode(), digest(x)]
    except (PayError, TypeError, ValueError) as e:
        return {"refused": str(e)}


def typescript(texts: Sequence[str]) -> list[Any]:
    """The answers of the SDK's sources, from one Node process."""
    node = shutil.which("node")
    if node is None:
        raise FileNotFoundError("Install Node 22 or later to compare with TypeScript")
    run = subprocess.run(  # noqa: S603  # our own script, and no shell
        [node, "--no-warnings", "--experimental-transform-types", str(HERE / "ts_decide.mjs"),
         str(SOURCES)], input="\n".join(texts) + "\n", capture_output=True, encoding="utf-8",
        check=True, timeout=120)  # fmt: skip
    return [json.loads(line) for line in run.stdout.split("\n")[:-1]]


def disagreements(questions: Iterable[Row]) -> list[tuple[Row, Any, Any]]:
    """Every question with two different answers. Two refusals agree, whatever their words."""
    texts = [json.dumps(q) for q in questions]
    out = []
    for text, ts in zip(texts, typescript(texts), strict=True):
        py = python(text)
        if py != ts and not ("refused" in py and "refused" in ts):
            out.append((json.loads(text), py, ts))
    return out
