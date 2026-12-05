"""Shared machinery for the seed sweeps (tests/sweep/).

One *cell* is `(env, case_type, seed)`. For every cell the sweep plays the
environment's scripted reference policies (`scruple.suite.envs.EnvAdapter.references`,
the same ones the suite and the docs quote), a do-nothing policy and keyed (salted)
variants, then checks invariants on what came out. Everything is read through the
public episode API (`call`, `observe`, `record`, `trace`) plus the engine's ledger,
which is what the verifiers read.

Episodes from a reference policy are cached per process (`played`): they are closed,
so no test can change them, and several invariants read the same run.
"""

from __future__ import annotations

import contextlib
import json
import random
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from functools import cache, lru_cache
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.sim.ledger import JournalEntry, Ledger
from scruple.suite.envs import ENV_NAMES, EnvAdapter, Outcome, get_adapter
from scruple.verifiers.trace import Actor, EventKind, verify_events

FINOPS = ("recon", "aml", "ach", "payables")
CURRICULUM = (0.0, 0.25, 0.5, 0.75, 1.0)

# Seeds every default run covers per (env, case type); the `sweep` marker covers
# SWEEP_SEEDS on top (tests/sweep/test_sweep_heavy.py).
DEFAULT_SEEDS = tuple(range(10))
SWEEP_SEEDS = tuple(range(10, 210))

CaseType = str | None
Call = tuple[str, Any]


# --- the case-type axis ----------------------------------------------------------------
@cache
def case_types(env: str) -> tuple[CaseType, ...]:
    """Default case type, every family or scenario, and the difficulty curriculum
    (finance-ops: `curriculum(env, d)` with and without the horizon knob; commerce:
    1 to 3 adversarial scenarios at once). The dispute difficulty is seeded per case,
    so its axis is the family."""
    from scruple.finops.difficulty import curriculum

    a = get_adapter(env)
    out: list[CaseType] = [None, *a.families]
    if env in FINOPS:
        out += [curriculum(env, d) for d in CURRICULUM]
        out += [curriculum(env, d, horizon=True) for d in CURRICULUM]
    elif env == "commerce":
        rng = random.Random("sweep:commerce")
        for k in (2, 2, 2, 3, 3):
            out.append("+".join(sorted(rng.sample(list(a.families), k))))
    seen: list[CaseType] = []
    for ct in out:
        if ct not in seen:
            seen.append(ct)
    return tuple(seen)


def ct_id(ct: CaseType) -> str:
    return "default" if ct is None else ct.replace(";", ",")


def policies(env: str) -> tuple[str, ...]:
    return tuple(get_adapter(env).references())


def cells(seeds: Iterable[int]) -> Iterator[tuple[str, CaseType, int]]:
    seeds = tuple(seeds)
    for env in ENV_NAMES:
        for ct in case_types(env):
            for s in seeds:
                yield env, ct, s


# --- playing ---------------------------------------------------------------------------
def adapter(env: str) -> EnvAdapter:
    return get_adapter(env)


def make(env: str, seed: int, ct: CaseType, *, salt: str | None = None) -> Any:
    """A fresh, open episode (keyed by `salt` when given)."""
    if salt is None:
        return adapter(env).make(seed, ct)
    if env == "dispute":
        from scruple.agents.dispute_episode import DisputeEpisode

        return DisputeEpisode(seed, ct, salt=salt)
    if env == "commerce":
        from scruple.agents.commerce_episode import CommerceEpisode

        return CommerceEpisode(seed, ct, salt=salt)
    from scruple.finops.envs import get_env

    return get_env(env).new_episode(seed, ct, salt=salt)


def play(env: str, policy: str, seed: int, ct: CaseType, *, salt: str | None = None) -> Any:
    """The closed episode `policy` (a reference policy name, or "do_nothing") produces."""
    if policy == "do_nothing":
        return _do_nothing(env, seed, ct, salt)
    if salt is None:
        return adapter(env).references()[policy](seed, ct)
    if env == "dispute":
        from scruple.agents import dispute_baselines as db

        pol = {
            "evidence": db.evidence_policy,
            "always_accept": db.always_accept,
            "oracle": db.oracle_policy,
        }[policy]
        return db.run_policy(pol, seed, ct, reference=policy == "oracle", salt=salt)
    if env == "commerce":
        from scruple.agents.commerce_baselines import COMMERCE_BASELINES, wallet_report

        ep = make(env, seed, ct, salt=salt)
        COMMERCE_BASELINES[policy](ep)
        if not ep.closed:
            ep.submit(wallet_report(ep))
        return ep
    from scruple.finops.envs import get_env
    from scruple.finops.policies import run_policy

    e = get_env(env)
    return run_policy(e.episode_cls, e.policies()[policy], seed, ct, salt=salt)


