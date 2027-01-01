from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scruple.connect import Ask, ConnectError, intent_for
from scruple.connect.bank import (
    FileRail,
    destination,
    iso20022,
    read_camt,
    read_pacs002,
    read_pain001,
    to_send,
    write_approved,
    xml,
)
from scruple.pay import Decision, Intent, Mandate, PayError, Scrumple, Term, digest, reconcile
from scruple.pay.model import Relation

from .bank_files import (
    ASK,
    CAMT,
    CARD,
    IBAN,
    KEY,
    NOW,
    OTHER,
    PAIN,
    batch,
    camt,
    detail,
    ntry,
    pain,
    pay_tx,
    status,
)
from .purchase import purchase


def code(f: Callable[..., Any], *args: Any, **kw: Any) -> str:
    with pytest.raises(ConnectError) as e:
        f(*args, **kw)
    assert CARD not in str(e.value) and IBAN not in str(e.value)
    return e.value.code


def refused(data: bytes, want: str) -> None:
    assert code(read_pain001, data, ASK, key=KEY) == want


class Yes:
    """A vendor master that agrees with every payment but those to `bad`."""

    def __init__(self, bad: str = "Stranger") -> None:
        self.bad = bad

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        same: Relation = "is" if intent.payee != self.bad else "is_not"
        who = Term("payee", "is", intent.payee, "record")
        return (who, Term("account", same, intent.account or "", "record"))


def scrumple(total: int = 1_000_000, rail: FileRail | None = None) -> Scrumple:
    m = Mandate("m-1", "Us", "agent-1", "USD", 500_000, total, NOW - 1, NOW + 10**10)
    return Scrumple(m, rail=rail or FileRail(), facts=[Yes()], now=lambda: NOW)


def decide(pay: Scrumple, data: bytes) -> dict[str, Decision]:
    """What the module's own docstring tells a user to write."""
    return to_send([pay.pay(p.reading.intent) for p in read_pain001(data, ASK, key=KEY)])


# ---- XML ----

LAUGHS = (
    '<!DOCTYPE a [<!ENTITY x "ha"><!ENTITY y "&x;&x;">]><a>&y;</a>',
    '<!DOCTYPE a SYSTEM "file:///etc/passwd"><a/>',
)


@pytest.mark.parametrize("text", LAUGHS)
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_a_document_type_is_refused_in_any_encoding(text: str, encoding: str) -> None:
    assert code(xml.parse, text.encode(encoding)) == "doctype"


def test_broken_deep_and_huge_xml_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in (
        b"",
        b"<a>",
        b"\xff\xff",
        b'<?xml version="1.0" encoding="nonsense"?><a/>',
        b"<a>&x;</a>",
    ):
        assert code(xml.parse, bad) == "bad_xml"
    assert code(xml.parse, b"<a>" * 5000) == "too_deep"
    assert code(xml.parse, b"<a/>", limit=3) == "too_large"
    monkeypatch.setattr(xml, "MAX_ELEMENTS", 3)
    assert code(xml.parse, b"<a><b/><b/><b/></a>") == "too_large"


# ---- pain.001 ----


def test_a_payment_file_reads_as_payments() -> None:
    (p,) = read_pain001(PAIN, ASK, key=KEY)
    i = p.reading.intent
    assert (i.amount_minor, i.currency, i.payee, i.reference) == (
        4200,
        "USD",
        "shop.example",
        "PO-7",
    )
    assert i.account == destination(OTHER, KEY) and i.method == destination(IBAN, KEY)
    assert i.rail == "wire" and p.at == "batch 1, payment 1"
    same = intent_for(ASK, amount_minor=4200, currency="USD", payee="shop.example", rail="card",
                      reference="PO-7")  # fmt: skip
    assert purchase(i) == purchase(same) and i.id == same.id


def test_the_debt_is_named_by_the_invoice_or_else_the_end_to_end_id() -> None:
    def ref(**kw: str) -> str | None:
        return read_pain001(pain(batch([pay_tx(**kw)])), ASK, key=KEY)[0].reading.intent.reference

    assert ref(words="Payment of invoice no. 2041, thanks") == "2041"
    assert ref(words="INV-2041") == "INV-2041"
    assert ref(words="Invoice 2041 and invoice 2042") == "E2E-1"
    assert ref(words="thanks") == "E2E-1"
    strd = "<RmtInf><Strd><CdtrRefInf><Ref>RF18539007547034</Ref></CdtrRefInf></Strd></RmtInf>"
    assert ref(words="x", more=strd) == "RF18539007547034"
    refused(pain(batch([pay_tx(e2e="NOTPROVIDED", words="")])), "no_payment_id")


