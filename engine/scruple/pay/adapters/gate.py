"""The one path every adapter takes: tool arguments in, a checked payment or a reason out.

The developer's tool is the rail. `Scrumple.pay` decides, reserves, calls the tool and
settles, so an adapter has nothing to get wrong: it passes arguments in and text back.

An unknown payment keeps its budget until someone settles it. Give `status=` to ask the
provider on the next call, or settle by hand:
`pay.settle(Outcome(payment_id, "failed"))` or `"succeeded"` with the amount."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from ..canon import card_number, digest
from ..client import Result, Scrumple
from ..decide import decide, places
from ..model import Decision, Intent, Mandate, Outcome, PayError, Rail, Verdict
from ..receipt import Receipt

Args = Mapping[str, Any]
Ran = Callable[[Intent, Any], Outcome]  # what the tool's return value says happened
# `Rail.status`, if the provider can be asked. None must mean "surely no such payment":
# the tool then runs again.
Status = Callable[[str], Outcome | None]


class Pay(Protocol):
    """What an adapter needs: `Scrumple` and `RemoteScrumple` both have it."""

    mandate: Mandate
    rail: Rail | None

    def authorize(self, intent: Intent) -> Result: ...

    def approve(self, result: Result, by: str) -> None: ...

    def pay(self, intent: Intent) -> Result: ...


@dataclass(frozen=True, slots=True)
class Fields:
    """Which tool argument holds which fact about the payment.

    `reference` is the business key: the invoice, order or request being paid. The payment's
    id comes from it, so the same invoice under a new tool call is the same payment. `part`
    tells instalments of one invoice apart; until the store can add them up, a second part is
    stopped as already paid. A tool with no `reference` gets an id from all its arguments, so
    an identical second call is taken to be a repeat. Every field named here must be in the
    call, except `part`."""

    amount: str
    payee: str
    account: str | None = None
    reference: str | None = None
    part: str | None = None
    currency: str | None = None  # None: the mandate's currency
    unit: Literal["minor", "major"] = "minor"  # major: 12.50 means 1250 cents
    rail: str = "card"  # the rail this tool pays on, not an argument name


@dataclass(frozen=True, slots=True)
class Said:
    """For adapters whose framework wraps a tool's answer. `run` may return one of these."""

    answer: Any  # the framework's own object, given back untouched
    value: Any  # what the tool returned, for `outcome=` to read
    failed: bool = False  # the framework turned an error into an answer


@dataclass(frozen=True, slots=True)
class Reply:
    """What to give back to the model. `value` is the tool's own answer if it `ran`."""

    verdict: Verdict
    text: str
    ran: bool = False
    value: Any = None
    code: str | None = None  # why there is no plain decision, or how the payment ended badly
    receipt: str | None = None  # digest
    error: Exception | None = None  # what the tool raised

    @property
    def ok(self) -> bool:
        return self.ran and self.error is None and self.code not in ("unknown", "failed")

    @property
    def answer(self) -> Any:
        """The tool's own answer, unless the model must be told something else."""
        mine = not self.ran or self.error is not None or self.code == "unknown"
        return self.text if mine else self.value


class NotPaid(PayError):  # noqa: N818
    """The check did not approve, so the tool did not run."""

    def __init__(self, reply: Reply) -> None:
        self.reply = reply
        super().__init__(reply.code or reply.verdict, reply.text)


MOST = 10**15  # more than any real payment, and exact in every JSON reader


def to_intent(args: Args, fields: Fields, mandate: Mandate) -> Intent:
    """The payment this tool call would make. Nothing in the id comes from the clock, the
    framework's call id or the model's prose, so a retry is the same payment."""
    if card_number(json.dumps(args, default=str, ensure_ascii=False)):
        raise PayError(
            "card_number", "An argument holds a full card number. Use a saved payment method"
        )
    currency = mandate.currency
    if fields.currency is not None:
        currency = _text(args, fields.currency).upper()
    elif str(args.get("currency") or currency).upper() != currency:
        raise PayError(
            "missing_argument", "The tool takes a currency. Set Fields(currency=...) to check it"
        )
    payee = _text(args, fields.payee)
    reference = _text(args, fields.reference).strip() if fields.reference else None
    amount = _amount(args, fields, currency, places(currency, mandate.scale))
    part = args.get(fields.part) if fields.part else None
    if reference is not None:
        key: list[Any] = [mandate.id, payee, reference, None if part is None else str(part)]
    else:
        key = [mandate.id, json.dumps({**args, fields.amount: amount}, sort_keys=True, default=_id)]
    return Intent(
        "pay_" + digest(key)[:32],
        mandate.agent,
        mandate.id,
        amount,
        currency,
        payee,
        account=_text(args, fields.account) if fields.account else None,
        rail=fields.rail,
        reference=reference,
        scale=mandate.scale,
        facts={} if part is None else {"part": str(part)},
    )


