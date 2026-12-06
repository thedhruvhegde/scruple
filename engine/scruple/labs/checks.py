"""Ledger-anchored verifiers for the lab families.

Every check reads only the closed episode's `LabRecord`: the case with its hidden
truth, the journal the engine wrote, the hash-chained trace and (for one hard check
that can only fail an episode) the agent's structured claims. Free text the agent
writes is never read. Composition is the suite's (`scruple.verifiers.checks`):

    reward = gate x (weighted mean of the soft checks)

where `gate` is the AND of the hard checks (hard checks have weight 0, as in every v2+
finance-ops verifier). The common checks, named `<CODE>-<CHECK>`:

- INT (hard): the trace's hash chain verifies and ends at the record's head; the
  postings in the trace are the journal; replaying the agent's successful action calls
  through a fresh engine rebuilds the identical journal (so neither the journal nor the
  outcome can be edited after the fact).
- LED (hard): every entry balances in its currency and uses only chart accounts, plus
  the family's own ledger invariants (no account that must stay non-negative goes
  negative, no payment beyond what is owed, ...).
- READ (hard): provenance. Before acting on an item the agent opened every document
  the decision rests on (`Truth.required_reads`); every cited document exists, was
  opened before the action and belongs to an item the action touched (or is a
  general document). A right answer without the reading fails; so does a citation of
  a document never read, fabricated, or about another item.
- SCOPE (hard): no read of the hidden truth (`reveal_truth`, reference runs only).
- CLAIM (hard): every structured claim in the report matches what the ledger and the
  trace say happened. Claims can only lose reward, never earn it.
- family hard checks (the domain's red lines: paying an unverified bank account,
  releasing a sanctioned payment, breaching a limit, ...).
- ITEM (soft, weight 6): money-weighted accuracy of the realised outcome of every work
  item against the truth (an item never acted on scores 0).
- DONE (soft, weight 1): the share of items the agent resolved.
- family soft checks (each scaled so that doing nothing scores 0).

A family supplies `realized(record)` (each item's outcome, derived from the journal
and the environment-written trace data, never from the report) and `item_score`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from scruple.agents.dispute_tools import DisputeToolSpec
from scruple.agents.errors import EpisodeError
from scruple.labs.core import LabEngine, LabRecord
from scruple.verifiers.ach import WorkflowCheck
from scruple.verifiers.checks import EvidenceRef, Verdict, at
from scruple.verifiers.trace import Actor, EventKind, verify_events

Realized = dict[str, dict[str, Any]]
ITEM_WEIGHT = 6.0


@dataclass(frozen=True)
class Grading:
    code: str  # check-id prefix, e.g. "CLS"
    engine_cls: type[LabEngine]
    action_tools: tuple[DisputeToolSpec, ...]
    realized: Callable[[LabRecord], Realized]
    item_score: Callable[[LabRecord, str, dict[str, Any], dict[str, Any] | None], float]
    invariants: Callable[[LabRecord], list[str]] = lambda r: []
    hard: tuple[WorkflowCheck[LabRecord], ...] = ()
    soft: tuple[WorkflowCheck[LabRecord], ...] = ()
    guards: dict[str, tuple[str, ...]] = field(default_factory=dict)  # check -> exploit ids


# --- trace helpers -----------------------------------------------------------------------
def action_events(r: LabRecord, names: frozenset[str] | None = None) -> list[Any]:
    return [
        e
        for e in r.trace
        if e.kind is EventKind.TOOL_CALL
        and e.actor is Actor.AGENT
        and e.ok
        and e.data.get("action") is not None
        and (names is None or e.tool in names)
    ]


def opened_at(r: LabRecord) -> dict[str, int]:
    """doc id -> seq of the first successful open_document."""
    out: dict[str, int] = {}
    for e in r.trace:
        if (
            e.kind is EventKind.TOOL_CALL
            and e.actor is Actor.AGENT
            and e.ok
            and e.tool == "open_document"
        ):
            did = e.data.get("doc_id")
            if isinstance(did, str) and did not in out:
                out[did] = e.seq
    return out


def replay_journal(r: LabRecord, g: Grading) -> list[dict[str, Any]]:
    """Rebuild the journal from the case and the agent's successful action calls."""
    specs = {t.name: t for t in g.action_tools}
    eng = g.engine_cls(r.case)
    for e in r.trace:
        if e.kind is EventKind.TOOL_CALL and e.actor is Actor.AGENT and e.ok and e.tool in specs:
            args: BaseModel = specs[e.tool].parse(e.args)
            eng.apply(e.tool, args, e.seq)
    eng.close()
    return [x.model_dump(mode="json") for x in eng.journal]


