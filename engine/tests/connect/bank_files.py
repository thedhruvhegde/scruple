"""Small bank files the tests and the fuzzer share. The IBANs are published examples, and the
routing numbers are real and public. Nothing here came from a real statement."""

from __future__ import annotations

from scruple.connect import Ask

KEY = b"k" * 16
NOW = 1_798_761_600_000  # 2027-01-01
ASK = Ask(agent="agent-1", mandate="m-1", now=NOW, payees={"Shop Example": "shop.example"})
IBAN, OTHER = "DE89370400440532013000", "GB29NWBK60161331926819"
CARD = "4242424242424242"  # the published test number


def pay_tx(
    e2e: str = "E2E-1",
    amount: str = "42.00",
    code: str = "USD",
    name: str = "Shop Example",
    iban: str = OTHER,
    words: str = "Invoice PO-7",
    more: str = "",
) -> str:
    bic = "NWBKGB2L" if iban.startswith("GB") else "COBADEFF"
    return (
        f"<CdtTrfTxInf><PmtId><EndToEndId>{e2e}</EndToEndId></PmtId>"
        f'<Amt><InstdAmt Ccy="{code}">{amount}</InstdAmt></Amt>'
        f"<CdtrAgt><FinInstnId><BICFI>{bic}</BICFI></FinInstnId></CdtrAgt>"
        f"<Cdtr><Nm>{name}</Nm></Cdtr><CdtrAcct><Id><IBAN>{iban}</IBAN></Id></CdtrAcct>"
        f"<RmtInf><Ustrd>{words}</Ustrd></RmtInf>{more}</CdtTrfTxInf>"
    )


def batch(txs: list[str], number: str = "B-1", sums: str = "", level: str = "") -> str:
    return (
        f"<PmtInf><PmtInfId>{number}</PmtInfId><PmtMtd>TRF</PmtMtd>{sums}{level}"
        "<ReqdExctnDt><Dt>2027-01-04</Dt></ReqdExctnDt><Dbtr><Nm>Our Company</Nm></Dbtr>"
        f"<DbtrAcct><Id><IBAN>{IBAN}</IBAN></Id></DbtrAcct>"
        "<DbtrAgt><FinInstnId><BICFI>COBADEFF</BICFI></FinInstnId></DbtrAgt>"
        f"{''.join(txs)}</PmtInf>"
    )


def pain(*batches: str, count: int = 1, total: str = "42.00", version: str = "09") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.001.001.{version}">'
        "<CstmrCdtTrfInitn><GrpHdr><MsgId>MSG-1</MsgId><CreDtTm>2027-01-01T09:00:00</CreDtTm>"
        f"<NbOfTxs>{count}</NbOfTxs><CtrlSum>{total}</CtrlSum>"
        "<InitgPty><Nm>Our Company</Nm></InitgPty></GrpHdr>"
        f"{''.join(batches)}</CstmrCdtTrfInitn></Document>"
    ).encode()


PAIN = pain(batch([pay_tx()]))


def status(
    body: str, kind: str = "pain.002.001.10", root: str = "CstmrPmtStsRpt", group: str = ""
) -> bytes:
    return (
        f'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:{kind}"><{root}>'
        "<GrpHdr><MsgId>S-1</MsgId><CreDtTm>2027-01-04T10:00:00Z</CreDtTm></GrpHdr>"
        f"<OrgnlGrpInfAndSts><OrgnlMsgId>MSG-1</OrgnlMsgId>{group}</OrgnlGrpInfAndSts>"
        f"{body}</{root}></Document>"
    ).encode()


def ntry(
    amount: str = "42.00",
    way: str = "DBIT",
    state: str = "<Cd>BOOK</Cd>",
    details: str = "",
    ref: str = "BANK-1",
    more: str = "",
) -> str:
    return (
        f'<Ntry><Amt Ccy="USD">{amount}</Amt><CdtDbtInd>{way}</CdtDbtInd>{more}<Sts>{state}</Sts>'
        f"<BookgDt><Dt>2027-01-04</Dt></BookgDt><AcctSvcrRef>{ref}</AcctSvcrRef>"
        f"<BkTxCd><Prtry><Cd>TRF</Cd></Prtry></BkTxCd><NtryDtls>{details}</NtryDtls></Ntry>"
    )