@pytest.mark.parametrize(
    ("level", "rail"), [("SEPA", "sepa"), ("NURG", "ach"), ("URGP", "wire"), ("odd", "wire")]
)
def test_the_rail_comes_from_the_service_level(level: str, rail: str) -> None:
    info = f"<PmtTpInf><SvcLvl><Cd>{level}</Cd></SvcLvl></PmtTpInf>"
    (p,) = read_pain001(pain(batch([pay_tx()], level=info)), ASK, key=KEY)
    assert p.reading.intent.rail == rail


BAD = {
    "wrong count": (pain(batch([pay_tx()]), count=2), "control_total"),
    "wrong sum": (pain(batch([pay_tx()]), total="42.01"), "control_total"),
    "sum not a number": (pain(batch([pay_tx()]), total="NaN"), "control_total"),
    "wrong batch sum": (pain(batch([pay_tx()], sums="<CtrlSum>1</CtrlSum>")), "control_total"),
    "one debt twice": (
        pain(batch([pay_tx(), pay_tx("E2E-2")]), count=2, total="84.00"), "same_payment_twice"),
    "one id twice": (
        pain(batch([pay_tx(), pay_tx(words="INV-8")]), count=2, total="84.00"),
        "same_payment_twice"),
    "no payments": (pain(batch([]), count=0, total="0"), "empty"),
    "a fraction of a cent": (
        pain(batch([pay_tx(amount="42.001")]), total="42.001"), "inexact_amount"),
    "minus": (pain(batch([pay_tx(amount="-42.00")])), "amount"),
    "zero": (pain(batch([pay_tx(amount="0.00")]), total="0"), "amount"),
    "currency": (pain(batch([pay_tx(code="XXX")])), "currency"),
    "bad IBAN": (pain(batch([pay_tx(iban="GB28NWBK60161331926819")])), "ok"),
    "card in the words": (pain(batch([pay_tx(words=CARD)])), "card_number"),
    "card in the name": (pain(batch([pay_tx(name=CARD)])), "card_number"),
    "long words": (pain(batch([pay_tx(words="x" * 2000)])), "too_large"),
    "a cheque": (PAIN.replace(b"TRF", b"CHK"), "unsupported"),
    "another kind": (CAMT, "unsupported"),
    "no namespace": (b"<Document><CstmrCdtTrfInitn/></Document>", "unsupported"),
    "foreign element": (
        pain(batch([pay_tx(more='<x:IBAN xmlns:x="urn:x">1</x:IBAN>')])), "unsupported"),
    "two accounts": (
        PAIN.replace(b"<IBAN>GB", b"<Othr><Id>1</Id></Othr><IBAN>GB"), "bad_account"),
    "words between fields": (PAIN.replace(b"</Cdtr>", b"</Cdtr>hello"), "bad_xml"),
    "two creditors": (PAIN.replace(b"<Cdtr>", b"<Cdtr><Nm>x</Nm></Cdtr><Cdtr>"), "duplicate_field"),
    "two amounts": (
        PAIN.replace(b"<Amt>", b"<Amt><EqvtAmt/>"), "amount"),
    "number without bank": (
        PAIN.replace(f"<IBAN>{OTHER}</IBAN>".encode(), b"<Othr><Id>12345678</Id></Othr>")
        .replace(b"<BICFI>NWBKGB2L</BICFI>", b""), "bad_account"),
}  # fmt: skip


@pytest.mark.parametrize("name", [n for n, (_, want) in BAD.items() if want != "ok"])
def test_a_file_we_cannot_trust_is_refused_whole(name: str) -> None:
    refused(*BAD[name])


@pytest.mark.parametrize(
    "extra",
    [
        "<IntrmyAgt1><FinInstnId><BICFI>THIEFXX1</BICFI></FinInstnId></IntrmyAgt1>",
        "<InstrForCdtrAgt><InstrInf>credit account 999 instead</InstrInf></InstrForCdtrAgt>",
        "<XchgRateInf><XchgRate>9.9</XchgRate></XchgRateInf>",
        "<CdtrAgtAcct><Id><Othr><Id>999</Id></Othr></Id></CdtrAgtAcct>",
        "<Anything/>",
    ],
)
def test_a_field_that_could_move_the_money_elsewhere_is_refused(extra: str) -> None:
    refused(pain(batch([pay_tx(more=extra)])), "unsupported")
    refused(PAIN.replace(b"<Dbtr>", extra.encode() + b"<Dbtr>"), "unsupported")


