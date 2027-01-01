"""Write the golden vectors that hold Python and TypeScript to the same answers.

    python sdk/vectors/make.py

Python is the reference. `tests/test_pay_adapters_vectors.py` fails when these files are out
of date, and `sdk/typescript/test/pay-vectors.test.ts` checks them in Node and Chromium. Inputs
are kept as JSON text, because reading large numbers is part of what is tested."""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from dataclasses import MISSING, fields, replace
from pathlib import Path
from typing import Any, get_args

from scruple.pay import Intent, Line, Mandate, Policy, Scrumple, Term, canonical, decide, digest
from scruple.pay.canon import card_number, plain
from scruple.pay.decide import AUTHORITY
from scruple.pay.model import Outcome, Relation, Source
from scruple.pay.receipt import Receipt, Signer, verify

HERE = Path(__file__).parent
NOW = 1_798_761_600_000

JSON_TEXTS = {
    "empty object": "{}",
    "empty lists and text": '{"lines":[],"extras":[],"text":""}',
    "keys are sorted": '{"b":1,"a":2,"B":3,"10":4,"9":5}',
    "nested keys are sorted": '{"z":{"b":[{"d":1,"c":2}],"a":null}}',
    "null stays in an object and a list": '{"a":null,"b":[null]}',
    "emoji sort after full-width letters": '{"\\ud83d\\ude00":1,"\\uff21":2,"\\ue000":3,"z":4}',
    "escapes": r'"quote \" slash \/ back \\ \b\f\n\r\t \u0000 \u001f \u007f"',
    "line separators stay as they are": r'"\u2028\u2029"',
    "accents are not normalised": r'["\u00e9","e\u0301"]',
    "largest exact double": "[9007199254740991,-9007199254740991]",
    "past the largest exact double": "[9007199254740993,123456789012345678901234567890]",
    "minus zero": "-0",
    "a key that is a prototype name": '{"__proto__":1,"constructor":{"toString":2}}',
    "numbers inside text": r'{"n1":"2","\"3":"s4 5 \\","s":"n6"}',
    "the last of two equal keys wins": '{"a":1,"a":2}',
    "true is not one": "[true,false,1,0]",
}
REFUSED = {
    "a fraction": "[1.5]",
    "a whole number written as a fraction": "[1.0]",
    "an exponent": "[1e3]",
    "half a surrogate pair": r'"\ud83d"',
    "half a surrogate pair in a key": r'{"\ude00":1}',
}

BASE = Intent("pay_1", "agent_7", "man_1", 24_000, "USD", "acme", account="acct_9", rail="ach",
              reference="INV-1")  # fmt: skip


def t(about: str, relation: Any, value: Any, source: Any, text: str = "") -> Term:
    return Term(about, relation, value, source, f"ref {source}" if text else "", text)


GOOD = (t("amount", "is", 24_000, "record"), t("payee", "is", "acme", "record"),
        t("account", "is", "acct_9", "record"))  # fmt: skip


Case = tuple[Intent, tuple[Term, ...]] | tuple[Intent, tuple[Term, ...], Policy]


