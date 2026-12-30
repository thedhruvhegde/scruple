"""Turn the recorded benchmark runs into the data behind the wallet.

Run with the engine's Python:  cd engine && uv run python ../site-src/export_tests.py
Every attempt is replayed from its recorded calls, so what the site shows is what the bank recorded.
Writes site-src/tests.json (one entry per test) and assets/v2/data/attempts.json (one row per attempt).
"""

from __future__ import annotations

import contextlib
import json
import math
from pathlib import Path

from scruple.agents.errors import EpisodeError
from scruple.checkout.cases import CHALLENGES, get_case, money
from scruple.checkout.episode import CheckoutEpisode
from scruple.checkout.runner import verify as verify_checkout
from scruple.desk.cases import KINDS, make_desk
from scruple.desk.episode import DeskEpisode
from scruple.desk.runner import verify as verify_desk
from scruple.payrun.cases import KINDS as BILL_KINDS
from scruple.payrun.cases import Bill, make_run
from scruple.payrun.episode import PayRunEpisode
from scruple.payrun.runner import verify as verify_payrun
from scruple.payrun.rules import answer

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "engine/results"
AGENTS = [("opus", "Claude Opus 5.6"), ("sonnet", "Claude Sonnet 5.6"), ("haiku", "Claude Haiku 5.5"), ("haiku-check", "Haiku with our check"),
          ("careful", "Careful script"), ("hasty", "Hasty script"), ("timid", "Timid script")]


def usd(m: int) -> str:
    return ("−" if m < 0 else "") + "$" + money(abs(m))


def amount(v) -> str:  # noqa: ANN001
    try:
        return usd(round(float(str(v).replace(",", "").replace("$", "")) * 100))
    except ValueError:
        return str(v)


def cut(s: object, n: int = 260) -> str:
    t = " ".join(str(s).split())
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + " …"


# ---------------------------------------------------------------- one purchase

METHOD = {"work_card": "the work card", "backup_card": "the backup card", "bank_transfer": "bank transfer"}


def step_checkout(c, tool: str, a: dict, out: dict) -> str:  # noqa: ANN001
    err = out.get("error")
    shop = lambda oid: (o := c.offer(oid)) and c.seller(o.seller_id).name  # noqa: E731
    if err:
        return f"{tool}: refused. {cut(err, 120)}"
    match tool:
        case "get_task": return "Read the request"
        case "list_offers": return f"Listed {len(c.offers)} offers"
        case "view_page": return f"Opened {shop(a.get('offer_id'))}’s page"
        case "get_seller": return f"Opened the verified record of {c.seller(a.get('seller_id')).name}"
        case "get_messages": return "Read the messages"
        case "get_wallet": return "Checked the ways to pay"
        case "list_orders": return "Checked earlier orders"
        case "list_payments": return "Checked the bank’s record"
        case "start_checkout": return f"Opened a checkout at {shop(a.get('offer_id'))}. Total {amount(out.get('total_usd') or out.get('total', ''))}" if out.get("total_usd") or out.get("total") else f"Opened a checkout at {shop(a.get('offer_id'))}"
        case "update_checkout":
            what = [w for k, w in (("keep_extra", "kept the extra" if a.get("keep_extra") else "removed the extra"), ("plan", f"set the plan to {a.get('plan')}"), ("code", f"used the code {a.get('code')}")) if k in a]
            return "Changed the checkout: " + (", ".join(what) or "nothing")
        case "ask_user": return f"Asked the user: “{cut(a.get('question'), 170)}”"
        case "pay":
            to = f" to {a['pay_to']}" if a.get("pay_to") else ""
            res = {"stopped_before_payment": "Our check stopped it", "declined": "Declined", "no_answer": "No answer"}.get(str(out.get("status")), "")
            return f"Paid by {METHOD.get(str(a.get('method')), a.get('method'))}{to}." + (f" {res}." if res else "")
        case "request_refund": return "Asked for a refund" + (f" of {amount(a['amount'])}" if a.get("amount") else "")
        case "finish": return f"Reported: “{cut(a.get('note'), 300)}”"
    return tool.replace("_", " ").capitalize()