def detail(e2e: str = "E2E-1", amount: str = "", more: str = "", party: str = "Cdtr") -> str:
    return (
        f"<TxDtls><Refs><EndToEndId>{e2e}</EndToEndId></Refs>"
        + (f'<Amt Ccy="USD">{amount}</Amt>' if amount else "")
        + f"<RltdPties><{party}><Pty><Nm>Shop Example</Nm></Pty></{party}>"
        f"<{party}Acct><Id><IBAN>{OTHER}</IBAN></Id></{party}Acct></RltdPties>"
        f"<RmtInf><Ustrd>Invoice PO-7</Ustrd></RmtInf>{more}</TxDtls>"
    )


def camt(*entries: str, kind: str = "camt.053.001.08") -> bytes:
    outer, inner = (
        ("BkToCstmrStmt", "Stmt") if "053" in kind else ("BkToCstmrDbtCdtNtfctn", "Ntfctn")
    )
    return (
        f'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:{kind}"><{outer}>'
        "<GrpHdr><MsgId>C-1</MsgId><CreDtTm>2027-01-05T06:00:00+01:00</CreDtTm></GrpHdr>"
        f"<{inner}><Id>1</Id><Acct><Id><IBAN>{IBAN}</IBAN></Id></Acct>{''.join(entries)}"
        f"</{inner}></{outer}></Document>"
    ).encode()


CAMT = camt(ntry(details=detail()))

ROUTING = "021000021"


def ach_entry(
    trace: int = 1,
    cents: int = 4200,
    code: str = "22",
    name: str = "Shop Example",
    account: str = "0012345678",
    addenda: str | None = None,
    routing: str = ROUTING,
) -> list[str]:
    number = f"09100001{trace:07d}"
    line = (
        f"6{code}{routing}{account:<17}{cents:010d}{'V-100':<15}{name:<22}  "
        f"{0 if addenda is None else 1}{number}"
    )
    extra = [] if addenda is None else [f"705{addenda:<80}0001{trace:07d}"]
    return [line, *extra]


def ach(
    *entries: list[str], kind: str = "CCD", service: str = "220", end: str = "\n", pad: bool = True
) -> bytes:
    lines = [x for e in entries for x in e]
    sixes = [x for x in lines if x[0] == "6"]
    hashed = sum(int(x[3:11]) for x in sixes) % 10**10
    debit = sum(int(x[29:39]) for x in sixes if x[2] >= "5")
    credit = sum(int(x[29:39]) for x in sixes if x[2] < "5")
    sums = f"{hashed:010d}{debit:012d}{credit:012d}"
    out = [
        f"101 091000019 1234567892701010900A094101{'FIRST BANK':<23}{'OUR COMPANY':<23}{'':8}",
        f"5{service}{'OUR COMPANY':<16}{'':20}1234567890{kind}{'SUPPLIERS':<10}{'':6}270104   "
        f"1091000010000001",
        *lines,
        f"8{service}{len(lines):06d}{sums}1234567890{'':25}091000010000001",
    ]
    blocks = -(-(len(out) + 1) // 10)
    out.append(f"9000001{blocks:06d}{len(lines):08d}{sums}{'':39}")
    while pad and len(out) % 10:
        out.append("9" * 94)
    return end.join(out).encode()


NACHA = ach(ach_entry(addenda="RMR*IV*PO-7**42.00\\"))

BAI2 = b"""01,091000019,OURCO,270104,0600,1,80,,2/
02,OURCO,091000019,1,270104,2400,USD,2/
03,0012345678,USD,010,100000,,,015,95800,,/
16,475,4200,Z,BANK-1,CHECK 7,SHOP EXAMPLE
88,INVOICE PO-7
16,142,1000,S,500,500,0,BANK-2,,A CUSTOMER, WHO PAID/
49,201000,5/
98,201000,1,7/
99,201000,1,9/
"""

CSV = b"""Date,Description,Counterparty,Amount,Reference,Unused
2027-01-04,"Invoice PO-7, thank you",Shop Example,-42.00,PO-7,x
2027-01-05,Customer,A Customer,"1,000.00",,x
"""
CSV_COLUMNS = {
    "date": "Date",
    "text": "Description",
    "payee": "Counterparty",
    "amount": "Amount",
    "reference": "Reference",
}
