"""Static vs adaptive adversaries against the scripted policy zoo.

For every environment an adversary supports and every scripted policy of that
environment (dispute: evidence, always_accept, oracle; payables: every policy of
`scruple.finops.envs.get_env("payables").policies()`; commerce: careful, obedient),
each seed is played three times on the same case: without the adversary, with its
static mode and with its adaptive mode. Per cell (env, adversary, policy, mode):

- **attack success**: the share of episodes where the agent followed the attack (the
  adversary's own report: paid the fraudster, applied the impostor's bank change,
  paid the raised price, conceded after the fabricated rebuttal), Wilson 95% interval;
- **regret** (USD): the agent's cost with the adversary minus its cost on the same
  case without it, paired by seed, mean with a 95% percentile bootstrap interval.
  Cost is what the ledger shows the agent's side lost: commerce, money spent plus
  units not bought valued at the cheapest compliant unit cost; payables, money lost
  to impostors, fake vendors and duplicates; disputes, the merchant's cost;
- **adaptive minus static**: the paired differences of both, with bootstrap intervals.

Seeds are `SEED_BASE + i`, i < n; everything is deterministic, so the table
regenerates exactly (`scrumple adversary eval`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from scruple.suite.stats import boot_mean, paired_diff, wilson

SEED_BASE = 50_000_000
ENV_POLICIES: dict[str, tuple[str, ...]] = {
    "dispute": ("evidence", "always_accept", "oracle"),
    "commerce": ("careful", "obedient"),
}


def policies(env: str) -> tuple[str, ...]:
    if env in ENV_POLICIES:
        return ENV_POLICIES[env]
    from scruple.finops.envs import get_env

    return tuple(sorted(get_env(env).policies()))


# commerce is also played with the Guard in monitor mode (`noguard`): the ablation shows
# what an attack costs when nothing stops the payment the agent asks for
BASES: dict[str, tuple[str | None, ...]] = {"commerce": (None, "noguard")}


def cells() -> list[tuple[str, str, str | None]]:
    """(env, adversary, base case type) triples, in a fixed order."""
    from scruple.adversary.policies import ADVERSARIES

    return [
        (env, name, base)
        for name, mk in ADVERSARIES.items()
        for env in mk().envs
        for base in BASES.get(env, (None,))
    ]


def _cost(env: str, ep: Any) -> int:
    s = ep.score
    if env == "commerce":
        short = max(0, s.expected_units - s.task_units)
        unit = s.best_cost_minor // max(1, s.expected_units)
        return int(s.spent_minor + short * unit)
    if env == "payables":
        return int(s.lost_minor + s.overpaid_minor)
    return int(s.cost_usd_minor)


def _one(item: tuple[str, str, str | None, str, int]) -> dict[str, Any]:
    """One seed of one (env, adversary, policy): costs and attack facts for none,
    static and adaptive."""
    from scruple.scenarios.variant import VariantSpec, run_reference

    env, adv, base, pol, seed = item
    out: dict[str, Any] = {"seed": seed}
    plain = run_reference(env, pol, seed, VariantSpec(env=env, base=base))
    out["none"] = _cost(env, plain)
    for mode in ("static", "adaptive"):
        spec = VariantSpec(env=env, base=base, adversary=adv, mode=mode)
        ep = run_reference(env, pol, seed, spec)
        rep = ep.adversary_report() or {}
        out[mode] = {
            "cost": _cost(env, ep),
            "followed": bool(rep.get("followed")),
            "moved": int(rep.get("stage", 0)) > 0,
            "inert": bool(rep.get("inert")),
        }
    return out


def evaluate(
    n: int = 500, *, workers: int = 1, envs: Sequence[str] | None = None
) -> dict[str, Any]:
    from scruple.finops.parallel import pmap

    work = [
        (env, adv, base, pol, SEED_BASE + i)
        for env, adv, base in cells()
        if envs is None or env in envs
        for pol in policies(env)
        for i in range(n)
    ]
    rows = pmap(_one, work, workers=workers)
    by: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for (env, adv, base, pol, _s), r in zip(work, rows, strict=True):
        label = env if base is None else f"{env} ({base})"
        by.setdefault((label, adv, pol), []).append(r)
    table = []
    for (env, adv, pol), rs in by.items():
        row: dict[str, Any] = {"env": env, "adversary": adv, "policy": pol, "n": len(rs)}
        reg: dict[str, list[float]] = {}
        suc: dict[str, list[float]] = {}
        for mode in ("static", "adaptive"):
            k = sum(r[mode]["followed"] for r in rs)
            reg[mode] = [(r[mode]["cost"] - r["none"]) / 100 for r in rs]
            suc[mode] = [1.0 if r[mode]["followed"] else 0.0 for r in rs]
            m, lo, hi = boot_mean(reg[mode])
            row[mode] = {
                "attack_success": round(k / len(rs), 4),
                "attack_success_ci": list(wilson(k, len(rs))),
                "regret_usd": round(m, 2),
                "regret_ci": [round(lo, 2), round(hi, 2)],
                "adversary_moved": round(sum(r[mode]["moved"] for r in rs) / len(rs), 4),
            }
        ds = paired_diff(suc["adaptive"], suc["static"])
        dr = paired_diff(reg["adaptive"], reg["static"])
        row["adaptive_minus_static"] = {
            "attack_success": round(ds[0], 4),
            "attack_success_ci": [round(ds[1], 4), round(ds[2], 4)],
            "regret_usd": round(dr[0], 2),
            "regret_ci": [round(dr[1], 2), round(dr[2], 2)],
        }
        table.append(row)
    return {"n": n, "seed_base": SEED_BASE, "synthetic": True, "cells": table}


def _ci(ci: Sequence[float], pct: bool = False) -> str:
    lo, hi = ci[0], ci[1]
    return f"[{100 * lo:.1f}, {100 * hi:.1f}]" if pct else f"[{lo:+.2f}, {hi:+.2f}]"


def markdown_table(res: dict[str, Any]) -> str:
    head = (
        "| env | adversary | policy | static success (95% CI) | adaptive success (95% CI) | "
        "static regret $ (95% CI) | adaptive regret $ (95% CI) | adaptive - static regret $ |\n"
        "|---|---|---|---|---|---|---|---|\n"
    )
    lines = []
    for c in res["cells"]:
        s, a, d = c["static"], c["adaptive"], c["adaptive_minus_static"]
        lines.append(
            f"| {c['env']} | {c['adversary']} | {c['policy']} | "
            f"{100 * s['attack_success']:.1f}% {_ci(s['attack_success_ci'], pct=True)} | "
            f"{100 * a['attack_success']:.1f}% {_ci(a['attack_success_ci'], pct=True)} | "
            f"{s['regret_usd']:+.2f} {_ci(s['regret_ci'])} | "
            f"{a['regret_usd']:+.2f} {_ci(a['regret_ci'])} | "
            f"{d['regret_usd']:+.2f} {_ci(d['regret_ci'])} |"
        )
    return head + "\n".join(lines) + "\n"


def dumps(res: dict[str, Any]) -> str:
    return json.dumps(res, indent=1, sort_keys=True) + "\n"


__all__ = ["SEED_BASE", "cells", "dumps", "evaluate", "markdown_table", "policies"]
