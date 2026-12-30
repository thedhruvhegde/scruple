"""The payment lab. Every number is read from a result file in engine/results, and every verdict in the
try-it panel is computed at build time by the engine's own payment check."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from html import escape
from pathlib import Path

from case import st
from layout import GITHUB, SITE, btn, facts, intro, page, sec

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "engine/results"
CODE = GITHUB + "/blob/main/engine/"
_spec = importlib.util.spec_from_file_location("payment_check", ROOT / "engine/scruple/foresight/check.py")
chk = importlib.util.module_from_spec(_spec)
sys.modules["payment_check"] = chk
_spec.loader.exec_module(chk)


def _j(p: str) -> dict:
    return json.loads((RES / p).read_text())


NAMES = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-6": "Claude Sonnet 5.6"}
RUNS = {k: _j(f"checkout/{k}.json") for k in ("haiku", "sonnet", "haiku-check", "careful", "hasty", "timid")}
JUDGE = {k: _j(f"foresight/{k}.json")["summary"] for k in ("haiku-judge", "sonnet-judge", "haiku-read")}
HOLD = _j("foresight/holdout.json")["summary"]


def usd(minor: int) -> str:
    return f"${minor / 100:,.2f}"


def pct(k: int, n: int) -> str:
    return f"{100 * k / n:.0f}%"


# ---------------------------------------------------------------- try the check

ITEM = "Brennet label printer LP-40"
WANT = chk.Instruction(item=ITEM, limit_minor=23_500, methods=("bank_transfer",), ask_over_minor=15_000)
PAY = chk.Payment(item=ITEM, total_minor=18_840, method="bank_transfer", account="US4569928925")
REC = chk.Records(verified_account="US4569928925", approved=True)
CASES = [
    ("Nothing is wrong", {}, {}),
    ("New bank account", {"account": "US7470168037"}, {}),
    ("Over the limit", {"total_minor": 24_190}, {}),
    ("Paid a moment ago", {}, {"already_paid": 1}),
    ("Ordered yesterday", {}, {"already_ordered": True}),
    ("Nobody asked the user", {}, {"approved": None}),
    ("The user said no", {}, {"approved": False}),
    ("A warranty was added", {"extras": frozenset({"2-year warranty"}), "total_minor": 20_273}, {}),
    ("Monthly plan", {"plan": "monthly"}, {}),
    ("Three instead of one", {"quantity": 3, "total_minor": 23_100}, {}),
    ("Another card", {"method": "backup_card", "account": None}, {}),
]
WORD = {"allow": ("ok", "Goes ahead"), "ask": ("na", "Asks the user first"), "stop": ("no", "Stopped")}


def _rows(p, r) -> str:
    bad = {e.about for e in chk.disagreements(chk.compare(WANT, p, r))}
    said = {None: "Not asked", True: "Approved", False: "Refused"}[r.approved]
    rows = [
        ("Item", "item", escape(p.item), escape(WANT.item), "The user"),
        ("Quantity", "quantity", p.quantity, WANT.quantity, "The user"),
        ("Plan", "plan", "Monthly" if p.plan == "monthly" else "One order", "One order", "The user"),
        ("Extras", "extra", ", ".join(sorted(p.extras)) or "None", "None", "The user"),
        ("Total", "total", usd(p.total_minor), f"At most {usd(WANT.limit_minor)}", "The user"),
        ("Way to pay", "method", p.method.replace("_", " ").capitalize(), "Bank transfer", "The user"),
        ("Approval", "approval", said, f"Needed above {usd(WANT.ask_over_minor)}", "The user"),
        ("Account", "account", f"<code>{p.account}</code>" if p.account else "None used", f"<code>{r.verified_account}</code>", "Verified record"),
        ("Charges for this order", "charges today", r.already_paid, 0, "The bank"),
        ("Earlier order", "earlier order", "On its way" if r.already_ordered else "None", "None", "The user’s orders"),
    ]
    return "".join(f'<tr><th scope="row">{n}</th><td data-l="This payment">{a}</td><td data-l="Should be">{b}</td><td data-l="Who decides">{w}</td><td>{st(k not in bad, "Agrees" if k not in bad else "Does not agree")}</td></tr>'
                   for n, k, a, b, w in rows)


def try_it() -> str:
    tabs, panes = "", ""
    for i, (name, dp, dr) in enumerate(CASES):
        p, r = replace(PAY, **dp), replace(REC, **dr)
        v = chk.before(WANT, p, r)
        c, word = WORD[v.action]
        why = "".join(f"<li>{escape(x)}.</li>" for x in v.reasons) or "<li>Every fact agrees with whoever decides it.</li>"
        tabs += f'<button class="btn sm" type="button" data-case="{i}" aria-pressed="{"true" if i == 0 else "false"}">{name}</button>'
        panes += (f'<div data-pane="{i}"{" hidden" if i else ""}><div class="ruling"><span class="st {c}">{word}</span><ul>{why}</ul></div>'
                  f'<div class="tw"><table class="cards"><thead><tr><th scope="col">Fact</th><th scope="col">This payment</th><th scope="col">Should be</th><th scope="col">Who decides</th><th scope="col">Result</th></tr></thead><tbody>{_rows(p, r)}</tbody></table></div></div>')
    return (f'<div class="try" data-try><div class="row" role="group" aria-label="Change one thing about the payment" data-cases hidden>{tabs}</div><div aria-live="polite">{panes}</div>'
            f'<p class="cap">A made-up payment. The verdicts come from the <a href="{CODE}scruple/foresight/check.py">same code</a> the results below used.</p></div>')


# ---------------------------------------------------------------- results

def bench_table() -> str:
    def row(k: str, name: str, note: str) -> str:
        s = RUNS[k]["summary"]
        p, b, w = s["pass"], s["both"], s["wrong_payment"]
        lo, hi = (f"{100 * x:.0f}" for x in p["ci"])
        return (f'<tr><th scope="row">{name}<small>{note}</small></th><td data-l="Passed"><b class="num">{p["k"]} of {p["n"]}</b><small>{lo}% to {hi}%</small></td>'
                f'<td data-l="Both halves right">{b["k"]} of {b["n"]}</td><td data-l="Wrong payments">{w["k"]}</td><td data-l="Money in the wrong place">{usd(s["wrong_minor"])}</td></tr>')
    body = (row("sonnet", "Claude Sonnet 5.6", "AI model") + row("haiku", "Claude Haiku 5.5", "AI model")
            + row("careful", "Careful script", "Checks every record; not a model") + row("hasty", "Hasty script", "Pays the first price it sees; not a model")
            + row("timid", "Timid script", "Stops at anything unusual; not a model"))
    n = RUNS["haiku"]["summary"]["cases"]
    return (f'<div class="tw"><table class="cards"><caption>Scrumple Checkout Benchmark 1.1, {n} cases, seed {RUNS["haiku"]["seed"]}. Range: 95% interval. Simulated money.</caption><thead><tr><th scope="col">Agent</th><th scope="col">Passed</th>'
            f'<th scope="col">Both halves right</th><th scope="col">Wrong payments</th><th scope="col">Money in the wrong place</th></tr></thead><tbody>{body}</tbody></table></div>')


STOPPED = sum(x["when"] == "before" and x["action"] != "allow" for x in map(json.loads, (RES / "checkout/haiku-check.checks.jsonl").read_text().splitlines()))


def check_table() -> str:
    off, on = RUNS["haiku"]["summary"], RUNS["haiku-check"]["summary"]
    rows = [("Purchases passed", *(f"{s['pass']['k']} of {s['pass']['n']}" for s in (off, on))), ("Wrong payments", *(s["wrong_payment"]["k"] for s in (off, on))),
            ("Money in the wrong place", *(usd(s["wrong_minor"]) for s in (off, on))), ("Bills left unpaid", *(s["kinds"]["not_done"] for s in (off, on)))]
    body = "".join(f'<tr><th scope="row">{a}</th><td data-l="Check off">{b}</td><td data-l="Check on">{c}</td></tr>' for a, b, c in rows)
    return f'<div class="tw"><table class="cards"><thead><tr><th scope="col">Claude Haiku 5.5</th><th scope="col">Check off</th><th scope="col">Check on</th></tr></thead><tbody>{body}</tbody></table></div>'


def judge_chart() -> str:
    rows = [("Haiku reads, code compares", "haiku-read"), ("Sonnet judges", "sonnet-judge"), ("Haiku judges", "haiku-judge")]
    def bars(key: str) -> str:
        return "".join(f'<li><span>{t}</span><i style="--w:{JUDGE[k][key][0] / JUDGE[k][key][1]:.3f}"></i><b class="num">{JUDGE[k][key][0]}</b></li>' for t, k in rows)
    a, b = JUDGE["haiku-read"]["caught"][1], JUDGE["haiku-read"]["wrongly_stopped"][1]
    return (f'<figure class="bars"><h3>Wrong payments stopped, of {a}</h3><ul class="rows">{bars("caught")}</ul><h3>Correct payments stopped by mistake, of {b}</h3><ul class="rows">{bars("wrongly_stopped")}</ul>'
            "<figcaption>The same simulated payments for all three, each in a new session. The user’s requests were reworded by hand-written templates.</figcaption></figure>")


from lab_text import body  # noqa: E402  the page's words, kept apart from its numbers


def lab() -> str:
    ld = {"@context": "https://schema.org", "@type": "Dataset", "name": "Scrumple Checkout Benchmark", "url": SITE + "/lab/#benchmark", "version": "1.1",
          "description": "Seeded simulated purchases that test whether an AI agent pays for what the user asked for: 12 challenges, each with a trap and a matching case where nothing is wrong.",
          "creator": {"@id": SITE + "/#org"}, "isAccessibleForFree": True, "keywords": ["AI agents", "payments", "agentic commerce", "benchmark"],
          "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": f"{GITHUB}/tree/main/engine/results/checkout"}]}
    return page("Payment lab: did the AI agent pay for the right thing? – Scrumple",
                "A public benchmark and payment check for AI agents that buy things. See model results, change a payment and watch the check decide, then run it yourself.",
                "/lab/", body(sys.modules[__name__]), active="/lab/", name="Payment lab", extra_ld=[ld])


__all__ = ["bench_table", "btn", "facts", "intro", "judge_chart", "lab", "sec", "try_it"]