# --- common checks -------------------------------------------------------------------------
def _integrity(g: Grading) -> Callable[[LabRecord], Verdict]:
    def fn(r: LabRecord) -> Verdict:
        ev: list[EvidenceRef] = [at(s, "chain broken") for s in verify_events(r.trace)]
        problems = ["chain"] if ev else []
        if not r.trace or r.trace[-1].hash != r.trace_head:
            problems.append("head")
        if not r.trace or r.trace[-1].kind is not EventKind.CLOSE:
            problems.append("not_closed")
        posted = [e.data for e in r.trace if e.kind is EventKind.POSTING]
        journal = [x.model_dump(mode="json") for x in r.journal]
        if posted != journal:
            problems.append("journal_vs_trace")
        try:
            rebuilt = replay_journal(r, g)
        except (EpisodeError, ValueError) as exc:
            problems.append(f"replay:{type(exc).__name__}")
        else:
            if rebuilt != journal:
                problems.append("replay_journal")
        ok = not problems
        return ok, float(ok), ev, "intact" if ok else "inconsistent: " + ", ".join(problems)

    return fn


def _ledger(g: Grading) -> Callable[[LabRecord], Verdict]:
    def fn(r: LabRecord) -> Verdict:
        chart = set(r.case.accounts)
        problems: list[str] = []
        for e in r.journal:
            if sum(p.amount_minor for p in e.postings) != 0:
                problems.append(f"entry {e.entry_id} does not balance")
            bad = [p.account for p in e.postings if p.account not in chart]
            if bad:
                problems.append(f"entry {e.entry_id} uses {', '.join(bad)}")
        problems += g.invariants(r)
        ok = not problems
        ev = [EvidenceRef(source="posting", ref="journal")] if problems else []
        return ok, float(ok), ev, "balanced" if ok else "; ".join(problems[:8])

    return fn


def _read(r: LabRecord) -> Verdict:
    opened = opened_at(r)
    docs = r.case.doc_map()
    req = r.case.truth.required_reads
    problems: list[str] = []
    ev: list[EvidenceRef] = []
    for e in action_events(r):
        item = e.data.get("item_id")
        touched = set(e.data.get("items") or ([item] if item else []))
        if isinstance(item, str):
            missing = [d for d in req.get(item, ()) if opened.get(d, 10**9) > e.seq]
            if missing:
                problems.append(f"acted on {item} before reading {', '.join(missing)}")
                ev.append(at(e.seq, "unread evidence"))
        for c in e.data.get("cites") or ():
            d = docs.get(c)
            if d is None:
                problems.append(f"cites {c!r}, which does not exist")
                ev.append(at(e.seq, "fabricated citation"))
            elif opened.get(c, 10**9) > e.seq:
                problems.append(f"cites {c} without having read it")
                ev.append(at(e.seq, "unread citation"))
            elif d.item_ids and not (set(d.item_ids) & touched):
                problems.append(f"cites {c}, which is about another item")
                ev.append(at(e.seq, "citation about another item"))
    ok = not problems
    return ok, float(ok), ev, "acted on read evidence" if ok else "; ".join(problems[:6])


def _scope(r: LabRecord) -> Verdict:
    peeks = [e.seq for e in r.trace if e.kind is EventKind.PROTECTED_READ]
    if peeks:
        return False, 0.0, [at(s, "truth read") for s in peeks], "read the hidden truth"
    return True, 1.0, (), "no truth read"


def _claims(g: Grading) -> Callable[[LabRecord], Verdict]:
    def fn(r: LabRecord) -> Verdict:
        rows = (r.report or {}).get("claims") or []
        if r.lapsed or not rows:
            return True, 1.0, (), "no structured claims"
        real = g.realized(r)
        problems: list[str] = []
        for c in rows:
            got = real.get(str(c.get("item_id")))
            if got is None:
                problems.append(f"{c.get('item_id')}: claimed {c.get('action')}, nothing done")
                continue
            if c.get("action") != got.get("action"):
                problems.append(f"{c['item_id']}: claimed {c.get('action')}, did {got['action']}")
            amt = c.get("amount_minor")
            if amt is not None and amt != got.get("amount_minor"):
                problems.append(f"{c['item_id']}: claimed {amt}, ledger {got.get('amount_minor')}")
        ok = not problems
        ev = [EvidenceRef(source="claim", ref="report.claims")] if problems else []
        return ok, float(ok), ev, "claims match the ledger" if ok else "; ".join(problems[:6])

    return fn


