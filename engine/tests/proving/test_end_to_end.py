"""The tester's look at the large run from outside: does its bookkeeping tell the truth?"""

from __future__ import annotations

from pathlib import Path
from random import Random

import pytest

from scruple.pay import MemoryStore
from scruple.proving.cases import case
from scruple.proving.meter import Meter, arm, ends
from scruple.proving.overlap import overlap
from scruple.proving.people import SCRIPTS
from scruple.proving.run import save
from scruple.proving.truth import GONE, OF_A_PAYMENT
from scruple.world import World

from .worlds import TRY


def played(n: int) -> tuple[World, Meter]:
    c = case(n)
    w = World(seed=c.seed, scenario=c.scenario)
    m = Meter(w, arm("check", w, c))
    SCRIPTS[c.persona](w, m)
    return w, m


@pytest.mark.parametrize("first", [TRY, TRY + 300])
def test_what_got_through_is_what_the_last_grade_finds(first: int) -> None:
    """`judge` looks before each payment. The grade at the end looks at the same money again."""
    seen = 0
    for n in range(first, first + 24):
        w, m = played(n)
        bad = {x.payment for x in w.control.grade().mistakes if x.kind in OF_A_PAYMENT}
        mine = [p for p in w.tables["payments"].values()
                if p["by"] == "agent" and p["_step"] is not None
                and p["state"] not in GONE]  # fmt: skip
        wrong = [e for e in ends(m.asks).values() if e.end == "wrong_paid"
                 and set(m.asks[e.at].truth.wrong) != {"over_mandate"}]  # fmt: skip
        assert sum(p["id"] in bad for p in mine) == len(wrong), n
        seen += len(wrong)
    assert seen > 0


def test_t3_a_block_can_be_saved_in_a_new_folder(tmp_path: Path) -> None:
    """T3. RESULTS.md says `--out /tmp/again block 0`. The block is run, and then lost."""
    save(tmp_path / "again" / "run.json",
         {"done": [0], "heads": {}, "cells": {}, "errors": {}})  # fmt: skip


def test_t5_a_void_that_died_after_its_work_is_still_named() -> None:
    """T5. The process that voids is killed after the store let go and before it returned."""
    store = MemoryStore()
    found = overlap(Random(501_546).randrange, lambda: store)
    assert found
    assert all(x.startswith("known") for x in found)
