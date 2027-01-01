"""Hostile bank files. `python -m tests.connect.fuzz_bank 25000 1` runs that many from seed 1.

Each input is a good file with bytes, fields or lines changed. A reader may accept it or raise
`ConnectError`. Any other exception, or an input that takes over two seconds, is a bug. Where
a file of payments is accepted, its amounts must be whole, above zero and add up to what an
independent reading of the same text gives."""

from __future__ import annotations

import random
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape

from scruple.connect import ConnectError, books
from scruple.connect.bank import (
    FilePayment,
    bai2,
    nacha,
    read_camt,
    read_pacs002,
    read_pain001,
    table,
)

from .bank_files import (
    ASK,
    BAI2,
    CAMT,
    CARD,
    CSV,
    CSV_COLUMNS,
    KEY,
    NACHA,
    PAIN,
    ach,
    ach_entry,
    batch,
    camt,
    detail,
    ntry,
    pain,
    pay_tx,
    status,
)

TWO = pain(batch([pay_tx(), pay_tx("E2E-2", "0.10", words="INV-8")]), count=2, total="42.10")
STATUS = status(
    "<OrgnlPmtInfAndSts><OrgnlPmtInfId>B-1</OrgnlPmtInfId><TxInfAndSts><OrgnlEndToEndId>E2E-1"
    "</OrgnlEndToEndId><TxSts>ACSC</TxSts></TxInfAndSts></OrgnlPmtInfAndSts>"
)
BILLS = CSV.replace(b"-42.00", b"42.00").replace(b",,x", b",PO-8,x")
SENT = read_pain001(PAIN, ASK, key=KEY)
Read = Callable[[bytes], Any]
TARGETS: dict[str, tuple[Read, tuple[bytes, ...]]] = {
    "pain.001": (lambda b: read_pain001(b, ASK, key=KEY), (PAIN, TWO)),
    "camt": (lambda b: read_camt(b, key=KEY, sent=SENT),
             (CAMT, camt(ntry(details=detail("A", "40") + detail("B", "2"))))),
    "pacs.002": (lambda b: read_pacs002(b, SENT), (STATUS,)),
    "nacha": (lambda b: (nacha.lint(b), nacha.read(b, ASK, key=KEY))[1],
              (NACHA, ach(ach_entry(1), ach_entry(2, 10)))),
    "bai2": (lambda b: bai2.read(b, key=KEY, payees={"shop": "s"}), (BAI2,)),
    "csv": (lambda b: table.read(b, CSV_COLUMNS, key=KEY, currency="USD", dates="ymd"), (CSV,)),
    "books": (lambda b: books.invoices(b, {"id": "Reference", "payee": "Counterparty",
                                           "total": "Amount", "issued": "Date"},
                                       currency="USD", dates="ymd"), (BILLS,)),
}  # fmt: skip
SPICE = [b"", b"0", b"-1", b"9" * 30, b"1e9", b"NaN", b"\x00", b"\xff", b"\xe2\x80\xae", b"&#0;",
         b"<!DOCTYPE a>", b"&lt;", b"<a>", b"</", b'"', b",", b"/", b"\n", b"\r", b"88,", b"42.005",
         b"0.1", "\u0664\u0662".encode(), CARD.encode(), b"<![CDATA[", b"<?x?>", b"=1+1", b"USD",
         b"JPY", b"KWD", b"16,475,1/\n", b"D,99999999999", b"2027-13-45", b"x" * 300]  # fmt: skip
# digits are hit most, because that is where the money is
NUMBER = re.compile(rb"[0-9.,]+")


LEAF = re.compile(rb"<(\w+)[^<>]*>([^<>]*)</\1>")


