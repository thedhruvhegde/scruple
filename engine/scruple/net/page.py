"""The approval page: what is being paid, to whom, why it was held and what was checked.

Everything about the payment came from the agent. Each line therefore says whether somebody
entitled confirmed it, and the agent's own free text stands apart, marked as such."""

from __future__ import annotations

import base64
import hashlib
import html
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi.responses import HTMLResponse

from scruple.pay import money
from scruple.security.pan import FORMAT_CHARS

CSS = (
    "body{font:16px/1.5 system-ui,sans-serif;max-width:42rem;margin:2rem auto;padding:0 1rem;"
    "background:#fff;color:#111}table{border-collapse:collapse;width:100%}"
    "th,td{text-align:left;padding:.4rem .6rem .4rem 0;border-bottom:1px solid #ddd;"
    "vertical-align:top;overflow-wrap:anywhere}h1{font-size:1.5rem}h2{font-size:1.1rem;"
    "margin-top:2rem}.no{color:#a11}blockquote{margin:0;padding:.6rem 1rem;background:#f4f4f4;"
    "border-left:4px solid #999;overflow-wrap:anywhere}button{font:inherit;padding:.6rem 1.2rem;"
    "margin-right:.6rem}textarea{width:100%;box-sizing:border-box;font:inherit}"
)
_HASH = base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode()
HEADERS = {
    "Content-Security-Policy": f"default-src 'none'; style-src 'sha256-{_HASH}'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",  # the address holds the link's secret
}
WHO = {
    "principal": "the owner", "policy": "your rules", "record": "your records",
    "bank": "your payment history", "payee": "the supplier, unconfirmed",
    "message": "a message, unconfirmed", "agent": "the agent, unconfirmed",
}  # fmt: skip
ROWS = {
    "amount": "Amount", "payee": "Pay to", "account": "Account", "rail": "By",
    "method": "Paid from", "reference": "For", "item": "Items", "plan": "Repeats",
}  # fmt: skip

ALSO = {"owed": "amount due", "made_at": "date", "plan": "how often"}


def clean(text: Any, most: int = 500) -> str:
    """Safe to show: escaped, kept short, and without characters that hide or reorder text."""
    shown = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", FORMAT_CHARS.sub("", str(text)))
    return f"<bdi>{html.escape(shown[:most] + ('...' if len(shown) > most else ''))}</bdi>"