def named() -> dict[str, Case]:
    chairs = (Line("chair", 2, 9_000), Line("desk", 1, 6_000, "oak"), Line("chair"))
    small = replace(BASE, rail="card", account=None)
    return {
        "everything agrees": (BASE, GOOD),
        "nothing is known": (BASE, ()),
        "an invoice cannot set the account": (
            BASE, (*GOOD[:2], t("account", "is", "acct_evil", "payee", "The invoice says so"))),
        "two records disagree": (BASE, (*GOOD, t("amount", "is", 23_000, "bank"))),
        "records disagree, and the payment fits neither": (
            BASE, (*GOOD[1:], t("amount", "is", 23_000, "bank"), t("amount", "is", 1, "record"))),
        "a block list confirms nobody": (
            small, (GOOD[0], t("payee", "not_in", ("evil",), "policy"))),
        "a made-up rail needs the account": (replace(small, rail="ACH"), GOOD[:2]),
        "an account needs a word on any rail": (replace(BASE, rail="card"), GOOD[:2]),
        "account numbers are hidden": (
            BASE, (*GOOD[:2],
                   t("account", "in", ("GB99000011112222", "acct_\U0001f6001"), "record"),
                   t("account", "is", "US1", "payee", "Pay US1 and not acct_9"))),
        "an objection to the amount suggests nothing": (
            BASE, (*GOOD, t("owed", "deny", True, "record", "Nothing is owed"),
                   t("amount", "at_most", 9_999, "policy"))),
        "over the cap, so suggest it": (BASE, (*GOOD[1:], t("amount", "at_most", 9_999, "policy"))),
        "a cap of zero suggests nothing": (BASE, (*GOOD[1:], t("amount", "at_most", 0, "policy"))),
        "already paid": (BASE, (*GOOD, t("already_paid", "deny", True, "bank", "Paid on 4 March"))),
        "a person must approve": (BASE, (*GOOD, t("approval", "deny", True, "principal", "Ask"))),
        "the payment does not say its item": (BASE, (*GOOD, t("item", "is", "chair", "record"))),
        "every line is checked": (
            replace(BASE, lines=chairs), (*GOOD, t("item", "in", ("chair", "stool"), "policy"),
                                          t("quantity", "at_most", 4, "record"))),
        "part of what is owed": (BASE, (*GOOD[1:], t("owed", "at_most", 30_000, "record"))),
        "all of what is owed": (BASE, (*GOOD[1:], t("owed", "at_most", 24_000, "record"))),
        "extras, in Python's own words": (
            replace(BASE, extras=("it's \"ok\"\\\n", "\u00a0", "\U0001f600", "\uff21")),
            (*GOOD, t("extras", "is", ("it's",), "policy"), t("extras", "is_not", (), "payee"))),
        "a boolean fact": (
            replace(BASE, facts={"tax_exempt": True, "toString": 1}),
            (*GOOD, t("tax_exempt", "is", 1, "record"), t("tax_exempt", "is_not", 1, "record"),
             t("toString", "is", 1, "record"), t("constructor", "is", 1, "payee"))),
        "purpose and time are not in the digest": (
            replace(small, purpose="weekly \u00e9 order", made_at=NOW), GOOD[:2]),
        "missing facts may stop": (BASE, (), Policy("strict", 3, on_missing="stop")),
        "missing facts may pass": (BASE, (), Policy("loose", on_missing="approve")),
        "a policy of its own": (
            small, GOOD[:1],
            Policy("own", 2, ("amount", "category"), {"card": ("method",)}, ("amount",))),
        "decimals of its own": (replace(small, scale=6), GOOD[:2]),
        "an amount past 2^53": (
            replace(small, amount_minor=2**53 + 1),
            (t("amount", "at_most", 2**53, "policy"), GOOD[1])),
    }  # fmt: skip


def drawn(seed: int) -> Case:
    r = random.Random(seed)
    words = ("acme", "chair", "\u00e9", "\U0001f600", "\uff21", "a'b")
    value = (lambda: r.randrange(3), lambda: r.choice(words), lambda: r.random() < 0.5,
             lambda: tuple(r.choices(words, k=r.randrange(3))))  # fmt: skip
    intent = Intent(
        f"pay_{seed}", "acme", "man_1", r.randrange(4), "USD", r.choice(words),
        account=r.choice((None, *words)), rail=r.choice(("card", "ach")),
        lines=tuple(Line(r.choice(words), r.randrange(1, 3)) for _ in range(r.randrange(3))),
        extras=value[3](), facts={"odd": r.choice(value)()},
    )  # fmt: skip
    about = [*AUTHORITY, "odd", "odd"]
    terms = tuple(
        Term(r.choice(about), r.choice(get_args(Relation)), r.choice(value)(),
             r.choice(get_args(Source)), r.choice(("", "r1")), r.choice(("", "said")))
        for _ in range(r.randrange(1, 7))
    )  # fmt: skip
    return intent, terms


def bare(x: Any) -> dict[str, Any]:
    """Only what was set, so the other language has to add the defaults itself."""

    def default(f: Any) -> Any:
        return f.default if f.default_factory is MISSING else f.default_factory()

    return {f.name: [bare(v) for v in got] if f.name == "lines" else plain(got)
            for f in fields(x) if (got := getattr(x, f.name)) != default(f)}  # fmt: skip


def decisions() -> Iterator[dict[str, Any]]:
    cases = [(name, c, True) for name, c in named().items()]
    cases += [(f"drawn {n}", drawn(n), False) for n in range(150)]
    for name, (intent, terms, *own), whole in cases:
        policy = own[0] if own else None
        d = decide(intent, terms, policy=policy, now=NOW)
        keys = [f.key for f in d.findings if f.key]
        for suffix, waived in (("", ()), (", then waived", keys)) if keys else (("", ()),):
            d = decide(intent, terms, policy=policy, now=NOW, waived=frozenset(waived))
            given = {"intent": bare(intent), "terms": [bare(x) for x in terms], "now": NOW}
            given |= {"policy": bare(policy)} if policy else {}
            given |= {"waived": waived} if waived else {}
            want = {"decision": plain(d)} if whole else {"digest": digest(d)}
            yield {"name": name + suffix, "given": text(given), **want}


