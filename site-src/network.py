"""The network page. The demo's facts come from export_network.py; its answers come from the compiled rule in assets/v2/pay.js.

The tables below name the facts, sources and differences the code knows. test_network.py compares them with it."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

import faults
from case import st
from layout import BUILD, SITE, V, btn, intro, page, plate, sec, table
from start import github

DEMO = Path(__file__).resolve().parent.parent / "assets/v2/data/network_demo.json"
TITLE = "Payment authorization for AI agents – Scrumple"
DESC = "One call before an AI agent pays. Scrumple answers approve, hold or stop, with plain reasons and a signed receipt. Change a payment and watch the rule decide."
WORD = {"approve": st(True, "Approve"), "hold": st(None, "Hold"), "stop": st(False, "Stop")}


def points(*items: str) -> str:
    return '<ul class="list">' + "".join(f"<li>{i}.</li>" for i in items) + "</ul>"


def demo() -> str:
    d = json.loads(DEMO.read_text())
    sets = "".join(f'<fieldset><legend>{c["label"]}</legend>' + "".join(
        f'<label><input type="radio" name="{c["key"]}" value="{i}"{" checked" if not i else ""}>{o["text"]}</label>' for i, o in enumerate(c["options"])) + "</fieldset>" for c in d["demo"]["controls"])
    rows = [[" and ".join(r["change"]) or "Nothing changed", WORD[r["verdict"]], "<br>".join(map(escape, r["reasons"])) or "Nothing speaks against it"] for r in d["table"]]
    return f"""<div class="demo"><p class="ruling" data-answer role="status">{d["first"]["answer"]}</p>