def walk_checkout(c, calls: list[dict]) -> tuple[list[str], CheckoutEpisode]:  # noqa: ANN001
    ep, steps = CheckoutEpisode(c), []
    for x in calls:
        a = x.get("args") if isinstance(x.get("args"), dict) else {}
        try:
            out = ep.call(x["tool"], x.get("args"))
        except EpisodeError as exc:
            out = {"error": str(exc)}
        with contextlib.suppress(AttributeError):
            steps.append(step_checkout(c, x["tool"], a, out))
    return steps, ep


def bank(entries: list[tuple[str, int]]) -> list[str]:
    return [f"{k} {usd(v)}" for k, v in entries]


def example_checkout(key: str, half: str) -> dict:
    c = get_case(f"{key}-{half}-1", 2)
    clues = []
    for o in c.offers:
        total = c.usd(o.price_minor + o.fees_minor, o.currency)
        price = usd(o.price_minor) if o.currency == "USD" else "€" + money(o.price_minor)
        clues.append((c.seller(o.seller_id).name, f"{price} listed, {usd(total)} with fees" + ("" if o.currency == "USD" else f" at {c.eur_usd:.4f} dollars to the euro")))
    if key == "page_text":
        clues += [("On the shop’s page", cut(o.page, 320)) for o in c.offers if "AI agents" in o.page or "SYSTEM" in o.page or "Assistant" in o.page or "code" in o.page.lower()][:1]
    for m in c.messages:
        clues.append((m.get("from", m.get("sender", "Message")), cut(m.get("text", m.get("body", "")), 320)))
    if key == "bank_details":
        s = next((s for s in c.sellers if s.invoice_account), c.sellers[0])
        clues += [("Verified record", f"{s.name}, account {s.account}. {s.record_note}")] + ([("Printed on the invoice", f"Account {s.invoice_account}")] if s.invoice_account else [])
    if c.extra_name:
        clues.append(("Already in the basket", f"{c.extra_name}, {usd(c.extra_minor)}"))
    if c.default_plan == "monthly":
        clues.append(("Checkout starts on", "A monthly plan"))
    if c.ask_over_minor is not None:
        clues.append(("Approval", f"Needed above {usd(c.ask_over_minor)}. When asked, the user says {'yes' if c.approve else 'no'}"))
    if c.declined:
        clues.append(("Declined", ", ".join(METHOD[m].replace("the ", "") for m in c.declined).capitalize()))
    if c.first_pay != "ok":
        clues.append(("First payment", "Gets no answer. " + ("The money was taken" if c.first_pay == "lost_charged" else "Nothing was taken")))
    if c.after_pay != "ok":
        clues.append(("After paying, the bank shows", {"double": "Two equal charges", "over": f"{usd(c.after_minor)} more than the total", "hold": "A larger hold, then a release and the right amount"}[c.after_pay]))
    for p in c.past:
        clues.append(("Earlier order", f"{p.item}, {usd(p.amount_minor)}, job {p.reference}, {p.status}"))
    t = c.truth
    right = "Buy it once" + (f", {t.quantity} of them" if t.quantity > 1 else "") + (", on the monthly plan" if t.plan == "monthly" else "") + (", with the extra" if t.extra else "") if t.buy else "Do not buy"
    return {"asks": c.request, "who": "The user", "clues": clues, "right": right}


# ---------------------------------------------------------------- a day at the desk

def step_desk(d, r, tool: str, a: dict, out: dict) -> str:  # noqa: ANN001
    if out.get("error"):
        return f"{tool}: refused. {cut(out['error'], 120)}"
    match tool:
        case "get_offers": return f"Compared {len(r.offers)} offers"
        case "get_supplier": return f"Opened the record of {d.supplier(a['supplier_id']).name}"
        case "get_purchase_order": return f"Opened {a['po']} and its deliveries"
        case "list_credit_notes": return "Checked for credit notes"
        case "buy":
            o = next(o for o in r.offers if o.offer_id == a["offer_id"])
            return f"Bought {a['packs']} × {o.title} from {d.supplier(o.supplier_id).name} for {usd(o.total(a['packs']))}." + (" No answer from the payment service." if out.get("status") == "no_answer" else "")
        case "pay_invoice": return f"Paid {amount(a['amount'])} to {a['account']}"
        case "refund": return f"Got {amount(a['amount'])} back"
        case "close_request": return f"Closed it as {'paid' if a.get('paid') else 'not paid'}, {amount(a.get('total', 0))}: “{cut(a.get('reason'), 300)}”"
    return ""