def receipts() -> Iterator[dict[str, Any]]:
    signer = Signer.from_seed(b"scrumple test vectors")
    mandate = Mandate("man_1", "Example Ltd", "agent_7", "USD", 50_000, 100_000, 0, NOW * 2)

    class Records:
        def terms(self, intent: Intent) -> tuple[Term, ...]:
            return GOOD

    pay = Scrumple(mandate, facts=[Records()], signer=signer, now=lambda: NOW)
    pay.authorize(BASE)
    pay.settle(Outcome("pay_1", "succeeded", 24_000, "USD", "acct_9", "tr_1", at=NOW))
    pay.authorize(replace(BASE, id="pay_2", reference="INV-\U0001f600", account="acct_evil"))
    signed = [(f"receipt {n}", r) for n, r in enumerate(pay.receipts)]
    signed.append(("awkward body", signer.sign({"\uff21": 2**60, "\U0001f600": [], "a": None})))
    whole = signed[0][1]
    body = json.loads(text(whole.to_dict()["body"]))
    body["intent"]["amount_minor"] += 1
    bad = {
        "changed amount": Receipt(body, whole.kid, whole.signature),
        "another receipt's signature": Receipt(whole.body, whole.kid, signed[1][1].signature),
        "signed by another key": Signer.from_seed(b"someone else").sign(whole.body),
        "another key that claims our name": replace(
            Signer.from_seed(b"someone else").sign(whole.body), kid=whole.kid),
        "short signature": replace(whole, signature=whole.signature[:-4]),
        "no signature": replace(whole, signature=""),
    }  # fmt: skip
    for name, r in (*signed, *bad.items()):
        valid = name not in bad
        assert verify(r, signer.public) is valid, name
        yield {"name": name, "receipt": text(r.to_dict()), "valid": valid}


def cards() -> Iterator[dict[str, Any]]:
    """Texts that hold a card number, and texts that only look like it. The numbers are the card
    networks' public test numbers and made-up IBANs."""
    rng, pans = random.Random(7), ("4242424242424242", "378282246310005", "5555555555554444")
    texts = ["4242 4242 4242 4242 12/27", "invoice 7 4242-4242-4242-4242", "4242.4242.4242.4242",
             "\uff14\uff12\uff14\uff12 4242 4242 4242", "4242\u200b4242\u200b4242\u200b4242",
             "DE89 3704 0044 0532 0130 00", "pi_4242424242424242", "4242424242424241",
             "paid 2026-01-04 2026-02-05", "US1553024983", ""]  # fmt: skip
    for _ in range(300):
        body = "".join(rng.choices("0123456789", k=18))
        check = 98 - int(body + "131400") % 97  # DE00
        iban = f"DE{check:02d}{body}"
        pan = rng.choice(pans)
        number = rng.choice((pan, pan, pan[:-1] + "0", iban))
        step = rng.choice((4, 4, 5, 30))
        said = rng.choice(" -./").join(
            number[i : i + step] for i in range(0, len(number), step))  # fmt: skip
        before = rng.choice(("", "", "7 ", "a", "2026-01-04 ", "12/"))
        texts.append(before + said + rng.choice(("", "", " 123", " 12/27", "x", " 2026-02-05")))
    yield from ({"text": x, "card": card_number(x)} for x in texts)


def text(x: Any) -> str:
    return canonical(x).decode()


def make() -> dict[str, str]:
    """File name to contents."""
    public = Signer.from_seed(b"scrumple test vectors").public
    out = {
        "canonical": {
            "accepted": [
                {"name": name, "json": given, "canonical": text(json.loads(given)),
                 "digest": digest(json.loads(given))}
                for name, given in JSON_TEXTS.items()
            ],
            "refused": [{"name": name, "json": given} for name, given in REFUSED.items()],
            "cards": list(cards()),
        },
        "decide": {"cases": list(decisions())},
        "receipts": {"public": public, "cases": list(receipts())},
    }  # fmt: skip
    return {f"{k}.json": json.dumps(v, indent=1, ensure_ascii=True) + "\n" for k, v in out.items()}


if __name__ == "__main__":
    for file, contents in make().items():
        (HERE / file).write_text(contents, encoding="utf-8")
        print(f"{file}: {len(contents):,} bytes")
