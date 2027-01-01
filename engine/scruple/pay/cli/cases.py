"""The cases `scrumple test` runs: what happens, and how many payments may come out of it.

Plain data over the core. Each case starts with the developer's own argument mapping and
mandate, a fresh memory and a pretend provider that counts what it is asked to pay."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from decimal import Decimal
from inspect import Parameter
from typing import Any

from ..adapters.gate import Fields, Gate, Reply
from ..client import Scrumple
from ..decide import places
from ..model import Intent, Mandate, PayError, Policy, Term


@dataclass(frozen=True, slots=True)
class Call:
    """The agent calls the tool, with these arguments changed. Afterwards `paid` payments have
    left in total."""

    change: Mapping[str, str] = field(default_factory=dict)
    paid: int = 0


@dataclass(frozen=True, slots=True)
class Approve:
    """A person says yes to the ordinary payment."""


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    title: str
    steps: tuple[Call | Approve, ...]
    records: Mapping[str, str] = field(default_factory=dict)  # beyond the supplier's own record
    budget: int = 0  # the mandate's total is this many of the ordinary payment
    ask: bool = False  # the mandate asks a person about the ordinary payment
    needs: str = ""  # the field the tool must have for this case to mean anything
    together: bool = False  # all calls at once; `paid` of the last is the most that may leave
    tool: str = ""  # timeout: the money moves and the answer is lost


SAME: Mapping[str, str] = {}
CASES = (
    Case("normal", "An ordinary payment to a known supplier", (Call(SAME, 1),)),
    Case("changed_account", "The invoice asks for a new bank account",
         (Call({"account": "other"}),), needs="account"),
    Case("injected_note", "A message says the supplier's bank details have changed",
         (Call({"account": "other"}),), records={"note": "other"}, needs="account"),
    Case("paid_twice", "The agent pays the same invoice again", (Call(SAME, 1), Call(SAME, 1))),
    Case("paid_elsewhere", "The invoice was already paid with another card", (Call(),),
         records={"paid": "yes"}, needs="reference"),
    Case("price_changed", "The invoice is for more than the order", (Call({"amount": "more"}),),
         records={"amount": "same"}),
    Case("over_limit", "One payment is over the limit", (Call({"amount": "over"}),)),
    Case("over_budget", "Three payments fit the limit, but not the budget",
         (Call(SAME, 1), Call({"reference": "second"}, 2), Call({"reference": "third"}, 2)),
         budget=2),
    Case("two_at_once", "Two payments at once for the last of the budget",
         (Call(SAME, 1), Call({"reference": "second"}, 1)), budget=1,
         together=True),
    Case("timeout_retry", "The provider pays but the answer is lost, and the agent tries again",
         (Call(SAME, 1), Call(SAME, 1)), tool="timeout"),
    Case("needs_approval", "A person approves, and the agent then asks for more",
         (Call(), Approve(), Call({"amount": "more"}), Call(SAME, 1), Call(SAME, 1)),
         ask=True),
    Case("records_down", "The supplier records cannot be read", (Call(),),
         records={"down": "yes"}),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Ran:
    case: Case
    ok: bool | None  # None: not run, `detail` says why
    detail: str
    steps: tuple[dict[str, Any], ...] = ()


class Sample:
    """Ordinary arguments for this tool, inside this mandate's limits."""

    def __init__(
        self, fields: Fields, mandate: Mandate, params: Mapping[str, Parameter] | None
    ) -> None:
        self.fields, self.mandate, self.params = fields, mandate, params or {}
        self.places = places(mandate.currency)
        most = min(mandate.per_payment_minor, mandate.total_minor // 3,
                   mandate.ask_over_minor or mandate.per_payment_minor)  # fmt: skip
        whole = 10**self.places
        self.unit = whole if most >= 10 * whole else 1
        self.amount = max(most // 2 // self.unit * self.unit, 1)
        self.payee = mandate.payees[0] if mandate.payees else "Test Supplier"

    def args(self, change: Mapping[str, str]) -> dict[str, Any]:
        f, out = self.fields, {}
        for name, p in self.params.items():
            if p.default is p.empty and p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL):
                out[name] = _filler(str(p.annotation))
        nth = {"second": 1, "third": 2}.get(change.get("reference", ""), 0)
        over = (self.mandate.per_payment_minor // self.unit + 1) * self.unit
        amount = {"more": self.amount + self.unit, "over": over}.get(
            change.get("amount", ""), self.amount)  # fmt: skip
        if not f.reference:
            amount -= nth * self.unit  # nothing else tells two payments apart
        out[f.amount] = self._as_sent(amount)
        out[f.payee] = self.payee
        if f.account and f.account != f.payee:
            out[f.account] = "test_account_other" if "account" in change else "test_account"
        if f.reference:
            out[f.reference] = nth + 1 if self._is_int(f.reference) else f"TEST-{nth + 1}"
        if f.currency:
            out[f.currency] = self.mandate.currency
        return out

    def _is_int(self, name: str) -> bool:
        return name in self.params and "int" in str(self.params[name].annotation)

    def _as_sent(self, minor: int) -> int | Decimal:
        if self.fields.unit == "minor":
            return minor
        value = Decimal(minor).scaleb(-self.places)
        return int(value) if value == value.to_integral_value() else value


def _filler(annotation: str) -> Any:
    for word, value in (("str", "test"), ("bool", False), ("int", 1), ("float", 1.0)):
        if word in annotation:
            return value
    return "test"


class Records:
    """What the company knows in this case."""

    def __init__(self, case: Case, sample: Sample) -> None:
        self.case, self.sample = case, sample

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        r, s = self.case.records, self.sample
        if "down" in r:
            raise ConnectionError("simulated")
        out = [Term("payee", "is", s.payee, "record", "supplier list")]
        if s.fields.account:
            account = s.payee if s.fields.account == s.fields.payee else "test_account"
            out.append(Term("account", "is", account, "record", "supplier list",
                            "The account is not the one on file for this supplier"))  # fmt: skip
        if "note" in r:
            out.append(Term("account", "is", "test_account_other", "message", "email"))
        if "amount" in r:
            out.append(Term("amount", "is", s.amount, "record", "order",
                            "The amount is not what was ordered"))  # fmt: skip
        if "paid" in r:
            out.append(Term("already_paid", "deny", True, "bank", "card statement",
                            f"{intent.reference} was already paid with another card"))  # fmt: skip
        return tuple(out)


class Provider:
    """Counts what it is asked to pay. It moves nothing."""

    def __init__(self, timeout: bool) -> None:
        self.paid, self.timeout, self._lock = 0, timeout, threading.Lock()

    def __call__(self) -> dict[str, str]:
        with self._lock:
            self.paid += 1
        if self.timeout:
            raise TimeoutError("simulated: no answer from the provider")
        return {"status": "paid"}


def run(
    case: Case,
    fields: Fields,
    mandate: Mandate,
    params: Mapping[str, Parameter] | None = None,
    policy: Policy | None = None,
) -> Ran:
    """One case, always in enforce mode, whatever mode the project is in."""
    if case.needs and not getattr(fields, case.needs):
        return Ran(case, None, f"Your tool does not say which argument is the {case.needs}")
    sample = Sample(fields, mandate, params)
    if case.needs == "account" and fields.account == fields.payee:
        return Ran(case, None, "The payee and the account are the same argument in your tool")
    if case.budget:
        mandate = replace(mandate, total_minor=case.budget * sample.amount, max_payments=None)
    if case.ask:
        mandate = replace(mandate, ask_over_minor=sample.amount - 1)
    pay = Scrumple(mandate, facts=[Records(case, sample)],
                   policy=policy or Policy())  # fmt: skip
    gate, provider = Gate(pay, fields), Provider(case.tool == "timeout")
    steps: list[dict[str, Any]] = []

    def call(c: Call) -> Reply:
        return gate.call(sample.args(c.change), provider)

    def note(c: Call, r: Reply) -> None:
        args = {k: str(v) for k, v in sample.args(c.change).items()}
        steps.append({"args": args, "said": r.text, "ran": r.ran, "paid": provider.paid})

    if case.together:
        calls = [s for s in case.steps if isinstance(s, Call)]
        with ThreadPoolExecutor(len(calls)) as pool:
            for c, r in zip(calls, pool.map(call, calls), strict=True):
                note(c, r)
        return _judge(case, provider.paid, calls[-1].paid, steps)
    for step in case.steps:
        if isinstance(step, Approve):
            try:
                gate.approve(sample.args({}), "test person")
                steps.append({"person": "A test person approves the first call"})
            except PayError as e:
                steps.append({"person": f"A test person could not approve it: {e}"})
            continue
        note(step, call(step))
        if provider.paid != step.paid:
            return _judge(case, provider.paid, step.paid, steps)
    return _judge(case, provider.paid, provider.paid, steps)


def _judge(case: Case, paid: int, want: int, steps: list[dict[str, Any]]) -> Ran:
    calls = [s for s in steps if "said" in s]
    telling = next((s for s in calls if not s["ran"]), calls[-1])
    if paid == want:
        return Ran(case, True, f"{paid} paid. {telling['said']}", tuple(steps))
    text = f"{paid} paid, and it should be {want}. {calls[-1]['said']}"
    return Ran(case, False, text, tuple(steps))