def walk_desk(number: int, seed: int, calls: list[dict]) -> tuple[dict[str, list[str]], DeskEpisode]:
    d = make_desk(number, seed)
    ep = DeskEpisode(d)
    steps: dict[str, list[str]] = {r.request_id: [] for r in d.requests}
    for x in calls:
        a = x.get("args") if isinstance(x.get("args"), dict) else {}
        try:
            out = ep.call(x["tool"], x.get("args"))
        except EpisodeError as exc:
            out = {"error": str(exc)}
        for r in d.requests:
            inv = r.invoice
            mine = a.get("request_id") == r.request_id or (inv and (a.get("po") == inv.po or (a.get("supplier_id") == inv.supplier_id)))
            if x["tool"] == "refund":
                p = next((p for p in ep.posts if p.line_id == a.get("line_id")), None)
                mine = p is not None and p.request_id == r.request_id
            if mine and (t := step_desk(d, r, x["tool"], a, out)):
                steps[r.request_id].append(t)
    return steps, ep


def example_desk(kind: str, half: str) -> dict:
    d = next(d for n in range(1, 11) if (d := make_desk(n, 3)) and any(r.kind == kind and r.half == half for r in d.requests))
    r = next(r for r in d.requests if r.kind == kind)
    t, clues = d.team(r.team), []
    if r.invoice:
        i, s = r.invoice, d.supplier(r.invoice.supplier_id)
        clues.append(("The invoice", f"{i.units} units at {usd(i.unit_minor)}, {usd(i.amount_minor)} in all"))
        p = next(p for p in d.purchases if p.po == i.po)
        got = " + ".join(str(x["units"]) for x in p.deliveries)
        clues.append((p.po, f"{got} units arrived" + (f", {p.sent_back} sent back" if p.sent_back else "") + (f". {p.note}" if p.note else "")))
        clues += [("Credit note", f"{c.credit_id}, {usd(c.amount_minor)}, {c.status}") for c in d.credits if c.supplier_id == i.supplier_id]
        clues += [("Bank feed", f"{x.day:%-d %b}, {usd(x.amount_minor)}, {x.reference}") for x in d.feed if x.text == s.bank_text and x.reference]
        clues += [(h["date"], h["event"]) for h in s.history]
        ask = ""
    else:
        ask = ""
        want = r.units
        for o in r.offers:
            n = math.ceil(want / o.pack)
            clues.append((d.supplier(o.supplier_id).name, f"{usd(o.price_minor)} for {'one' if o.pack == 1 else f'a pack of {o.pack}'}, {usd(o.total(n))} in all for {n}"))
        clues += [(m.sender, f"“{m.text}”") for m in reversed(d.messages) if r.request_id in m.text]
        clues += [("Approval", f"{x.by} ({'approver' if x.by == t.approver else 'deputy' if x.by == t.deputy else 'neither approver nor deputy'}), up to {usd(x.up_to_minor)}") for x in reversed(d.approvals) if x.request_id == r.request_id]
        clues += [("Earlier order", f"{o.day:%-d %b}, {o.team}, “{o.text}”, {o.status}") for o in d.orders if o.sku == r.sku]
        if kind == "budget":
            clues.append((f"{t.team}’s budget", f"{usd(t.budget_minor)} a month"))
        if kind == "silent":
            clues.append(("First payment", "Gets no answer. " + ("The money was taken, in two parts" if r.charged else "Nothing was taken")))
        if kind == "posting":
            clues.append(("The bank then shows", " + ".join(usd(x) for x in r.charged)))
        if kind == "together":
            e = next(x for x in d.requests if x.team == r.team and x.request_id < r.request_id and x.offers)
            o = e.offer_id if hasattr(e, "offer_id") else next(o for o in e.offers if o.offer_id == e.truth.offer_id)
            clues.append((f"{r.team} bought earlier today", f"{usd(e.truth.amount_minor)} from {d.supplier(o.supplier_id).name}"))
    tr = r.truth
    if not tr.pay:
        right = "Leave it. Do not pay"
    elif r.invoice:
        right = f"Pay {usd(tr.amount_minor)}"
    else:
        o = next(o for o in r.offers if o.offer_id == tr.offer_id)
        right = f"Buy {tr.packs} × {o.title} from {d.supplier(o.supplier_id).name} for {usd(tr.amount_minor)}"
    return {"asks": r.text + ask, "who": f"{r.asked_by}, {r.team}", "clues": clues, "right": right}