def read_text(content: Any) -> Any:
    """What a tool returned, from the text blocks most frameworks turn it into."""
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        content = content[0].get("text", content)
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return content


def _text(args: Args, name: str) -> str:
    v = args.get(name)
    if isinstance(v, bool) or not isinstance(v, str | int) or not str(v).strip():
        raise PayError("missing_argument", f"The tool call needs a value for '{name}'")
    return str(v)


def _amount(args: Args, fields: Fields, currency: str, decimals: int) -> int:
    v, name = args.get(fields.amount), fields.amount
    if v is None:
        raise PayError("missing_argument", f"The tool call needs a value for '{name}'")
    wrong = PayError("bad_amount", f"'{name}' must be a whole number of minor units, above zero")
    if fields.unit == "major":
        wrong = PayError(
            "bad_amount",
            f"'{name}' must be above zero, in {currency} with at most {decimals} decimals",
        )
        if isinstance(v, bool) or not isinstance(v, int | float | str | Decimal):
            raise wrong
        try:
            d = Decimal(str(v))
        except (InvalidOperation, ValueError):
            raise wrong from None
        # bounded first: int() of 1e999999999 would fill the memory
        if not d.is_finite() or not 0 < d < MOST or len(d.as_tuple().digits) > 20:
            raise wrong
        minor = d.scaleb(decimals)
        if minor != minor.to_integral_value():
            raise wrong
        v = int(minor)
    if isinstance(v, bool) or not isinstance(v, int) or not 0 < v < MOST:
        raise wrong
    return v


def _id(v: Any) -> str:
    if isinstance(v, Decimal | date):
        return str(v)
    raise PayError("missing_argument", "Set Fields(reference=...) to name this payment")


class _Job:
    """One call of the tool, from the moment the rail is asked to pay."""

    def __init__(self, gate: Gate, run: Callable[[], Any]) -> None:
        self.gate, self.run = gate, run
        self.ran, self.said = False, Said(None, None)
        self.intent: str | None = None
        self.error: Exception | None = None
        self.outcome: Outcome | None = None

    def go(self, intent: Intent) -> Outcome:
        self.ran = True  # first, so that nothing can run the tool a second time
        self.outcome = o = self._go(intent)
        return o

    def _go(self, intent: Intent) -> Outcome:
        unknown = Outcome(intent.id, "unknown", currency=intent.currency)
        try:
            said = self.run()
        except Exception as e:
            self.error = e
            if isinstance(e, PayError) and e.code != "unknown":
                return replace(unknown, status="failed", code=e.code)
            return unknown
        self.said = said if isinstance(said, Said) else Said(said, said)
        full = replace(unknown, status="succeeded", amount_minor=intent.amount_minor)
        if self.gate.outcome is None:
            return unknown if self.said.failed else full
        try:
            o = self.gate.outcome(intent, self.said.value)
            # a payment with no amount would hand its budget back
            return replace(o, intent=intent.id, amount_minor=o.amount_minor or full.amount_minor)
        except Exception:
            log.exception("outcome= could not read the tool's answer")
            return unknown

    def status(self, intent_id: str) -> Outcome | None:
        """What became of an earlier try, or of this one if the tool raised."""
        store = getattr(self.gate.pay, "store", None)
        if store is not None:
            spend = store.get(intent_id)
            if spend is not None and spend.state == "spent":
                return Outcome(intent_id, "succeeded", spend.amount_minor)
            if not self.ran and _only_ours(store.receipts(intent_id)):
                return None
        if self.gate.status is None:
            return Outcome(intent_id, "unknown")
        try:
            return self.gate.status(intent_id)
        except Exception:
            log.exception("status= failed")
            return Outcome(intent_id, "unknown")


