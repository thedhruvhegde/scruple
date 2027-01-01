"""The shared path every adapter takes: arguments to a payment, the gate, and the decorator."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.pay import (
    Intent,
    MemoryStore,
    Outcome,
    PayError,
    RemoteScrumple,
    Scrumple,
    SqliteStore,
    Term,
    digest,
)
from scruple.pay.adapters import (
    Fields,
    Gate,
    NotPaid,
    Reply,
    Said,
    gate_of,
    guard,
    payment_id,
    to_intent,
)
from tests.pay_conformance import (
    FIELDS,
    MANDATE,
    NOW,
    Conformance,
    Ledger,
    Records,
    gate,
    invoice,
)


def scrumple(**k: Any) -> Scrumple:
    return Scrumple(MANDATE, facts=[Records()], now=lambda: NOW, **k)


class Plain:
    """No framework: the program calls the decorated function and reads `NotPaid`."""

    def run(self, g: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        pay = guard(g.pay, g.fields)(tool)
        seen = [""] * len(calls)

        def one(n: int) -> None:
            try:
                seen[n] = str(pay(**calls[n]))
            except NotPaid as e:
                seen[n] = str(e)

        threads = [threading.Thread(target=one, args=(n,)) for n in range(len(calls))]
        for t in threads:
            t.start()
            if not parallel:
                t.join()
        for t in threads:
            t.join()
        return seen


class PlainAsync:
    def run(self, g: Gate, tool: Callable[..., Any], calls: Sequence[dict[str, Any]],
            parallel: bool = False) -> list[str]:  # fmt: skip
        async def atool(**k: Any) -> Any:
            return tool(**k)

        pay = guard(g.pay, g.fields)(atool)

        async def one(c: dict[str, Any]) -> str:
            try:
                return str(await pay(**c))
            except NotPaid as e:
                return str(e)

        async def main() -> list[str]:
            if parallel:
                return list(await asyncio.gather(*map(one, calls)))
            return [await one(c) for c in calls]

        return asyncio.run(main())


class TestPlain(Conformance):
    harness = Plain()


class TestPlainAsync(Conformance):
    harness = PlainAsync()


# arguments to a payment


def code(args: dict[str, Any], fields: Fields = FIELDS) -> str:
    with pytest.raises(PayError) as e:
        to_intent(args, fields, MANDATE)
    return e.value.code


def test_to_intent_names_every_fact() -> None:
    i = to_intent(invoice(), FIELDS, MANDATE)
    assert (i.agent, i.mandate, i.payee, i.account) == ("buyer", "m1", "s1", "US1")
    assert (i.amount_minor, i.currency, i.rail, i.reference) == (10_000, "USD", "ach", "INV-1")
    assert (i.made_at, i.purpose) == (0, "")


def test_the_id_comes_from_the_invoice_and_not_from_the_rest() -> None:
    def pid(**k: Any) -> str:
        return to_intent({**invoice(), **k}, replace(FIELDS, part="part"), MANDATE).id

    assert pid() == pid(memo="again, please") == pid(invoice_id=" INV-1 ") == pid(part=None)
    assert len({pid(), pid(invoice_id="INV-2"), pid(supplier="s2"), pid(part=1)}) == 4


def test_without_a_reference_the_models_words_do_not_make_a_new_payment() -> None:
    f = replace(FIELDS, reference=None, unit="major")

    def pid(**k: Any) -> str:
        return to_intent({**invoice(), **k}, f, MANDATE).id

    assert pid(amount_cents=12.5) == pid(amount_cents="12.50") == pid(amount_cents=Decimal("12.5"))
    assert pid(memo="March paper") == pid(memo="Paper for March") == pid()
    assert len({pid(), pid(account="US2"), pid(supplier="s2"), pid(amount_cents=1)}) == 4


def test_every_argument_is_part_of_what_was_approved() -> None:
    """A tool can take a second account that nobody mapped."""

    @dataclass
    class Bank:
        routing: str

    def bound(**k: Any) -> str:
        return digest(to_intent({**invoice(), **k}, FIELDS, MANDATE).bound())

    assert bound() == bound(memo="") == bound(memo=None)
    assert bound(bank=Bank("021")) == bound(bank=Bank("021")) != bound(bank=Bank("999"))
    assert bound(tags={"a", "b"}) == bound(tags={"b", "a"})
    assert bound(client=object()) == bound(client=object())  # its address is not its value
    assert "021" not in str(to_intent({**invoice(), "bank": Bank("021")}, FIELDS, MANDATE))

    g, big = gate(), {**invoice(amount=80_000), "routing_number": "021000021"}
    g.call(big, lambda: "sent")
    g.approve(big, "Ana")
    other = {**big, "routing_number": "999999999"}
    assert g.call(other, raises(AssertionError("ran"))).verdict == "hold"
    assert g.call(big, lambda: "sent").answer == "sent"


@pytest.mark.parametrize("name", ["amount_cents", "supplier", "account", "invoice_id"])
@pytest.mark.parametrize("value", [None, "", " ", True, ["x"]])
def test_an_argument_we_cannot_read_is_refused(name: str, value: Any) -> None:
    assert code({**invoice(), name: value}) in ("missing_argument", "bad_amount")


@pytest.mark.parametrize("bad", [0, -1, 12.0, "100", 10**15, float("nan")])
def test_minor_units_are_whole_numbers(bad: Any) -> None:
    assert code(invoice(amount=bad)) == "bad_amount"


@pytest.mark.parametrize(
    "bad", [0, -1, 12.345, "12,50", "nan", "inf", "1e999999999", "1e-9", True, [], "9" * 500]
)
def test_major_units_are_exact_or_refused(bad: Any) -> None:
    assert code(invoice(amount=bad), replace(FIELDS, unit="major")) == "bad_amount"


@given(st.integers(1, 10**12))
def test_major_units_never_round(minor: int) -> None:
    f = replace(FIELDS, unit="major")
    for text in (f"{minor // 100}.{minor % 100:02d}", float(Decimal(minor) / 100)):
        assert to_intent(invoice(amount=text), f, MANDATE).amount_minor == minor  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("currency", "amount", "minor"),
    [("jpy", 500, 500), ("KWD", "1.234", 1234), ("USDC", 0.0012, 1200)],
)
def test_major_units_follow_the_currency(currency: str, amount: Any, minor: int) -> None:
    f = replace(FIELDS, unit="major", currency="ccy")
    i = to_intent({**invoice(amount=amount), "ccy": currency}, f, MANDATE)
    assert (i.amount_minor, i.currency) == (minor, currency.upper())


def test_a_currency_argument_nobody_mapped_is_refused_unless_it_is_ours() -> None:
    assert code({**invoice(), "currency": "EUR"}) == "missing_argument"
    assert to_intent({**invoice(), "currency": "usd"}, FIELDS, MANDATE).currency == "USD"


@pytest.mark.parametrize(
    "card",
    [
        "4242424242424242",
        "pay 4242 4242 4242 4242 now",
        4242424242424242,
        {"deep": [{"pan": "4242-4242-4242-4242"}]},
    ],
)
def test_card_numbers_are_refused_and_not_repeated(card: Any) -> None:
    ran: list[int] = []
    r = gate().call({**invoice(), "memo": card}, lambda: ran.append(1))
    assert (r.code, ran) == ("card_number", [])
    assert "4242" not in r.text


# how a payment ends


def ends(run: Callable[[], Any], g: Gate | None = None) -> Reply:
    return (g or gate()).call(invoice(), run)


def raises(e: BaseException) -> Callable[[], Any]:
    def run() -> Any:
        raise e

    return run


def state(g: Gate) -> str | None:
    assert isinstance(g.pay, Scrumple)
    spend = g.pay.store.get(to_intent(invoice(), FIELDS, MANDATE).id)
    return spend.state if spend else None


def test_any_error_from_the_tool_is_unknown_and_never_paid_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    g = gate()
    r = ends(raises(RuntimeError("GET /pay?key=sk_live_1 timed out")), g)
    assert (r.ran, r.code, r.ok, state(g)) == (True, "unknown", False, "held")
    assert "Do not pay again" in r.answer
    assert "RuntimeError" in r.answer
    assert "sk_live" not in r.answer + caplog.text  # an exception's text can hold a key
    assert "raised RuntimeError" in caplog.text
    assert ", in raises" in caplog.text or ", in run" in caplog.text
    again = ends(raises(AssertionError("ran twice")), g)
    assert (again.ran, again.code) == (False, "unknown")
    assert "Do not pay again" in again.answer


def test_a_tool_that_says_it_sent_nothing_can_be_called_again() -> None:
    g = gate()
    r = ends(raises(PayError("declined", "The bank declined it")), g)
    assert (r.code, state(g)) == ("failed", "released")
    assert r.answer == "The payment failed. Nothing was paid. The bank declined it"
    assert ends(lambda: "sent", g).answer == "sent"
    assert ends(raises(AssertionError("ran twice")), g).code == "already_paid"


def test_a_person_can_settle_an_unknown_payment() -> None:
    g = gate()
    r = ends(raises(TimeoutError()), g)
    assert isinstance(g.pay, Scrumple)
    payment = next(w for w in r.text.split() if w.startswith("pay_"))
    g.pay.settle(Outcome(payment, "failed"))
    assert ends(lambda: "sent", g).answer == "sent"


def test_status_settles_an_unknown_payment() -> None:
    """It gets the payment, and the tool can send the payment's id for it to look up."""
    booked: dict[str, int] = {}

    def tool() -> None:
        booked[payment_id()] = 10_000
        raise TimeoutError

    def status(i: Intent) -> Outcome | None:
        assert i.reference == "INV-1"
        return Outcome(i.id, "succeeded", booked[i.id], "USD") if i.id in booked else None

    g = gate(status=status)
    r = ends(tool, g)  # asked at once: the money did go through
    assert (r.code, r.answer, state(g)) == (None, "Paid.", "spent")
    assert ends(raises(AssertionError("ran twice")), g).code == "already_paid"
    with pytest.raises(PayError, match="inside a guarded tool"):
        payment_id()