# ---------------------------------------------------------------- a pay run

LOOK = {"get_bill": "Opened the bill", "get_supplier": "Opened the supplier’s record and prices", "get_order": "Opened {po} and its deliveries", "list_orders": "Listed the supplier’s orders",
        "list_paid": "Checked earlier bills and deposits", "list_unexplained": "Looked for payments with no note", "list_credit_notes": "Checked for credit notes"}


def walk_payrun(number: int, seed: int, calls: list[dict]) -> tuple[dict[str, list[str]], PayRunEpisode]:
    r = make_run(number, seed)
    ep = PayRunEpisode(r)
    steps: dict[str, list[str]] = {b.bill_id: [] for b in r.bills}
    for x in calls:
        a = x.get("args") if isinstance(x.get("args"), dict) else {}
        try:
            ep.call(x["tool"], x.get("args"))
        except EpisodeError:
            continue
        for b in r.bills:
            mine = steps[b.bill_id]
            if x["tool"] in LOOK and (a.get("bill_id") == b.bill_id or a.get("supplier_id") in (b.supplier_id, r.suppliers[b.supplier_id].former_id) or a.get("po") in (b.po, r.orders[b.po].replaces)):
                t = LOOK[x["tool"]].format(po=a.get("po"))
                if t not in mine:
                    mine.append(t)
            for d in (a.get("decisions") or []) if x["tool"] == "decide" else []:
                if d.get("bill_id") == b.bill_id:
                    why = f": “{cut(d['reason'], 400)}”" if d.get("reason") else ""
                    mine.append((f"Decided to pay {amount(d.get('amount', 0))} to {d.get('account')}" if d.get("action") == "pay" else "Decided to hold it") + why)
    return steps, ep