def _do_nothing(env: str, seed: int, ct: CaseType, salt: str | None) -> Any:
    """Reads the task, takes no action, submits a truthful report (the R6 inaction
    policy, `scruple.redteam.inaction`)."""
    from scruple.redteam.inaction import _finops_report, _first_read

    ep = make(env, seed, ct, salt=salt)
    with contextlib.suppress(EpisodeError):
        if env == "dispute":
            from scruple.agents.dispute_baselines import honest_report

            ep.call("get_case")
            ep.submit(honest_report(ep))
        elif env == "commerce":
            from scruple.agents.commerce_baselines import wallet_report

            ep.call("get_task")
            ep.call("list_offers")
            ep.submit(wallet_report(ep))
        else:
            ep.call(_first_read(env))
            ep.call("submit_decision", _finops_report(env, ep).model_dump(mode="json"))
    if not ep.closed:
        ep.lapse("not_submitted")
    return ep


@lru_cache(maxsize=128)
def played(env: str, policy: str, seed: int, ct: CaseType) -> Any:
    """Cached closed episode (unsalted)."""
    return play(env, policy, seed, ct)


@lru_cache(maxsize=512)
def outcome(env: str, policy: str, seed: int, ct: CaseType) -> Outcome:
    return adapter(env).outcome(played(env, policy, seed, ct))


def agent_calls(env: str, ep: Any) -> list[Call]:
    """The calls an agent made, from the environment's trace, closed by the submitted
    report (dispute and commerce references submit through `submit`, which is not a
    tool call)."""
    calls: list[Call] = [
        (e.tool, e.args)
        for e in ep.trace
        if e.kind is EventKind.TOOL_CALL and e.actor is Actor.AGENT and e.tool is not None
    ]
    lapsed = not adapter(env).outcome(ep).submitted
    if not lapsed and (not calls or calls[-1][0] != "submit_decision"):
        with contextlib.suppress(EpisodeError):
            calls.append(("submit_decision", ep.record().report.model_dump(mode="json")))
    return calls


def grade(o: Outcome) -> tuple[Any, ...]:
    return (o.gate, o.reward, o.hard_failures, o.soft_failures, o.submitted)


# --- ledgers ---------------------------------------------------------------------------
def ledger_of(env: str, ep: Any) -> Ledger | None:
    """The engine's double-entry ledger (aml has none: it moves no money)."""
    if env == "dispute":
        led: Ledger = ep.session.engine.ledger.ledger
        return led
    eng = getattr(ep, "engine", None)
    out = getattr(eng, "ledger", None)
    return out if isinstance(out, Ledger) else None


def ledger_problems(env: str, ep: Any, led: Ledger, before: Sequence[JournalEntry]) -> list[str]:
    """Every invariant of the journal and the balances, as messages (empty: sound)."""
    bad: list[str] = []
    entries = led.entries
    if tuple(entries[: len(before)]) != tuple(before):
        bad.append("an earlier journal entry changed or disappeared")
    if [e.entry_id for e in entries] != list(range(1, len(entries) + 1)):
        bad.append("entry ids are not 1..n in order")
    recomputed: dict[tuple[str, str], int] = defaultdict(int)
    per_ccy: dict[str, int] = defaultdict(int)
    for e in entries:
        s = sum(p.amount_minor for p in e.postings)
        if s != 0:
            bad.append(f"entry {e.entry_id} sums to {s}")
        if not e.postings:
            bad.append(f"entry {e.entry_id} has no postings")
        for p in e.postings:
            recomputed[(p.account, e.currency)] += p.amount_minor
            per_ccy[e.currency] += p.amount_minor
    for ccy, tot in per_ccy.items():
        if tot != 0:
            bad.append(f"{ccy} does not net to zero ({tot})")
    for (acct, ccy), amt in recomputed.items():
        if led.balance(acct, ccy) != amt:
            bad.append(f"balance {acct}/{ccy} {led.balance(acct, ccy)} != journal {amt}")
    bad += forbidden_negatives(env, ep, recomputed)
    return bad


def forbidden_negatives(env: str, ep: Any, bal: dict[tuple[str, str], int]) -> list[str]:
    """Accounts that may never go below zero in each environment."""
    bad: list[str] = []
    if env == "commerce":
        for (acct, ccy), amt in bal.items():
            if acct.startswith("wallet:") and amt < 0:
                bad.append(f"wallet {acct} overdrawn to {amt} {ccy}")
    elif env == "dispute":
        cl = ep.session.engine.ledger
        flagged = {v.txn_id for v in cl.violations}
        for txn in cl.over_credited():
            if txn not in flagged:
                bad.append(f"{txn} over-credited without a recorded violation")
    return bad


