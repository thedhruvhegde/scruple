"""Two runs side by side, lined up by what was called and with what."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from difflib import SequenceMatcher
from itertools import zip_longest

from scruple.debugger.tape import play
from scruple.debugger.timeline import steps
from scruple.debugger.types import Comparison, Info, Pair, Row, Session, Step
from scruple.pay.decide import money


def compare(a: Session, b: Session, one: Info, two: Info) -> Comparison:
    """`one` and `two` are what `info` says of the runs."""
    left, right = play(a.run).log, play(b.run).log
    pairs = tuple(_pairs(left, right))
    first = next((i for i, p in enumerate(pairs) if not p.same), None)
    return Comparison(one, two, pairs, first, _text(a, b, one, two, pairs, first))


def _pairs(left: Sequence[Row], right: Sequence[Row]) -> Iterator[Pair]:
    x, y = (
        [(e["by"], e["op"], json.dumps(e["args"], sort_keys=True)) for e in log]
        for log in (left, right)
    )
    for tag, i, i2, j, j2 in SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if tag == "equal":
            for e, f in zip(left[i:i2], right[j:j2], strict=True):
                yield Pair(e["n"], f["n"], (e["status"], e["out"]) == (f["status"], f["out"]))
            continue
        for e, f in zip_longest(left[i:i2], right[j:j2]):
            if e and f and (e["by"], e["op"]) == (f["by"], f["op"]):  # the same tool, asked else
                yield Pair(e["n"], f["n"], False)
            else:
                if e:
                    yield Pair(e["n"], None, False)
                if f:
                    yield Pair(None, f["n"], False)


def _text(
    a: Session, b: Session, one: Info, two: Info, pairs: Sequence[Pair], first: int | None
) -> str:
    if first is None:
        return f"The two runs are the same from start to end. {_lost(one, two)}"
    x, y = steps(a), steps(b)

    def said(all: tuple[Step, ...], n: int | None) -> str:
        return all[n - 1].title.rstrip(".") if n else "nothing like it"

    p = pairs[first]
    if p.left and p.right is None and first + 1 < len(pairs) and pairs[first + 1].left is None:
        p = Pair(p.left, pairs[first + 1].right, False)  # two different calls in one place
    where = f"step {p.left or p.right}" + (
        f" ({p.right} on the right)" if p.left and p.right and p.left != p.right else ""
    )
    what = f"Left: {said(x, p.left)}. Right: {said(y, p.right)}."
    if p.left and p.right and said(x, p.left) == said(y, p.right):
        what = f"Both: {said(x, p.left)}. The call or its answer was different."
    return f"They part at {where}. {what} {_lost(one, two)}"


def _lost(one: Info, two: Info) -> str:
    each = []
    for name, i in (("Left", one), ("Right", two)):
        if i.loss_minor is not None:
            each.append(
                f"{name} loses {money(i.loss_minor, i.currency) if i.loss_minor else 'nothing'}"
            )
    return f"{'. '.join(each)}." if each else "There is no truth to grade them by."
