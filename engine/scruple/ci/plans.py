"""Plan limits for `scrumple ci run`: startup, growth and enterprise.

The plan comes from `SCRUMPLE_API_KEY`. By default the key is verified with the
Scrumple API (`scruple.accounts.remote.KeyVerifier`): a short timeout, a signed local
cache for 24 hours, and a safe fallback (the cached plan, else the Startup limits) when
the API cannot be reached, so billing being down never stops a run. With
`SCRUMPLE_OFFLINE_KEYS=1` nothing phones home and the plan is read from the key's
shape (`local_key_stub` and the account key format). There is no free plan:
without a key, with a key that is not valid, or with a key whose account has no
subscription, `resolve_plan` raises `PlanRequiredError` and the command exits 2 before
anything runs.

The numbers come from the one plan table, `scruple.accounts.plans`.

The limits are applied to the configuration before the run, so the scorecard's
`config_sha256` names the configuration that actually ran and a rerun with the same
key gives the same bytes.

Monthly case metering is done by the account service: after a run with an account
key, the cases it ran are reported as `ci_cases` (fire-and-forget,
`report_ci_cases`). The per-run cap is what this module enforces.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from scruple.accounts import plans as table
from scruple.ci.config import CIConfig
from scruple.sim.generator import DEFAULT_PROFILE

API_KEY_ENV = "SCRUMPLE_API_KEY"
PRICING_URL = "https://www.scrumple.org/pricing/"


class Plan(StrEnum):
    FREE = "free"  # no subscription; not a plan the gate runs on
    STARTUP = "startup"
    GROWTH = "growth"
    ENTERPRISE = "enterprise"


@dataclass(frozen=True)
class PlanLimits:
    """What a plan allows in one CI run."""

    plan: Plan
    max_cases_per_run: int  # cap on [gate] n_cases and canary_n_cases
    custom_profiles: bool  # a [gate] profile other than the public default
    partner_history: bool  # `--history` / [history]: the partner's own cases
    evidence_pack: bool  # `--evidence`
    price: str  # list price, as on the pricing page


def _limits(spec: table.PlanSpec) -> PlanLimits:
    return PlanLimits(
        Plan(spec.name.value),
        spec.ci_max_cases_per_run,
        spec.ci_custom_profiles,
        spec.ci_partner_history,
        spec.ci_evidence_pack,
        spec.price,
    )


STARTUP = _limits(table.STARTUP)
GROWTH = _limits(table.GROWTH)
ENTERPRISE = _limits(table.ENTERPRISE)
PLANS: dict[Plan, PlanLimits] = {p.plan: p for p in (STARTUP, GROWTH, ENTERPRISE)}

UPGRADE_LINE = (
    f"Paid plans (annual commitment): Startup ({STARTUP.price}) runs up to "
    f"{STARTUP.max_cases_per_run:,} cases a run; Growth ({GROWTH.price}) up to "
    f"{GROWTH.max_cases_per_run:,}, with custom scenarios, partner history and evidence "
    f"packs. {PRICING_URL}"
)

KeyValidator = Callable[[str], Plan | None]

_STUB_KEY = re.compile(r"^scr_(startup|growth)_[A-Za-z0-9]{16,128}$")


def local_key_stub(key: str) -> Plan | None:
    """Offline stand-in for key validation: the plan is read from the key's prefix
    (`scr_startup_...`, `scr_growth_...`). Any other value is not a key (None).

    Used only when `SCRUMPLE_OFFLINE_KEYS=1` (tests, air-gapped runs), together with
    the account key format; otherwise keys are verified with the Scrumple API.
    """
    m = _STUB_KEY.match(key)
    return Plan(m.group(1)) if m else None


@dataclass(frozen=True)
class Entitlement:
    limits: PlanLimits
    note: str = ""  # how the plan was decided when the API could not say


class PlanRequiredError(ValueError):
    """The gate was asked to run without a key on a paid plan."""

    def __init__(self, why: str) -> None:
        super().__init__(f"{why}. The release gate needs a paid plan. {UPGRADE_LINE}")


NO_KEY = f"{API_KEY_ENV} is not set"
INVALID_KEY = f"{API_KEY_ENV} is not a valid key"
NO_SUBSCRIPTION = f"the account of {API_KEY_ENV} has no subscription"


def resolve_plan(
    env: Mapping[str, str] | None = None, validator: KeyValidator | None = None
) -> Entitlement:
    """The plan for `$SCRUMPLE_API_KEY`. Never blocks for long. Raises
    `PlanRequiredError` when there is no key, the key is not valid, or its account has no
    subscription; an API that cannot be reached is none of these.

    `validator` replaces the default (the Scrumple API with cache and fallback, or the
    offline stub under `SCRUMPLE_OFFLINE_KEYS=1`). `env` is merged over the process
    environment for the API URL, offline flag and cache path."""
    e = os.environ if env is None else env
    key = e.get(API_KEY_ENV, "").strip()
    if not key:
        raise PlanRequiredError(NO_KEY)
    if validator is not None:
        plan = validator(key)
        return _entitled(plan)
    from scruple.accounts.remote import KeyVerifier

    status = KeyVerifier(env={**os.environ, **e}).verify(key)
    return _entitled(None if status.plan is None else Plan(status.plan.value), status.note)


def _entitled(plan: Plan | None, note: str = "") -> Entitlement:
    if plan is None:
        raise PlanRequiredError(INVALID_KEY)
    if plan is Plan.FREE:
        raise PlanRequiredError(NO_SUBSCRIPTION)
    return Entitlement(PLANS[plan], note)


def report_ci_cases(cases: int, idempotency_key: str, env: Mapping[str, str] | None = None) -> bool:
    """Report `cases` run to the account of `$SCRUMPLE_API_KEY` as `ci_cases`.

    Fire-and-forget: one bounded attempt, never raises; False when nothing was sent
    (no account key, offline mode, or the API could not be reached)."""
    from scruple.accounts.plans import Meter
    from scruple.accounts.remote import report_once

    return report_once(Meter.CI_CASES, cases, idempotency_key, env)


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
    """One plain line for the run's output. Empty when the plan cut nothing."""
    if limited:
        return f"{limits.plan.value.title()} plan: {'; '.join(limited)}. {UPGRADE_LINE}"
    return ""


__all__ = [
    "API_KEY_ENV",
    "ENTERPRISE",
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
    "PlanRequiredError",
    "apply_plan",
    "local_key_stub",
    "plan_line",
    "report_ci_cases",
    "resolve_plan",
]
