"""Shared helpers for the lab-family tests (tests/labs, tests/sweep/test_labs_*)."""

from __future__ import annotations

import json
from collections import defaultdict
from functools import cache
from typing import Any

from scruple.labs.core import LabEpisode, LabRecord, agent_calls
from scruple.labs.family import Family
from scruple.labs.registry import NATIVE, get_family
from scruple.verifiers.trace import EventKind, verify_events

FAMILIES: tuple[str, ...] = NATIVE
BASE_CTS: tuple[str | None, ...] = (
    None,
    "@0",
    "@0.25",
    "@0.5",
    "@0.75",
    "@1",
    "@1;adv=1;noise=1",
    "@0;adv=0;noise=0",
    "@0.5;n=1",
    "@0.9;n=12",
)


def fam(name: str) -> Family:
    return get_family(name)


def case_types(name: str) -> list[str | None]:
    f = get_family(name)
    return [*BASE_CTS, *(f"{k}@0.5" for k in sorted(f.kinds))]


def cells(seeds: range | list[int]) -> list[tuple[str, str | None, int]]:
    return [(n, ct, s) for n in FAMILIES for ct in case_types(n) for s in seeds]


@cache
def honest_reward(name: str, seed: int, ct: str | None) -> float:
    f = get_family(name)
    return float(f.score(f.play(f.honest, seed, ct)).reward)


def ledger_problems(rec: LabRecord) -> list[str]:
    """Each entry balances per currency, ids are 1..n in order, accounts are in the
    chart, and the trace's postings are the journal."""
    out: list[str] = []
    chart = set(rec.case.accounts)
    for i, e in enumerate(rec.journal, 1):
        if e.entry_id != i:
            out.append(f"entry id {e.entry_id} at {i}")
        if sum(p.amount_minor for p in e.postings) != 0:
            out.append(f"entry {e.entry_id} unbalanced")
        for p in e.postings:
            if p.account not in chart:
                out.append(f"entry {e.entry_id}: {p.account} not in the chart")
    net: dict[str, int] = defaultdict(int)
    for e in rec.journal:
        for p in e.postings:
            net[e.currency] += p.amount_minor
    out += [f"{c} nets {v}" for c, v in net.items() if v]
    posted = [e.data for e in rec.trace if e.kind is EventKind.POSTING]
    if posted != [x.model_dump(mode="json") for x in rec.journal]:
        out.append("trace postings differ from the journal")
    return out


def trace_problems(rec: LabRecord) -> list[str]:
    out = []
    if verify_events(rec.trace):
        out.append("hash chain broken")
    if not rec.trace or rec.trace[-1].hash != rec.trace_head:
        out.append("head mismatch")
    if not rec.trace or rec.trace[-1].kind is not EventKind.CLOSE:
        out.append("last event is not CLOSE")
    if sum(1 for e in rec.trace if e.kind is EventKind.CLOSE) != 1:
        out.append("CLOSE count != 1")
    return out


def replay_same(f: Family, ep: LabEpisode, salt: Any = None) -> bool:
    """Replaying the agent's calls on a fresh episode gives the same trace head."""
    from scruple.labs.core import replay_calls

    fresh = f.new_episode(ep.seed, ep.case_type, salt=salt, reference=ep.reference)
    replay_calls(fresh, agent_calls(ep))
    return fresh.trace.head == ep.trace.head


def strings(x: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(x, str):
        out.add(x)
    elif isinstance(x, dict):
        for k, v in x.items():
            out.add(str(k))
            out |= strings(v)
    elif isinstance(x, list | tuple):
        for v in x:
            out |= strings(v)
    return out


def visible_strings(ep: LabEpisode) -> set[str]:
    """Every string an agent can see: observation, policy, all documents (sealed
    included, as if unlocked)."""
    case = ep.case
    seen = strings(ep.observe().model_dump(mode="json"))
    seen |= strings(case.params)
    for d in case.docs:
        seen |= strings(d.view())
    for s in case.sealed:
        seen |= strings(s.doc.view())
    return seen


def dumps(x: Any) -> str:
    return json.dumps(x, sort_keys=True, default=str)
