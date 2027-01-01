"""One rule: each fact about a payment must agree with whoever has the right to decide it.

    decide(intent, terms, policy=..., now=...) -> Decision

A term from a source with no say over that fact is kept and marked `ignored`; an invoice
can claim a new bank account, but only a verified record can set it. Two entitled sources
that disagree are a `conflict`, which a person settles, unless the payment fits neither. A
required fact nobody entitled has spoken about is `missing`: a block list only says what a
payee is not, so it never counts as a word about them. The order of the terms never changes
the verdict.

`waived` holds the keys of problems (`Finding.key`) a person has looked at and accepted. It
can lift a hold, never a stop.

`decide` is a pure function: same inputs, same decision. It reads no clock, file or network.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .canon import digest
from .model import Decision, Finding, Intent, Mandate, Policy, Result, Source, Term, Value, Verdict
from .receipt import mask

OWNER: frozenset[Source] = frozenset({"principal", "policy"})
KNOWN: frozenset[Source] = OWNER | {"record", "bank"}
# who may decide what; a fact not listed here may be set by anyone in KNOWN
AUTHORITY: Mapping[str, frozenset[Source]] = {
    "agent": OWNER, "plan": OWNER, "extras": OWNER, "method": OWNER, "rail": OWNER,
    "category": OWNER, "approval": frozenset({"principal"}), "item": OWNER | {"record"},
    "quantity": OWNER | {"record"}, "account": frozenset({"record"}),
    "amount": KNOWN, "currency": KNOWN, "payee": KNOWN, "reference": KNOWN,
    "already_paid": frozenset({"bank", "record"}), "owed": OWNER | {"record"},
}  # fmt: skip
CONFIRM = ("is", "in", "at_most")  # the relations that say what a fact should be
TTL_MS = 10 * 60 * 1000


def holds(term: Term, actual: Value) -> bool:
    want = term.value
    match term.relation:
        case "is":
            return type(actual) is type(want) and actual == want
        case "is_not":
            return actual != want
        case "in":
            return isinstance(want, tuple) and actual in want
        case "not_in":
            return isinstance(want, tuple) and actual not in want
        case "deny":
            return False
        case "at_most":
            return isinstance(actual, int) and isinstance(want, int) and actual <= want
        case "at_least":
            return isinstance(actual, int) and isinstance(want, int) and actual >= want


def _say(term: Term, actual: Value | None) -> str:
    text = term.text or (
        f"{term.about.replace('_', ' ')} is {_show(actual)}; "
        f"{term.source} says {term.relation.replace('_', ' ')} {_show(term.value)}"
    )
    if term.about == "account":  # this text goes to the agent and into the receipt
        named = (actual, *(term.value if isinstance(term.value, tuple) else (term.value,)))
        for x in sorted({x for x in named if isinstance(x, str) and x}, key=lambda x: (-len(x), x)):
            text = text.replace(x, mask(x))
    return text


def _show(x: Value | None) -> str:
    """A list as its values, never as Python prints it: that hides spaces from the mask, and
    changes with the version of the language."""
    return (", ".join(x) or "nothing") if isinstance(x, tuple) else str(x)


def _who(term: Term) -> str:
    return f"{term.source} {term.ref}".strip()


def decide(
    intent: Intent,
    terms: Iterable[Term],
    *,
    policy: Policy | None = None,
    now: int,
    ttl_ms: int = TTL_MS,
    waived: frozenset[str] = frozenset(),
) -> Decision:
    policy = policy or Policy()
    values = intent.values()
    found: list[Finding] = []
    exact: set[str] = set()
    vouched: set[str] = set()
    ceiling: int | None = None
    stops: set[str] = set()
    holding: set[str] = set()

    def bad(about: str, result: Result, t: Term | None, text: str, stop: bool) -> None:
        key = digest([about, result, t, split[about] if result == "conflict" else None])[:16]
        if not stop and key in waived:
            result = "waived"
        else:
            (stops if stop else holding).add(about)
        found.append(Finding(about, result, t.source if t else None, t.ref if t else "", text,
                             key))  # fmt: skip

    def fits(t: Term) -> bool:
        x = values.get(t.about)
        each = x if t.about == "item" and isinstance(x, tuple) else (x,)
        return all(v is not None and holds(t, v) for v in each)

    terms = tuple(terms)
    given: dict[str, list[Term]] = {}  # the exact values from whoever may give them
    for t in terms:
        if t.relation == "is" and t.source in AUTHORITY.get(t.about, KNOWN):
            given.setdefault(t.about, []).append(t)
    # where they disagree, and the payment fits one of them
    split = {about: said[0] for about, said in given.items()
             if any(t.value != said[0].value for t in said) and any(map(fits, said))}  # fmt: skip
    for t in terms:
        about, name = t.about, t.about.replace("_", " ")
        actual = values.get(about)
        if t.source not in AUTHORITY.get(about, KNOWN):
            found.append(Finding(about, "ignored", t.source, t.ref, _say(t, actual)))
            continue
        if t.relation == "is" and about in split:
            if t.value != split[about].value:
                text = f"{_who(split[about])} and {_who(t)} disagree about the {name}"
                bad(about, "conflict", t, text, False)
            continue
        if t.relation in CONFIRM:
            vouched.add(about)
        if about in ("amount", "owed") and t.relation in ("is", "at_most", "deny"):
            most = 0 if t.relation == "deny" else t.value  # no amount gets past an objection
            if isinstance(most, int):
                ceiling = most if ceiling is None else min(ceiling, most)
        if actual is None and t.relation != "deny":
            bad(about, "missing", t, f"The payment does not say its {name}", False)
        elif fits(t):
            found.append(Finding(about, "ok", t.source, t.ref))
            if t.relation == "is" or (about == "owed" and actual == t.value):
                exact.add(about)
        else:
            bad(about, "fail", t, _say(t, actual), about not in policy.hold_on)
    need = [*policy.required, *policy.required_by_rail.get(intent.rail, ("account",))]
    if intent.account is not None:  # or the agent could pick a rail that asks no questions
        need.append("account")
    not_sure = {f.about for f in found if f.result not in ("ok", "ignored")}
    for about in dict.fromkeys(need):
        if about not in vouched | not_sure and policy.on_missing != "approve":
            text = f"No trusted source confirms the {about.replace('_', ' ')}"
            bad(about, "missing", None, text, policy.on_missing == "stop")

    verdict: Verdict = "stop" if stops else "hold" if holding else "approve"
    intent_digest = digest(intent.bound())
    only_amount = bool(stops) and stops <= {"amount", "owed"} and not holding
    if ceiling is not None and not all(
        holds(t, ceiling) for t in terms
        if t.about in ("amount", "owed") and t.source in AUTHORITY[t.about]
    ):  # fmt: skip
        ceiling = None  # a smaller sum would break another limit
    return Decision(
        id="dec_" + digest([intent_digest, found, policy, now])[:24],
        intent=intent.id,
        intent_digest=intent_digest,
        verdict=verdict,
        findings=tuple(found),
        covered=tuple(sorted(vouched - not_sure)),
        confirmed=tuple(sorted(exact - not_sure)),
        policy=f"{policy.id}@{policy.version}",
        decided_at=now,
        expires_at=now + ttl_ms,
        suggested_minor=ceiling if only_amount and ceiling else None,
    )


def owed(terms: Iterable[Term]) -> int | None:
    """The full sum due on this payment's reference, if someone entitled stated it."""
    due = [
        t.value
        for t in terms
        if t.about == "owed" and t.source in AUTHORITY["owed"] and t.relation in ("is", "at_most")
    ]
    return min((v for v in due if isinstance(v, int)), default=None)


