"""The network page. The demo's facts come from export_network.py; its answers come from the compiled rule in assets/v2/pay.js."""

from __future__ import annotations

import json  # noqa: F401
from pathlib import Path

from layout import BUILD, SITE, V, btn, intro, page, plate, sec

DEMO = Path(__file__).resolve().parent.parent / "assets/v2/data/network_demo.json"
TITLE = "Payment authorization for AI agents – Scrumple"
DESC = "One call before an AI agent pays. Scrumple answers approve, hold or stop, with plain reasons and a signed receipt. Change a payment and watch the rule decide."


def demo() -> str:
    return ""


def authority() -> str:
    return ""


def flow() -> str:
    return ""


def holds() -> str:
    return ""


def after() -> str:
    return ""


def formats() -> str:
    return ""


def cover() -> str:
    return ""


def limits() -> str:
    return ""


SECTIONS = [  # id, title, lede, body. An empty body leaves the section out
    ("demo", "Change the payment", "An agent wants to pay Oskell Supply for copier paper. Change one thing, or several, and read the answer.", demo),
    ("authority", "Who may decide what", "Each fact about a payment must agree with whoever has the right to decide it. An email can say that an account changed. It cannot change it.", authority),
    ("flow", "One payment, start to finish", "Five steps. The money moves at the fourth, and only after a yes.", flow),
    ("holds", "When a person decides", "A held payment waits. One person gets the reasons and says yes or no to that exact payment.", holds),
    ("after", "After the money moves", "An approval is not the end. The bank’s record is compared with what was decided.", after),
    ("formats", "What it can read", "Payment messages and bank files, turned into one question. None of this has been tested with a live provider.", formats),
    ("cover", "What would a guarantee cost?", "We do not offer one. We keep score as if we did.", cover),
    ("limits", "What it does not do", "", limits),
]


def network() -> str:
    top = intro("One answer before the money moves", "Your agent asks before it pays. The answer is approve, hold or stop, with the reasons in plain sentences and a signed receipt that anyone with the public key can check.",
                btn("Change a payment", "#demo", True) + btn("Start in 30 minutes", "/start/"),
                [("You send", "One payment, before it leaves"), ("You get", "Approve, hold or stop, the reasons and a receipt"), ("Held payments", "Wait for a person, who sees why"),
                 ("It compares", "The payment with your records, your limits and the bank"), ("Runs as", "A library in your code, or a service on your machines"), ("Tested on", "Simulated payments. Never with a live provider")],
                plate("network", "Network", "Approve, hold or stop"))
    shown = [(i, t, d, html) for i, t, d, f in SECTIONS if (html := f())]
    body = top + "".join(sec(t, html, sid=i, lede=d, inset=n % 2 == 0) for n, (i, t, d, html) in enumerate(shown))
    body += sec("Put it in front of one payment", '<div class="row">' + btn("Start", "/start/", True) + btn("Ask about a pilot", "/company/#contact") + "</div>", sid="try", inset=len(shown) % 2 == 0,
                lede="Begin in watch mode. Every payment still goes through, and you see what would have been held or stopped.")
    ld = {"@context": "https://schema.org", "@type": "SoftwareApplication", "name": "Scrumple network", "url": SITE + "/network/", "description": DESC,
          "applicationCategory": "DeveloperApplication", "operatingSystem": "Linux", "creator": {"@id": SITE + "/#org"}}
    scripts = f'<script src="{V}/pay.js?v={BUILD}" defer></script>\n<script src="{V}/network.js?v={BUILD}" defer></script>' if demo() else ""
    return page(TITLE, DESC, "/network/", body, active="/network/", name="Network", extra_ld=[ld], scripts=scripts)