def test_another_address_or_bank_for_the_account_is_refused() -> None:
    proxy = b"</Id><Prxy><Id>thief@pay.example</Id></Prxy></CdtrAcct>"
    refused(PAIN.replace(b"</Id></CdtrAcct>", proxy), "unsupported")
    refused(PAIN.replace(b"NWBKGB2L", b"THIEGB2L"), "bad_account")
    refused(
        PAIN.replace(
            b"</BICFI></FinInstnId></CdtrAgt>",
            b"</BICFI><ClrSysMmbId><MmbId>999999</MmbId></ClrSysMmbId></FinInstnId></CdtrAgt>",
        ),
        "bad_account",
    )
    german = pain(batch([pay_tx(iban=IBAN)]))
    assert read_pain001(german, ASK, key=KEY)
    refused(
        german.replace(
            b"<BICFI>COBADEFF</BICFI></FinInstnId></CdtrAgt><Cdtr>",
            b"<BICFI>THIEFXX1</BICFI></FinInstnId></CdtrAgt><Cdtr>",
        ),
        "bad_account",
    )


def test_someone_behind_the_account_holder_is_part_of_who_is_paid() -> None:
    data = pain(batch([pay_tx(more="<UltmtCdtr><Nm>Thief Ltd</Nm></UltmtCdtr>")]))
    (p,) = read_pain001(data, ASK, key=KEY)
    assert p.reading.intent.payee == "Shop Example for Thief Ltd"
    nameless = data.replace(b"<Nm>Thief Ltd</Nm>", b"")
    assert read_pain001(nameless, ASK, key=KEY)[0].reading.intent.payee.endswith("someone unnamed")