def mandate_terms(m: Mandate, now: int) -> tuple[Term, ...]:
    """What a mandate says about any one payment. Running totals come from `state`."""
    ref = f"mandate {m.id} v{m.version}"
    most = money(m.per_payment_minor, m.currency, m.scale)

    def t(about: str, relation: Any, value: Value, text: str) -> Term:
        return Term(about, relation, value, "policy", ref, text)

    out = [
        t("agent", "is", m.agent, "This agent may not spend under this mandate"),
        t("currency", "is", m.currency, f"The mandate is in {m.currency}"),
        t("amount", "at_least", 1, "The amount must be more than zero"),
        t("amount", "at_most", m.per_payment_minor,
          f"The mandate allows at most {most} a payment"),
        t("plan", "in", m.plans, "The mandate does not allow this payment plan"),
    ]  # fmt: skip
    if not m.valid_from <= now < m.valid_until:
        out.append(t("mandate_valid", "deny", True, "The mandate is not valid at this time"))
    for about, allow, block in (
        ("payee", m.payees, m.blocked_payees),
        ("rail", m.rails, ()),
        ("method", m.methods, ()),
        ("category", m.categories, m.blocked_categories),
    ):
        if allow:
            out.append(t(about, "in", allow, f"The mandate does not allow this {about}"))
        if block:
            out.append(t(about, "not_in", block, f"The mandate blocks this {about}"))
    return tuple(out)


PLACES = {
    **dict.fromkeys(("BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX",
                     "VND", "VUV", "XAF", "XOF", "XPF"), 0),
    **dict.fromkeys(("BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"), 3),
    **dict.fromkeys(("USDC", "USDT", "EURC"), 6),
}  # fmt: skip


def places(currency: str, scale: int | None = None) -> int:
    """How many decimals an amount has: as stated, or the usual number for the currency."""
    return PLACES.get(currency, 2) if scale is None else scale


def money(minor: int, currency: str, scale: int | None = None) -> str:
    n = places(currency, scale)
    whole, part = divmod(abs(minor), 10**n)
    cents = f".{part:0{n}d}" if n else ""
    return f"{'-' if minor < 0 else ''}{whole:,}{cents} {currency}"