def test_a_provider_that_cannot_find_it_does_not_send_it_again() -> None:
    def broken(_: Intent) -> Outcome:
        raise ConnectionError

    for status in (lambda _: None, broken):
        g = gate(status=status)
        for run in (raises(TimeoutError()), raises(AssertionError("ran twice"))):
            assert ends(run, g).code == "unknown"
        assert state(g) == "held"


def test_two_processes_cannot_both_send_while_one_is_at_it(tmp_path: Any) -> None:
    """The provider has not booked the first payment yet, so it knows of none."""
    seen: list[Reply] = []
    gates = [gate(SqliteStore(tmp_path / "pay.db", "local"), status=lambda _: None)
             for _ in range(2)]  # fmt: skip

    def slow() -> str:
        seen.append(ends(raises(AssertionError("ran twice")), gates[1]))
        return "sent"

    assert ends(slow, gates[0]).answer == "sent"
    assert [(r.ran, r.code) for r in seen] == [(False, "unknown")]


def test_a_try_the_provider_says_failed_is_written_down_before_another() -> None:
    """Two callers could both hear of the failure, so neither sends on that word alone."""
    said = False
    g = gate(status=lambda i: Outcome(i.id, "failed") if said else None)
    ends(raises(TimeoutError()), g)
    said = True
    r = ends(raises(AssertionError("too early")), g)
    assert (r.ran, r.code, state(g)) == (False, "failed", "released")
    assert "same call again" in r.answer
    # an old failure says nothing about the try after it
    assert ends(raises(TimeoutError()), g).code == "unknown"
    assert ends(raises(AssertionError("ran twice")), g).code == "unknown"
    assert state(g) == "held"


