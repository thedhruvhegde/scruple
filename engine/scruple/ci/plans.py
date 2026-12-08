"""Plan limits for `scrumple ci run`: free, startup and growth.

Everything here is offline and deterministic. Nothing phones home: the plan comes
from `SCRUMPLE_API_KEY` through a pluggable key validator, and the shipped validator
is a local stub (see `local_key_stub`). Without a key the run is on the free plan:
at most `FREE.max_cases_per_run` held-out cases (and as many canary cases), on the
public scenario set (the built-in default profile), synthetic cases only.

The limits are applied to the configuration before the run, so the scorecard's
`config_sha256` names the configuration that actually ran and a rerun with the same
key gives the same bytes.

Monthly case metering is not done here: it needs state outside the run. The free
plan is a per-run cap today.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from scruple.ci.config import CIConfig
from scruple.sim.generator import DEFAULT_PROFILE

API_KEY_ENV = "SCRUMPLE_API_KEY"
PRICING_URL = "https://www.scrumple.org/pricing/"


class Plan(StrEnum):
    FREE = "free"
    STARTUP = "startup"
    GROWTH = "growth"


@dataclass(frozen=True)
class PlanLimits:
    """What a plan allows in one CI run."""

    plan: Plan
    max_cases_per_run: int  # cap on [gate] n_cases and canary_n_cases
    custom_profiles: bool  # a [gate] profile other than the public default
    partner_history: bool  # `--history` / [history]: the partner's own cases
    evidence_pack: bool  # `--evidence`
    price: str  # list price, as on the pricing page


FREE = PlanLimits(Plan.FREE, 200, False, False, False, "$0")
STARTUP = PlanLimits(Plan.STARTUP, 5_000, False, False, False, "$2k/mo")
GROWTH = PlanLimits(Plan.GROWTH, 100_000, True, True, True, "$5k/mo")
PLANS: dict[Plan, PlanLimits] = {p.plan: p for p in (FREE, STARTUP, GROWTH)}

UPGRADE_LINE = (
    f"Paid plans: Startup ({STARTUP.price}) runs up to {STARTUP.max_cases_per_run:,} cases "
    f"a run; Growth ({GROWTH.price}) up to {GROWTH.max_cases_per_run:,}, with custom "
    f"scenarios, partner history and evidence packs. {PRICING_URL}"
)

KeyValidator = Callable[[str], Plan | None]

_STUB_KEY = re.compile(r"^scr_(startup|growth)_[A-Za-z0-9]{16,128}$")


def local_key_stub(key: str) -> Plan | None:
    """Offline stand-in for key validation: the plan is read from the key's prefix
    (`scr_startup_...`, `scr_growth_...`). Any other value is not a key (None).

    TODO: validate keys against the Scrumple API (signed, revocable, per-organisation)
    once that service exists; keep this stub for offline and air-gapped runs.
    """
    m = _STUB_KEY.match(key)
    return Plan(m.group(1)) if m else None


@dataclass(frozen=True)
class Entitlement:
    limits: PlanLimits
    note: str = ""  # why the key was not used, if one was given


def resolve_plan(
    env: Mapping[str, str] | None = None, validator: KeyValidator = local_key_stub
) -> Entitlement:
    e = os.environ if env is None else env
    key = e.get(API_KEY_ENV, "").strip()
    if not key:
        return Entitlement(FREE)
    plan = validator(key)
    if plan is None:
        return Entitlement(FREE, f"{API_KEY_ENV} is not a valid key; running on the free plan")
    return Entitlement(PLANS[plan])


@dataclass(frozen=True)
class Applied:
    cfg: CIConfig
    limited: tuple[str, ...]  # what the plan cut, in plain words
    run_history: bool  # run the `--history` source asked for on the command line
    run_evidence: bool  # write the `--evidence` pack asked for


def apply_plan(
    cfg: CIConfig,
    limits: PlanLimits,
    history_requested: bool = False,
    evidence_requested: bool = False,
) -> Applied:
    """Clamp the configuration to the plan. Never raises: a run on a smaller plan does
    less and says what it left out."""
    limited: list[str] = []
    g = cfg.gate
    update: dict[str, object] = {}
    cap = limits.max_cases_per_run
    if g.n_cases > cap:
        update["n_cases"] = cap
        limited.append(f"ran {cap:,} of {g.n_cases:,} held-out cases")
    if g.canary_n_cases > cap:
        update["canary_n_cases"] = cap
        limited.append(f"ran {cap:,} of {g.canary_n_cases:,} canary cases")
    if not limits.custom_profiles and (
        g.profile != DEFAULT_PROFILE or g.canary_profile != DEFAULT_PROFILE
    ):
        update["profile"] = DEFAULT_PROFILE
        update["canary_profile"] = DEFAULT_PROFILE
        limited.append("used the public scenario set instead of the custom profile")
    history_on = history_requested or cfg.history is not None
    if history_on and not limits.partner_history:
        limited.append("skipped partner history")
    if evidence_requested and not limits.evidence_pack:
        limited.append("skipped the evidence pack")
    new_cfg = cfg
    if update:
        new_cfg = cfg.model_copy(update={"gate": g.model_copy(update=update)})
    if cfg.history is not None and not limits.partner_history:
        new_cfg = new_cfg.model_copy(update={"history": None})
    return Applied(
        cfg=new_cfg,
        limited=tuple(limited),
        run_history=history_requested and limits.partner_history,
        run_evidence=evidence_requested and limits.evidence_pack,
    )


def plan_line(limits: PlanLimits, limited: tuple[str, ...]) -> str:
    """One plain line for the run's output. Empty on a paid plan that cut nothing."""
    if limits.plan is Plan.FREE:
        did = f" ({'; '.join(limited)})" if limited else ""
        return f"Free plan, up to {FREE.max_cases_per_run} cases a run{did}. {UPGRADE_LINE}"
    if limited:
        return f"{limits.plan.value.title()} plan: {'; '.join(limited)}. {UPGRADE_LINE}"
    return ""


__all__ = [
    "API_KEY_ENV",
    "FREE",
    "GROWTH",
    "PLANS",
    "PRICING_URL",
    "STARTUP",
    "UPGRADE_LINE",
    "Applied",
    "Entitlement",
    "KeyValidator",
    "Plan",
    "PlanLimits",
    "apply_plan",
    "local_key_stub",
    "plan_line",
    "resolve_plan",
]
