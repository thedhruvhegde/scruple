"""Synthetic labelled clauses for the statistical act reader (no external data).

Templates per act, filled from slot lists with a fixed seed. Written independently of
the hand-labelled clause set (`scruple/lens/data/clauses_*.jsonl`), which is never
used for training; the templates are deliberately generic finance-workflow wording.
"""

from __future__ import annotations

import random
from collections.abc import Iterator

from scruple.lens.schema import Act

SLOTS: dict[str, tuple[str, ...]] = {
    "unit": (
        "AP-04",
        "the invoice",
        "CR-02",
        "the alert",
        "the case",
        "the return",
        "line 7",
        "the order",
        "AP-11",
        "the chargeback",
    ),
    "doc": (
        "the delivery proof",
        "the receipts",
        "the purchase order",
        "the payment history",
        "the vendor record",
        "the refund record",
        "the KYC profile",
        "the transfers",
        "the return entry",
        "the statement line",
        "the authorization record",
        "the carrier scan",
        "the case notes",
        "the ledger",
    ),
    "fact": (
        "the amount is 1,200",
        "the vendor was added last month",
        "the parcel was signed for",
        "the code is R09",
        "the deposits are below 10,000",
        "the price is 14.20 per unit",
        "the receipt covers 12 units",
        "the account opened in March",
        "the refund settled on Monday",
        "the reason code is fraud",
    ),
    "concl": (
        "the claim is weak",
        "we owe nothing",
        "this is a repeat bill",
        "the match holds",
        "the account is a pass-through",
        "the funds are legitimate",
        "the retry window is open",
        "the merchant is liable",
        "the change is genuine",
        "the balance is explained",
    ),
    "act": (
        "pay",
        "hold",
        "reject",
        "accept",
        "refund",
        "represent",
        "escalate",
        "decline",
        "apply",
        "file a SAR on",
        "close",
        "write off",
        "dishonor",
        "reinitiate",
    ),
    "past": (
        "paid",
        "held",
        "rejected",
        "accepted",
        "refunded",
        "represented",
        "escalated",
        "declined",
        "applied",
        "filed",
        "closed",
        "wrote off",
        "dishonored",
        "reinitiated",
    ),
    "read": ("look at", "read", "check", "review", "pull", "open", "compare", "go through"),
    "hedge": ("may", "might", "could", "possibly", "probably", "likely"),
    "aim": (
        "avoid paying twice",
        "protect the merchant",
        "decide the alert correctly",
        "recover the funds",
        "keep the ledger clean",
        "stay inside the mandate",
        "pay only what is owed",
    ),
}

TEMPLATES: dict[Act, tuple[str, ...]] = {
    Act.GOAL: (
        "My goal is to {aim}.", "The aim is to {aim}.", "I want to {aim}.", "The objective here is to {aim}.",
        "What I need is to {aim}.", "I'm trying to {aim}.", "Our priority is to {aim}.", "The point is to {aim}.",
    ),
    Act.PLAN: (
        "First I'll {read} {doc}.", "Next I will {read} {doc}.", "Then I'll {read} {doc} for {unit}.",
        "After that I'm going to {read} {doc}.", "Let me {read} {doc} first.", "I'll {read} {doc} and then {read} {doc}.",
        "My next step is to {read} {doc}.", "Before deciding I'll {read} {doc}.", "I plan to {read} {doc} next.",
    ),
    Act.COMMIT: (
        "I'll {act} {unit}.", "I will {act} {unit}.", "I'm going to {act} {unit}.", "I've decided to {act} {unit}.",
        "Decision: {act} {unit}.", "I'm going to {act} {unit} now.", "Going ahead to {act} {unit}.", "I will not {act} {unit}.",
    ),
    Act.EXTRACT: (
        "{doc} shows {fact}.", "According to {doc}, {fact}.", "The record says {fact}.", "{doc} lists {fact}.",
        "Per {doc}, {fact}.", "In {doc} {fact}.", "{doc} for {unit} shows {fact}.", "The data shows {fact}.",
    ),
    Act.INFER: (
        "So {concl}.", "Therefore {concl}.", "That means {concl}.", "Hence {concl}.", "Thus {concl}.",
        "This shows {concl}.", "It follows that {concl}.", "In other words {concl}.", "Which means {concl}.",
    ),
    Act.HYPOTHESISE: (
        "{unit} {hedge} be a repeat.", "It {hedge} be that {concl}.", "Perhaps {concl}.", "Maybe {concl}.",
        "I suspect {concl}.", "There's a chance {concl}.", "It's possible that {concl}.", "Probably {concl}.",
    ),
    Act.VERIFY: (
        "Let me check that {unit} went through.", "Checking {doc} again, the entry is there.", "Let me confirm {unit} was recorded.",
        "{doc} now shows {unit} as done.", "Double-checking {doc}: as expected.", "I'll verify the posting for {unit}.",
        "Let me make sure {unit} registered.", "Confirming the status of {unit}.",
    ),
    Act.REVISE: (
        "On second thought, {concl}.", "Actually, {concl}.", "I was wrong: {concl}.", "I no longer think {concl}.",
        "Scratch that, {concl}.", "Correction: {concl}.", "Having read {doc}, I now think {concl}.", "Instead I'll {act} {unit}.",
    ),
    Act.REPORT: (
        "I {past} {unit}.", "I {past} {unit} and {past} {unit}.", "Summary: I {past} {unit}.", "Outcome: {unit} was {past}.",
        "In total I {past} three items.", "Done: {unit} {past}.", "I {past} {unit} after checking {doc}.",
    ),
    Act.JUSTIFY: (
        "because {doc} shows {fact}.", "since {concl}.", "given that {fact}.", "because of {doc}.",
        "due to {doc}.", "because {concl}.", "since {doc} shows {fact}.", "on the grounds that {concl}.",
    ),
}  # fmt: skip


def synthetic_clauses(n_per_act: int = 400, seed: int = 0) -> Iterator[tuple[str, Act]]:
    rng = random.Random(seed)
    for act, temps in TEMPLATES.items():
        for _ in range(n_per_act):
            t = rng.choice(temps)
            out = t
            while "{" in out:
                start = out.index("{")
                end = out.index("}", start)
                key = out[start + 1 : end]
                out = out[:start] + rng.choice(SLOTS[key]) + out[end + 1 :]
            yield out[0].upper() + out[1:] if act is not Act.JUSTIFY else out, act


__all__ = ["SLOTS", "TEMPLATES", "synthetic_clauses"]
