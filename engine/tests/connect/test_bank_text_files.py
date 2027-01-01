"""NACHA, BAI2 and CSV statements."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.connect import ConnectError
from scruple.connect.bank import bai2, common, destination, nacha, read_pain001, table
from scruple.connect.packs.nacha_entry import PACK

from .bank_files import (
    ASK,
    BAI2,
    CARD,
    CSV,
    CSV_COLUMNS,
    IBAN,
    KEY,
    NACHA,
    PAIN,
    ROUTING,
    ach,
    ach_entry,
)

JAN_4 = 1_799_020_800_000


def code(f: Callable[..., Any], *args: Any, **kw: Any) -> str:
    with pytest.raises(ConnectError) as e:
        f(*args, **kw)
    assert CARD not in str(e.value)
    return e.value.code


# ---- shared ----


def test_one_account_has_one_reference_and_another_bank_another() -> None:
    a = destination("0012345678", KEY, ROUTING)
    assert a == destination(" 0012345678 ", KEY, ROUTING)
    assert a != destination("0012345678", KEY, "011000015")
    assert destination(IBAN, KEY, "COBADEFF") == destination(IBAN, KEY)
    assert destination("1", KEY, "COBADEFFXXX") == destination("1", KEY, "COBADEFF")
    for number, bank in (("12345", ""), (IBAN[:-1] + "1", ""), ("", ROUTING), ("1" * 65, ROUTING)):
        assert code(destination, number, KEY, bank) == "bad_account"


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("RMR*IV*A-1**5.00\\", "A-1"), ("Bill #77", "77"), ("INV2041", "INV2041"),
        ("invoice dated 3 May", None), ("Invoice A-1, invoice A-1", "A-1"), ("thanks", None),
        ("billing 2027", None), ("", None),
    ],
)  # fmt: skip
def test_finding_the_invoice(text: str, want: str | None) -> None:
    assert common.invoice_in(text) == want


# ---- NACHA ----


def test_one_purchase_reads_the_same_from_an_ach_file_and_an_xml_file() -> None:
    a = nacha.read(NACHA, ASK, key=KEY)[0].reading.intent
    b = read_pain001(PAIN, ASK, key=KEY)[0].reading.intent
    assert (a.id, a.payee, a.reference, a.amount_minor) == (b.id, b.payee, b.reference, 4200)
    assert a.rail == "ach" and a.account == destination("0012345678", KEY, ROUTING)


def test_the_nacha_pack_runs_on_what_the_reader_gives() -> None:
    def verdict(kind: str) -> str:
        (p,) = nacha.read(ach(ach_entry(addenda="Invoice PO-7"), kind=kind), ASK, key=KEY)
        about: dict[str, str | bool] = {
            "entry_class": p.reading.version,
            "direction": "credit",
            "wages": True,
        }
        given = {**p.reading.ids, **about}
        found = [t for c in PACK.clauses for t in c.check(p.reading.intent, given)]
        return found[0].text if found else "fine"

    assert verdict("CCD") == "fine"
    assert "describe a payment for wages as PAYROLL" in verdict("PPD")  # it says SUPPLIERS


@pytest.mark.parametrize(
    "data",
    [NACHA, NACHA.replace(b"\n", b"\r\n"), NACHA.replace(b"\n", b""), NACHA + b"\n"],
)
def test_line_endings_do_not_matter(data: bytes) -> None:
    assert nacha.lint(data) == () and len(nacha.read(data, ASK, key=KEY)) == 1


def test_without_an_invoice_the_trace_and_date_name_the_payment() -> None:
    data = ach(ach_entry(1), ach_entry(2), ach_entry(3, 0, "23"))
    got = [p.reading.intent.reference for p in nacha.read(data, ASK, key=KEY)]
    assert got == ["ach 270104 091000010000001", "ach 270104 091000010000002"]


def test_a_business_entry_with_addenda_has_its_name_elsewhere() -> None:
    entry = ach_entry(name="0001Shop Example", addenda="INV-5")
    (p,) = nacha.read(ach(entry, kind="CTX"), ASK, key=KEY)
    assert p.reading.intent.payee == "shop.example"


def swap(line: int, start: int, text: str) -> bytes:
    lines = NACHA.decode().split("\n")
    lines[line] = lines[line][:start] + text + lines[line][start + len(text) :]
    return "\n".join(lines).encode()


@pytest.mark.parametrize(
    ("data", "line", "want"),
    [
        (swap(0, 34, "080"), 1, "file_header"),
        (swap(0, 23, "271301"), 1, "date"),
        (swap(1, 1, "999"), 2, "service_class"),
        (swap(1, 50, "12A"), 2, "entry_class"),
        (swap(1, 53, " " * 10), 2, "description"),
        (swap(1, 69, "270230"), 2, "date"),
        (swap(2, 1, "99"), 3, "transaction_code"),
        (swap(2, 1, "27"), 3, "service_class"),
        (swap(2, 1, "23"), 3, "amount"),
        (swap(2, 11, "0"), 3, "routing_number"),
        (swap(2, 12, " " * 17), 3, "account"),
        (swap(2, 29, "00000x4200"), 3, "not_a_number"),
        (swap(2, 79, "x"), 3, "trace"),
        (swap(2, 78, "0"), 5, "addenda"),
        (swap(4, 4, "000009"), 5, "control_total"),
        (swap(4, 10, "0000000001"), 5, "control_total"),
        (swap(4, 44, "0000000000"), 5, "batch_control"),
        (swap(5, 1, "000002"), 6, "control_total"),
        (swap(5, 7, "000009"), 6, "block_count"),
        (swap(3, 0, "2"), 4, "record_type"),
        (swap(7, 0, "1"), 8, "order"),
        (NACHA.replace(b"\n9000001", b"\n900001"), 6, "line_length"),
        (b"\n".join(NACHA.split(b"\n")[:5]), 5, "order"),
        (b"\n".join(NACHA.split(b"\n")[1:]), 1, "order"),
        (b"", 1, "order"),
        (ach(ach_entry(), pad=False), 5, "padding"),
        (ach(ach_entry(2), ach_entry(1)), 4, "trace"),
    ],
)
def test_lint_names_the_line_and_the_problem(data: bytes, line: int, want: str) -> None:
    found = nacha.lint(data)
    assert (line, want) in {(p.line, p.code) for p in found}
    if not all(p.warning for p in found):
        assert code(nacha.read, data, ASK, key=KEY) == "nacha_file"


def test_lines_out_of_place_are_found() -> None:
    head, batch, entry, extra, end, tail = NACHA.split(b"\n")[:6]
    for lines in ([head, entry], [head, extra], [head, batch, extra], [head, batch, batch],
                  [head, end], [head, batch, tail], [head, head]):  # fmt: skip
        assert "order" in {p.code for p in nacha.lint(b"\n".join(lines))}


def test_lint_stops_at_a_thousand_problems() -> None:
    assert len(nacha.lint(b"x\n" * 5000)) == 1000


def test_files_that_do_more_than_pay_suppliers_are_refused() -> None:
    def refuses(want: str, *entries: list[str], kind: str = "CCD", service: str = "220") -> None:
        assert code(nacha.read, ach(*entries, kind=kind, service=service), ASK, key=KEY) == want

    refuses("debit_entry", ach_entry(1), ach_entry(2, code="27"), service="200")
    refuses("unsupported", ach_entry(), kind="IAT")
    refuses("unsupported", ach_entry(code="21"))
    refuses("empty", ach_entry(cents=0, code="23"))
    refuses("amount", ach_entry(cents=0))
    refuses("card_number", ach_entry(addenda=CARD))
    refuses("same_payment_twice", ach_entry(1, addenda="INV-5"), ach_entry(2, addenda="INV-5"))
    assert code(nacha.lint, "é".encode()) == "bad_text"
    assert code(nacha.lint, b"1" * (common.MAX_BYTES + 1)) == "too_large"


def test_any_edit_changes_what_an_approval_is_for() -> None:
    a = nacha.read(NACHA, ASK, key=KEY)[0].reading.intent
    b = nacha.read(swap(2, 76, "XX"), ASK, key=KEY)[0].reading.intent
    assert a.id == b.id and a.bound() != b.bound()


# ---- BAI2 ----


def test_a_bai2_statement() -> None:
    out, back = bai2.read(BAI2, key=KEY, payees={"shop example": "shop.example"})
    assert (out.amount_minor, out.payee, out.reference, out.rail_ref, out.at) == (
        4200, "shop.example", "PO-7", "BANK-1", JAN_4)  # fmt: skip
    assert (back.amount_minor, back.payee, back.text) == (-1000, None, "A CUSTOMER, WHO PAID")
    assert out.status == "posted"


def bai(entry: str, total: int, lines: int = 1, group: str = "1,270104,,USD,2") -> bytes:
    return (
        f"01,A,B,270104,0600,1,,,2/\n02,B,A,{group}/\n03,123,/\n{entry}\n"
        f"49,{total},{lines + 2}/\n98,{total},1,{lines + 4}/\n99,{total},1,{lines + 6}/\n"
    ).encode()


def test_bai2_funds_types_and_returns() -> None:
    for funds in ("", "Z", "0", "S,1,2,3", "V,270105,1200", "D,2,0,1,1,2"):
        (e,) = bai2.read(bai(f"16,475,10,{funds},BK,CU,words/", 10), key=KEY)
        assert (e.rail_ref, e.reference, e.text) == ("BK", "CU", "words")
    (e,) = bai2.read(bai("16,257,10,,BK,CU,R02/", 10), key=KEY)
    assert (e.amount_minor, e.text) == (-10, "Returned or reversed. R02")
    (e,) = bai2.read(bai("16,475,10/", 10, group="1,270104,,,3"), key=KEY)
    assert e.status == "pending"
    assert bai2.read(bai("16,890,,,,,A NOTE/", 0), key=KEY) == ()
    (e,) = bai2.read(bai("16,475,10,,,,b and a/", 10), key=KEY, payees={"a": "1", "b": "2"})
    assert e.payee is None  # two names fit, so neither is claimed


@pytest.mark.parametrize(
    ("data", "want"),
    [
        (BAI2.replace(b"4200", b"4300"), "control_total"),
        (BAI2.replace(b"475,4200", b"475," + b"0" * 5000 + b"4200"), "amount"),
        (BAI2.replace(b"88,INVOICE PO-7\n", b""), "control_total"),
        (b"\n".join(BAI2.split(b"\n")[:-2]), "order"),
        (BAI2 + BAI2, "order"),
        (b"", "order"),
        (b"88,x/", "order"),
        (BAI2.replace(b",80,,2/", b",80,,1/"), "unsupported"),
        (bai("16,475,10/", 10, group="2,270104,,USD,2"), "unsupported"),
        (bai("16,475,10/", 10, group="1,270104,,USD,9"), "bad_field"),
        (bai("16,475,10/", 10, group="1,,,USD,2"), "bad_date"),
        (bai("16,475,10/", 10, group="1,270104,,XXX,2"), "currency"),
        (bai("16,720,10/", 10), "unsupported"),
        (bai("16,475,/", 0), "unsupported"),
        (bai("16,475/", 0), "bad_field"),
        (bai("16,475,-10/", 10), "amount"),
        (bai("16,475,1" + "0" * 16 + "/", 10), "amount"),
        (bai("16,475,10,Q/", 10), "bad_field"),
        (bai("16,475,10,D/", 10), "bad_field"),
        (bai(f"16,475,10,,,,{CARD}/", 10), "card_number"),
        (b"\xff", "bad_text"),
        (b"x" * (common.MAX_BYTES + 1), "too_large"),
        (b"\n" * (common.MAX_ROWS + 1), "too_large"),
    ],
)
def test_a_bai2_file_that_was_cut_edited_or_odd(data: bytes, want: str) -> None:
    assert code(bai2.read, data, key=KEY) == want


# ---- CSV ----


def read(data: bytes, columns: dict[str, str] | None = None, **kw: Any) -> Any:
    return table.read(data, columns or CSV_COLUMNS,
                      **{"key": KEY, "currency": "USD", "dates": "ymd", **kw})  # fmt: skip


def test_a_csv_statement() -> None:
    out, back = read(CSV, payees={"Shop Example": "shop.example"})
    assert (out.amount_minor, out.payee, out.reference, out.at) == (
        4200, "shop.example", "PO-7", JAN_4)  # fmt: skip
    assert back.amount_minor == -100_000
    assert read(b"\xef\xbb\xbf" + CSV.replace(b"\n", b"\r\n"))[0].id == out.id or out.payee
    assert read(CSV, out="positive")[0].amount_minor == -4200


def test_semicolons_decimal_commas_debit_columns_and_accounts() -> None:
    data = (f"Datum;Soll;Haben;IBAN;Konto\n04.01.2027;1.042,00;;{IBAN};1234\n"
            "05.01.2027;;7,50;;1234\n\n").encode()  # fmt: skip
    columns = {"date": "Datum", "debit": "Soll", "credit": "Haben", "account": "IBAN",
               "own_account": "Konto"}  # fmt: skip
    a, b = read(data, columns, currency="EUR", dates="dmy", decimal=",")
    assert (a.amount_minor, a.account, a.at) == (104_200, destination(IBAN, KEY), JAN_4)
    assert (b.amount_minor, b.account) == (-750, None)


@pytest.mark.parametrize(
    ("raw", "want"),
    [("(12.00)", -1200), ("1,234", 123_400), ("+5", 500), ("007.5", 750), (".5", None),
     ("12,34", None), ("1.234,00", None), ("$5", None), ("--5", None), ("", None), ("1e3", None),
     ("0.001", None), ("(-5)", None)],
)  # fmt: skip
def test_spreadsheet_amounts(raw: str, want: int | None) -> None:
    if want is None:
        assert code(table.money, raw, "USD") in ("amount", "inexact_amount")
    else:
        assert table.money(raw, "USD") == want


@given(st.integers(-(10**14), 10**14), st.sampled_from([".", ","]))
def test_amounts_survive_any_way_of_writing_them(n: int, mark: Any) -> None:
    whole, part = divmod(abs(n), 100)
    text = f"{'-' if n < 0 else ''}{whole:,}.{part:02d}"
    if mark == ",":
        text = text.translate({ord(","): ".", ord("."): ","})
    assert table.money(text, "USD", mark) == n


def test_dates_follow_the_order_given() -> None:
    assert table.day("03/04/2027", "dmy") != table.day("03/04/2027", "mdy")
    assert table.day("1/4/27", "mdy") == table.day("2027-01-04 10:00:00", "ymd") == JAN_4
    for raw, order in (("13/13/2027", "dmy"), ("4 Jan 2027", "dmy"), ("2027-01-04", "dmy")):
        assert code(table.day, raw, order) == "bad_date"


@pytest.mark.parametrize(
    ("data", "columns", "want"),
    [
        (CSV, {**CSV_COLUMNS, "amout": "Unused"}, "bad_mapping"),
        (CSV, {**CSV_COLUMNS, "bank_ref": "Reference"}, "bad_mapping"),
        (CSV, {**CSV_COLUMNS, "debit": "Unused"}, "bad_mapping"),
        (CSV, {"date": "Date"}, "bad_mapping"),
        (CSV, {**CSV_COLUMNS, "bank_ref": "Gone"}, "bad_header"),
        (CSV.replace(b"Unused", b"Amount"), None, "bad_header"),
        (CSV.replace(b",PO-7,x", b",PO-7"), None, "bad_row"),
        (CSV + b",,,Total,,\n", None, "amount"),
        (CSV + b",,,5.00,,\n", None, "missing_field"),
        (CSV + b'2027-01-05,"x', None, "bad_csv"),
        (CSV.replace(b"PO-7, thank you", CARD.encode()), None, "card_number"),
        (CSV + b"\xff", None, "bad_text"),
        (b"", None, "bad_header"),
        (b"x" * (common.MAX_BYTES + 1), None, "too_large"),
    ],
)
def test_a_csv_we_might_misread_is_refused(data: bytes, columns: Any, want: str) -> None:
    assert code(read, data, columns) == want


def test_a_row_with_both_or_neither_way_is_refused() -> None:
    columns = {"date": "d", "debit": "o", "credit": "i"}
    for row in ("2027-01-04,1,1", "2027-01-04,,"):
        assert code(read, f"d,o,i\n{row}\n".encode(), columns) == "amount"


def test_a_refusal_says_where() -> None:
    with pytest.raises(ConnectError, match=r"^line 2: "):
        read(CSV.replace(b"2027-01-04", b"yesterday"))
    with pytest.raises(ConnectError, match=r"^line 3: "):
        nacha.read(ach(ach_entry(cents=0)), ASK, key=KEY)


def test_hostile_files_never_crash_a_reader() -> None:
    from . import fuzz_bank

    found = fuzz_bank.main(3000, 0)
    assert all(found[f"{name} accepted"] for name in fuzz_bank.TARGETS)