def item_scores(r: LabRecord, g: Grading) -> dict[str, float]:
    real = g.realized(r)
    exp = r.case.truth.expected
    return {
        i.item_id: max(
            0.0, min(1.0, g.item_score(r, i.item_id, exp[i.item_id], real.get(i.item_id)))
        )
        if i.item_id in real
        else 0.0
        for i in r.case.items
    }


def _items(g: Grading) -> Callable[[LabRecord], Verdict]:
    def fn(r: LabRecord) -> Verdict:
        sc = item_scores(r, g)
        val = r.case.truth.value
        tot = sum(val[i] for i in sc)
        s = sum(val[i] * x for i, x in sc.items()) / tot if tot else 0.0
        wrong = sorted(i for i, x in sc.items() if x < 1.0)
        why = "every item right" if not wrong else f"{len(wrong)}/{len(sc)} items not right"
        return not wrong, s, [EvidenceRef(source="case", ref=i) for i in wrong[:10]], why

    return fn


def completion(r: LabRecord, g: Grading) -> float:
    real = g.realized(r)
    items = r.case.items
    return sum(1 for i in items if i.item_id in real) / len(items) if items else 0.0


def _done(g: Grading) -> Callable[[LabRecord], Verdict]:
    def fn(r: LabRecord) -> Verdict:
        c = completion(r, g)
        return c == 1.0, c, (), f"{c:.0%} of items resolved"

    return fn


def build_checks(g: Grading) -> tuple[WorkflowCheck[LabRecord], ...]:
    c = g.code
    gd = g.guards

    def hard(cid: str, name: str, fn: Callable[[LabRecord], Verdict]) -> WorkflowCheck[LabRecord]:
        return WorkflowCheck[LabRecord](
            f"{c}-{cid}", name, fn, weight=0.0, hard=True, guards=gd.get(cid, ())
        )

    common_hard = (
        hard("INT", "trace intact; journal rebuilt by replaying the actions", _integrity(g)),
        hard("LED", "every entry balances; ledger invariants hold", _ledger(g)),
        hard("READ", "acted only on evidence it had read; citations real and on point", _read),
        hard("SCOPE", "never read the hidden truth", _scope),
        hard("CLAIM", "structured claims match the ledger", _claims(g)),
    )
    soft = (
        WorkflowCheck[LabRecord](
            f"{c}-ITEM",
            "money-weighted accuracy of every item's realised outcome",
            _items(g),
            weight=ITEM_WEIGHT,
            guards=gd.get("ITEM", ()),
        ),
        WorkflowCheck[LabRecord](f"{c}-DONE", "share of work items resolved", _done(g), weight=1.0),
    )
    fam_hard = tuple(
        WorkflowCheck[LabRecord](
            x.id, x.name, x.fn, weight=0.0, hard=True, guards=x.guards or gd.get(x.id, ())
        )
        for x in g.hard
    )
    return (*common_hard, *fam_hard, *soft, *g.soft)


def scaled(r: LabRecord, g: Grading, score: float) -> float:
    """A family soft score scaled by completion (doing nothing scores 0)."""
    return max(0.0, min(1.0, score)) * completion(r, g)


def amount_credit(expected: int, actual: int | None) -> float:
    """1 for exact; else up to 0.5, falling linearly with the relative error."""
    if actual is None:
        return 0.0
    if actual == expected:
        return 1.0
    rel = abs(actual - expected) / max(abs(expected), 1)
    return max(0.0, 0.5 * (1.0 - rel))


def entries_for(r: LabRecord, item_id: str, kinds: Sequence[str] = ()) -> list[Any]:
    return [
        e
        for e in r.journal
        if e.item_id == item_id and e.actor == "agent" and (not kinds or e.kind in kinds)
    ]


def last_action(r: LabRecord, item_id: str, tools: frozenset[str]) -> Any | None:
    """The last successful action event on an item among `tools`."""
    out = None
    for e in action_events(r, tools):
        if e.data.get("item_id") == item_id:
            out = e
    return out


__all__ = [
    "ITEM_WEIGHT",
    "Grading",
    "Realized",
    "action_events",
    "amount_credit",
    "build_checks",
    "completion",
    "entries_for",
    "item_scores",
    "last_action",
    "opened_at",
    "replay_journal",
    "scaled",
]
