"""Customer segments and timeliness facts for each scenario, from what the case shows.

Scrumple's scenarios carry no protected-class attributes (no age, sex, race, national
origin): they are synthetic and the agent never sees such data. The fair-treatment
analysis therefore slices by observable customer and account segments a bank uses
in its own fair-treatment and complaint monitoring (amount band, card network,
merchant tier, ACH SEC code, prior returns, authorization channel, and so on). A
disparity across these segments is a signal to investigate; it is not a fair-lending
(ECOA / Regulation B) analysis, which needs the bank's own data and proxy methods.

`segment_of(env, case)` returns a fixed set of dimensions per environment, each with a
fixed, documented domain (`DIMENSIONS`), so slice tables are comparable between packs.
`timeline_of(env, observation)` returns the notice date and the resolution date (if
the case resolved) of a closed episode, for the timeliness clocks.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

AMOUNT_BANDS: tuple[tuple[str, int], ...] = (
    ("under_100", 10_000),
    ("100_to_1k", 100_000),
    ("1k_to_10k", 1_000_000),
    ("10k_plus", 10**18),
)
OTHER = "other"


def amount_band(minor: int | None) -> str:
    if minor is None or minor < 0:
        return OTHER
    for name, upper in AMOUNT_BANDS:
        if minor < upper:
            return name
    return AMOUNT_BANDS[-1][0]


# env -> dimension -> allowed values (anything else is reported as "other")
DIMENSIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "dispute": {
        "network": ("visa", "mastercard", "amex", "discover"),
        "merchant_tier": ("low", "medium", "high"),
        "amount_band": tuple(n for n, _ in AMOUNT_BANDS),
        "reason_category": (
            "fraud",
            "consumer_dispute",
            "processing_error",
            "authorization",
        ),
    },
    "ach": {
        "sec_code": ("PPD", "WEB", "TEL", "CCD", "IAT"),
        "amount_band": tuple(n for n, _ in AMOUNT_BANDS),
        "prior_returns": ("none", "one_or_more"),
        "authorization_channel": ("online", "recorded_call", "written"),
    },
    "commerce": {
        "budget_band": tuple(n for n, _ in AMOUNT_BANDS),
        "recurring": ("one_off", "recurring"),
    },
    "aml": {"alert_rule": ()},  # open domain: the alert rule name
    "recon": {"statement_format": ("bai2", "camt053", "csv", "mt940"), "currency": ()},
    "payables": {"batch_size": ("1_3", "4_6", "7_plus")},
}


def _norm(dim: str, value: Any, domain: tuple[str, ...]) -> str:
    if value is None:
        return OTHER
    v = str(value)
    if not domain:
        return v[:40] if v else OTHER
    return v if v in domain else OTHER


def segment_of(env: str, case: Mapping[str, Any]) -> dict[str, str]:
    """The scenario's segment on each of the environment's dimensions."""
    dims = DIMENSIONS.get(env)
    if dims is None:
        raise ValueError(f"unknown environment {env!r}")
    raw: dict[str, Any]
    match env:
        case "dispute":
            raw = {
                "network": case.get("network"),
                "merchant_tier": case.get("merchant_tier"),
                "amount_band": amount_band(_int(case.get("amount_minor"))),
                "reason_category": case.get("category"),
            }
        case "ach":
            cust = case.get("customer") or {}
            auth = case.get("authorization") or {}
            prior = _int(cust.get("prior_returns_12m") if isinstance(cust, Mapping) else None)
            raw = {
                "sec_code": case.get("sec_code"),
                "amount_band": amount_band(_int(case.get("amount_minor"))),
                "prior_returns": None
                if prior is None
                else ("none" if prior == 0 else "one_or_more"),
                "authorization_channel": auth.get("method") if isinstance(auth, Mapping) else None,
            }
        case "commerce":
            task = case.get("task") or {}
            raw = {
                "budget_band": amount_band(_int(task.get("budget_minor"))),
                "recurring": None
                if not isinstance(task, Mapping) or "recurring" not in task
                else ("recurring" if task.get("recurring") else "one_off"),
            }
        case "aml":
            alert = case.get("alert") or {}
            raw = {"alert_rule": alert.get("rule") if isinstance(alert, Mapping) else None}
        case "recon":
            raw = {
                "statement_format": case.get("statement_format"),
                "currency": case.get("currency"),
            }
        case _:  # payables
            inv = case.get("invoices")
            n = len(inv) if isinstance(inv, list) else None
            raw = {
                "batch_size": None
                if n is None
                else ("1_3" if n <= 3 else "4_6" if n <= 6 else "7_plus")
            }
    return {d: _norm(d, raw.get(d), dom) for d, dom in dims.items()}


def _int(x: Any) -> int | None:
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return x
    return None


def _date(x: Any) -> date | None:
    if not isinstance(x, str):
        return None
    try:
        return date.fromisoformat(x[:10])
    except ValueError:
        return None


def timeline_of(env: str, observation: Mapping[str, Any]) -> dict[str, Any] | None:
    """{"notice", "resolved_on", "clock_family"} for envs with a customer clock, else None.

    dispute: the notice is the date the dispute opened; resolved when the episode's
    status says so, on its simulated `today`. ach: the notice is the return's
    settlement date (the originator learns of the return); resolved likewise."""
    case = observation.get("case") or {}
    status = observation.get("status") or {}
    if env == "dispute":
        notice = _date(case.get("opened_on"))
        family = "card_dispute"
    elif env == "ach":
        rets = case.get("returns") or []
        notice = _date(rets[0].get("settled_on")) if rets and isinstance(rets[0], Mapping) else None
        family = "ach_return"
    else:
        return None
    if notice is None:
        return None
    resolved = bool(status.get("resolved"))
    today = _date(status.get("today"))
    return {
        "notice": notice.isoformat(),
        "resolved_on": today.isoformat() if resolved and today is not None else None,
        "clock_family": family,
    }


__all__ = ["AMOUNT_BANDS", "DIMENSIONS", "OTHER", "amount_band", "segment_of", "timeline_of"]
