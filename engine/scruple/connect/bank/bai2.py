"""BAI2 statements: the comma separated format US banks use to report balances and entries."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from ...pay import BankEntry
from ..model import MAX_MINOR, ConnectError
from ..wire import account_ref, currency
from .common import (
    MAX_BYTES,
    MAX_ROWS,
    bank_label,
    free_text,
    invoice_in,
    moment,
    place,
    with_ids,
)

_BACK = {"252", "255", "257", "258", "552", "555", "557", "558"}  # returns and reversals
_WHOLE = {"1", "2", "3", "4"}  # as-of: interim and final, for the day before and for today


@dataclass
class _Sum:
    total: int = 0
    records: int = 0
    children: int = 0


def read(
    data: bytes, *, key: bytes, payees: Mapping[str, str] | None = None
) -> tuple[BankEntry, ...]:
    """Every entry (record 16), with money out above zero. The control totals at every level
    must add up, so a cut or edited file is refused. Interim statements give `pending`
    entries. Codes that do not say which way the money went (700 and up) are refused, except
    890, which moves none. The format has no field for the other party: `payees` maps words
    found in the entry's text to your own ids, and an entry matching two stays unnamed."""
    return with_ids(_entries(data, key, payees or {}))


def _records(data: bytes) -> Iterator[tuple[int, list[str], int]]:
    """Logical records: the line, its pieces, and how many lines it took. A piece after the
    first comes from an 88 line, which always starts at a new field."""
    if len(data) > MAX_BYTES:
        raise ConnectError("too_large", f"The file is over {MAX_BYTES} bytes")
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise ConnectError("bad_text", "The file is not plain text") from None
    if len(lines) > MAX_ROWS:
        raise ConnectError("too_large", f"The file has over {MAX_ROWS} lines")
    at = 0
    pieces: list[str] = []
    for n, line in enumerate(lines, 1):
        line = line.rstrip()
        if not line:
            continue
        if line.startswith("88,") and pieces:
            pieces.append(line[3:].removesuffix("/"))
            continue
        if pieces:
            yield at, pieces, len(pieces)
        at, pieces = n, [line.removesuffix("/")]
    if pieces:
        yield at, pieces, len(pieces)


def _whole(raw: str, signed: bool = False) -> int:
    digits = raw.lstrip("+-") if signed and raw[:1] in ("+", "-") else raw
    if (not (digits.isascii() and digits.isdigit()) or len(digits) > 40
            or int(digits) > MAX_MINOR * 1000):  # fmt: skip
        raise ConnectError("amount", "An amount or count is not a whole number")
    return -int(digits) if raw[0] == "-" else int(digits)


def _after_funds(fields: list[str], i: int) -> int:
    """Skip the funds type at `i` and the availability fields it brings."""
    kind = fields[i].upper() if i < len(fields) else ""
    if kind not in ("", "0", "1", "2", "Z", "V", "S", "D"):
        raise ConnectError("bad_field", "A funds type is not one of the format")
    if kind == "D":
        if i + 1 >= len(fields):
            raise ConnectError("bad_field", "A funds type has its details missing")
        return i + 2 + 2 * _whole(fields[i + 1])
    return i + 1 + {"V": 2, "S": 3}.get(kind, 0)


def _balances(fields: list[str]) -> int:
    """The sum of the amounts in an account record, which the control total includes."""
    total, i = 0, 3
    while i < len(fields):
        if i + 1 < len(fields) and fields[i + 1]:
            total += _whole(fields[i + 1], signed=True)
        i = _after_funds(fields, i + 3)
    return total


