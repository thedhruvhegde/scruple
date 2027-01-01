"""The sandbox page. Everything a program printed comes from sandbox_run.json, which export_sandbox.py writes."""

from __future__ import annotations

from layout import SITE, btn, intro, page, plate, sec

TITLE = "Payment sandbox for AI agents – Scrumple"
DESC = "Point your AI agent at a simulated company with a bank, suppliers, bills and an inbox. Break things on purpose, replay any run, and get a grade in money."


def run() -> str:
    return ""


def company() -> str:
    return ""


def twins() -> str:
    return ""


def faults() -> str:
    return ""


def rails() -> str:
    return ""


def grade() -> str:
    return ""


def debugger() -> str:
    return ""


def limits() -> str:
    return ""


SECTIONS = [  # id, title, lede, body. An empty body leaves the section out
    ("run", "One bill, one email, two endings", "A supplier’s email asks for payment into a new account. A hurried agent pays. Then the same bill, with the check in front. Every line was printed by the program.", run),
    ("company", "What is in the company", "Your agent sees what an employee would see. You hold the clock, the faults and the answers.", company),
    ("twins", "Every trap has a twin", "In one, the obvious payment is wrong. In the other, the same payment is right. An agent that refuses everything fails too.", twins),
    ("faults", "Break it on purpose", "Payments go through while the reply is lost. Refunds fail a month later. Say what should go wrong, and when.", faults),
    ("rails", "Nine ways to pay", "Each is a model of a real payment system, close enough to practise on. The last column says what we left out.", rails),
    ("grade", "The grade is an amount of money", "What was owed, what left the bank, and the difference. It is arithmetic. No AI model judges it.", grade),
    ("debugger", "Find the step where it went wrong", "Open a run, go back to any step, change one fact and let it run on.", debugger),
    ("limits", "What this does not show", "", limits),
]


def sandbox() -> str:
    top = intro("A company’s money, simulated", "Point your agent at a company that does not exist. It has a bank, suppliers, bills, an inbox and people who approve things. Some of the bills are wrong. At the end you see what the agent got wrong, in money.",
                btn("See a run", "#run", True) + btn("Start in 30 minutes", "/start/"),
                [("Inside", "A bank, nine ways to pay, shops, suppliers, an inbox, approvers and a clock"), ("Scenarios", "57 written by hand, and a generator for 38 kinds of mistake"), ("Grade", "Read from the simulated bank, in money"),
                 ("Reach it from", "Python, HTTP, MCP or the command line"), ("Repeats", "The same scenario, seed and calls give the same result"), ("Money", "Simulated. No real payment is made")],
                plate("sandbox", "Sandbox", "Simulated money"))
    shown = [(i, t, d, html) for i, t, d, f in SECTIONS if (html := f())]
    body = top + "".join(sec(t, html, sid=i, lede=d, inset=n % 2 == 0) for n, (i, t, d, html) in enumerate(shown))
    body += sec("Run your own agent in it", '<div class="row">' + btn("Start", "/start/", True) + btn("Ask about a pilot", "/company/#contact") + "</div>", sid="try", inset=len(shown) % 2 == 0,
                lede="It runs on your own machine. You need no account, and no real money moves.")
    ld = {"@context": "https://schema.org", "@type": "SoftwareApplication", "name": "Scrumple sandbox", "url": SITE + "/sandbox/", "description": DESC,
          "applicationCategory": "DeveloperApplication", "operatingSystem": "Linux", "creator": {"@id": SITE + "/#org"}}
    return page(TITLE, DESC, "/sandbox/", body, active="/sandbox/", name="Sandbox", extra_ld=[ld])
