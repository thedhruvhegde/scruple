"""The part the framework adapters share, without a framework."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator
from typing import Any

import pytest

from scruple.pay import PayError
from scruple.pay.adapters.wrap import accept, wrap
from tests.pay_adapter_pause import CALL, Rig

SMALL = {**CALL, "amount_cents": 100}


class Context:
    """What a framework passes to a tool. It has no canonical form."""


def test_the_context_reaches_the_tool_but_not_the_gate() -> None:
    rig, ctx, got = Rig(), Context(), list[Any]()

    def pay(c: Context, **k: Any) -> str:
        got.append(c)
        return "sent"

    asked: list[dict[str, Any]] = []

    def ask(c: Any, args: dict[str, Any]) -> str | None:
        assert c is ctx
        asked.append(args)
        return None

    fn = wrap(rig.gate, pay, context=Context, takes="c", ask=ask)
    assert fn(ctx, **SMALL) == "sent" and got == [ctx] and asked == [SMALL]


@pytest.mark.parametrize("by_name", [True, False])
def test_a_tool_without_a_context_gets_a_wrapper_with_one(by_name: bool) -> None:
    rig, ctx = Rig(), Context()
    fn = wrap(rig.gate, rig.pay_invoice, context=Context)
    assert next(iter(inspect.signature(fn).parameters)) == "tool_context"
    out = fn(tool_context=ctx, **SMALL) if by_name else fn(ctx, **SMALL)
    assert out["id"] == "tr_1"


def test_async_tools_are_awaited_and_errors_are_unknown() -> None:
    rig = Rig()

    async def pay(invoice_id: str, supplier: str, account: str, amount_cents: int) -> str:
        rig.paid.append(invoice_id)
        raise TimeoutError

    fn = wrap(rig.gate, pay)
    assert "Do not pay again" in asyncio.run(fn(**SMALL))
    assert "Do not pay again" in asyncio.run(fn(**SMALL)) and rig.paid == ["INV-1"]


def test_ask_can_end_the_call() -> None:
    rig = Rig()
    fn = wrap(rig.gate, rig.pay_invoice, context=Context, ask=lambda c, a: "no")
    assert fn(Context(), **SMALL) == "no" and rig.paid == []


def test_a_def_that_returns_a_coroutine_is_refused_not_counted_as_paid() -> None:
    rig = Rig()

    async def send() -> None:
        rig.paid.append("sent")

    def pay(invoice_id: str, supplier: str, account: str, amount_cents: int) -> Any:
        return send()

    assert "async def" in wrap(rig.gate, pay)(**SMALL) and rig.paid == []


def test_what_cannot_be_guarded_is_refused_at_once() -> None:
    rig = Rig()

    def stream(amount_cents: int) -> Iterator[int]:
        yield amount_cents

    def misnamed(invoice_id: str, vendor: str, account: str, amount_cents: int) -> None: ...

    with pytest.raises(TypeError, match="misnamed has no argument named 'supplier'"):
        wrap(rig.gate, misnamed)

    with pytest.raises(PayError, match="streams"):
        wrap(rig.gate, stream)
    with pytest.raises(PayError, match="already has a check"):
        wrap(rig.gate, wrap(rig.gate, rig.pay_invoice))


def test_a_yes_needs_a_name_and_a_hold() -> None:
    rig = Rig()
    for context in ({}, {"by": ""}, {"by": None}, None):
        assert "does not say who" in str(accept(rig.gate, CALL, lambda c: c["by"], context))
    assert accept(rig.gate, SMALL, lambda c: "", {}) is None  # nothing to approve
    assert "has seen" in str(accept(rig.gate, CALL, lambda c: "maria", {}))
    assert rig.gate.ask(CALL) is not None
    assert accept(rig.gate, CALL, lambda c: "maria", {}) is None
    assert rig.gate.check(CALL).verdict == "approve"