<div class="two-up"><div class="stack"><form id="ask" class="stack" autocomplete="off" hidden><p>Try this first: pick the new account and the email together. The email explains the change, and the answer is still stop. Nothing you pick is sent anywhere.</p>{sets}<div><button class="btn sm" type="reset">Start again</button></div></form>
<div id="alone">{table(["Change", "Answer", "Why"], rows, "The same payment with one change at a time, and with the two that belong together. Answers by the Python code.")}</div>
<p class="cap">The company, the suppliers and the bills are made up. Limits: 2,500 USD a payment, and a person is asked above 1,000 USD. What the company’s records say about each choice was worked out beforehand by our Python package. The rule that weighs it is <a href="{github("engine/sdk/typescript/src/pay/decide.ts")}">the one in our TypeScript package</a>, and it runs in this page.</p></div>
<div class="tix"><article><h3>The paper it leaves</h3><div class="stack" data-paper>{d["first"]["paper"]}</div>
<div class="stack seal"><p><b>Signed receipt</b><br><span data-seal role="status">With scripts on, this page signs the paper and checks the signature.</span></p><div><button class="btn sm" type="button" data-change hidden>Change the amount on the paper</button></div>
<small data-note hidden>Signed with a key made in this page a moment ago. It shows how a receipt works and is worth nothing else.</small></div></article></div></div>
<script>(function(ask, alone){{ if(!(window.crypto && crypto.subtle)) return; const turn = (on) => {{ ask.hidden = !on; alone.hidden = on; }}; turn(true); addEventListener("load", () => turn("on" in ask.dataset)); }})(document.getElementById("ask"), document.getElementById("alone"))</script>
<details data-raw hidden><summary>See this receipt as data</summary><div class="events" tabindex="0" role="region" aria-label="The receipt as data"><pre class="code" data-json></pre></div></details>
<script type="application/json" id="demo-data">{json.dumps(d["demo"], ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")}</script></div>"""


OWNER, KNOWN = {"principal", "policy"}, {"principal", "policy", "record", "bank"}
SETTLES: list[tuple[str, set[str], set[str], str, str]] = [  # label, facts, sources, who may settle it, what does not count
    ("Account", {"account"}, {"record"}, "Your record of an account that somebody checked", "An email, an invoice, or the agent"),
    ("Approval", {"approval"}, {"principal"}, "A person who may approve", "The agent saying that somebody agreed"),
    ("Agent, kind of payment, way to pay, category, extras, plan", {"agent", "rail", "method", "category", "extras", "plan"}, OWNER, "You, as the owner, or your limits", "What the shop selected by default"),
    ("Item, quantity, amount due", {"item", "quantity", "owed"}, OWNER | {"record"}, "You, your limits, or your records of orders, deliveries and bills", "A shop page or a reminder"),
    ("Already paid", {"already_paid"}, {"bank", "record"}, "The bank, or your own payment records", "A supplier who says the bill is open"),
    ("Amount, currency, seller, bill number, and the rest", {"amount", "currency", "payee", "reference", "delivery"}, KNOWN, "You, your limits, your records or the bank", "The agent’s own account of it"),
]


def authority() -> str:
    rows = [[a, b, c] for a, _, _, b, c in SETTLES]
    return table(["Fact", "Who may settle it", "What does not count"], rows) + f"""<div class="two-up mt-l"><div class="stack"><h3>Saying is not settling</h3>
<p>A seller, a message and the agent can only say things. What they say is written down and shown to the person who decides. It confirms nothing.</p>
<p>If two sources that may both settle a fact disagree, and the payment fits one of them, a person is asked. If nobody entitled has named the seller, or for a bank transfer the account, the payment waits too.</p>
<p>A limit counts as a word about the amount. Under it, and with no bill or order on record, the amount is not questioned.</p></div>
<div class="stack"><h3>Trusting another company</h3>
<p>A seller can sign what is in the cart. A bank can sign who owns an account. You keep a list of their keys, and say for each key which facts it may settle and for which suppliers.</p>
<p>A signed statement also carries a label that says who is speaking. We ignore that label. Your list decides. <a href="{github("engine/docs/net/API.md")}">How to add a key</a></p></div></div>"""


def flow() -> str:
    steps = [
        ("The agent asks", "It sends the amount, the seller, the account and the bill. Nothing has been paid.", "→ one payment, with its own id", "Before any money"),
        ("The facts are read", "Your limits, suppliers, orders, bills and earlier payments. Also signed statements from a seller or a bank, for the facts you let their key settle.", "→ what each fact should be", "From your systems"),
        ("Scrumple answers", "Each fact is compared with whoever may settle it. If one does not fit, the payment is held for a person or stopped.", "→ approve, hold or stop, with the reasons and a receipt", "The same facts, the same answer"),
        ("Your provider pays", "After a yes, your own payment provider sends the money. Scrumple never holds it.", "→ paid, failed, or not known yet", "Only after a yes"),
        ("The bank is compared", "The bank’s entry is put beside the decision.", "→ a list of what does not fit", "Needs a bank feed"),
    ]
    li = "".join(f'<li><span class="n">{n:02}</span><div><h3>{h}</h3><p>{p}</p></div><code>{o}</code><small>{w}</small></li>' for n, (h, p, o, w) in enumerate(steps, 1))
    return f"""<figure class="eng"><div class="io"><p><b>What the agent wants</b>One payment, for one bill or order</p><p><b>What you already know</b>Limits, suppliers, orders, deliveries, earlier payments</p></div>
<ol>{li}</ol><div class="io out"><p><b>What you keep</b>A signed receipt for each decision, each tied to the one before it</p></div>
<figcaption>In watch mode, step 4 happens whatever the answer is. You read what would have been held or stopped, and turn the check on when you agree with it.</figcaption></figure>"""


def holds() -> str:
    hold = next(r for r in json.loads(DEMO.read_text())["table"] if r["verdict"] == "hold")
    return f"""<div class="two-up even"><div class="ex"><h3>What the person sees</h3>{points(
        "The amount, the seller, the account and the bill, each marked as confirmed or not", f"Why it was held, in a sentence. In the demo above: “{escape(hold['reasons'][0])}”",
        "What was checked and agrees, and who said so", "What the agent wrote, set apart and marked as unchecked", "Whether somebody has turned down the same bill before")}</div>
<div class="ex"><h3>What their answer means in the service</h3>{points(
        "A yes covers this exact payment and the problems shown. Every check then runs again. If the account has changed since, the payment stops",
        "A no is final for that payment. If the agent asks again under another name, the next person sees that it was turned down", "They have 24 hours. After that the agent has to ask again", "You can ask for two people above an amount you set",
        "The agent that asked cannot approve, and the name comes from the person’s own key or link, never from the message")}</div></div>
<p class="cap mt">Approval links and two people are part of the <a href="{github("engine/docs/net/API.md")}">service</a>. In the library your own code asks the person, and whoever can run that code can say yes under any name. The 24 hours and the final no belong to the service too. A person who says yes without looking lets a wrong payment through.</p>"""


FOUND = {  # every `Kind` in scruple/pay/model.py
    "more_than_approved": ("Too much", "The bank shows more than was approved. Shops can charge a card for more than you agreed"),
    "less_than_approved": ("Too little", "Less left than was approved, so part of a bill may still be open"),
    "wrong_account": ("Another account", "The money went somewhere other than the approved account"),
    "wrong_currency": ("Another currency", "The bank’s entry is not in the approved currency"),
    "charged_twice": ("Charged twice", "One approval, two charges"),
    "not_charged": ("Never left", "The agent says it paid, and the bank has no such entry"),
    "refund_missing": ("Refund missing", "A refund was promised, and the bank has not shown it"),
    "not_approved": ("Paid after a no", "Money moved for a payment that was held, stopped, cancelled or had failed"),
    "no_receipt": ("Nobody asked", "Money moved and there is no decision for it. Something paid without the check"),
}


def after() -> str:
    return table(["Difference", "What it means"], [list(r) for r in FOUND.values()]) + f"""<div class="two-up mt-l"><div class="stack"><h3>No reply is not a failure</h3>
<p>Sometimes a payment goes through and the reply is lost. We then write “unknown”. The money stays set aside in the budget, and the provider is asked what happened before anything is sent again.{" Exceptions that we know of are <a href=\"#open\">listed below</a>." if faults.listed()[0] else ""}</p></div>
<div class="stack"><h3>It needs the bank’s side</h3><p>These differences come from bank or card entries that you send in. Without them we only know what the agent and the provider reported. <a href="{github("engine/docs/pay/CORE.md")}">How the comparison works</a></p></div></div>"""


def formats() -> str:
    rows = [
        ["UCP checkout", "A checkout that is ready to pay", "The checkout is unsigned, and a signature inside it is not checked"],
        ["AP2, Mastercard Verifiable Intent, Visa", "Signatures checked with keys you trust. The signed limits become your limits", "Part of Visa’s message is our guess, because its fields are not public"],
        ["ACP, KYAPay", "Signatures and fields checked. They can stop a payment, never confirm one", "An ACP payment waits for a person unless you know the site as the seller’s"],
        ["x402", "Two payment schemes, judged at the most the seller can take", "EVM networks only. The wallet’s signature is not checked"],
        ["MPP", "One-time charges, and the receipt", "Sessions, subscriptions and on-chain payments are refused"],
        ["Stripe shared payment tokens", "The request that would create one", "A preview. We have never checked a token that Stripe issued"],
        ["Stripe Issuing", "The question Stripe asks while a card is being charged", "A hold is answered no, because the shop does not wait. A shop can later take more than was approved"],
        ["Bank files: ISO 20022", "Payment files, status reports and statements. Payment files are written again with only the approved payments", "Banks add rules of their own, which we do not know"],
        ["Bank files: NACHA", "Layout checked and credits read", "We write no NACHA file. Files with debits, returns or international entries are refused"],
        ["Statements: BAI2, CSV", "Entries read. BAI2 totals are checked too", "BAI2 does not name the other party"],
    ]
    return table(["Format", "What works", "What is modelled or left out"], rows, "Written from public documents, as of January 2027, and tested on examples we made ourselves. Several of these formats are drafts.") + (
        f'<p class="mt">An amount that cannot be read exactly is refused, never rounded. A receipt can also go back to the other side as a signed token. <a href="{github("engine/docs/net/CONNECT.md")}">All formats, with sources</a></p>')


def cover() -> str:
    return """<div class="prose"><p>Scrumple does not offer cover, and does not promise to pay for anyone’s loss. Nobody has a loss history for payments made by AI agents, so any price today would be a guess. We built a model that gives each decision a price and records what a guarantee would have paid. So far it has only seen simulated payments, and the network does not use it: the answers you get carry no price. It is there to find out whether such a price can be right.</p></div>"""


def still_open() -> str:
    named, rest = faults.listed()
    items = [f"<li>{t}</li>" for t in named]
    if rest:
        items.append(f"<li>{rest} smaller {'one' if rest == 1 else 'ones'}, which we do not think can lose money.</li>")
    half = -(-len(items) // 2)
    return f"""<div class="stack mt-l" id="open"><h3>Faults we know of and have not fixed</h3><p>Each comes from our own attacks in simulation and has a <a href="{github("engine/" + faults.FILES[0])}">test that fails</a> until it is fixed. Checked on 1 January 2027.</p>
<div class="two-up">{"".join(f'<ul class="list">{"".join(x)}</ul>' for x in (items[:half], items[half:]) if x)}</div></div>""" if items else ""


def limits() -> str:
    return f"""<div class="two-up">{points(
        "<b>It is no wall when it runs inside your agent.</b> An agent that holds the bank login can pay without asking. Keep the login away from it, or let your provider refuse a payment that has no good receipt",
        "<b>An approval is not a cap.</b> A shop can charge a card for more than was approved. We can only show you that it happened",
        "<b>A wrong record gives a wrong yes.</b> If the wrong account is in your supplier list, we will agree with it",
        "<b>A limit is not a price check.</b> With no bill or order on record, an amount under your limit is approved, whatever the goods are worth",
        "<b>It cannot see everything.</b> Wrong goods in the right box, or a refund that nobody asked for, pass unnoticed",
        "<b>An owner can answer as two people.</b> Whoever makes approval links could make two for themselves. Each vote records who made the link, and we do not prevent it",
        "<b>Do not cancel while you send.</b> If one process voids a payment while another is sending it, the budget can be passed. We found this in simulation and have not solved it",
        "<b>A receipt is evidence of what was decided.</b> It does not settle who is liable")}{points(
        "<b>No live provider.</b> No real bank, card network, payment provider or seller has been connected. Every payment so far was simulated",
        "<b>It is new, and we still find faults.</b> Our own attacks found more than twenty on the day it was written, and some paid twice. Apart from that one, those that could move money are repaired. Expect more, and begin in watch mode",
        "<b>It is slower than we wanted.</b> We aimed for 200 microseconds for a typical decision. The middle value was 286 to 427 in memory, and 873 to 961 with a database file. The slowest 1 in 100 took over 1,800 in memory and up to 6,900 with a file. The service gave 59 to 139 answers a second with PostgreSQL and two workers. All of it on one busy, shared machine with 4 cores",
        "<b>The service is yours to run.</b> There is no hosted version to sign up for",
        "<b>No outside group has tested it.</b> The tests, the attacks and the code come from one team")}</div>{still_open()}"""


SECTIONS = [  # id, title, lede, body. An empty body leaves the section out
    ("demo", "Change the payment", "An agent wants to pay Oskell Supply for copier paper. This is the answer, and what changes it.", demo),
    ("authority", "Who may decide what", "Each fact about a payment must agree with whoever has the right to decide it. An email can say that an account changed. It cannot change it.", authority),
    ("flow", "One payment, start to finish", "Five steps. The money moves at the fourth, and only after a yes.", flow),
    ("holds", "When a person decides", "A held payment waits. One person gets the reasons and says yes or no to that exact payment.", holds),
    ("after", "After the money moves", "An approval is not the end. The bank’s record is compared with what was decided.", after),
    ("formats", "What it can read", "Payment messages and bank files, turned into one question. None of this has been tested with a live provider.", formats),
    ("cover", "What would a guarantee cost?", "We do not offer one. We built a model to study the question.", cover),
    ("limits", "What it does not do", "", limits),
]


def network() -> str:
    top = intro("One answer before the money moves", "Your agent asks before it pays. The answer is approve, hold or stop, with the reasons in plain sentences and a signed receipt that anyone with the public key can check.",
                btn("Change a payment", "#demo", True) + btn("Start", "/start/"),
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