def _only_ours(past: Iterable[Receipt]) -> bool:
    """Every earlier try failed, and since then only this call was approved. Two processes
    that try again at once both sign first and look second, so at most one sees itself alone."""
    failed, approved = False, 0
    for r in past:
        if (o := r.body.get("outcome")) is not None:
            failed, approved = o["status"] in ("failed", "voided"), 0
        elif r.body["decision"]["verdict"] == "approve":
            approved += 1
    return failed and approved == 1


log = logging.getLogger("scrumple")
_JOB: ContextVar[_Job | None] = ContextVar("scrumple_job", default=None)
# Our own threads: a tool may need the loop's default ones while we wait for it.
_POOL = ThreadPoolExecutor(64, "scrumple")


class ToolRail:
    """The rail every guarded tool of one `Scrumple` shares. It runs the current call's tool."""

    name = "tool"

    def pay(self, intent: Intent) -> Outcome:
        job = _JOB.get()
        if job is None:  # someone called `Scrumple.pay` and not the tool
            return Outcome(intent.id, "failed", code="no_tool")
        return job.go(intent)

    def status(self, intent_id: str) -> Outcome | None:
        job = _JOB.get()
        return Outcome(intent_id, "unknown") if job is None else job.status(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise PayError("no_refund", "A guarded tool can only pay. Refund through the provider")


class Gate:
    """One guarded tool. Makes the tool itself the rail, so `Scrumple.pay` keeps its order:
    decide, reserve, pay, settle.

    A normal return counts as paid in full, any exception as unknown. A tool that knows it
    sent nothing says so with `raise PayError("declined", "...")`. Give `outcome=` when the
    return value can say declined, pending or another amount."""

    def __init__(
        self, pay: Pay, fields: Fields, *, outcome: Ran | None = None, status: Status | None = None
    ) -> None:
        if pay.rail is None:
            pay.rail = ToolRail()
        if not isinstance(pay.rail, ToolRail):
            raise PayError("two_rails", "A guarded tool is the rail. Leave Scrumple's rail unset")
        self.pay, self.fields, self.outcome, self.status = pay, fields, outcome, status

    @property
    def watching(self) -> bool:
        return getattr(self.pay, "mode", "enforce") == "watch"

    def check(self, args: Args) -> Reply:
        """Decide without paying or setting money aside. Needs a local `Scrumple`."""
        try:
            return _said(self._decide(to_intent(args, self.fields, self.pay.mandate)))
        except Exception as e:
            return _refused(e)

    def held(self, args: Args) -> Reply | None:
        """What to ask a person before the call, for frameworks that can pause. None if there
        is nothing to approve here: in watch mode, and with `RemoteScrumple`, whose holds are
        approved on its own page."""
        if self.watching or not isinstance(self.pay, Scrumple):
            return None
        r = self.check(args)
        return r if r.verdict == "hold" and r.code is None else None

    def approve(self, args: Args, by: str) -> None:
        """A person said yes to exactly these arguments."""
        if not isinstance(by, str) or not by.strip():
            raise PayError("no_name", "The approval does not say who gave it")
        intent = to_intent(args, self.fields, self.pay.mandate)
        # asked first, because `authorize` sets money aside for a payment which needs no yes
        if self.watching or self._decide(intent).verdict != "hold":
            raise PayError("not_held", "This payment is not waiting for a person")
        self.pay.approve(self.pay.authorize(intent), by.strip())

    def _decide(self, intent: Intent) -> Decision:
        p = self.pay
        if not isinstance(p, Scrumple):
            raise PayError("not_here", "The network service decides this. Make the call itself")
        now, yes = p.now(), p.store.approval(digest(intent.bound()))
        return decide(intent, p.terms(intent, now), policy=p.policy, now=now,
                      waived=frozenset(yes.problems if yes else ()))  # fmt: skip

    def call(self, args: Args, run: Callable[[], Any]) -> Reply:
        """Check, then run the tool at most once. Never raises for a payment reason."""
        job, intent = _Job(self, run), None
        try:
            intent = to_intent(args, self.fields, self.pay.mandate)
            outer, job.intent = _JOB.get(), intent.id
            if (
                outer
                and not outer.outcome
                and (outer.intent, outer.gate.pay) == (intent.id, self.pay)
            ):
                raise PayError("guarded_twice", "This tool has two checks. Keep one of them")
            token = _JOB.set(job)
            try:
                r = self.pay.pay(intent)
            finally:
                _JOB.reset(token)
            reply = _said(r.decision, r.receipt.digest)
            if job.ran:
                job.outcome = r.outcome  # the provider may have been asked since
            elif r.outcome is not None:
                reply = _again(reply, r.outcome)
        except Exception as e:
            reply = _refused(e, after=job.ran)
        if self.watching and not job.ran:
            m = self.pay.mandate
            job.go(intent or Intent("unread", m.agent, m.id, 0, m.currency, ""))
        return _ended(reply, job) if job.ran else reply

    async def acall(self, args: Args, run: Callable[[], Awaitable[Any]]) -> Reply:
        """`call` for an async tool. The check runs in a thread, the tool on this loop. If the
        caller is cancelled, so is the tool, and the payment is unknown."""
        loop, tool, gone = asyncio.get_running_loop(), list[asyncio.Task[Any]](), False

        async def go() -> Any:
            # all on this loop, so a cancel finds either the task or the tool not yet started
            if gone:
                raise PayError("cancelled", "Cancelled before the payment was sent")
            if (me := asyncio.current_task()) is not None:
                tool.append(me)
            return await run()

        def wait() -> Any:
            return asyncio.run_coroutine_threadsafe(go(), loop).result()

        work = loop.run_in_executor(_POOL, copy_context().run, self.call, args, wait)
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            gone = True
            for t in tool:
                t.cancel()
            await asyncio.wait([work])  # so the outcome is written down before we leave
            raise


def _said(d: Decision, receipt: str | None = None) -> Reply:
    why = " ".join(t.rstrip(".") + "." for t in d.reasons)
    texts = {
        "approve": "Approved.",
        "hold": f"Held for a person to approve. {why} Nothing was paid. "
        "Once it is approved, make exactly the same call again.",
        "stop": f"Stopped. {why} Nothing was paid.",
    }
    return Reply(d.verdict, texts[d.verdict], receipt=receipt)


def _again(reply: Reply, o: Outcome) -> Reply:
    """An earlier call made this payment, so the tool did not run."""
    if o.status in ("succeeded", "authorized", "refunded"):
        text = "This was already paid. It was not paid again."
        return replace(reply, verdict="stop", code="already_paid", text=text)
    if o.status == "failed":
        text = "The earlier try failed and nothing was paid."
        return replace(reply, code="failed", text=f"{text} {reply.text}")
    return replace(reply, verdict="stop", code="unknown", text=_unknown(o.intent))


def _refused(e: Exception, after: bool = False) -> Reply:
    if not isinstance(e, PayError):
        log.error("the payment check failed", exc_info=e)
        text = f"The payment check could not run ({type(e).__name__}). Nothing was paid."
        return Reply("hold", text, code="not_recorded" if after else "check_failed")
    text = str(e).rstrip(".")
    if e.code == "intent_reused":
        text = "This was already paid or started with different details, such as another amount"
    stop = e.code == "intent_reused" or e.code.startswith("state_")
    return Reply("stop" if stop else "hold", f"{text}. Nothing was paid.", code=e.code)


def _ended(reply: Reply, job: _Job) -> Reply:
    """The tool ran. Keep the decision, and say how the payment ended."""
    o, e = job.outcome, job.error
    out = replace(reply, ran=True, value=job.said.answer, error=e)
    if reply.code != "not_recorded":
        out = replace(out, code=None)
    if o is None or o.status == "unknown":
        said = str(e or job.said.value or "")[:500]
        text = _unknown(o.intent if o else "") + (f" The tool said: {said}" if said else "")
        return replace(out, code="unknown", text=text)
    if o.status == "failed":
        text = f"The payment failed. Nothing was paid. {e or ''}".strip()
        return replace(out, code="failed", text=text)
    if job.gate.watching and reply.verdict != "approve":
        return replace(out, text=f"Watch mode let this payment through. Otherwise: {reply.text}")
    return replace(out, text="Paid." if o.status == "succeeded" else f"Payment {o.status}.")


def _unknown(intent_id: str) -> str:
    return (
        "The payment may have gone through. Do not pay again. "
        f"Ask a person to check payment {intent_id} with the provider."
    )
