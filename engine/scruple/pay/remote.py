"""The same calls as `Scrumple`, answered by the network service over HTTP.

The service decides, reserves and signs. The rail stays here, with its credential."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from .client import Result, clock
from .model import Intent, Mandate, Mode, Outcome, PayError, Rail, Term
from .receipt import Receipt


@dataclass
class RemoteScrumple:
    """In enforce mode a service that cannot be reached means hold, never approve."""

    url: str
    key: str = field(repr=False)
    rail: Rail | None = None
    mandate: Mandate | None = None
    mode: Mode = "enforce"
    timeout_s: float = 5.0
    tries: int = 3
    now: Callable[[], int] = clock
    on_result: Callable[[Result], None] | None = None

    def authorize(self, intent: Intent, terms: Iterable[Term] = ()) -> Result:
        raise NotImplementedError

    def pay(self, intent: Intent) -> Result:
        raise NotImplementedError

    def settle(self, o: Outcome) -> Receipt:
        raise NotImplementedError

    def void(self, intent_id: str) -> Receipt:
        raise NotImplementedError

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        raise PayError("not_allowed", "The agent's key cannot approve; use the approval page")