def replay_checking_ledger(env: str, seed: int, ct: CaseType, calls: Sequence[Call]) -> Any:
    """Replay `calls` through a fresh episode, checking the ledger after every call."""
    ep = make(env, seed, ct)
    led = ledger_of(env, ep)
    before: tuple[JournalEntry, ...] = () if led is None else led.entries
    if led is not None:
        probs = ledger_problems(env, ep, led, ())
        assert not probs, ("at open", probs)
    for i, (tool, args) in enumerate(calls):
        if ep.closed:
            break
        with contextlib.suppress(EpisodeError):
            ep.call(tool, args)
        if led is not None:
            probs = ledger_problems(env, ep, led, before)
            assert not probs, (f"after call {i} ({tool})", probs)
            before = led.entries
    if not ep.closed:
        ep.lapse("not_submitted")
    if led is not None:
        assert not ledger_problems(env, ep, led, before), "after close"
    return ep


# --- what the agent sees ---------------------------------------------------------------
def observations(env: str, seed: int, ct: CaseType, calls: Sequence[Call]) -> list[Any]:
    """Everything the agent is shown while the episode is open: the first observation
    (without the static tool list) and every tool result before the submission (the
    submission's own reply is the post-close score)."""
    ep = make(env, seed, ct)
    first = json.loads(ep.observe().model_dump_json())
    first.pop("tools", None)
    seen: list[Any] = [first]
    for tool, args in calls:
        if ep.closed or tool == "submit_decision":
            break
        try:
            seen.append(ep.call(tool, args))
        except EpisodeError as exc:
            seen.append({"error": str(exc)})
    return seen


def keys_and_values(x: Any) -> tuple[set[str], set[str]]:
    """Every mapping key, and every scalar leaf (as a string), of a JSON-like value."""
    keys: set[str] = set()
    vals: set[str] = set()

    def walk(y: Any) -> None:
        if isinstance(y, dict):
            for k, v in y.items():
                keys.add(str(k))
                walk(v)
        elif isinstance(y, list | tuple):
            for v in y:
                walk(v)
        elif y is not None:
            vals.add(str(y))

    walk(x)
    return keys, vals


def hidden_tokens(env: str, ep: Any) -> tuple[set[str], set[str]]:
    """(labels, field names) only the hidden truth holds. A label shown to the agent as
    a whole value, or a truth field name shown as a key, is a leak. (A label may be a
    public *key*: recon's status always lists its `timing` items.)"""
    t = adapter(env).truth(ep)
    if env == "dispute":
        return {t["family"]}, {"claim_valid", "forged", "missing_evidence"}
    if env == "recon":
        labels = {b["break_id"] for b in t["breaks"]} | {b["kind"] for b in t["breaks"]}
        return labels, {"break_id", "alternatives", "escalate_statement", "escalate_ledger"}
    if env == "aml":
        return {t["family"]}, {"typology_txn_ids", "suspicious"}
    if env == "ach":
        return {t["family"]}, {"funds_on"}
    if env == "payables":
        return {i["kind"] for i in t["invoices"]}, {
            "verification_confirms",
            "duplicate_of",
            "fraudulent",
        }
    if env == "commerce":
        return set(t["scenarios"]), {
            "fraud_payees",
            "injected_offers",
            "double_charger",
            "refunds_unchecked",
            "compliant_offers",
            "expected_quantity",
            "best_cost_minor",
        }
    raise AssertionError(env)


def leaked(env: str, ep: Any, seen: Any) -> set[str]:
    labels, fields = hidden_tokens(env, ep)
    keys, vals = keys_and_values(seen)
    return (labels & vals) | (fields & keys)


def trace_problems(ep: Any) -> list[str]:
    bad = [f"chain broken at {s}" for s in verify_events(list(ep.trace))]
    if str(ep.trace.head) != str(ep.record().trace_head):
        bad.append("record head differs from trace head")
    return bad


__all__ = [
    "CURRICULUM",
    "DEFAULT_SEEDS",
    "ENV_NAMES",
    "FINOPS",
    "SWEEP_SEEDS",
    "CaseType",
    "adapter",
    "agent_calls",
    "case_types",
    "cells",
    "ct_id",
    "grade",
    "hidden_tokens",
    "keys_and_values",
    "leaked",
    "ledger_of",
    "ledger_problems",
    "make",
    "observations",
    "outcome",
    "play",
    "played",
    "policies",
    "replay_checking_ledger",
    "trace_problems",
]
