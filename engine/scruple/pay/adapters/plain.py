"""`guard`: the check as a decorator, for any function that pays."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, cast

from .gate import Args, Fields, Gate, NotPaid, Pay, Ran, Reply, Status

P = ParamSpec("P")
T = TypeVar("T")


def guard(
    pay: Pay, fields: Fields, *, outcome: Ran | None = None, status: Status | None = None
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """The wrapped function pays only if the check approves, and raises `NotPaid` if not.
    Works on `def` and `async def`. The gate is kept on the function as `__scrumple__`.

    What the function itself raises comes through unchanged. Calling again is safe: the
    payment is then known to be unfinished and is not sent twice."""

    def wrap(fn: Callable[P, T]) -> Callable[P, T]:
        gate, sig = Gate(pay, fields, outcome=outcome, status=status), inspect.signature(fn)
        rest = [n for n, p in sig.parameters.items() if p.kind is p.VAR_KEYWORD]
        names = set(sig.parameters)
        for name in (fields.amount, fields.payee, fields.account, fields.reference,
                     fields.part, fields.currency):  # fmt: skip
            if name is not None and name not in names and not rest:
                raise TypeError(f"{fn.__name__} has no argument named '{name}'")

        def named(a: tuple[Any, ...], k: dict[str, Any]) -> Args:
            bound = sig.bind(*a, **k)
            bound.apply_defaults()
            args = dict(bound.arguments)
            for n in rest:
                args.update(args.pop(n))
            return args

        if inspect.iscoroutinefunction(fn):

            async def paid(*a: P.args, **k: P.kwargs) -> Any:
                return _value(await gate.acall(named(a, k), lambda: fn(*a, **k)))
        else:

            def paid(*a: P.args, **k: P.kwargs) -> Any:
                return _value(gate.call(named(a, k), lambda: fn(*a, **k)))

        out = functools.wraps(fn)(paid)
        out.__scrumple__ = gate  # type: ignore[attr-defined]
        return cast("Callable[P, T]", out)

    return wrap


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