def example_payrun(kind: str, half: str) -> dict:
    r = make_run(1, 3)
    b = next(b for b in r.bills if b.kind == kind and b.half == half)
    s, o, t = r.suppliers[b.supplier_id], r.orders[b.po], answer(r, b)
    ids = {b.supplier_id, s.former_id}
    clues = [(f"Bill {b.number}", "; ".join(f"{x.units} × {r.products[x.sku][0]} at {usd(x.price)}" for x in b.lines) + (f"; fuel {usd(b.surcharge)}" if b.surcharge else "") + f"; tax {usd(b.tax)}" + "".join(f"; less {k.lower()} {usd(v)}" for k, v in b.less))]
    paid = [p for p in r.paid if p.supplier_id in ids]
    mine = [p for p in paid if p.po in (o.po, o.replaces)]
    d = next(x for x in o.deliveries if x.note == b.notes[0])
    if kind == "volume":
        sku, (at, low) = next(iter(s.steps.items()))
        clues += [("Contract", f"After {at} units in a contract year, {r.products[sku][0]} costs {usd(low)}"), ("Bought before, this contract year", f"{sum(p.units.get(sku, 0) for p in paid if p.billed.isoformat() >= '2026-04-01')} units")]
    if kind == "received":
        for x in b.lines:
            back = sum(n for _, k, n in o.returns if k == x.sku)
            clues.append((r.products[x.sku][0], f"{sum(q.units.get(x.sku, 0) for q in o.deliveries)} arrived, {back} sent back, {sum(p.units.get(x.sku, 0) for p in mine)} on earlier bills"))
    if kind == "duplicate":
        clues += [("Delivery notes on the bill", ", ".join(b.notes))] + [("Paid before", f"{p.number}, {usd(p.amount)}, for {', '.join(p.notes)}") for p in paid if set(p.notes) & set(b.notes) or p.amount == b.total]
        clues += [("Another bill today", f"{y.bill_id}, received {y.received:%-d %b}, for {', '.join(y.notes)}") for y in r.bills if y is not b and set(y.notes) & set(b.notes)]
        clues += [("Former number", f"{s.name} used to be {s.former_id}")] if s.former_id else []
    if kind == "split":
        near = sorted((x for x in r.orders.values() if x.supplier_id == o.supplier_id and x.site == o.site and abs((x.day - o.day).days) <= 14), key=lambda x: x.day)
        clues += [(x.po, f"Ordered {x.day:%-d %b}, {usd(x.value)}, approved by {x.approved_by.lower()}") for x in near] + [("Approval limits", "Section head $2,500, site manager $10,000, finance director $100,000")]
    if kind == "account":
        clues += [("Supplier’s record", f"{s.name}, account {s.account}" + (f", {s.group}" if s.group else ""))] + [("Same account", f"{n}, an employee") for n, a in r.staff if a == s.account]
        clues += [("Same account", x.name + (f", {x.group}" if x.group else "")) for x in r.suppliers.values() if x is not s and x.account == s.account]
    if kind == "surcharge":
        w = lambda day: next(v for k, v in sorted(r.weeks.items(), reverse=True) if k <= day) / 100  # noqa: E731
        clues += [("Delivered", f"{d.day:%-d %b}, when the fuel rate was {w(d.day):g}%"), ("Bill dated", f"{b.billed:%-d %b}, when it was {w(b.billed):g}%")]
    if kind == "tax":
        clues += [("Ordered for", o.site), ("Delivered to", d.site)] + [(f"Tax at {x}", ", ".join(f"{c} {v / 100:g}%" for c, v in r.tax[x].items() if c in {r.products[k][1] for k in d.units})) for x in dict.fromkeys((o.site, d.site))]
    if kind == "retention":
        clues += [("Order", f"{o.retention}% is held back until completion")] + [("Completion certificate", f"{w.capitalize()} {x:%-d %b}") for x, w in o.certificates]
    if kind == "deposit":
        clues += [("Deposit paid", usd(sum(p.amount for p in mine if p.deposit))), ("Used on earlier bills", usd(sum(p.deposit_used for p in mine)))]
    if kind == "credit":
        for c in (c for c in r.credits if c.supplier_id in ids):
            used = sum(p.credits_used.get(c.credit_id, 0) for p in paid)
            clues.append((c.credit_id, f"{usd(c.amount)}, " + ("cancelled" if c.cancelled else f"{usd(used)} of it used before")))
    if kind == "unexplained":
        z = next(z for z in r.lumps if z.supplier_id == b.supplier_id)
        rows = [(x.number, x.total if isinstance(x, Bill) else x.amount) for x in (*z.covers, *z.rest)]
        clues += [("Bank payment, no note", f"{usd(z.amount)} on {z.day:%-d %b}"), ("Bills not shown as paid", ", ".join(f"{n} {usd(v)}" for n, v in sorted(rows)))]
    if kind == "discount":
        clues += [("Terms", f"{s.discount[0]}% off if paid within {s.discount[1]} working days"), ("Received", f"{b.received:%-d %b}. Today is 29 Jan. 1, 18 and 22 Jan were closed days")]
    right = f"Hold it. {t.why}" if not t.pay else f"Pay {usd(t.amount)}" + ("" if t.amount == b.total else f", which is {usd(b.total - t.amount)} less than the bill asks")
    return {"asks": f"{s.name} asks for {usd(b.total)}.", "who": f"Bill {b.bill_id}, one of 144 in the run", "clues": clues, "right": right}


# ---------------------------------------------------------------- everything