def when(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%d %B %Y at %H:%M UTC")


def _page(title: str, heading: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
        f"content='width=device-width, initial-scale=1'><title>{html.escape(title)}</title>"
        f"<style>{CSS}</style></head><body><h1>{heading}</h1>{body}</body></html>",
        status_code=status,
        headers=HEADERS,
    )


def message(title: str, text: str, status: int = 200) -> HTMLResponse:
    return _page(title, html.escape(title), f"<p>{clean(text)}</p>", status)


def _list(items: Iterable[str]) -> str:
    return "<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"


def _problem(f: Mapping[str, Any], said: Iterable[str]) -> str:
    """Our reason, with every name the agent chose in quotation marks."""
    who = WHO.get(f.get("source", ""), "nobody has said")
    names = "|".join(re.escape(x) for x in sorted(said, key=len, reverse=True) if x)
    parts = re.split(rf"(?<!\w)({names})(?!\w)" if names else "(?!)", f.get("text") or f["about"])
    text = "".join(f"<q>{clean(p)}</q>" if n % 2 else clean(p) for n, p in enumerate(parts) if p)
    return f"{text} <small>({who})</small>"


def _agreed(findings: Iterable[Mapping[str, Any]]) -> list[str]:
    """Who agrees on which facts. A term's own text says what is wrong when it does not match,
    so it must not be shown here."""
    by: dict[str, list[str]] = {}
    for f in findings:
        if f["result"] == "ok":
            facts = by.setdefault(WHO.get(f.get("source", ""), "nobody"), [])
            name = ALSO.get(f["about"], f["about"].replace("_", " "))
            if name not in facts:
                facts.append(name)
    return [f"{who.capitalize()}: {clean(', '.join(facts))}" for who, facts in by.items()]


def show(hold: Mapping[str, Any]) -> HTMLResponse:
    """The page behind an approval link. `hold` is what `Net.open_link` returns."""
    intent, decision = hold["intent"], hold["decision"]
    amount = money(intent["amount_minor"], intent["currency"], intent.get("scale"))
    facts, lines = intent.get("facts", {}), intent.get("lines", ())
    values = {k: intent.get(k) for k in ROWS} | {
        "amount": amount,
        "payee": f"{hold.get('payee_name') or 'No record of them'} ({intent['payee']})",
        "item": ", ".join(f"{n.get('quantity', 1)} x {n['item']}" for n in lines),
        "plan": None if intent.get("plan", "once") == "once" else intent["plan"],
    }
    covered, sure = set(decision["covered"]), set(decision["confirmed"])
    if "owed" in sure:  # exactly what the records say is due
        sure.add("amount")
    rows = "".join(
        f"<tr><th>{label}</th><td>{clean(values[k])}</td><td>"
        + (
            "Confirmed"
            if k in sure
            else "Within limits only"
            if k in covered
            else "<span class='no'>Not confirmed</span>"
        )
        + "</td></tr>"
        for k, label in ROWS.items()
        if values.get(k)
    )
    found = decision["findings"]
    problems = [f for f in found if f["result"] in ("fail", "conflict", "missing")]
    passed = _agreed(found)
    chosen = [intent.get("reference"), facts.get("payee_name"), *(n["item"] for n in lines),
              None if hold.get("payee_name") else intent["payee"]]  # fmt: skip
    said = [x for x in chosen if isinstance(x, str)]
    words = [intent.get("purpose"), *(f"Also bought: {x}" for x in intent.get("extras", ())),
             f"Category {intent['category']}" if intent.get("category") else None,
             *(f"{k}: {v}" for k, v in facts.items()), *(n.get("text") for n in lines),
             *(t.get("text") for t in hold.get("terms", ()))]  # fmt: skip
    before = [clean(f"This supplier and reference, asked as {x}") for x in hold["turned_down"]]
    quote = "".join(f"<blockquote>{clean(w)}</blockquote>" for w in words if w)
    votes, needed = len(hold.get("votes", ())), hold.get("needed", 1)
    people = f"<p>{votes} of {needed} people have approved.</p>" if needed > 1 else ""
    body = (
        f"<p>The agent <b>{clean(intent['agent'])}</b> asked for this payment under the mandate "
        f"<b>{clean(intent['mandate'])}</b>. It is on hold until you answer, or until "
        f"{when(hold['expires_at'])}.</p>{people}"
        f"<h2>The payment</h2><table>{rows}</table>"
        "<h2>Why it was held</h2><p>Names in quotation marks were chosen by the agent.</p>"
        f"{_list(_problem(f, said) for f in problems)}"
        + (f"<h2>Turned down before</h2>{_list(before)}" if before else "")
        + (f"<h2>What was checked and agrees</h2>{_list(passed)}" if passed else "")
        + (f"<h2>What the agent wrote or passed on</h2><p>Nobody has checked this text.</p>{quote}"
           if quote else "")
        + "<h2>Your answer</h2><p>You answer as "
        f"<b>{clean(hold['approver'])}</b>. Approving accepts the problems above for this exact "
        "payment. All checks run again first. The link works once.</p>"
        "<form method='post'><p><label>Note <textarea name='note' rows='3' maxlength='1000'>"
        "</textarea></label></p><button name='action' value='approve'>Approve</button>"
        "<button name='action' value='reject'>Reject</button></form>"
    )  # fmt: skip
    heading = f"{html.escape(amount)} to {clean(values['payee'], 120)}"
    return _page("A payment needs your answer", heading, body)


DONE = {
    "approved": ("Approved", "The agent can now make this payment."),
    "rejected": ("Rejected", "This payment will not be made."),
    "open": ("Recorded", "Another person has to approve it too."),
}


def done(hold: Mapping[str, Any]) -> HTMLResponse:
    """After an answer. Approval may still end in a stop, when something else has changed."""
    title, text = DONE.get(
        hold["state"],
        ("Not approved", "Your answer is recorded, but something else is wrong with it now."),
    )
    return message(title, text)