def test_outcome_reads_what_the_tool_returned() -> None:
    def outcome(intent: Any, value: Any) -> Outcome:
        return Outcome("whatever", value["status"], value.get("amount", 0), "USD")

    for value, code_, state_ in [
        ({"status": "succeeded"}, None, "spent"),
        ({"status": "failed"}, "failed", "released"),
        ({"status": "pending"}, None, "held"),
        ({}, "unknown", "held"),  # it could not be read
    ]:
        g = gate(outcome=outcome)
        r = ends(lambda v=value: v, g)  # type: ignore[misc]
        assert (r.code, state(g)) == (code_, state_)
        assert r.answer == (value if code_ != "unknown" else r.text)


def test_an_answer_the_framework_made_from_an_error_is_unknown() -> None:
    r = ends(lambda: Said("wrapped", "boom", failed=True))
    assert r.code == "unknown"
    assert "boom" in r.answer
    assert ends(lambda: Said("wrapped", "fine")).answer == "wrapped"


def test_a_failure_to_record_does_not_hide_that_the_tool_ran() -> None:
    class Full(MemoryStore):
        def commit(self, *_: Any, **__: Any) -> Any:
            raise OSError("disk is full")

    r = ends(lambda: "sent", gate(Full()))
    assert (r.ran, r.code, r.answer) == (True, "not_recorded", "sent")