def test_reading_a_batch_looks_at_each_payment_a_fixed_number_of_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Time grew with the square of the batch: 20,000 payments took 88 seconds."""
    seen, accounts = 0, list[str]()
    shape = iso20022._shape

    def account(party: Any, *_: str | bytes) -> str:
        accounts.append(party.tag)
        return "a"

    def counted(e: Any, skip: tuple[str, ...] = ()) -> list[Any]:
        nonlocal seen
        seen += e.tag == "Dbtr"
        return shape(e, skip)

    monkeypatch.setattr(iso20022, "_shape", counted)
    monkeypatch.setattr(iso20022, "_account", account)
    txs = [pay_tx(f"E{n}", "1.00", words=f"INV-{n}") for n in range(50)]
    assert len(read_pain001(pain(batch(txs), count=50, total="50.00"), ASK, key=KEY)) == 50
    assert seen == 1 and accounts.count("PmtInf") == 1


def test_a_mistyped_iban_is_never_read_as_the_right_account() -> None:
    (p,) = read_pain001(BAD["bad IBAN"][0], ASK, key=KEY)
    assert p.reading.intent.account != destination(OTHER, KEY)


# ---- writing ----


def three() -> bytes:
    return pain(
        batch([pay_tx(), pay_tx("E2E-2", "10.50", name="Stranger", words="INV-8")],
              sums="<NbOfTxs>2</NbOfTxs><CtrlSum>52.50</CtrlSum>"),
        batch([pay_tx("E2E-3", "7", name="Stranger", words="INV-9")], "B-2"),
        count=3, total="59.5",
    )  # fmt: skip


def test_only_approved_payments_are_written() -> None:
    out = write_approved(three(), decide(scrumple(), three()), ASK, key=KEY, now=NOW)
    (p,) = read_pain001(out, ASK, key=KEY)
    assert p.reading.intent.reference == "PO-7"
    assert out.count(b"<NbOfTxs>1</NbOfTxs>") == 2 and out.count(b"<CtrlSum>42.00</CtrlSum>") == 2
    assert b"Stranger" not in out and b"B-2" not in out and b"MSG-1" in out
    assert b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.001.001.09">' in out


def test_a_decision_is_good_only_for_what_it_was_made_for() -> None:
    ok = decide(scrumple(), PAIN)
    ((name, d),) = ok.items()

    def refuses(data: bytes, decisions: dict[str, Decision], now: int = NOW) -> None:
        assert code(write_approved, data, decisions, ASK, key=KEY, now=now) == "nothing_approved"

    refuses(PAIN, {})
    refuses(PAIN, {name: replace(d, verdict="hold")})
    refuses(PAIN, {name: replace(d, intent="other")})
    refuses(PAIN, ok, d.expires_at)
    refuses(PAIN, ok, NOW - 1)
    for old, new in (  # an edit of any kind after the decision, even to a field nobody compares
        ("42.00", "43.00"), (OTHER, "GB02NWBK60161331926820"), ("Shop Example", "Shop Exampel"),
        ("<Nm>Our Company</Nm></InitgPty>", "<Nm>Someone</Nm></InitgPty><FwdgAgt/>"),
        ("NWBKGB2L", "NWBKGB3L"), ("2027-01-04", "2027-01-05"), ("TRF</PmtMtd>",
        "TRF</PmtMtd><ChrgBr>DEBT</ChrgBr>"),
    ):  # fmt: skip
        assert old in PAIN.decode()
        refuses(PAIN.decode().replace(old, new).encode(), ok)
    later = PAIN.replace(b"T09:00:00", b"T09:01:00").replace(b"MSG-1", b"MSG-2")
    assert write_approved(later, ok, ASK, key=KEY, now=NOW)  # the same file, exported again


def test_a_payment_approved_later_goes_in_a_file_with_a_new_id() -> None:
    ok = decide(scrumple(), PAIN)
    out = write_approved(PAIN, ok, ASK, key=KEY, now=NOW, message_id="MSG-1-B")
    assert b"<MsgId>MSG-1-B</MsgId>" in out
    assert code(write_approved, PAIN, ok, ASK, key=KEY, now=NOW, message_id="x" * 36) == "bad_field"


def test_words_with_markup_stay_words() -> None:
    data = pain(batch([pay_tx(words="A &amp; B &lt;/Ustrd&gt; INV-7")]))
    out = write_approved(data, decide(scrumple(), data), ASK, key=KEY, now=NOW)
    assert read_pain001(out, ASK, key=KEY) == read_pain001(data, ASK, key=KEY)


def test_a_batch_shares_one_budget_and_a_second_run_sends_nothing() -> None:
    data = pain(batch([pay_tx(), pay_tx("E2E-2", words="INV-8")]), count=2, total="84.00")
    pay = scrumple(total=5000)
    assert len(decide(pay, data)) == 1  # either fits the budget alone, and both do not
    assert decide(pay, data) == {}


def test_the_rail_remembers_or_says_it_cannot_tell() -> None:
    (p,) = read_pain001(PAIN, ASK, key=KEY)
    i, kept = p.reading.intent, {}  # type: ignore[var-annotated]
    seen = FileRail().status(i.id)
    assert seen is not None and seen.status == "unknown"
    first = FileRail(kept)
    assert first.status(i.id) is None and first.pay(i).status == "pending"
    again = FileRail(kept).status(i.id)
    assert again is not None and again.code == "already_sent"
    with pytest.raises(PayError, match="through the bank"):
        first.refund(i.id, 1, "k")


# ---- the bank's answer ----


def tx_status(word: str, e2e: str = "E2E-1", more: str = "") -> str:
    return (
        "<OrgnlPmtInfAndSts><OrgnlPmtInfId>B-1</OrgnlPmtInfId><TxInfAndSts>"
        f"<OrgnlEndToEndId>{e2e}</OrgnlEndToEndId><TxSts>{word}</TxSts>{more}"
        "</TxInfAndSts></OrgnlPmtInfAndSts>"
    )


def test_a_bank_answer_settles_or_releases_the_payment() -> None:
    pay = scrumple()
    decide(pay, PAIN)
    sent = read_pain001(PAIN, ASK, key=KEY)
    name = sent[0].reading.intent.id
    (o,) = read_pacs002(status(tx_status("ACSP")), sent)
    assert (o.intent, o.status) == (name, "pending")
    (o,) = read_pacs002(status(tx_status("ACSC")), sent)
    assert (o.status, o.amount_minor, o.currency) == ("succeeded", 4200, "USD")
    pay.settle(o)
    spend = pay.store.get(name)
    assert spend is not None and spend.state == "spent"
    why = "<StsRsnInf><Rsn><Cd>AC04</Cd></Rsn></StsRsnInf>"
    (o,) = read_pacs002(status(tx_status("RJCT", more=why)), sent)
    assert (o.status, o.code) == ("failed", "AC04")


def test_a_status_for_the_whole_file_or_batch_reaches_each_payment() -> None:
    data = pain(batch([pay_tx(), pay_tx("E2E-2", words="INV-8")]), count=2, total="84.00")
    sent = read_pain001(data, ASK, key=KEY)
    got = read_pacs002(status("", group="<GrpSts>RJCT</GrpSts>"), sent)
    assert [o.status for o in got] == ["failed", "failed"]
    mixed = tx_status("RJCT").replace("<TxInf", "<PmtInfSts>ACSC</PmtInfSts><TxInf", 1)
    assert [o.status for o in read_pacs002(status(mixed), sent)] == ["failed", "succeeded"]


def test_what_the_bank_leaves_open_is_unknown() -> None:
    (o,) = read_pacs002(status(tx_status("ACSC")))  # paid, and nobody says how much
    assert (o.intent, o.status) == ("bank:E2E-1", "unknown")
    amount = '<OrgnlTxRef><IntrBkSttlmAmt Ccy="USD">41.00</IntrBkSttlmAmt></OrgnlTxRef>'
    pacs = status(tx_status("ACSC", more=amount), "pacs.002.001.12", "FIToFIPmtStsRpt")
    (o,) = read_pacs002(pacs, read_pain001(PAIN, ASK, key=KEY))
    assert (o.status, o.amount_minor) == ("succeeded", 4100)
    (o,) = read_pacs002(status(tx_status("WHAT")), read_pain001(PAIN, ASK, key=KEY))
    assert o.status == "unknown"
    two = tx_status("ACSC") + tx_status("RJCT")
    assert code(read_pacs002, status(two)) == "conflict"


def two_without_a_name() -> bytes:
    txs = [pay_tx("NOTPROVIDED", words=f"Invoice INV-{n}") for n in (1, 2)]
    return pain(batch([*txs, pay_tx("E2E-3", words="Invoice INV-3")]), count=3, total="126.00")


def test_an_answer_is_never_given_to_a_payment_it_may_not_be_for() -> None:
    pay, sent = scrumple(), read_pain001(two_without_a_name(), ASK, key=KEY)
    decide(pay, two_without_a_name())
    ours = {p.reading.intent.id for p in sent}
    some = tx_status("RJCT", "NOTPROVIDED")
    for report in (
        some,
        tx_status("RJCT", ""),
        some.replace("<TxInf", "<PmtInfSts>ACSC</PmtInfSts><TxInf", 1),  # which two were paid?
        tx_status("RJCT", "E2E-3").replace("B-1", "OLD"),
        "<TxInfAndSts><OrgnlGrpInf><OrgnlMsgId>OLD</OrgnlMsgId></OrgnlGrpInf>"
        "<OrgnlEndToEndId>E2E-3</OrgnlEndToEndId><TxSts>RJCT</TxSts></TxInfAndSts>",
    ):
        (o,) = read_pacs002(status(report, group="<GrpSts>ACSC</GrpSts>"), sent)
        assert o.intent.startswith("bank:") and o.intent not in ours
        with pytest.raises(PayError, match="Nothing was reserved"):
            pay.settle(o)
    other = status(tx_status("RJCT", "E2E-3")).replace(b"MSG-1", b"LAST-YEAR")
    assert [o.intent for o in read_pacs002(other, sent)] == ["bank:E2E-3"]
    (o,) = read_pacs002(status(tx_status("RJCT", "E2E-3")), sent)
    assert o.intent == sent[2].reading.intent.id
    two = tx_status("RJCT", "NOTPROVIDED") + tx_status("ACSC", "NOTPROVIDED")
    assert len(read_pacs002(status(two), sent)) == 2  # not a conflict: they are two payments
    (e,) = read_camt(camt(ntry("7.00", details=detail("NOTPROVIDED"))), key=KEY, sent=sent)
    assert e.intent is None


def test_a_payment_the_bank_refused_can_be_sent_again() -> None:
    rail = FileRail()
    pay, sent = scrumple(rail=rail), read_pain001(PAIN, ASK, key=KEY)
    decide(pay, PAIN)
    for word, again in (("ACSP", 0), ("RJCT", 1), ("ACSC", 0), ("ACSC", 0)):
        for o in read_pacs002(status(tx_status(word)), sent):
            pay.settle(rail.hear(o))
        assert len(decide(pay, PAIN)) == again, word


# ---- statements ----


def test_a_statement_entry_matches_the_payment_it_came_from() -> None:
    sent = read_pain001(PAIN, ASK, key=KEY)
    (e,) = read_camt(CAMT, key=KEY, sent=sent, payees=ASK.payees)
    i = sent[0].reading.intent
    assert (e.intent, e.account, e.reference, e.payee, e.amount_minor, e.currency) == (
        i.id, i.account, i.reference, i.payee, i.amount_minor, i.currency)  # fmt: skip
    assert (e.rail_ref, e.status, e.text) == ("BANK-1", "posted", "Invoice PO-7")


def test_entry_states_signs_and_returns() -> None:
    back = detail(more="<RtrInf><Rsn><Cd>AC04</Cd></Rsn></RtrInf>", party="Dbtr")
    got = read_camt(
        camt(ntry(), ntry(state="PDNG"), ntry(way="CRDT", details=back), ntry(state="INFO"),
             ntry(way="CRDT", more="<RvslInd>true</RvslInd>"), kind="camt.054.001.02"),
        key=KEY)  # fmt: skip
    assert [(e.amount_minor, e.status) for e in got] == [
        (4200, "posted"), (4200, "pending"), (-4200, "posted"), (-4200, "posted")]  # fmt: skip
    assert got[2].text.startswith("Returned AC04") and got[3].text == "Returned"
    assert len({e.id for e in got}) == 4


def test_a_batch_entry_is_split_only_when_it_adds_up() -> None:
    parts = detail("A", "40.00") + detail("B", "2.00")
    got = read_camt(camt(ntry(details=parts)), key=KEY)
    assert [(e.amount_minor, e.reference) for e in got] == [(4000, "PO-7"), (200, "PO-7")]
    for bad in (detail("A", "40.00") + detail("B", "3.00"), detail("A") + detail("B", "2.00")):
        (e,) = read_camt(camt(ntry(details=bad)), key=KEY)
        assert (e.amount_minor, e.reference) == (4200, None)


def test_reading_an_overlapping_statement_gives_the_same_ids() -> None:
    a = read_camt(camt(ntry(ref="1"), ntry(ref="2")), key=KEY)
    b = read_camt(camt(ntry(ref="2"), ntry(ref="3")), key=KEY)
    assert a[1].id == b[0].id and a[0].id != b[1].id


def test_hostile_statements() -> None:
    assert code(read_camt, PAIN, key=KEY) == "unsupported"
    assert code(read_camt, camt(ntry(state="ODD")), key=KEY) == "unsupported"
    assert code(read_camt, camt(ntry(way="UP")), key=KEY) == "bad_field"
    assert (
        code(read_camt, camt(ntry()).replace(b"2027-01-04", b"2027-02-30"), key=KEY) == "bad_date"
    )
    card = detail(more=f"<AddtlTxInf>{CARD}</AddtlTxInf>")
    assert code(read_camt, camt(ntry(details=card)), key=KEY) == "card_number"
    (e,) = read_camt(camt(ntry(ref=CARD)), key=KEY)
    assert e.rail_ref == "hidden_4242"


def test_the_digest_of_a_payment_does_not_depend_on_spacing() -> None:
    spaced = PAIN.replace(b"><", b">\n  <")
    a, b = (read_pain001(x, ASK, key=KEY)[0].reading.intent for x in (PAIN, spaced))
    assert digest(a) == digest(b)


def test_an_ask_with_finer_amounts_gives_finer_outcomes() -> None:
    fine = Ask(ASK.agent, ASK.mandate, NOW, payees=ASK.payees, scale=6)
    sent = read_pain001(PAIN, fine, key=KEY)
    more = '<OrgnlTxRef><Amt><InstdAmt Ccy="USD">42.00</InstdAmt></Amt></OrgnlTxRef>'
    (o,) = read_pacs002(status(tx_status("ACSC", more=more)), sent)
    assert o.amount_minor == sent[0].reading.intent.amount_minor == 42_000_000


def test_the_receipt_and_the_statement_agree() -> None:
    pay, sent = scrumple(), read_pain001(PAIN, ASK, key=KEY)
    decide(pay, PAIN)
    for o in read_pacs002(status(tx_status("ACSC")), sent):
        pay.settle(o)
    entries = read_camt(CAMT, key=KEY, sent=sent, payees=ASK.payees)
    assert reconcile(pay.receipts, entries) == ()
