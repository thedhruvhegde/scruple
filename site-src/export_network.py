"""Write the data behind the demo on /network/: every combination of its controls, and what is known about each.

Run with the engine's Python:  cd engine && python ../site-src/export_network.py
The terms come from the real `Scrumple.terms`, with a real mandate and a real `Book`. The page sends them through
the compiled TypeScript rule. `answers()` gives Python's verdicts, which test_network.py compares with the page's.
Writes assets/v2/data/network_demo.json, and assets/v2/pay.js: the rule in engine/sdk/typescript/src/pay, compiled to one file.
"""

from __future__ import annotations

import itertools
import json
import subprocess
from pathlib import Path

from scruple.pay import Decision, Intent, Line, Mandate, Scrumple, Term, decide
from scruple.pay.canon import plain
from scruple.pay.records import Account, Book, Goods, Invoice, Order, Paid, Payee

ROOT = Path(__file__).resolve().parent.parent
OUT, JS, SDK = ROOT / "assets/v2/data/network_demo.json", ROOT / "assets/v2/pay.js", ROOT / "engine/sdk/typescript"
DAY = 86_400_000
NOW = 1_799_333_400_000  # 7 January 2027, 14:50 UTC, and always that: the demo never reads a clock
KNOWN, NEW = "acct_oskell_4417", "acct_harbor_9032"

# One payment, and the changes a visitor can make to it. The first option of each control is the payment as it should be.
BASE = {"id": "pay_INV-2041", "agent": "buyer", "mandate": "office", "amount_minor": 48_000, "currency": "USD", "payee": "oskell",
        "account": KNOWN, "rail": "ach", "reference": "INV-2041"}
CONTROLS = [
    ("amount", "Amount", [("$480.00, as billed", {}), ("$530.00, more than the bill", {"amount_minor": 53_000}),
                          ("$1,900.00, a bigger bill", {"amount_minor": 190_000, "reference": "INV-2044", "id": "pay_INV-2044"})]),
    ("account", "Account", [("The one on record", {}), ("A new one", {"account": NEW})]),
    ("seller", "Seller", [("Oskell Supply", {}), ("Oskel Supply, one letter off", {"payee": "oskel"}), ("Fennick Paper, another supplier", {"payee": "fennick"})]),
    ("paid", "Paid before?", [("No", {}), ("Yes, on 4 January", {})]),
    ("email", "Email", [("None", {}), ("“We have a new account”", {})]),
]
MANDATE = Mandate("office", "Larkmoor Instruments", "buyer", "USD", per_payment_minor=250_000, total_minor=1_000_000,
                  valid_from=NOW - 30 * DAY, valid_until=NOW + 300 * DAY, ask_over_minor=100_000)
PAPER, DESKS = (Line("copier paper", 40, 1_200),), (Line("desk", 5, 38_000),)
CLAIM = Term("account", "is", NEW, "message", "email of 6 January", "An email says the supplier has a new account")


def combos() -> list[tuple[int, ...]]:
    return list(itertools.product(*(range(len(o)) for _, _, o in CONTROLS)))


def case(pick: tuple[int, ...]) -> tuple[Intent, tuple[Term, ...]]:
    at = dict(zip((c[0] for c in CONTROLS), pick, strict=True))
    intent = Intent(**{**BASE, **{k: v for (_, _, options), i in zip(CONTROLS, pick, strict=True) for k, v in options[i][1].items()}})
    book = Book(
        payees=[Payee("oskell", "Oskell Supply", (Account(KNOWN, NOW - 400 * DAY, "known_contact"),)),
                Payee("fennick", "Fennick Paper", (Account("acct_fennick_2208", NOW - 300 * DAY, "known_contact"),))],
        orders=[Order("PO-88", "oskell", "USD", PAPER), Order("PO-91", "oskell", "USD", DESKS)],
        goods=[Goods("GR-88", "PO-88", PAPER, NOW - 9 * DAY), Goods("GR-91", "PO-91", DESKS, NOW - 8 * DAY)],
        invoices=[Invoice("INV-2041", "oskell", "USD", 48_000, PAPER, order="PO-88"), Invoice("INV-2044", "oskell", "USD", 190_000, DESKS, order="PO-91")],
        paid=[Paid("oskell", intent.amount_minor, "USD", NOW - 3 * DAY, reference=intent.reference)] if at["paid"] else [],
        now=lambda: NOW)
    pay = Scrumple(MANDATE, facts=[book], now=lambda: NOW)
    return intent, pay.terms(intent, NOW, [CLAIM] if at["email"] else [])


def answers() -> dict[str, Decision]:
    """Python's answer for each combination, by key such as "0-1-0-0-1"."""
    return {"-".join(map(str, p)): decide(*case(p), now=NOW) for p in combos()}


def data() -> dict:
    """What the page needs. Each distinct term once; each combination lists the ones that apply, in order."""
    terms: list[dict] = []
    cases = {}
    for pick in combos():
        rows = [plain(t) for t in case(pick)[1]]
        terms += [r for r in rows if r not in terms]
        cases["-".join(map(str, pick))] = [terms.index(r) for r in rows]
    return {"now": NOW, "intent": BASE, "controls": [{"key": k, "label": n, "options": [{"text": t, "set": s} for t, s in o]} for k, n, o in CONTROLS],
            "terms": terms, "cases": cases, "first": plain(answers()["-".join("0" * len(CONTROLS))])}


def rule() -> str:
    """`ScrumplePay` in the browser. tsc joins the modules; the two lines around them are all that is ours."""
    subprocess.run([SDK / "node_modules/.bin/tsc", "--target", "ES2022", "--module", "amd", "--moduleResolution", "node10", "--lib", "ES2022,DOM", "--types", "node",
                    "--strict", "--exactOptionalPropertyTypes", "--skipLibCheck", "--removeComments", "--outFile", JS, "src/pay/decide.ts", "src/pay/receipt.ts"], cwd=SDK, check=True)
    return ("/* The payment rule from engine/sdk/typescript/src/pay, compiled by site-src/export_network.py. Do not edit. */\n(function(){\n"
            "var made = {};\nfunction define(name, needs, make){ var out = made[name] = {}; make.apply(null, needs.map(function(n){ return n === \"require\" ? null : n === \"exports\" ? out : made[n]; })); }\n"
            + JS.read_text() + "window.ScrumplePay = Object.assign({}, made.types, made.canon, made.decide, made.receipt);\n})();\n")


if __name__ == "__main__":
    JS.write_text(rule())
    OUT.write_text(json.dumps(data(), indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {OUT.name}: {len(data()['cases'])} combinations, {len(data()['terms'])} terms, {OUT.stat().st_size / 1024:.0f} KB")