def test_a_broken_check_pays_nothing() -> None:
    class Broken(MemoryStore):
        def reserve(self, *_: Any, **__: Any) -> Any:
            raise OSError("disk")

    r = ends(raises(AssertionError("ran")), gate(Broken()))
    assert (r.ran, r.verdict, r.code) == (False, "hold", "check_failed")


def test_same_invoice_with_another_amount() -> None:
    g = gate()
    ends(lambda: "sent", g)
    r = g.call(invoice(amount=9_999), raises(AssertionError("ran")))
    assert (r.verdict, r.code) == ("stop", "intent_reused")
    assert "different details" in r.text

    g = gate()
    ends(raises(PayError("declined", "no funds")), g)
    r = g.call(invoice(amount=9_999), raises(AssertionError("ran")))
    assert "a reference of its own" in r.text  # nothing was paid, so say how to go on


def test_a_refusal_inside_the_tool_does_not_mean_the_tool_paid_nothing() -> None:
    fee = guard(scrumple(), FIELDS)(lambda invoice_id, supplier, account, amount_cents: "sent")
    sent: list[int] = []

    def tool() -> None:
        sent.append(1)
        fee(**invoice("FEE-1", account="US9"))

    g = gate()
    assert ends(tool, g).code == "unknown"
    assert ends(tool, g).code == "unknown"
    assert sent == [1]


@pytest.mark.parametrize("args", [invoice(account="US9"), invoice(amount=80_000), {}, invoice()])
def test_watch_always_runs_the_tool_once(args: dict[str, Any], tmp_path: Any) -> None:
    g, ran = Gate(scrumple(mode="watch"), FIELDS), Ledger(tmp_path / "sent")
    assert g.held(args) is None
    for n in (1, 2):
        r = g.call(args, lambda: ran.pay_invoice(**invoice()))
        assert (r.answer["status"], len(ran.lines)) == ("sent", n)


def test_watch_runs_the_tool_when_the_check_is_broken() -> None:
    class Broken(MemoryStore):
        def terms(self, *_: Any, **__: Any) -> Any:
            raise OSError("disk")

    assert (
        ends(lambda: "sent", Gate(scrumple(mode="watch", store=Broken()), FIELDS)).answer == "sent"
    )


def test_asking_first_does_not_use_the_budget_or_block_the_payment() -> None:
    g = gate()
    assert g.check(invoice()).verdict == "approve"
    assert g.held(invoice()) is None
    with pytest.raises(PayError, match="not waiting"):
        g.approve(invoice(), "Ana")
    assert state(g) is None
    assert ends(lambda: "sent", g).answer == "sent"


