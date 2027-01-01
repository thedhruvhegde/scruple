"""NACHA files: fixed lines of 94 characters that carry US bank transfers (ACH).

`lint` finds what a bank would send a file back for: counts, totals, check digits, order. It
checks the layout only, from public descriptions of it, and not the Nacha Operating Rules.
`read` gives the payments of a file that passes, and refuses a file it would only half
understand."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ...pay import digest
from ..model import Ask, ConnectError, intent_for
from ..model import Reading as _Reading
from .common import MAX_BYTES, FilePayment, destination, free_text, invoice_in, place

WIDTH = 94
MAX_PROBLEMS = 1000
_CREDIT = {"22", "32", "42", "52"}
_DEBIT = {"27", "37", "47", "55"}
_QUIET = {"23", "24", "33", "34", "43", "44", "53", "54", "28", "29", "38", "39", "48", "49"}
_RETURNED = {"21", "26", "31", "36", "41", "46", "51", "56"}
_CREDIT_CLASSES = {"PPD", "CCD", "CTX", "CIE", "WEB"}
_CLASS = re.compile(r"[A-Z]{3}")


@dataclass(frozen=True, slots=True)
class Problem:
    """`warning`: a bank may still take the file."""

    line: int
    code: str
    text: str
    warning: bool = False


@dataclass
class _Totals:
    entries: int = 0  # entry and addenda lines
    hash: int = 0
    debit: int = 0
    credit: int = 0

    def add(self, other: _Totals) -> None:
        self.entries += other.entries
        self.hash += other.hash
        self.debit += other.debit
        self.credit += other.credit


@dataclass
class _Entry:
    line: int
    header: str
    raw: str
    addenda: list[str] = field(default_factory=list)


def _lines(data: bytes) -> list[str]:
    if len(data) > MAX_BYTES:
        raise ConnectError("too_large", f"The file is over {MAX_BYTES} bytes")
    if not data.isascii():
        raise ConnectError("bad_text", "An ACH file holds plain ASCII text only")
    text = data.decode("ascii")
    if "\n" not in text and "\r" not in text:
        return [text[i : i + WIDTH] for i in range(0, len(text), WIDTH)]
    return text.replace("\r\n", "\n").rstrip("\n").split("\n")


def lint(data: bytes) -> tuple[Problem, ...]:
    """Every problem found, in file order, up to a thousand."""
    return tuple(_walk(data)[0])


def _check_digit(routing: str) -> bool:
    return sum(int(d) * w for d, w in zip(routing, (3, 7, 1) * 3, strict=True)) % 10 == 0


def _is_day(raw: str) -> bool:
    try:
        date(2000 + int(raw[:2]), int(raw[2:4]), int(raw[4:]))
    except ValueError:
        return False
    return True


def _walk(data: bytes) -> tuple[list[Problem], list[_Entry]]:
    lines = _lines(data)
    out: list[Problem] = []
    entries: list[_Entry] = []
    whole, batch = _Totals(), _Totals()
    header, batches, last_trace, closed = "", 0, "", False

    def bad(code: str, text: str, warning: bool = False) -> None:
        if len(out) < MAX_PROBLEMS:
            out.append(Problem(n, code, text, warning))

    def number(raw: str, what: str) -> int:
        if raw.isdigit():
            return int(raw)
        bad("not_a_number", f"The {what} must be all digits")
        return 0

    def totals(line: str, at: int, t: _Totals, what: str) -> None:
        """The count, hash and two sums, which sit side by side in both control records."""
        width = 6 if what == "batch" else 8
        for name, size, found in (
            ("count of entries", width, t.entries), ("entry hash", 10, t.hash % 10**10),
            ("debit total", 12, t.debit), ("credit total", 12, t.credit),
        ):  # fmt: skip
            said = number(line[at : at + size], f"{what} {name}")
            at += size
            if said != found:
                bad("control_total", f"The {what} {name} says {said} and the lines give {found}")

    def finish() -> None:
        last = entries[-1] if entries and entries[-1].header is header else None
        if last and (last.raw[78] == "1") != bool(last.addenda):
            bad("addenda", "The entry above and its extra lines do not agree")

    n = 1
    for n, line in enumerate(lines, 1):
        kind = line[:1]
        if len(line) != WIDTH:
            bad("line_length", f"The line has {len(line)} characters and needs {WIDTH}")
            line = line[:WIDTH].ljust(WIDTH)
        if closed:
            if line != "9" * WIDTH:
                bad("order", "Something follows the end of the file")
            continue
        if (n == 1) != (kind == "1"):
            bad("order", "The file header must be the first line, and only that")
        if kind == "1":
            if line[34:40] != "094101":
                bad("file_header", "The file header does not give the standard sizes")
            if not _is_day(line[23:29]):
                bad("date", "The file date is not a real date")
        elif kind == "5":
            if header:
                bad("order", "A batch starts before the last one ended")
            header, batch, last_trace, batches = line, _Totals(), "", batches + 1
            if line[1:4] not in ("200", "220", "225"):
                bad("service_class", "The batch must say 200, 220 or 225")
            if not _CLASS.fullmatch(line[50:53]):
                bad("entry_class", "The batch has no three letter entry class")
            if not line[53:63].strip():
                bad("description", "The batch has no entry description")
            if not _is_day(line[69:75]):
                bad("date", "The effective date is not a real date")
        elif kind == "6":
            finish()
            if not header:
                bad("order", "An entry is outside a batch")
            entries.append(_Entry(n, header, line))
            code, amount = line[1:3], number(line[29:39], "amount")
            batch.entries += 1
            batch.hash += number(line[3:11], "routing number")
            if line[3:12].isdigit() and not _check_digit(line[3:12]):
                bad("routing_number", "The routing number has a wrong check digit")
            debit = code[1:] >= "5"  # in every kind of account, the second digit says which way
            if code not in _CREDIT | _DEBIT | _QUIET | _RETURNED:
                bad("transaction_code", "The transaction code is not one in use")
            elif code in _QUIET and amount:
                bad("amount", "A test or zero entry must not carry an amount")
            elif header[1:4] == ("220" if debit else "225"):
                bad("service_class", "The entry goes the other way from what its batch allows")
            if debit:
                batch.debit += amount
            else:
                batch.credit += amount
            if header[50:53] != "IAT" and not line[12:29].strip():
                bad("account", "The entry has no account number")
            if not (trace := line[79:94]).isdigit():
                bad("trace", "The trace number must be all digits")
            elif trace <= last_trace:
                bad("trace", "Trace numbers must go up within a batch")
            last_trace = trace
        elif kind == "7":
            batch.entries += 1
            if not entries or entries[-1].header is not header or not header:
                bad("order", "An extra line follows no entry")
            else:
                entries[-1].addenda.append(line)
        elif kind == "8":
            finish()
            if not header:
                bad("order", "A batch ends that never started")
            totals(line, 4, batch, "batch")
            for a, b, c, what in ((1, 4, 1, "service class"), (44, 54, 40, "company id"),
                                  (79, 87, 79, "bank"), (87, 94, 87, "batch number")):  # fmt: skip
                if header and line[a:b] != header[c : c + b - a]:
                    bad("batch_control", f"The {what} differs from the start of the batch")
            whole.add(batch)
            header = ""
        elif kind == "9":
            if header:
                bad("order", "The file ends inside a batch")
            if number(line[1:7], "batch count") != batches:
                bad("control_total", f"The file has {batches} batches and its last line differs")
            totals(line, 13, whole, "file")
            blocks = -(-len(lines) // 10)
            if number(line[7:13], "block count") != blocks:
                bad("block_count", f"The file fills {blocks} blocks of ten lines", True)
            closed = True
        elif kind != "1":
            bad("record_type", "The line starts with no known record type")
    if not closed:
        bad("order", "The file has no end record")
    if len(lines) % 10:
        bad("padding", "The file is not filled up to a multiple of ten lines", True)
    return out, entries


def read(data: bytes, ask: Ask, *, key: bytes) -> tuple[FilePayment, ...]:
    """The credits in a file: money leaving the company. Test and zero entries are left out,
    because they move no money.

    Refused whole: a file that also collects money, returns, and international entries. Names
    in this format stop at 22 characters, so map them with `Ask.payees`. Without one invoice
    number in the extra lines, the reference is the effective date and trace number: a file
    made again on another day is then not seen as the same debt.

    We write no NACHA file. Take the payments that were not approved out of the original
    yourself before it goes to the bank: nothing here does."""
    problems, entries = _walk(data)
    for p in problems:
        if not p.warning:
            raise ConnectError("nacha_file", f"Line {p.line}: {p.text}", "Run lint to see them all")
    out = []
    for e in entries:
        with place(f"line {e.line}"):
            code, kind = e.raw[1:3], e.header[50:53]
            if code in _QUIET:
                continue
            if code in _DEBIT:
                fix = "Ask for a file of credits only, without an offset entry"
                raise ConnectError("debit_entry", "The file also collects money", fix)
            if code in _RETURNED or kind not in _CREDIT_CLASSES:
                raise ConnectError("unsupported", f"We cannot check {kind} entries of this kind")
            out.append(FilePayment(f"line {e.line}", _payment(e, kind, ask, key)))
    if not out:
        raise ConnectError("empty", "The file holds no payments")
    ids = [p.reading.intent.id for p in out]
    if len(set(ids)) != len(ids):
        raise ConnectError("same_payment_twice", "Two payments in the file are for one debt")
    return tuple(out)


def _payment(e: _Entry, kind: str, ask: Ask, key: bytes) -> _Reading:
    raw, head = e.raw, e.header
    name = raw[58:74] if kind == "CTX" else raw[54:76]
    words = free_text(*(a[3:83] for a in e.addenda))
    trace, day = raw[79:94], head[69:75]
    intent = intent_for(
        ask,
        amount_minor=int(raw[29:39]),
        currency="USD",
        payee=free_text(name) or "unnamed",
        rail="ach",
        account=destination(raw[12:29], key, raw[3:12]),
        reference=invoice_in(words) or f"ach {day} {trace}",
        purpose=free_text(head[53:63], words),
        # a yes is for this instruction exactly; the trace number and extra lines are in it
        facts={"entry_class": kind, "instruction": digest([head[:87], raw, e.addenda])},
    )
    note = "Names in this format stop at 22 characters"
    ids = {"trace": trace, "company": head[40:50].strip(), "entry_description": head[53:63].strip()}
    return _Reading("nacha", kind, intent, ids=ids, notes=(note,))
