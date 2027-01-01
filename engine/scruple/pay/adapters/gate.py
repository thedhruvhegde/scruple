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
import re
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from ..canon import digest
from ..client import Result
from ..model import Intent, Mandate, Outcome, PayError, Rail, Verdict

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


# ISO 4217 minor units where they are not 2, and the stablecoins' own.
DIGITS = {
    **dict.fromkeys("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF".split(), 0),
    **dict.fromkeys("BHD IQD JOD KWD LYD OMR TND".split(), 3),
    **dict.fromkeys("USDC USDT EURC".split(), 6),
}
CARD = re.compile(r"(?<!\d)(?<!\d[ -])\d(?:[ -]?\d){12,18}(?![ -]?\d)")
MOST = 10**15  # more than any real payment, and exact in every JSON reader


def to_intent(args: Args, fields: Fields, mandate: Mandate) -> Intent:
    """The payment this tool call would make. Nothing in the id comes from the clock, the
    framework's call id or the model's prose, so a retry is the same payment."""
    if _has_card(args):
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
    amount = _amount(args, fields, currency)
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
        facts={} if part is None else {"part": str(part)},
    )


def _text(args: Args, name: str) -> str:
    v = args.get(name)
    if isinstance(v, bool) or not isinstance(v, str | int) or not str(v).strip():
        raise PayError("missing_argument", f"The tool call needs a value for '{name}'")
    return str(v)


