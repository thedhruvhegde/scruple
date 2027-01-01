"""`guard` and `guard_text`: the check as a decorator, for any function that pays."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, cast

from .fields import Fields
from .gate import Gate, NotPaid, Pay, Ran, Reply, Status
from .wrap import wrap

P = ParamSpec("P")
T = TypeVar("T")


def guard(
    pay: Pay, fields: Fields, *, outcome: Ran | None = None, status: Status | None = None
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """The wrapped function pays only if the check approves, and raises `NotPaid` if not.
    Works on `def` and `async def`. The gate is kept on the function as `__scrumple__`.

    What the function itself raises comes through unchanged. Calling again is safe: the
    payment is then known to be unfinished and is not sent twice."""
    gate = Gate(pay, fields, outcome=outcome, status=status)

    def deco(fn: Callable[P, T]) -> Callable[P, T]:
        return cast("Callable[P, T]", wrap(gate, fn, ends=_value))

    return deco


def guard_text(
    pay: Pay, fields: Fields, *, outcome: Ran | None = None, status: Status | None = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """`guard` for a function that an agent framework calls. Put it directly above `def`, below
    the framework's own `@tool`. If the check does not approve, the function returns the reason
    as text: a model can act on that, where an exception would end the run. Your own program
    should use `guard`: it must not read a sentence as a payment."""
    gate = Gate(pay, fields, outcome=outcome, status=status)
    return lambda fn: wrap(gate, fn)


def _value(r: Reply) -> Any:
    if r.error is not None:
        r.error.add_note(r.text)
        raise r.error
    if not r.ran:
        raise NotPaid(r)
    return r.value


def gate_of(fn: Callable[..., Any]) -> Gate | None:
    gate = getattr(fn, "__scrumple__", None)
    return gate if isinstance(gate, Gate) else None
