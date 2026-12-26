"""The price list. Pricing, the home page, the product pages and the structured data all read this."""

from __future__ import annotations

# key: (product, name, what you get, time, price in dollars or None, highest price or None, unit)
OFFERS = {
    "scan": ("audit", "Scan", "A one-page review of one environment or one agent.", "48 hours", 0, None, ""),
    "agent-audit": ("audit", "Agent Audit", "Your agent through 100 or more finance cases with traps in them. A report of failures with transcripts and a score.", "5 business days", 5000, None, ""),
    "environment-audit": ("audit", "Environment Audit", "Our exploit library against your graders. The exploit list, proposed fixes and a re-test.", "1 to 2 weeks", 7500, None, "per task family"),
    "rehearsal": ("gate", "Rehearsal", "Your agent runs one full pay run, close or collections cycle at a company set up with your customer’s policy. A report a controller can read.", "2 weeks", 7500, None, ""),
    "gate": ("gate", "Gate", "The same suite on every release, in CI, with decisions and a history.", "Ongoing", 2000, None, "per agent a month, billed yearly"),
    "guard": ("gate", "Guard (beta)", "Checks each payment a live agent makes before it goes out.", "Ongoing", None, None, ""),
    "drills-starter": ("drills", "Drills Starter", "Fifty finance tasks with graders, for your training stack.", "1 week", 12000, None, ""),
    "drills-custom": ("drills", "Drills Custom", "A new task family made to your workflow and policies.", "4 to 6 weeks", 40000, 80000, ""),
    "replicas-pilot": ("replicas", "Replicas Pilot", "Ledgerline on your agent stack with 200 seeded scenarios, written success criteria and a price for the annual contract that follows.", "3 weeks", 20000, None, ""),
    "replicas-custom": ("replicas", "Replicas Custom", "A working copy of the finance app your agents need.", "6 to 10 weeks", 60000, 250000, ""),
    "studio": ("studio", "Studio sprint", "Two weeks of our time on your environment, replica or test suite.", "2 weeks", 15000, None, ""),
}
GROUPS = [("audit", "Audit", "One-time reviews"), ("gate", "Gate", "Repeated release checks"), ("drills", "Drills", "Training tasks"),
          ("replicas", "Replicas", "Working copies of finance apps"), ("studio", "Studio", "Our time")]


def price(key: str, unit: bool = True) -> str:
    _, _, _, _, lo, hi, u = OFFERS[key]
    if lo is None:
        return "Ask us"
    s = "Free" if lo == 0 else f"${lo:,}" + (f" to ${hi:,}" if hi else "")
    return f"{s} {u}" if unit and u else s


def table(group: str) -> str:
    name = next(n for k, n, _ in GROUPS if k == group)
    rows = "".join(f'<tr id="{k}"><th scope="row">{o[1]}</th><td>{o[2]}</td><td>{o[3]}</td><td class="price">{price(k)}</td></tr>'
                   for k, o in OFFERS.items() if o[0] == group)
    return (f'<div class="tw"><table class="offers"><caption class="sr">{name} prices</caption><thead><tr><th scope="col">Item</th><th scope="col">What you get</th>'
            f'<th scope="col">Time</th><th scope="col">Price</th></tr></thead><tbody>{rows}</tbody></table></div>')


def ld(group: str | None = None) -> list[dict]:
    out = []
    for k, o in OFFERS.items():
        if o[4] is None or (group and o[0] != group):
            continue
        spec = {"@type": "PriceSpecification", "minPrice": o[4], "maxPrice": o[5], "priceCurrency": "USD"} if o[5] else None
        out.append({"@type": "Offer", "name": o[1], "description": o[2], "price": o[4], "priceCurrency": "USD",
                    "url": f"https://www.scrumple.org/pricing/#{k}", **({"priceSpecification": spec} if spec else {})})
    return out
