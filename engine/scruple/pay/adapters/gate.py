"""The one path every adapter takes: tool arguments in, a checked payment or a reason out.

The developer's tool is the rail. `Scrumple.pay` decides, reserves, calls the tool and
settles, so an adapter has nothing to get wrong: it passes arguments in and text back.

An unknown payment keeps its budget until someone settles it: `scrumple settle`, or
`pay.settle(Outcome(payment_id, "failed"))` in code. Give `status=` to ask the provider on the
next call, and send `payment_id()` along with the payment so that it can answer."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, replace
from traceback import format_tb
from typing import Any, ClassVar, Protocol

from ..canon import digest, parse
from ..client import Result, Scrumple
from ..decide import decide
from ..model import Decision, Intent, Mandate, Outcome, PayError, Rail, Verdict
from ..receipt import SCHEMA, Receipt
from .fields import Args, Fields, to_intent

Ran = Callable[[Intent, Any], Outcome]  # what the tool's return value says happened
# What the provider says about an earlier try, found by `intent.id` if the tool sent it, or by
# the reference. None: it cannot tell. That never sends the payment again, because another
# process may be sending it at this moment.
Status = Callable[[Intent], Outcome | None]


class Pay(Protocol):
    """What an adapter needs: `Scrumple` and `RemoteScrumple` both have it."""

    rail: Rail | None

    @property
    def mandate(self) -> Mandate | None: ...

    def authorize(self, intent: Intent) -> Result: ...

    def approve(self, result: Result, by: str) -> None: ...

    def pay(self, intent: Intent) -> Result: ...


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


class _Job:
    """One call of the tool, from the moment the rail is asked to pay."""

    def __init__(self, gate: Gate, run: Callable[[], Any]) -> None:
        self.gate, self.run = gate, run
        self.ran, self.said = False, Said(None, None)
        self.intent: Intent | None = None
        self.over: Outcome | None = None  # the provider says an earlier try failed
        self.error: Exception | None = None
        self.outcome: Outcome | None = None

    def go(self, intent: Intent) -> Outcome:
        if self.over is not None:  # write that down first: only the next call may send it
            return self.over
        self.ran = True  # first, so that nothing can run the tool a second time
        self.outcome = o = self._go(intent)
        return o

    def _go(self, intent: Intent) -> Outcome:
        unknown = Outcome(intent.id, "unknown", currency=intent.currency)
        try:
            said = self.run()
        except Exception as e:
            self.error = e
            if not isinstance(e, PayError):
                log.warning("the tool raised %s in payment %s\n%s", type(e).__name__, intent.id,
                            _where(e))  # fmt: skip
            # `NotPaid` comes from another guarded tool inside this one, which may have paid
            elif e.code == "guarded_twice" or not (e.code == "unknown" or isinstance(e, NotPaid)):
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
        except Exception as e:
            log.warning("outcome= raised %s\n%s", type(e).__name__, _where(e))
            return unknown

    def status(self, intent_id: str) -> Outcome | None:
        """What became of an earlier try, or of this one if the tool raised. None only when it
        is certain that the tool may run: an earlier try failed and nobody else is at it."""
        unknown = Outcome(intent_id, "unknown", currency=self.gate.mandate.currency)
        past = self.gate.pay.store.receipts(intent_id) if self.gate.local else ()
        if not self.ran and _only_ours(past):
            return None
        if self.gate.status is None or self.intent is None:
            return unknown
        o = self.gate.status(self.intent) or unknown
        if o.status in ("failed", "voided"):
            if any(r.body.get("outcome", {}).get("status") == "failed" for r in past):
                return unknown  # it may mean that older try, and not the one in between
            self.over = o
        return o


def _where(e: Exception) -> str:
    """The traceback without the message, which can hold a key or an account."""
    return "".join(format_tb(e.__traceback__))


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
    scales = True  # the tool was called with its own amount, and this only reports it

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


def payment_id() -> str:
    """Inside a guarded tool: this payment's own id. Send it to the provider as the idempotency
    key or as metadata, and `status=` can look the payment up by it."""
    job = _JOB.get()
    if job is None or job.intent is None:
        raise PayError("no_payment", "Call payment_id() inside a guarded tool, while it runs")
    return job.intent.id


class Gate:
    """One guarded tool. Makes the tool itself the rail, so `Scrumple.pay` keeps its order:
    decide, reserve, pay, settle.

    A normal return counts as paid in full, any exception as unknown. A tool that knows it
    sent nothing says so with `raise PayError("declined", "...")`. Give `outcome=` when the
    return value can say declined, pending or another amount."""

    closed: ClassVar[bool] = False  # while the command line imports a project: nobody pays

    def __init__(
        self, pay: Pay, fields: Fields, *, outcome: Ran | None = None, status: Status | None = None
    ) -> None:
        if pay.rail is None:
            pay.rail = ToolRail()
        if not isinstance(pay.rail, ToolRail):
            raise PayError("two_rails", "A guarded tool is the rail. Leave Scrumple's rail unset")
        if pay.mandate is None:
            raise PayError("no_mandate", "Say what it may pay: RemoteScrumple(mandate=...)")
        self.pay: Any = pay
        self.fields, self.outcome, self.status = fields, outcome, status

    @property
    def mandate(self) -> Mandate:
        mandate: Mandate = self.pay.mandate
        return mandate

    @property
    def local(self) -> bool:
        """Whether decisions are made here, and not by the network service."""
        return isinstance(self.pay, Scrumple)

    @property
    def watching(self) -> bool:
        return getattr(self.pay, "mode", "enforce") == "watch"

    def check(self, args: Args) -> Reply:
        """Decide without paying or setting money aside. Needs a local `Scrumple`."""
        try:
            return _said(self._decide(to_intent(args, self.fields, self.mandate)))
        except Exception as e:
            return _refused(e)

    def held(self, args: Args) -> Reply | None:
        """What a person would be asked before this call. None if there is nothing to approve
        here: in watch mode, and with `RemoteScrumple`, whose holds are approved on its own
        page."""
        if self.watching or not self.local:
            return None
        r = self.check(args)
        return r if r.verdict == "hold" and r.code is None else None

    def ask(self, args: Args) -> Reply | None:
        """`held`, for a framework that is about to pause. What the person is shown is signed
        and kept, so their yes covers that and no problem that turns up later. `receipt` names
        the question, and stays the same while the problems do."""
        if self.held(args) is None:
            return None
        intent = to_intent(args, self.fields, self.mandate)
        now = self._decide(intent)
        for r in self._shown(intent):
            if _problems(r.decision) == _problems(now):
                return _said(r.decision, r.receipt.digest)
        r = self.pay.authorize(intent)
        if r.fresh:  # approved after all, between our two looks: give the budget back
            self.pay.settle(Outcome(intent.id, "voided"))
        return None if r.decision.verdict != "hold" else _said(r.decision, r.receipt.digest)

    def approve(self, args: Args, by: str, receipt: str | None = None) -> None:
        """A person said yes to exactly these arguments, for the reasons they were last shown or
        the ones in `receipt`. A new reason holds the payment again."""
        if not isinstance(by, str) or not by.strip():
            raise PayError("no_name", "The approval does not say who gave it")
        intent = to_intent(args, self.fields, self.mandate)
        if self.watching or self._decide(intent).verdict != "hold":
            raise PayError("not_held", "This payment is not waiting for a person")
        shown = [r for r in self._shown(intent) if receipt in (None, r.receipt.digest)]
        if not shown:
            raise PayError("not_shown", "Nobody has seen this payment yet. Make the call first")
        self.pay.approve(shown[-1], by.strip())

    def _decide(self, intent: Intent) -> Decision:
        p = self.pay
        if not self.local:
            raise PayError("not_here", "The network service decides this. Make the call itself")
        now, yes = p.now(), p.store.approval(digest(intent.bound()))
        return decide(intent, p.terms(intent, now), policy=p.policy, now=now,
                      waived=frozenset(yes.problems if yes else ()))  # fmt: skip

    def _shown(self, intent: Intent) -> list[Result]:
        """Every time this exact payment was held, oldest first."""
        past = [held(r) for r in self.pay.store.receipts(intent.id)]
        key = digest(intent.bound())
        return [r for r in past if r and r.decision.intent_digest == key]

    def call(self, args: Args, run: Callable[[], Any]) -> Reply:
        """Check, then run the tool at most once. Never raises for a payment reason."""
        if Gate.closed:
            return Reply("hold", "The command line is only reading this module, and importing it "
                         "made a payment. Put that call under `if __name__ == \"__main__\":`. "
                         "Nothing was paid.", code="only_reading")  # fmt: skip
        job = _Job(self, run)
        try:
            job.intent = intent = to_intent(args, self.fields, self.mandate)
            outer = _JOB.get()
            same = outer and outer.intent and outer.intent.id == intent.id
            if outer and same and not outer.outcome and outer.gate.pay is self.pay:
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
                reply = self._again(reply, r.outcome)
        except Exception as e:
            reply = self._reused(job.intent) if getattr(e, "code", "") == "intent_reused" else (
                _refused(e, after=job.ran))  # fmt: skip
        if self.watching and not job.ran:
            m, job.over = self.mandate, None
            job.go(job.intent or Intent("unread", m.agent, m.id, 0, m.currency, ""))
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

    def _again(self, reply: Reply, o: Outcome) -> Reply:
        """An earlier call made this payment, so the tool did not run."""
        if o.status in ("succeeded", "authorized", "refunded"):
            text = "This was already paid. It was not paid again."
            if self.fields.reference is None:
                text += " Another payment of the same amount needs a reference to tell them apart."
            return replace(reply, verdict="stop", code="already_paid", text=text)
        if o.status in ("failed", "voided"):
            then = reply.text
            if reply.verdict == "approve":
                then = ("Make exactly the same call again to pay." if self.local else
                        "A person must release it before it can be paid.")  # fmt: skip
            text = f"The earlier try failed and nothing was paid. {then}"
            return replace(reply, code="failed", text=text)
        return replace(reply, verdict="stop", code="unknown", text=_unknown(o.intent))

    def _reused(self, intent: Intent | None) -> Reply:
        """The same reference, and something else is different."""
        old = self.pay.store.get(intent.id) if self.local and intent else None
        text = "This was already paid or started with different details, such as another amount."
        if old is not None and old.state == "released":
            text = ("An earlier try with different details failed. This one was not sent. A "
                    "person has to give the changed payment a reference of its own.")  # fmt: skip
        return Reply("stop", f"{text} Nothing was paid now.", code="intent_reused")


def held(r: Receipt) -> Result | None:
    """The hold this receipt records, as `Scrumple.approve` takes it, or None if it is not one."""
    if r.body["schema"] != SCHEMA or r.body["decision"]["verdict"] != "hold":
        return None
    return Result(parse(Intent, r.body["intent"]), parse(Decision, r.body["decision"]), r)


def _problems(d: Decision) -> set[str]:
    """What is wrong, and what a person has accepted already."""
    return {f.key for f in d.findings if f.key}


def _said(d: Decision, receipt: str | None = None) -> Reply:
    why = " ".join(t.rstrip(".") + "." for t in d.reasons)
    if d.policy == "none":  # the network service did not answer, so there is nothing to approve
        return Reply("hold", f"{why} Nothing was paid.", code="unreachable")
    texts = {
        "approve": "Approved.",
        "hold": f"Held for a person to approve. {why} Nothing was paid. "
        "Once it is approved, make exactly the same call again.",
        "stop": f"Stopped. {why} Nothing was paid.",
    }
    return Reply(d.verdict, texts[d.verdict], receipt=receipt)


def _refused(e: Exception, after: bool = False) -> Reply:
    if not isinstance(e, PayError):
        log.error("the payment check raised %s\n%s", type(e).__name__, _where(e))
        text = f"The payment check could not run ({type(e).__name__}). Nothing was paid."
        return Reply("hold", text, code="not_recorded" if after else "check_failed")
    text = f"{str(e).rstrip('.')}. Nothing was paid."
    return Reply("stop" if e.code.startswith("state_") else "hold", text, code=e.code)


def _ended(reply: Reply, job: _Job) -> Reply:
    """The tool ran. Keep the decision, and say how the payment ended."""
    o, e = job.outcome, job.error
    out = replace(reply, ran=True, value=job.said.answer, error=e)
    if reply.code != "not_recorded":
        out = replace(out, code=None)
    if o is None or o.status == "unknown":
        # an exception's text can hold a key or an address, so the model gets only its name
        said = str(e if isinstance(e, PayError) else type(e).__name__ if e else
                   job.said.value or "")[:500]  # fmt: skip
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
