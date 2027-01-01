"""Put a gate around a function: shared by the decorators and the framework adapters.

Around the function inside a tool, not in a hook beside it, for two reasons. The framework has already checked the
arguments and filled in defaults, so what we judge is what the tool will get. And an error
from the tool reaches the gate before the framework turns it into a friendly string, which
would otherwise look like a payment that worked."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from ..model import PayError
from .gate import Gate, Reply

CONTEXT = "tool_context"  # the name ADK passes it by; the others pass it first
Ask = Callable[[Any, dict[str, Any]], str | None]


def wrap(
    gate: Gate,
    fn: Callable[..., Any],
    *,
    context: Any = None,
    takes: str | None = None,
    ask: Ask | None = None,
    ends: Callable[[Reply], Any] | None = None,
) -> Callable[..., Any]:
    """`fn`, run only if the gate approves. It returns the reason as text if not, or what
    `ends` makes of the reply.

    `context` is the type of the framework's own first argument and `takes` its name in
    `fn`; if `fn` has none, one is added. It is never shown to the gate. `ask` runs before
    the gate with the context and the arguments: it may pause the run by raising, or end
    the call by returning a text."""
    if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
        raise PayError("not_supported", "A tool that streams its result cannot be guarded")
    if getattr(fn, "__scrumple__", None) is not None:
        raise PayError("guarded_twice", "This function already has a check. Use one of the two")
    sig = inspect.signature(fn)
    add = context is not None and takes is None
    takes = takes or CONTEXT
    if add:
        first = inspect.Parameter(
            takes, inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=context
        )
        sig = sig.replace(parameters=[first, *sig.parameters.values()])
    rest = [p.name for p in sig.parameters.values() if p.kind is p.VAR_KEYWORD]
    answer = ends or (lambda r: r.answer)
    for name in gate.fields.names:
        if name not in sig.parameters and not rest:
            raise TypeError(f"{getattr(fn, '__name__', 'The tool')} has no argument named '{name}'")

    def split(
        a: tuple[Any, ...], k: dict[str, Any]
    ) -> tuple[Any, dict[str, Any], Callable[[], Any]]:
        bound = sig.bind(*a, **k)
        bound.apply_defaults()
        args = dict(bound.arguments)
        ctx = args.pop(takes) if context is not None else None
        for name in rest:
            more = args.pop(name)
            if twice := more.keys() & args.keys():  # f(amount, /, **k) takes two of one name
                raise TypeError(f"The tool got two values for '{min(twice)}'")
            args |= more
        if add:
            a, k = a[1:], {n: v for n, v in k.items() if n != takes}
        return ctx, args, functools.partial(fn, *a, **k)

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def inner(*a: Any, **k: Any) -> Any:
            ctx, args, run = split(a, k)
            text = ask(ctx, args) if ask else None
            return text if text is not None else answer(await gate.acall(args, run))
    else:

        @functools.wraps(fn)
        def inner(*a: Any, **k: Any) -> Any:
            ctx, args, run = split(a, k)
            text = ask(ctx, args) if ask else None
            return text if text is not None else answer(gate.call(args, lambda: _now(run)))

    out: Any = inner
    out.__scrumple__ = gate
    if ends is not None:
        return inner
    out.__signature__ = sig.replace(return_annotation=Any)
    out.__annotations__ = {**fn.__annotations__, "return": Any} | ({takes: context} if add else {})
    # a name no one can import, so a framework that saves tools by name cannot restore `fn`
    out.__qualname__ = f"wrap.<locals>.{getattr(fn, '__name__', 'tool')}"
    return inner


def _now(run: Callable[[], Any]) -> Any:
    got = run()
    if inspect.isawaitable(got):  # nothing has run yet, so this is a refusal, not a payment
        if inspect.iscoroutine(got):
            got.close()
        raise PayError("async_tool", "Declare the payment tool with `async def`")
    return got


def accept(
    gate: Gate, args: dict[str, Any], approver: Callable[[Any], str], ctx: Any
) -> str | None:
    """The framework says a person approved this call. Record who.
    Returns why the yes did not count, or None to go on to the check."""
    if gate.held(args) is None:  # no yes is needed: the check decides
        return None
    try:
        by = approver(ctx)
    except (AttributeError, LookupError, TypeError):  # the name was not sent
        by = ""
    try:
        gate.approve(args, by)
    except PayError as e:
        return f"Not paid. {e}"
    return None
