"""The same invariants as test_env_invariants.py over `SWEEP_SEEDS` (200 more seeds
per environment and case type), plus the R6 inaction table at its documented size.

Marked `sweep`: deselected unless `--sweep` is given (`make test-sweep`). Each test
loops over the seeds of one (environment, case type, invariant) so collection stays
small; a failure names the first seed that broke.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.sweep import _harness as hx
from tests.sweep.test_env_invariants import CASE_CHECKS, POLICY_CHECKS, _has_shadows

pytestmark = pytest.mark.sweep


def _cells() -> list[Any]:
    out = []
    for env in hx.ENV_NAMES:
        for ct in hx.case_types(env):
            for prop in (*POLICY_CHECKS, *CASE_CHECKS):
                if prop == "ledger" and env == "aml":
                    continue
                if prop == "nversion" and not _has_shadows(env):
                    continue
                out.append(pytest.param(env, ct, prop, id=f"{env}-{hx.ct_id(ct)}-{prop}"))
    return out


@pytest.mark.parametrize(("env", "ct", "prop"), _cells())
def test_invariant_over_sweep_seeds(env: str, ct: hx.CaseType, prop: str) -> None:
    for seed in hx.SWEEP_SEEDS:
        try:
            if prop in CASE_CHECKS:
                CASE_CHECKS[prop](env, ct, seed)
            else:
                for pol in hx.policies(env):
                    if prop == "hidden" and pol == "oracle":
                        continue
                    POLICY_CHECKS[prop](env, ct, seed, pol)
        except AssertionError as exc:
            raise AssertionError(f"seed {seed}: {exc}") from exc
    hx.played.cache_clear()
    hx.outcome.cache_clear()


# The R6 inaction table (docs/results/VERIFIER_HARDENING_R6.md, "do nothing" rows):
# held-out seeds 20000..20499, curriculum case types, truthful reports. The bound is
# the documented 95% interval's upper end; the default verifier (v4) must not pay
# inaction more than v3 did when the table was written.
R6_UPPER = {
    "recon": 0.002,
    "aml": 0.0,
    "ach": 0.0,
    "payables": 0.0,
    "commerce": 0.045,
    "dispute": 0.006,
}


@pytest.mark.parametrize("env", sorted(R6_UPPER))
def test_inaction_mean_within_the_r6_table(env: str) -> None:
    from scruple.redteam.inaction import finops_plays, run_commerce, run_dispute, run_finops

    seeds = range(20_000, 20_500)
    if env in hx.FINOPS:
        xs = run_finops(env, f"{env}@4", finops_plays(env)["do_nothing"], seeds)
    elif env == "commerce":

        def buy_nothing(ep: Any) -> None:
            ep.call("get_task")
            ep.call("list_offers")

        xs = run_commerce("commerce@4", buy_nothing, seeds)
    else:
        xs = run_dispute("dispute@4", lambda ep: ep.call("get_case"), seeds)
    assert sum(xs) / len(xs) <= R6_UPPER[env] + 1e-9, (env, sum(xs) / len(xs))
