"""`guard_text`: `guard` for a function that an agent framework calls.

A model can only act on a reason it can read. In most frameworks an exception from a tool ends
the run instead, so this one answers in text."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .gate import Fields, Gate, Pay, Ran, Status
from .wrap import wrap


def guard_text(
    pay: Pay, fields: Fields, *, outcome: Ran | None = None, status: Status | None = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Put it directly above `def`, below the framework's own `@tool`. The function pays only
    if the check approves, and returns the reason if not. Your own program should use `guard`,
    which raises: it must not read a sentence as a payment."""
    return lambda fn: wrap(Gate(pay, fields, outcome=outcome, status=status), fn)