def test_an_approval_needs_a_name_and_not_the_agents() -> None:
    g = gate()
    for by in ("", "  ", None, "buyer", " buyer "):
        with pytest.raises(PayError):
            g.approve(invoice(amount=80_000), by)  # type: ignore[arg-type]
    assert g.held(invoice(amount=80_000)) is not None


def test_a_yes_covers_only_the_problems_that_were_shown() -> None:
    class Changing(Records):
        new = False

        def terms(self, i: Any) -> Any:
            text = "The account was changed an hour ago"
            more = (Term("account_change", "deny", True, "record", "vendor master", text),)
            return (*super().terms(i), *(more if self.new else ()))

    records, big = Changing(), invoice(amount=80_000)
    g = gate(records=records)
    with pytest.raises(PayError) as e:
        g.approve(big, "Ana")
    assert e.value.code == "not_shown"
    question = g.ask(big)
    assert question is not None
    assert g.ask(big) == question  # asking again is the same question
    records.new = True
    g.approve(big, "Ana")
    r = g.call(big, raises(AssertionError("ran")))
    assert (r.verdict, "an hour ago" in r.text, "need a person" in r.text) == ("hold", True, False)
    g.approve(big, "Ana")
    assert g.call(big, lambda: "sent").answer == "sent"


def test_a_service_needs_a_mandate_to_guard_a_tool() -> None:
    with pytest.raises(PayError) as e:
        Gate(RemoteScrumple("http://localhost:1", "key"), FIELDS)
    assert e.value.code == "no_mandate"


def test_one_scrumple_guards_many_tools_but_takes_no_other_rail() -> None:
    pay = scrumple()
    Gate(pay, FIELDS)
    Gate(pay, FIELDS)
    with pytest.raises(PayError) as e:
        Gate(scrumple(rail=object()), FIELDS)
    assert e.value.code == "two_rails"


def test_calling_scrumple_pay_directly_pays_nothing() -> None:
    g = gate()
    assert isinstance(g.pay, Scrumple)
    r = g.pay.pay(to_intent(invoice(), FIELDS, MANDATE))
    assert r.outcome is not None
    assert r.outcome.status == "failed"


# the decorator


def test_the_decorator_keeps_the_function_and_fills_in_defaults() -> None:
    @guard(scrumple(), FIELDS)
    def pay(invoice_id: str, amount_cents: int, supplier: str = "s1", account: str = "US9") -> int:
        """Pay it."""
        return amount_cents

    assert (pay.__name__, pay.__doc__) == ("pay", "Pay it.")
    assert gate_of(pay) is not None
    assert gate_of(print) is None
    with pytest.raises(NotPaid, match="on file") as e:
        pay("INV-1", 5)
    assert e.value.code == "stop"
    assert pay("INV-1", 5, account="US1") == 5


def test_the_decorator_checks_its_field_names() -> None:
    with pytest.raises(TypeError, match="no argument named 'amount_cents'"):
        guard(scrumple(), FIELDS)(lambda supplier: None)


def test_a_wrapper_that_hides_an_async_tool_is_not_taken_for_a_payment() -> None:
    def retry(fn: Callable[..., Any]) -> Callable[..., Any]:
        return lambda invoice_id, supplier, account, amount_cents: fn()

    async def tool() -> None:
        raise AssertionError("ran")

    pay = scrumple()
    with pytest.raises(PayError, match="async def"):
        guard(pay, FIELDS)(retry(tool))(**invoice())
    assert pay.receipts[-1].body["outcome"]["status"] == "failed"

    def stream(invoice_id: str, supplier: str, account: str, amount_cents: int) -> Any:
        yield 1

    with pytest.raises(PayError, match="streams"):
        guard(pay, FIELDS)(stream)