def reshape(data: bytes, r: random.Random) -> bytes:
    """Change what the file says and keep it well formed, to get past the first checks."""
    for _ in range(r.choice((1, 1, 2, 3))):
        if not (found := list(LEAF.finditer(data))):  # not XML: overwrite without moving
            a = r.randrange(len(data) + 1)
            new = r.choice(SPICE)[:12]
            return data[:a] + new + data[a + len(new) :]
        m, new = r.choice(found), escape(r.choice(SPICE).decode("utf-8", "replace")).encode()
        new = b" " if b"\x00" in new else new
        a, b = m.span(2) if r.random() < 0.5 else m.span()
        new = new if a == m.start(2) else m.group() * r.choice((0, 2))
        data = data[:a] + new + data[b:]
    return data


def mutate(data: bytes, r: random.Random) -> bytes:
    if r.random() < 0.5:
        return reshape(data, r)
    for _ in range(r.choice((1, 1, 1, 2, 4))):
        size = len(data)
        a = r.randrange(size + 1)
        b = min(size, a + r.choice((0, 1, 1, 3, 10, 60)))
        match r.randrange(7):
            case 0:
                data = data[:a] + bytes([r.randrange(256)]) + data[a + 1 :]
            case 1:
                data = data[:a] + r.choice(SPICE) + data[b:]
            case 2:
                data = data[:a] + data[b:]
            case 3:
                data = data[:b] + data[a:]
            case 4:
                lines = re.split(rb"(?<=\n)|(?<=>)", data)
                i, j = r.randrange(len(lines)), r.randrange(len(lines))
                lines[i], lines[j] = lines[j], lines[i]
                data = b"".join(lines)
            case 5 if found := list(NUMBER.finditer(data)):
                m = r.choice(found)
                new = r.choice((*SPICE, str(r.randrange(10**6)).encode()))
                data = data[: m.start()] + new + data[m.end() :]
            case _:
                data = data[:a] if r.random() < 0.3 else data + data[a:b]
    return data


def check(name: str, data: bytes, got: Any) -> None:
    """What must be true of anything a reader accepted."""
    for x in got:
        if isinstance(x, FilePayment):
            i = x.reading.intent
            assert type(i.amount_minor) is int and i.amount_minor > 0 and i.account
    if name == "pain.001" and data.isascii() and b"<!--" not in data and b"CDATA" not in data:
        raw = [Decimal(m.decode()) for m in re.findall(rb"<InstdAmt[^>]*>\s*([0-9.]+)\s*<", data)]
        codes = set(re.findall(rb'Ccy=[\'"]([A-Z]{3})', data))
        if codes == {b"USD"}:
            assert sum(x.reading.intent.amount_minor for x in got) == sum(raw) * 100
    if name == "nacha":
        entries = [x for x in (data[i : i + 94] for i in _starts(data)) if x[1:3] in (
            b"22", b"32", b"42", b"52")]  # fmt: skip
        assert sum(x.reading.intent.amount_minor for x in got) == sum(
            int(e[29:39]) for e in entries
        )


def _starts(data: bytes) -> list[int]:
    if b"\n" not in data and b"\r" not in data:
        return [i for i in range(0, len(data), 94) if data[i : i + 1] == b"6"]
    return [m.start() for m in re.finditer(rb"(?m)^6", data)]


def main(n: int, seed: int) -> Counter[str]:
    """Counts by reader and result. Raises on the first bug, with the input that caused it."""
    r, found, slowest = random.Random(seed), Counter[str](), 0.0
    names = list(TARGETS)
    for k in range(n):
        name = names[k % len(names)]
        read, seeds = TARGETS[name]
        data = mutate(r.choice(seeds), r)
        began = time.perf_counter()
        try:
            got = read(data)
            check(name, data, got)
            result = "accepted"
        except ConnectError as e:
            result = e.code
        except Exception as e:
            raise AssertionError(f"{name}, seed {seed}, input {k}: {data!r}") from e
        slowest = max(slowest, time.perf_counter() - began)
        found[f"{name} {result}"] += 1
    assert slowest < 2, f"one input took {slowest:.1f} s"
    found["slowest_ms"] = round(slowest * 1000)
    return found


if __name__ == "__main__":
    for key, count in sorted(main(int(sys.argv[1]), int(sys.argv[2])).items()):
        print(f"{count:8} {key}")