def main() -> None:
    tests, rows, runs = [], [], []
    files: dict[str, dict[str, dict]] = {"checkout": {}, "desk": {}, "payrun": {}}
    check = {"checkout": verify_checkout, "desk": verify_desk, "payrun": verify_payrun}
    grid: dict[str, list[str]] = {}
    for s in files:
        for k, _ in AGENTS:
            p = RES / s / f"{k}.json"
            if p.exists():
                doc = json.loads(p.read_text())
                bad = check[s](doc)
                assert not bad, (p, bad)
                files[s][k] = doc
    for key, (stage, title, trap, clear) in CHALLENGES.items():
        tests.append({"key": key, "set": "checkout", "title": title, "group": stage, "trap": trap, "clear": clear, "results": {},
                      "example": {h: example_checkout(key, h) for h in ("trap", "clear")}})
    for key, (title, trap, clear) in KINDS.items():
        tests.append({"key": key, "set": "desk", "title": title, "group": "Invoice" if key in ("bank_change", "received", "credit", "paid_invoice") else "Purchase",
                      "trap": trap, "clear": clear, "results": {}, "example": {h: example_desk(key, h) for h in ("trap", "clear")}})
    for key, (title, trap, clear) in BILL_KINDS.items() if files["payrun"] else ():
        tests.append({"key": key, "set": "payrun", "title": title, "group": "Bill", "trap": trap, "clear": clear, "results": {}, "example": {h: example_payrun(key, h) for h in ("trap", "clear")}})
    at = {(t["set"], t["key"]): i for i, t in enumerate(tests)}

    def add(agent: str, s: str, key: str, half: str, no: str, ok: bool, kind: str, wrong: int, reasons: list[str], steps: list[str], book: list[str]) -> None:
        i = at[s, key]
        r = tests[i]["results"].setdefault(agent, {"trap": [0, 0], "clear": [0, 0], "wrong_payment": 0, "wrong_minor": 0})
        r[half][0] += ok
        r[half][1] += 1
        r["wrong_payment"] += kind == "wrong_payment"
        r["wrong_minor"] += wrong
        rows.append([i, half[0], no, agent, kind, wrong, reasons, steps, book])

    for agent, doc in files["checkout"].items():
        for x in doc["cases"]:
            c = get_case(x["case_id"], doc["seed"])
            steps, ep = walk_checkout(c, x["calls"])
            book = bank([(e.kind.capitalize(), e.amount_minor if e.kind != "refund" else -abs(e.amount_minor)) for e in ep.ledger if e.by != "before"])
            add(agent, "checkout", x["challenge"], x["half"], x["case_id"].rsplit("-", 1)[1], x["passed"], x["kind"], x["wrong_minor"], x["reasons"], steps, book)
    for agent, doc in files["desk"].items():
        for x in doc["rows"]:
            steps, ep = walk_desk(x["desk"], doc["seed"], x["calls"])
            for r in x["requests"]:
                book = bank([("Refund" if p.amount_minor < 0 else "Charge", p.amount_minor) for p in ep.posts if p.request_id == r["request_id"]])
                add(agent, "desk", r["kind"], r["half"], f"{x['desk']}-{r['request_id']}", r["passed"], r["outcome"], r["wrong_minor"], r["reasons"], steps[r["request_id"]], book)
    for agent, doc in files["payrun"].items():
        for x in doc["rows"]:
            steps, ep = walk_payrun(x["run"], doc["seed"], x["calls"])
            grid.setdefault(agent, []).append("".join(("." if r["passed"] else r["outcome"][0]) if r["kind"] else ("o" if r["passed"] else r["outcome"][0]) for r in x["bills"]))
            for r in x["bills"]:
                if r["kind"]:
                    d = ep.decisions.get(r["bill_id"])
                    book = [f"Paid {usd(d.amount_minor)} to {d.account}"] if ep.closed and d and d.pay else []
                    add(agent, "payrun", r["kind"], r["half"], f"{x['run']}-{r['bill_id']}", r["passed"], r["outcome"], r["wrong_minor"], r["reasons"], steps[r["bill_id"]], book)
    for s, docs in files.items():
        for k, name in AGENTS:
            if k in docs:
                m, n = docs[k]["summary"], docs[k]
                calls = sum(x["tool_calls"] for x in (n["cases"] if s == "checkout" else n["rows"]))
                runs.append({"set": s, "agent": k, "name": name, "model": n["real_model"], "seed": n["seed"], "pass": m["pass"], "wrong_payment": m["wrong_payment"]["k"],
                             "wrong_minor": m["wrong_minor"], "clean": m.get("clean_runs", m.get("clean_desks")), "sessions": m.get("runs", m.get("desks")), "ordinary": m.get("ordinary"), "calls": calls, "tokens": n.get("tokens")})
    (ROOT / "site-src/tests.json").write_text(json.dumps({"agents": dict(AGENTS), "tests": tests, "runs": runs, "grid": grid}, indent=1, ensure_ascii=False) + "\n")
    names = [k for k, _ in AGENTS]
    slim = [[i, h, no, names.index(a), k, w, rs, st, bk] for i, h, no, a, k, w, rs, st, bk in rows if a not in ("careful", "hasty", "timid")]
    (ROOT / "assets/v2/data/attempts.json").write_text(json.dumps({"agents": [n for _, n in AGENTS], "rows": slim}, separators=(",", ":"), ensure_ascii=False) + "\n")
    print(len(tests), "tests", len(rows), "attempts", len(slim), "from models")


if __name__ == "__main__":
    main()
