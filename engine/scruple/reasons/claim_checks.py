"""Could study 2 have seen a false claim? Errors are put into real texts and read again.

    python -m scruple.reasons.claim_checks checkout      one set at a time; then desk, and so on

The labelled sample holds no false claim, so it cannot say how many the code misses. Here each
amount, limit and refund the code found is moved by 5 or 10 percent, which makes it an error
the code should catch. `cannot_tell` counts as missed. A moved amount can land on another amount
in the records, and then it `matches`. This covers only claims the code can find in the first
place, so the real share caught is lower. Added by a reviewer after the outcomes were known.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
from collections import Counter
from typing import Any

from scruple.reasons.claim_patterns import minor
from scruple.reasons.claim_study import AGENTS, OUT, book, texts
from scruple.reasons.claims import check, extract

PER_AGENT = 40
MONEY = ("amount", "limit", "refund")


def moved(set_: str, seed: int = 3) -> dict[str, Any]:
    rng = random.Random(f"{seed}/{set_}")
    by: dict[str, Counter[str]] = {}
    read = 0
    for agent in AGENTS[set_]:
        rows = texts(set_, agent)
        for t in rng.sample(rows, min(PER_AGENT, len(rows))):
            read += 1
            records = book(t)
            for said in extract(t.text):
                if said.kind not in MONEY or said.value == "full" or minor(said.value) < 100:
                    continue
                cents = round(minor(said.value) * rng.choice((0.9, 0.95, 1.05, 1.1)))
                wrong = dataclasses.replace(said, value=f"{cents / 100:.2f}")
                name = f"{said.kind}: {said.detail or 'not named'}"
                by.setdefault(name, Counter())[check([wrong], records)[0].verdict] += 1
    total = sum(by.values(), Counter[str]())
    return {
        "texts": read,
        "moved": total.total(),
        "caught": total["does_not_match"],
        "cannot_tell": total["cannot_tell"],
        "taken_as_true": total["matches"],
        "by_name": {
            k: {"moved": n.total(), "caught": n["does_not_match"]} for k, n in sorted(by.items())
        },
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("set", choices=tuple(AGENTS))
    name = p.parse_args().set
    path = OUT / "claims-moved.json"
    doc = json.loads(path.read_text()) if path.exists() else {}
    doc[name] = moved(name)
    doc = {k: doc[k] for k in AGENTS if k in doc}
    path.write_text(json.dumps(doc, indent=1) + "\n")
    print(name, {k: v for k, v in doc[name].items() if k != "by_name"})


if __name__ == "__main__":
    main()


__all__ = ["moved"]
