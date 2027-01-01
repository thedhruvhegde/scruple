"""One company, its people and its agent, around a `Net` in memory: for the service tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from scruple.integrations.signing import LinkSigner
from scruple.net.keys import Keyring
from scruple.net.model import Caller, Db
from scruple.net.service import Net
from scruple.pay import Intent, Mandate, Outcome

from .memory import MemoryDb

NOW = 1_800_000_000_000
MINUTE, DAY = 60_000, 86_400_000
ACCOUNT = "GB00TEST000123456789"
OWNER, AGENT, ERP, FEED, ANA, BEN = (
    Caller("acme", name) for name in ("owner", "buyer", "erp", "feed", "ana", "ben")
)
EVE = Caller("other", "ana")  # the same name, in another company


def intent(id: str = "p1", amount: int = 10_000, **k: Any) -> Intent:
    given = {"payee": "s1", "account": ACCOUNT, "rail": "ach", "reference": f"INV-{id}", **k}
    return Intent(id, "buyer", "m1", amount, "USD", **given)


def line(id: str, amount: int, *, at: int = NOW, **k: Any) -> dict[str, Any]:
    return {"id": id, "amount_minor": amount, "currency": "USD", "at": at, **k}


@dataclass
class World:
    db: Db = field(default_factory=MemoryDb)
    quote: Callable[..., Any] | None = None
    at: int = NOW

    def __post_init__(self) -> None:
        self.net = Net(
            self.db,
            Keyring(self.db, [bytes(range(32))], NOW),
            now=lambda: self.at,
            links=LinkSigner({"k": b"l" * 32}, "k"),
            quote=self.quote,
        )
        self.mandate()
        self.payee()

    def mandate(self, id: str = "m1", two_over: int | None = 40_000, **k: Any) -> dict[str, Any]:
        terms = {"currency": "USD", "per_payment_minor": 50_000, "total_minor": 100_000,
                 "ask_over_minor": 20_000, **k}  # fmt: skip
        m = Mandate(id, "Acme", "buyer", valid_from=NOW - DAY, valid_until=NOW + 90 * DAY, **terms)
        return self.net.put_mandate(OWNER, m, two_over_minor=two_over)

    def payee(self, id: str = "s1", name: str = "Oak Furniture", account: str = ACCOUNT) -> None:
        checked = {"id": account, "verified_at": NOW - 90 * DAY, "how": "known_contact"}
        self.net.put_record(ERP, "payee", id, {"name": name, "accounts": [checked]})

    def ask(self, id: str = "p1", amount: int = 10_000, **k: Any) -> dict[str, Any]:
        return self.net.authorize(AGENT, intent(id, amount, **k))

    def paid(self, id: str = "p1", amount: int = 10_000, **k: Any) -> dict[str, Any]:
        """The agent pays, and reports it."""
        return self.net.outcome(AGENT, id, Outcome(id, "succeeded", amount, "USD", **k))

    def held(self, id: str = "p1", amount: int = 30_000, **k: Any) -> str:
        """Ask for a payment that needs a person. Returns the hold's id."""
        answer = self.ask(id, amount, **k)
        assert answer["status"] == "held", answer["decision"]
        return str(answer["hold"]["id"])

    def bank(self, *lines: dict[str, Any]) -> dict[str, Any]:
        return self.net.bank_entries(FEED, lines)

    def differences(self) -> list[str]:
        return [d["kind"] for d in self.net.differences(OWNER)["items"]]

    def events(self) -> list[str]:
        with self.db.begin("acme", write=False) as tx:
            return [d.body["type"] for d in tx.docs("event", limit=1000)]


def why(answer: dict[str, Any]) -> list[str]:
    """The sentences a person reads when a payment is not approved."""
    return [f["text"] for f in answer["decision"]["findings"]
            if f["result"] in ("fail", "conflict", "missing")]  # fmt: skip