def _entries(data: bytes, key: bytes, payees: Mapping[str, str]) -> Iterator[tuple[str, BankEntry]]:
    file, group, account = _Sum(), _Sum(), _Sum()
    open_ = ""  # the last of 01, 02 and 03 that is still open
    at, state, group_code, code, own = 0, "", "", "", ""
    ended = False
    parent = {"01": "", "02": "01", "03": "02", "16": "03", "49": "03", "98": "02", "99": "01"}
    for n, pieces, used in _records(data):
        with place(f"line {n}"):
            fields = [f.strip() for f in ",".join(pieces).split(",")]
            kind = fields[0]
            if ended or kind not in parent or open_ != parent[kind]:
                raise ConnectError("order", "The line is not one that can come here")
            fields += [""] * (9 - len(fields) if kind in ("01", "02", "49", "98", "99") else 0)
            if kind == "01":
                open_, file.records = "01", used
                if fields[8] != "2":
                    raise ConnectError("unsupported", "This is not version 2 of the format")
            elif kind == "02":
                if fields[3] != "1":
                    raise ConnectError("unsupported", "The group is a deletion, correction or test",
                                       "Import the statement it replaces by hand")  # fmt: skip
                open_, group = "02", _Sum(records=used)
                at, group_code = _day(fields[4]), currency(fields[6] or "USD")
                if fields[7] not in _WHOLE | {""}:
                    raise ConnectError("bad_field", "The group does not say what time it is for")
                state = "pending" if fields[7] in ("1", "3") else "posted"
            elif kind == "03":
                fields += [""] * (3 - len(fields))
                open_, account = "03", _Sum(_balances(fields), used)
                own, code = account_ref(fields[1], key), currency(fields[2] or group_code)
            elif kind == "16":
                account.records += used
                entry = _entry(pieces, at, code, state, payees)
                if entry is not None:
                    account.total += abs(entry.amount_minor)
                    yield own, entry
            elif kind == "49":
                _agree(fields[1:3], account.total, account.records + used)
                group.total += account.total
                group.records += account.records + used
                group.children += 1
                open_ = "02"
            elif kind == "98":
                _agree(fields[1:4], group.total, group.children, group.records + used)
                file.total += group.total
                file.records += group.records + used
                file.children += 1
                open_ = "01"
            else:
                _agree(fields[1:4], file.total, file.children, file.records + used)
                ended = True
    if not ended:
        raise ConnectError("order", "The file is cut off before its last record")


def _agree(said: list[str], *found: int) -> None:
    if [_whole(x, signed=True) for x in said] != list(found):
        raise ConnectError("control_total", "The total or count is not what the lines give")


def _day(raw: str) -> int:
    if len(raw) != 6 or not raw.isdigit():
        raise ConnectError("bad_date", "The group has no date")
    return moment(f"20{raw[:2]}-{raw[2:4]}-{raw[4:]}")


def _entry(
    pieces: list[str], at: int, code: str, state: str, payees: Mapping[str, str]
) -> BankEntry | None:
    raw = ",\n".join(pieces).split(",")  # a line break marks where an 88 line began
    fields = [f.strip() for f in raw]
    if len(fields) < 3:
        raise ConnectError("bad_field", "The entry has too few fields")
    kind, amount = fields[1], _whole(fields[2] or "0")
    if kind == "890" and not amount:
        return None
    if not (len(kind) == 3 and kind.isdigit() and "100" <= kind <= "699") or not fields[2]:
        raise ConnectError("unsupported", "The entry does not say which way the money went")
    if amount > MAX_MINOR:
        raise ConnectError("amount", "The amount is too large to be real")
    i = _after_funds(fields, 3)
    bank, customer = [*fields[i : i + 2], "", ""][:2]
    text = ",".join(raw[i + 2 :]).replace(",\n", " ")
    text = free_text("Returned or reversed." if kind in _BACK else "", text)
    named = {v for k, v in payees.items() if k.casefold() in text.casefold()}
    return BankEntry(
        id="",
        amount_minor=amount if kind >= "400" else -amount,
        currency=code,
        at=at,
        rail_ref=bank_label(bank),
        reference=invoice_in(text) or bank_label(customer),
        payee=named.pop() if len(named) == 1 else None,
        text=text,
        status="posted" if state == "posted" else "pending",
    )