def _amount(args: Args, fields: Fields, currency: str) -> int:
    v, name = args.get(fields.amount), fields.amount
    if v is None:
        raise PayError("missing_argument", f"The tool call needs a value for '{name}'")
    wrong = PayError("bad_amount", f"'{name}' must be a whole number of minor units, above zero")
    if fields.unit == "major":
        places = DIGITS.get(currency, 2)
        wrong = PayError(
            "bad_amount",
            f"'{name}' must be above zero with at most {places} decimals in {currency}",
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
        minor = d.scaleb(places)
        if minor != minor.to_integral_value():
            raise wrong
        v = int(minor)
    if isinstance(v, bool) or not isinstance(v, int) or not 0 < v < MOST:
        raise wrong
    return v


def _id(v: Any) -> str:
    if isinstance(v, Decimal | date):
        return str(v)
    raise PayError(
        "missing_argument", "Set Fields(reference=...): this call has nothing to name it"
    )


def _has_card(v: Any) -> bool:
    if isinstance(v, Mapping):
        return any(_has_card(k) or _has_card(x) for k, x in v.items())
    if isinstance(v, list | tuple | set | frozenset):
        return any(map(_has_card, v))
    return isinstance(v, str | int) and any(_luhn(m) for m in CARD.findall(str(v)))


def _luhn(text: str) -> bool:
    digits = [int(c) for c in reversed(text) if c.isdigit()]
    return sum(digits[::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2]) in range(0, 999, 10)


class _Job:
    """One call of the tool, from the moment the rail is asked to pay."""

    def __init__(self, gate: Gate, run: Callable[[], Any]) -> None:
        self.gate, self.run = gate, run
        self.ran, self.said = False, Said(None, None)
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
            return self.status(intent.id) or unknown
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
        store = getattr(self.gate.pay, "store", None)
        spend = store.get(intent_id) if store is not None else None
        if spend is not None and spend.state == "spent":
            return Outcome(intent_id, "succeeded", spend.amount_minor)
        if self.gate.status is None:
            return Outcome(intent_id, "unknown")
        try:
            return self.gate.status(intent_id)
        except Exception:
            log.exception("status= failed")
            return Outcome(intent_id, "unknown")


log = logging.getLogger("scrumple")
_JOB: ContextVar[_Job | None] = ContextVar("scrumple_job", default=None)
# Our own threads: a tool may need the loop's default ones while we wait for it.
_POOL = ThreadPoolExecutor(64, "scrumple")


class ToolRail:
    """The rail every guarded tool of one `Scrumple` shares. It runs the current call's tool."""

    name = "tool"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: set[str] = set()

    @contextmanager
    def one(self, intent_id: str) -> Iterator[None]:
        """Two identical calls at once: the second must not ask a provider that has not yet
        heard of the first."""
        with self._lock:
            if intent_id in self._open:
                raise PayError("in_progress", "This payment is being made now. Do not pay again")
            self._open.add(intent_id)
        try:
            yield
        finally:
            with self._lock:
                self._open.discard(intent_id)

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
        self._rail = pay.rail
        self.pay, self.fields, self.outcome, self.status = pay, fields, outcome, status

    @property
    def watching(self) -> bool:
        return getattr(self.pay, "mode", "enforce") == "watch"

    def check(self, args: Args) -> Reply:
        """Decide without paying."""
        try:
            return _decided(self.pay.authorize(to_intent(args, self.fields, self.pay.mandate)))
        except Exception as e:
            return _refused(e)

    def held(self, args: Args) -> Reply | None:
        """What to ask a person before the call, for frameworks that can pause. None if there
        is nothing a person could approve, and always None in watch mode."""
        r = None if self.watching else self.check(args)
        return r if r is not None and r.verdict == "hold" and r.code is None else None

    def approve(self, args: Args, by: str) -> None:
        """A person said yes to exactly these arguments."""
        if not isinstance(by, str) or not by.strip():
            raise PayError("no_name", "An approval needs the name of the person who gave it")
        intent = to_intent(args, self.fields, self.pay.mandate)
        self.pay.approve(self.pay.authorize(intent), by.strip())

    def call(self, args: Args, run: Callable[[], Any]) -> Reply:
        """Check, then run the tool at most once. Never raises for a payment reason."""
        job, intent = _Job(self, run), None
        try:
            intent = to_intent(args, self.fields, self.pay.mandate)
            with self._rail.one(intent.id):
                token = _JOB.set(job)
                try:
                    reply = _decided(self.pay.pay(intent))
                finally:
                    _JOB.reset(token)
        except Exception as e:
            reply = _refused(e, after=job.ran)
        if self.watching and not job.ran:
            m = self.pay.mandate
            job.go(intent or Intent("unread", m.agent, m.id, 0, m.currency, ""))
        return _ended(reply, job) if job.ran else reply

    async def acall(self, args: Args, run: Callable[[], Awaitable[Any]]) -> Reply:
        """`call` for an async tool. The check runs in a thread, the tool on this loop. If the
        caller is cancelled, so is the tool, and the payment is unknown."""
        loop, tool, gone = asyncio.get_running_loop(), list[Future[Any]](), threading.Event()

        async def go() -> Any:
            return await run()

        def wait() -> Any:
            if gone.is_set():
                raise PayError("cancelled", "Cancelled before the payment was sent")
            tool.append(asyncio.run_coroutine_threadsafe(go(), loop))
            return tool[0].result()

        work = loop.run_in_executor(_POOL, copy_context().run, self.call, args, wait)
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            gone.set()
            for t in tool:
                t.cancel()
            await asyncio.wait([work])  # so the outcome is written down before we leave
            raise


def _decided(r: Result) -> Reply:
    """Words for a decision, and for a payment that was already there."""
    d, o = r.decision, r.outcome
    why = " ".join(t.rstrip(".") + "." for t in d.reasons)
    texts = {
        "approve": "Approved.",
        "hold": f"Held for a person to approve. {why} Nothing was paid. "
        "Once it is approved, make exactly the same call again.",
        "stop": f"Stopped. {why} Nothing was paid.",
    }
    reply = Reply(d.verdict, texts[d.verdict], receipt=r.receipt.digest)
    if o is None:
        return reply
    if o.status in ("succeeded", "authorized"):
        text = "This was already paid. It was not paid again."
        return replace(reply, verdict="stop", code="already_paid", text=text)
    if o.status == "failed":
        text = "The earlier attempt failed and nothing was paid. Make the same call to try again."
        return replace(reply, verdict="hold", code="failed", text=text)
    return replace(reply, verdict="stop", code="unknown", text=_unknown(o.intent))


def _refused(e: Exception, after: bool = False) -> Reply:
    if not isinstance(e, PayError):
        log.error("the payment check failed", exc_info=e)
        text = f"The payment check could not run ({type(e).__name__}). Nothing was paid."
        return Reply("hold", text, code="not_recorded" if after else "check_failed")
    text = str(e).rstrip(".")
    if e.code == "intent_reused":
        text = "This was already paid or started with different details, such as another amount"
    stop = e.code in ("intent_reused", "in_progress") or e.code.startswith("state_")
    tail = "" if e.code == "in_progress" else " Nothing was paid."
    return Reply("stop" if stop else "hold", f"{text}.{tail}", code=e.code)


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
