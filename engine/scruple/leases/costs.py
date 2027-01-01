"""What a check costs, next to the payment it checks, for five kinds of payment.

    python -m scruple.leases.costs

The check is measured here, with the cases of `scruple.leases.load`. Its share of a payment's
time counts from when the payment was due, so waiting behind a slow one is included. Its
share of the value counts only the time inside the call. A payment's own time comes from the
public source named beside it. Its value is our example, not a statistic. The price of
computing is an assumption, and so is the network: the remote case is measured over this
machine's loopback, and a round trip between two sites is added to it."""

from __future__ import annotations

import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..pay import Intent, Line
from ..pay.lease import Lease
from ..pay.lease_plan import path_for
from .load import measure
from .record import no_options, save

CORE_HOUR = 0.05  # USD for one processor core for an hour: our assumption
NETWORK_US = 20_000  # one round trip to a service in another data centre: our assumption
CASES = {"lease": "lease_20000", "local": "authorize_200", "remote": "http_200"}
N = {"lease": 200_000, "local": 5_000, "remote": 5_000}

LEASE = Lease("l", "m1", 1, "default@1", "buyer", "key", "USD", 2, 4, 100, 10_000,
              (("api.example", "0xabc"),), "stablecoin", 0, 1, 0, 1_000_000)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Kind:
    name: str
    usd: float
    limit_s: float
    limit: str
    source: str
    intent: Intent


def _pay(minor: int, payee: str, account: str | None, rail: str, **more: Any) -> Intent:
    return Intent("p1", "buyer", "m1", minor, "USD", payee, account, rail, **more)


KINDS = (
    Kind("metered API call", 0.001, 0.001, "time between payments at 1,000 a second",
         "our example; one on-chain x402 settlement takes about 1.6 s in the middle case "
         "(30 payments, one blog: https://dev.to/bykamo/one-0001-price-two-settlement-models-"
         "x402-on-base-vs-mpp-sessions-on-tempo-3n1g, seen in search results only)",
         _pay(1, "api.example", "0xabc", "stablecoin")),
    Kind("card authorisation", 42, 2, "time Stripe Issuing waits for an answer",
         "https://docs.stripe.com/issuing/controls/real-time-authorizations.md, page read",
         _pay(4_200, "shop", None, "card")),
    Kind("instant transfer", 500, 20, "longest time a FedNow payment may take",
         "https://www.frbservices.org/wp-content/uploads/121526-fednow-service-operating-"
         "procedures.pdf, seen in search results only",
         _pay(50_000, "supplier", "acct", "fednow")),
    Kind("batch ACH", 2_000, 9_000, "same-day deadline of 10:30 to settlement at 13:00",
         "https://www.corpay.com/resources/blog/same-day-ach, seen in search results only",
         _pay(200_000, "supplier", "acct", "ach", reference="INV-7")),
    Kind("agent checkout", 42, 2, "the card authorisation alone; the whole checkout is longer",
         "https://docs.stripe.com/issuing/controls/real-time-authorizations.md, page read",
         _pay(4_200, "shop", None, "card", reference="cs_1", lines=(Line("chair"),))),
)  # fmt: skip


def report(n: dict[str, int] = N) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    for path, case in CASES.items():
        with tempfile.TemporaryDirectory() as where:
            got = measure(case, Path(where), n[path])
        checks[path] = {k: got[k] for k in ("what", "rate", "n", "service_us", "from_schedule_us",
                                            "load_before", "load_after")}  # fmt: skip
    rows = []
    for k in KINDS:
        row: dict[str, Any] = {"kind": k.name, "usd": k.usd, "limit_s": k.limit_s,
                               "limit": k.limit, "source": k.source, "check": {}}  # fmt: skip
        for path in CASES:
            due, busy = checks[path]["from_schedule_us"], checks[path]["service_us"]
            wait = NETWORK_US if path == "remote" else 0
            row["check"][path] = {
                "share_of_time_p50": (due["p50"] + wait) / 1e6 / k.limit_s,
                "share_of_time_p99": (due["p99"] + wait) / 1e6 / k.limit_s,
                "share_of_value": busy["p50"] / 1e6 / 3_600 * CORE_HOUR / k.usd,
            }
        chosen = path_for(k.intent, LEASE)
        rows.append(row | {"path": chosen.path, "why": chosen.why})
    return {"core_hour_usd": CORE_HOUR, "network_us": NETWORK_US, "checks": checks, "rows": rows}


def share(x: float) -> str:
    """Two figures, so that a small share is never shown as nothing."""
    return f"{x * 100:.{max(0, 1 - math.floor(math.log10(x * 100)))}f}%"


def show(result: dict[str, Any]) -> None:
    for path, c in result["checks"].items():
        for since in ("from_schedule_us", "service_us"):
            us = c[since]
            print(f"{path:7} {since:16} p50 {us['p50']:,.1f}, p99 {us['p99']:,.1f} (n {c['n']:,})")
    for r in result["rows"]:
        print(f"\n{r['kind']}, {r['usd']} USD in {r['limit_s']} s: {r['path']}. {r['why']}")
        for path, c in r["check"].items():
            print(f"  {path:7} p50 {share(c['share_of_time_p50'])} and p99 "
                  f"{share(c['share_of_time_p99'])} of the time, "
                  f"{share(c['share_of_value'])} of the value")  # fmt: skip


if __name__ == "__main__":
    no_options(__doc__)
    out = report()
    show(out)
    save("costs", out)
