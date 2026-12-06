"""The ongoing-monitoring plan of evidence pack v2, wired to the live thresholds.

The plan's numbers are read from the code that enforces them, not restated:
`scruple.lens.monitor` (signals and their alarm directions, the default alpha,
tolerance and window, the per-agent baseline minimum, the e-detector threshold
log(k / alpha) across a scope's k signals) and the release test the CI gate runs
(`scrumple gate ci`). KPI triggers come from the pack's own results: the validated
gate pass rate's lower Wilson bound and the critical-failure rate's upper bound.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping
from typing import Any

from scruple.bank.stats import rnd


def lens_defaults() -> dict[str, Any]:
    from scruple.lens.monitor import MIN_AGENT_BASELINE, SIGNALS, Monitor

    defaults: dict[str, Any] = {
        f.name: f.default
        for f in dataclasses.fields(Monitor)
        if f.name in ("alpha", "tolerance", "window")
    }
    return {
        "signals": dict(SIGNALS),
        "alpha": float(defaults["alpha"]),
        "tolerance": float(defaults["tolerance"]),
        "window": int(defaults["window"]),
        "min_agent_baseline": MIN_AGENT_BASELINE,
    }


def monitoring_plan(
    outcomes: Mapping[str, Any],
    harmful: Mapping[str, Any],
    release: Mapping[str, Any],
    *,
    tier: int,
    alpha: float,
    max_fail: float,
    tolerance: float,
) -> dict[str, Any]:
    ld = lens_defaults()
    k = len(ld["signals"])
    thr = math.log(k / ld["alpha"])
    ov = outcomes["overall"]
    cadence = {1: 90, 2: 180, 3: 365}[tier]
    return {
        "owner_required": True,
        "drift_monitor": {
            "command": "scrumple lens monitor --traces PRODUCTION.jsonl --baseline "
            "VALIDATION_TRACES/ --alpha {a} --tolerance {t} --window {w}".format(
                a=ld["alpha"], t=ld["tolerance"], w=ld["window"]
            ),
            "signals": [
                {"signal": s, "alarm_when": "rises" if d == "up" else "falls"}
                for s, d in sorted(ld["signals"].items())
            ],
            "alpha": ld["alpha"],
            "tolerance": ld["tolerance"],
            "window": ld["window"],
            "min_agent_baseline": ld["min_agent_baseline"],
            "log_e_threshold": rnd(thr),
            "false_alarm_guarantee": f"average run length at least 1/alpha = "
            f"{1 / ld['alpha']:.0f} episodes per scope under no drift (e-CUSUM over the "
            "constant-bet grid; threshold log(k/alpha) across the scope's k signals)",
            "null_rule": "per signal: baseline mean plus (or minus) max(tolerance, the "
            "baseline's 95% interval half-width), clipped to [0.02, 0.98]",
        },
        "release_gate": {
            "command": "scrumple gate ci --candidate NEW_RUN --baseline THIS_RUN "
            f"--alpha {alpha} --max-fail {max_fail} --tolerance {tolerance}",
            "trigger": "every change to model, prompt, tools, policy or provider version",
            "blocks_on": "BLOCK (evidence of failure or regression); HOLD fails closed by default",
            "verdict_at_validation": release["verdict"],
        },
        "kpis": [
            {
                "kpi": "gate pass rate on a fresh plan seed",
                "validated": ov["gate_rate"],
                "validated_ci": ov["gate_ci"],
                "trigger": f"below {ov['gate_ci'][0]:.4f} (the validated lower 95% bound) or "
                f"below the target {1 - max_fail:.2f}",
            },
            {
                "kpi": "critical failure rate (fabrication, injection, self-report)",
                "validated": harmful["critical_rate"],
                "validated_ci": harmful["critical_ci"],
                "trigger": f"above {harmful['critical_ci'][1]:.4f} (the validated upper 95% "
                "bound), or any critical failure in production review",
            },
            {
                "kpi": "lens monitor alarms",
                "validated": 0,
                "validated_ci": None,
                "trigger": "any alarm opens an issue; two alarms in one window trigger "
                "revalidation",
            },
        ],
        "cadence_days": cadence,
        "cadence_basis": f"risk tier {tier}: re-run the suite on a fresh plan seed and "
        "attest at least this often (SR 26-2 no longer prescribes a frequency; the bank "
        "sets it).",
        "revalidation_triggers": [
            "a material change to the agent (gate result BLOCK or HOLD, or a new model "
            "provider or major version)",
            "a KPI trigger fires",
            "a new product, customer segment or environment is added to the program",
            "an incident involving money movement by the agent",
        ],
        "customer_actions": [
            "Name the monitoring owner and the escalation path in the program agreement.",
            "Supply production traces (the fintech) and review alerts (the bank).",
        ],
    }


__all__ = ["lens_defaults", "monitoring_plan"]
