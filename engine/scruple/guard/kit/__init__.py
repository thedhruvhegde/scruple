"""Scrumple Guard developer kit: a pre-flight mandate check before each agent payment,
metered locally against a monthly free allowance (docs/guard/QUICKSTART.md).

    from scruple.guard.kit import Guard

    guard = Guard(mandate=signed_mandate, registry=merchants, key=mandate_key)
    decision = guard.check(payment)     # allow / step_up / deny, reasons, alternative

Alerting: `on_decision=WebhookNotifier(url, secret)` (scruple.guard.kit.notify).

The facade is stable; it reuses `scruple.guard.rules` and
`scruple.guard.protocols.preflight` unchanged.
"""

from __future__ import annotations

from scruple.guard.kit.guard import (
    AMOUNT_RULES,
    NATIVE,
    Decision,
    Guard,
    Payment,
    ProtocolPayment,
    in_mandate_alternative,
)
from scruple.guard.kit.metering import (
    API_KEY_ENV,
    FileUsageStore,
    MemoryUsageStore,
    Meter,
    MeterStatus,
    Usage,
    UsageStore,
    api_key_looks_valid,
    month_of,
)
from scruple.guard.kit.notify import WebhookNotifier, notifier_from_env, verify_signature
from scruple.guard.kit.plans import DEFAULT_PLAN, DEVELOPER, PLANS, Plan, get_plan

__all__ = [
    "AMOUNT_RULES",
    "API_KEY_ENV",
    "DEFAULT_PLAN",
    "DEVELOPER",
    "NATIVE",
    "PLANS",
    "Decision",
    "FileUsageStore",
    "Guard",
    "MemoryUsageStore",
    "Meter",
    "MeterStatus",
    "Payment",
    "Plan",
    "ProtocolPayment",
    "Usage",
    "UsageStore",
    "WebhookNotifier",
    "api_key_looks_valid",
    "get_plan",
    "in_mandate_alternative",
    "month_of",
    "notifier_from_env",
    "verify_signature",
]
