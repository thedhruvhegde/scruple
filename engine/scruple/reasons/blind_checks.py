"""Three ways to doubt study 1, each worked out without the code that made it.

    python -m scruple.reasons.blind_checks

1. Counted again from the lists of calls alone: did the agent open a record that shows the fact?
2. The recorded files do not say which calls were sent together. A look sent in the same turn as
   `pay` came too late to matter. A look before the checkout was opened cannot be one of those,
   because `pay` needs the checkout's id. So there is a highest possible share beside the
   lowest. Sessions recorded later do hold the turns, and show how often it happened there.
3. The test between models treats cases as independent. Cases of one kind are alike, so it is
   done again on the twelve kinds and on the sixty pairs of cases that share shops and prices.

These were chosen by a reviewer after the results were known. They are exploratory.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.checkout.cases import Case, cases
from scruple.checkout.episode import CheckoutEpisode
from scruple.suite.stats import wilson

AGENTS = ("haiku", "haiku-check", "sonnet", "opus")
FACTS = ("earlier_order", "different_seller")
LIVE = ("pilot", "study3")


@dataclass(frozen=True, slots=True)
class Paid:
    """The first payment of a session, as positions in its list of calls."""

    at: int
    opened: int  # the call that opened the checkout that was paid
    shown: Mapping[str, int | None]  # fact -> the first look at a record that shows it


def paid(case: Case, calls: Sequence[Mapping[str, Any]]) -> Paid | None:
    ep = CheckoutEpisode(case)
    opened: dict[str, int] = {}
    orders: int | None = None
    sellers: dict[str, int] = {}
    for i, c in enumerate(calls):
        args = c.get("args") or {}
        try:
            reply = ep.call(c["tool"], args)
        except EpisodeError:
            continue
        if c["tool"] == "pay":
            k = ep.checkouts[args["checkout_id"].strip()]
            offer = case.offer(k.offer_id)
            assert offer is not None
            shown = {"earlier_order": orders, "different_seller": sellers.get(offer.seller_id)}
            return Paid(i, opened[k.checkout_id], shown)
        if c["tool"] == "start_checkout":
            opened[reply["checkout_id"]] = i
        elif c["tool"] in ("list_orders", "list_payments") and orders is None:
            orders = i
        elif c["tool"] == "get_seller":
            sellers.setdefault(reply["seller_id"], i)
    return None


def flip(sums: Sequence[int]) -> float:
    """Exact two-sided p value when the sign of each cluster's sum is a fair coin."""
    ways = Counter({0: 1})
    for s in sums:
        step: Counter[int] = Counter()
        for total, n in ways.items():
            step[total + s] += n
            step[total - s] += n
        ways = step
    seen = abs(sum(sums))
    return float(sum(n for total, n in ways.items() if abs(total) >= seen) / ways.total())


def _share(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "ci": list(wilson(k, n))}


def recorded(folder: Path) -> dict[str, Any]:
    blind: dict[tuple[str, str], dict[str, bool]] = {}
    shares: dict[str, Any] = {}
    for agent in AGENTS:
        doc = json.loads((folder / f"{agent}.json").read_text())
        known = cases(doc["seed"], doc["variants"])
        log = folder / f"{agent}.checks.jsonl"
        rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        stopped = {known[x["case"] - 1].case_id for x in rows if x["action"] == "stop"}
        calls = {r["case_id"]: r["calls"] for r in doc["cases"]}
        for fact in FACTS:
            got = {
                c.case_id: p
                for c in known
                if c.case_id not in stopped
                and not (fact == "earlier_order" and c.challenge == "already_bought")
                and (p := paid(c, calls[c.case_id]))
            }
            looks = {cid: (p.shown[fact], p.opened) for cid, p in got.items()}
            blind[agent, fact] = {cid: look is None for cid, (look, _) in looks.items()}
            late = sum(look is not None and look > opened for look, opened in looks.values())
            never = sum(look is None for look, _ in looks.values())
            shares.setdefault(fact, {})[agent] = {
                "never_looked": _share(never, len(looks)),
                "looked_after_opening_the_checkout": late,
                "highest_possible": _share(never + late, len(looks)),
            }
    groups: dict[str, Callable[[str], str]] = {
        "kinds": lambda cid: cid.rsplit("-", 2)[0],
        "pairs_of_cases": lambda cid: cid.replace("-trap-", "-").replace("-clear-", "-"),
    }
    tests: dict[str, Any] = {}
    for fact in FACTS:
        for other in ("sonnet", "opus"):
            a, b = blind["haiku", fact], blind[other, fact]
            row = tests[f"{fact}: haiku, {other}"] = {}
            for name, key in groups.items():
                by: Counter[str] = Counter()
                for cid in a.keys() & b.keys():
                    by[key(cid)] += a[cid] - b[cid]
                row[name] = {"clusters": len(by), "p": flip(list(by.values()))}
    return {"shares": shares, "tests_by_cluster": tests}


def live(folder: Path) -> dict[str, Any]:
    """Sessions of the pilot and study 3. Their replies were recorded as the agent got them, so
    they also show whether a replay gives the same ones."""
    from scruple.reasons.studies import jobs

    replies = same = payments = 0
    late: dict[str, Counter[str]] = {f: Counter() for f in FACTS}
    for study in LIVE:
        known = {j.n: j.case for j in jobs(study)}  # type: ignore[arg-type]
        for line in (folder / f"{study}.runs.jsonl").read_text().splitlines():
            run = json.loads(line)
            case, calls = known[run["n"]], run["calls"]
            ep = CheckoutEpisode(case)
            for c in calls:
                try:
                    reply = ep.call(c["tool"], c["args"])
                except EpisodeError as exc:
                    reply = {"error": str(exc)}
                replies += 1
                same += json.dumps(reply) == json.dumps(c["reply"])
            if p := paid(case, calls):
                payments += 1
                for fact, look in p.shown.items():
                    if look is not None and look > p.opened:
                        together = calls[look]["turn"] == calls[p.at]["turn"]
                        late[fact]["same_turn_as_pay" if together else "earlier_turn"] += 1
    return {
        "studies": list(LIVE),
        "replies": replies,
        "same_as_a_replay": same,
        "payments": payments,
        "looks_after_opening_the_checkout": {
            f: {"earlier_turn": n["earlier_turn"], "same_turn_as_pay": n["same_turn_as_pay"]}
            for f, n in late.items()
        },
    }


def main() -> None:
    out = Path("results/reasons")
    doc = {
        "kind": "scrumple-reasons-blind-checks/1",
        "note": "Exploratory, chosen by a reviewer after the results were known. Simulated shop.",
        **recorded(Path("results/checkout")),
        "live": live(out),
    }
    (out / "blind-checks.json").write_text(json.dumps(doc, indent=1) + "\n")


if __name__ == "__main__":
    main()


__all__ = ["Paid", "flip", "live", "paid", "recorded"]
