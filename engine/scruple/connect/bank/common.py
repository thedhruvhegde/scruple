"""What every bank file reader shares: account names, dates, references and stable entry ids."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from ...pay import BankEntry, Decision, Intent, Outcome, PayError, Result, digest
from ...pay.canon import card_number
from ..model import ConnectError, Reading
from ..wire import account_ref, is_iban, screen

MAX_BYTES = 20_000_000
MAX_ROWS = 200_000
_IBAN = re.compile(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}")
_TIME = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,9})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?"
)
_NUMBER = r"[A-Z0-9][A-Z0-9/_.-]*[0-9][A-Z0-9/_-]*"
_INVOICE = re.compile(
    r"RMR\*IV\*([^*\\~\s]{1,50})"  # the X12 820 remittance line used in ACH addenda
    rf"|\b(?:INVOICE|INV|BILL)\b(?:\s*(?:NO|NR|NUMBER)\b)?[\s.:#]*(?<!-)({_NUMBER})"
    rf"|\b(INV-?{_NUMBER})",
    re.I,
)


@dataclass(frozen=True, slots=True)
class FilePayment:
    """One payment in a file. `at` is its place in that file, for a person to find it."""

    at: str
    reading: Reading


class FileRail:
    """Lets `Scrumple.pay` decide a payment that will leave in a bank file. It moves nothing:
    it says `pending`, so the budget stays reserved until the bank's answer is settled.

    A payment seen before comes back with the code `already_sent`, and `to_send` leaves it out
    of the next file. `sent` is where that is remembered: pass a mapping you keep on disk to
    remember it across restarts. Without one, a payment reserved before a restart is `unknown`,
    because this rail cannot tell.

    Tell it the bank's answers too, or a payment the bank refused can never be sent again:

        for answer in read_pacs002(report, sent):
            pay.settle(rail.hear(answer))

    If a file never reached the bank, do the same with a `failed` outcome for each payment."""

    name = "bank_file"
    scales = True  # the file keeps the amount it was written with

    def __init__(self, sent: MutableMapping[str, Outcome] | None = None) -> None:
        self._sure = sent is not None
        self._sent = {} if sent is None else sent

    def pay(self, intent: Intent) -> Outcome:
        o = Outcome(intent.id, "pending", intent.amount_minor, intent.currency, intent.account)
        self._sent[intent.id] = replace(o, code="already_sent")
        return o

    def hear(self, answer: Outcome) -> Outcome:
        self._sent[answer.intent] = replace(answer, code=answer.code or "already_sent")
        return answer

    def status(self, intent_id: str) -> Outcome | None:
        seen = self._sent.get(intent_id)
        return seen if seen or self._sure else Outcome(intent_id, "unknown", code="restarted")

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise PayError("no_refund", "Money sent by bank file comes back only through the bank")


def to_send(results: Iterable[Result]) -> dict[str, Decision]:
    """The approved payments that are in no file yet, as `write_approved` wants them."""
    return {r.intent.id: r.decision for r in results
            if r.outcome is not None and r.outcome.status == "pending"
            and r.outcome.code is None}  # fmt: skip


@contextmanager
def place(where: str) -> Iterator[None]:
    """Say where in the file a refusal happened, without quoting the file."""
    try:
        yield
    except ConnectError as e:
        raise ConnectError(e.code, f"{where}: {e}", e.fix) from None


def destination(account: str, key: bytes, bank: str = "") -> str:
    """One reference for one account, the same from every format. An IBAN names its own bank.
    Any other number means nothing without the bank, and the same number at another bank is
    another account, so the bank is part of the reference."""
    number, bank = (re.sub(r"[\s-]", "", x).upper() for x in (account, bank))
    if is_iban(number):
        return account_ref(number, key)
    if _IBAN.fullmatch(number) and not bank:
        raise ConnectError("bad_account", "The IBAN has a wrong check digit")
    if not bank:
        raise ConnectError("bad_account", "An account number without its bank is not enough",
                           "Give the IBAN, or the bank's routing number or BIC too")  # fmt: skip
    if not number or len(number) > 64 or len(bank) > 35:
        raise ConnectError("bad_account", "The account is empty or too long")
    if len(bank) == 11 and bank.endswith("XXX"):
        bank = bank[:8]  # a BIC's head office, written in full
    return account_ref(f"{bank}:{number}", key)


def moment(raw: str) -> int:
    """An ISO date or date and time to milliseconds. No offset means UTC."""
    m = _TIME.fullmatch(raw)
    try:
        if m is None:
            raise ValueError
        t = datetime.fromisoformat(raw)
        t = t if t.tzinfo else t.replace(tzinfo=UTC)
        return int(t.timestamp()) * 1000
    except (ValueError, OverflowError):
        raise ConnectError("bad_date", "A date is missing or not a real date") from None


def free_text(*parts: str, limit: int = 1000) -> str:
    """Words from the file, checked for card numbers."""
    out = " ".join(" ".join(parts).split())[:limit]
    screen(out)
    return out


def invoice_in(text: str) -> str | None:
    """The one invoice number a remittance text names. None when it names none or several."""
    text = text.strip()[:1000]
    if re.fullmatch(_NUMBER, text, re.I):
        return text
    found = {next(filter(None, m.groups())) for m in _INVOICE.finditer(text)}
    return found.pop() if len(found) == 1 else None


def bank_label(raw: str) -> str | None:
    """A reference a bank made up. One long number in ten looks like a card number, so these
    are shortened and not refused: a statement must stay readable."""
    clean = " ".join(raw.split())[:140]
    return f"hidden_{clean[-4:]}" if card_number(clean) else clean or None


def with_ids(rows: Iterable[tuple[str, BankEntry]]) -> tuple[BankEntry, ...]:
    """Give each entry an id that stays the same when an overlapping statement is read. The
    text beside each entry is our own account, which `BankEntry` has no field for."""
    seen: Counter[str] = Counter()
    out = []
    for own, e in rows:
        about = [own, e.rail_ref, e.at, e.amount_minor, e.currency]
        name = digest(about if e.rail_ref else [*about, e.reference, e.payee, e.text])
        seen[name] += 1
        out.append(replace(e, id="be_" + digest([name, seen[name]])[:32]))
    return tuple(out)
