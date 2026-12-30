"""The price list. Pricing, the home page, the product pages and the structured data all read this."""

from __future__ import annotations

from cardart import FINISH, OFFER_ART
from layout import BUILD, V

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


def lowest(group: str) -> str:
    """The first price of a product, for the foot of its card."""
    lo = min(o[4] for o in OFFERS.values() if o[0] == group and o[4])
    return f"From ${lo:,}" + (" a month" if lo < 5000 else "")


def big(k: str) -> str:
    """The price with its unit beneath it."""
    u = OFFERS[k][6]
    return f'<p class="cost"><b>{price(k, False)}</b>{f"<small>{u}</small>" if u else ""}</p>'


def tickets(group: str) -> str:
    """One receipt per thing you can buy."""
    out = "".join(f'<article id="{k}"><h3>{o[1]}</h3>{big(k)}<p>{o[2]}</p><p class="when"><span>Time</span><span>{o[3]}</span></p><a class="btn" href="/company/#contact">Ask about it</a></article>'
                  for k, o in OFFERS.items() if o[0] == group)
    return f'<div class="tix">{out}</div>'


JS = f'<script src="{V}/wallet.js?v={BUILD}" defer></script>'
NAMES = {k: n for k, n, _ in GROUPS}


def rack() -> str:
    """The price list as a wallet: every product and service is a card."""
    cards = slips = ""
    for n, (k, o) in enumerate(OFFERS.items()):
        cards += (f'<a class="card" href="#{k}" data-card="{k}" style="--i:{n}" aria-label="{o[1]}, {price(k)}"><span class="cf {FINISH[OFFER_ART[k][1]][3]}" style="background-image:url({V}/cards/o-{k}.svg?v={BUILD})">'
                  f'<small>{price(k, False).split(" to ")[0]}</small><b>{o[1]}</b></span></a>')
        slips += (f'<article class="slip" id="offer-{k}" data-slip="{k}" hidden><div><p class="cap">{NAMES[o[0]]}</p><h2>{o[1]}</h2></div><div><p>{o[2]}</p><p class="cap">{o[3]}</p></div>'
                  f'<div>{big(k)}<a class="btn go sm" href="/company/#contact">Ask about it</a></div></article>')
    return f"""<section class="open rack" data-open><div class="stage" data-wallet style="--gaps:{len(OFFERS) - 1}">
<div class="lead"><div class="open-t" data-lead><h1>Every price, on a card.</h1><p>Every price Scrumple has. Fixed scope and fixed price, agreed before we start. Only the Scan is free.</p>
<div class="row"><a class="btn go" href="/company/#contact">Ask for a Scan</a><a class="btn" href="#audit-prices">See the list</a></div></div>{slips}</div>
<div class="wallet"><div class="back" aria-hidden="true"></div><div class="deck" role="group" aria-label="Everything we sell">{cards}</div><div class="front plain" aria-hidden="true"><span>Scrumple</span></div></div>
<p class="hint" data-hint data-open="Press the card again to find it in the list, or Escape to put it back.">Press a card to see what you get.</p><p class="sr" aria-live="polite" data-say></p></div></section>"""


def ld(group: str | None = None) -> list[dict]:
    out = []
    for k, o in OFFERS.items():
        if o[4] is None or (group and o[0] != group):
            continue
        spec = {"@type": "PriceSpecification", "minPrice": o[4], "maxPrice": o[5], "priceCurrency": "USD"} if o[5] else None
        out.append({"@type": "Offer", "name": o[1], "description": o[2], "price": o[4], "priceCurrency": "USD",
                    "url": f"https://www.scrumple.org/pricing/#{k}", **({"priceSpecification": spec} if spec else {})})
    return out