def test_one_name_with_two_values_is_refused() -> None:
    def pay(amount_cents: int, /, **k: Any) -> None:
        raise AssertionError("ran")

    with pytest.raises(TypeError, match="two values for 'amount_cents'"):
        guard(scrumple(), FIELDS)(pay)(90_000, **invoice(amount=1))


def test_the_tools_own_exception_comes_through_with_our_note() -> None:
    ran = []

    @guard(scrumple(), FIELDS)
    def pay(invoice_id: str, amount_cents: int, supplier: str, account: str) -> None:
        ran.append(1)
        raise TimeoutError("slow bank")

    with pytest.raises(TimeoutError, match="slow bank") as e:
        pay(**invoice())
    assert "Do not pay again" in e.value.__notes__[0]
    with pytest.raises(NotPaid, match="Do not pay again"):
        pay(**invoice())
    assert ran == [1]


def test_a_tool_guarded_twice_is_refused_and_does_not_hang() -> None:
    pay, ran = scrumple(), []
    inner = guard(pay, FIELDS)(lambda invoice_id, supplier, account, amount_cents: ran.append(1))
    r = Gate(pay, FIELDS).call(invoice(), lambda: inner(**invoice()))
    assert (r.code, ran) == ("failed", [])
    assert "two checks" in r.answer


# async


def test_more_payments_at_once_than_the_loop_has_threads() -> None:
    """A tool which needs the loop's own threads must not wait for threads that wait for it."""

    async def main() -> list[Reply]:
        m = replace(MANDATE, total_minor=10**9)
        g = Gate(Scrumple(m, facts=[Records()], now=lambda: NOW), FIELDS)
        return await asyncio.gather(
            *(g.acall(invoice(f"INV-{n}"), lambda: asyncio.to_thread(lambda: "sent"))
              for n in range(50))
        )  # fmt: skip

    assert all(r.answer == "sent" for r in asyncio.run(asyncio.wait_for(main(), 20)))


def test_a_cancelled_payment_stops_the_tool_and_is_unknown() -> None:
    g, seen = gate(), []

    async def main() -> Reply:
        started = asyncio.Event()

        async def tool() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                seen.append("cancelled")
                raise

        task = asyncio.create_task(g.acall(invoice(), tool))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert state(g) == "held"
        return await g.acall(invoice(), tool)

    r = asyncio.run(main())
    assert seen == ["cancelled"]
    assert (r.ran, r.code) == (False, "unknown")


def test_a_payment_cancelled_before_it_was_sent_can_be_made_again() -> None:
    at, go_on = threading.Event(), threading.Event()

    class Slow(Records):
        def terms(self, i: Any) -> Any:
            at.set()
            go_on.wait(5)
            return super().terms(i)

    g = gate(records=Slow())

    async def tool() -> str:
        return "sent"

    async def main() -> Reply:
        task = asyncio.create_task(g.acall(invoice(), tool))
        await asyncio.to_thread(at.wait, 5)
        task.cancel()
        asyncio.get_running_loop().call_soon(go_on.set)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert state(g) == "released"
        return await g.acall(invoice(), tool)

    assert asyncio.run(main()).answer == "sent"


def test_cancelling_at_any_moment_never_hangs_or_leaves_it_half_done() -> None:
    async def tool() -> str:
        await asyncio.sleep(0)
        return "sent"

    async def main() -> None:
        for n in range(150):
            g = gate()
            task = asyncio.create_task(g.acall(invoice(), tool))
            for _ in range(1 + n % 15):
                await asyncio.sleep(0)
            task.cancel()
            await asyncio.wait([task])
            assert state(g) in ("held", "released", "spent")
            assert isinstance(g.pay, Scrumple)
            assert any("outcome" in r.body for r in g.pay.receipts)

    asyncio.run(asyncio.wait_for(main(), 30))


def test_ledger_reads_an_empty_file(tmp_path: Any) -> None:
    assert Ledger(tmp_path / "none").lines == []
