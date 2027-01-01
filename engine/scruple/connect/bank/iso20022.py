"""ISO 20022 files: the payments a company sends its bank (`pain.001`), what the bank says
about them (`pain.002`, `pacs.002`) and what it booked (`camt.053`, `camt.054`).

The way into an accounts payable team's existing flow, with no change at the bank:

    payments = read_pain001(data, ask, key=key)
    results = [pay.pay(p.reading.intent) for p in payments]      # pay has rail=FileRail()
    send_to_bank(write_approved(data, to_send(results), ask, key=key, now=now))

A decision lasts ten minutes, so write the file straight after the checks.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Iterator, Mapping
from decimal import Decimal
from typing import Any
from xml.etree import ElementTree as ET
from xml.etree.ElementTree import Element

from ...pay import BankEntry, Decision, Outcome, digest
from ...pay.decide import places
from ...pay.model import Status
from ..model import Ask, ConnectError, Reading, intent_for, rescale
from ..wire import currency, major, screen
from .common import (
    FilePayment,
    bank_label,
    destination,
    free_text,
    invoice_in,
    moment,
    place,
    with_ids,
)
from .xml import parse

_NAMESPACE = re.compile(
    r"urn:iso:std:iso:20022:tech:xsd:((pain|pacs|camt)\.[0-9]{3})\.001\.[0-9]{2}"
)
_COUNTS = ("NbOfTxs", "CtrlSum")
# account numbers, totals and ids of the file itself: long numbers that are not secrets to hide
_NUMBERS = frozenset({
    "IBAN", "Id", "MmbId", "InstdAmt", "NbOfTxs", "CtrlSum", "MsgId", "PmtInfId", "InstrId", "UETR",
})  # fmt: skip
_RAIL = {"SEPA": "sepa", "NURG": "ach"}  # anything else is treated as a wire, the strictest
_STATUS: dict[str, Status] = {
    "ACSC": "succeeded", "ACCC": "succeeded", "RJCT": "failed", "CANC": "failed",
    "RCVD": "pending", "PDNG": "pending", "PATC": "pending", "ACTC": "pending", "ACCP": "pending",
    "ACFC": "pending", "ACSP": "pending", "ACWC": "pending", "ACWP": "pending",
}  # fmt: skip


def _document(data: bytes, *kinds: str) -> tuple[str, str, Element]:
    """The message kind, its namespace and its body, with the namespace taken off the tags.
    An element from any other namespace keeps its full name, so no lookup can find it."""
    root = parse(data)
    namespace = root.tag[: -len("}Document")] if root.tag.endswith("}Document") else ""
    m = _NAMESPACE.fullmatch(namespace)
    if m is None or m.group(1) not in kinds or len(root) != 1:
        raise ConnectError("unsupported", f"This is not a {' or '.join(kinds)} file")
    for e in root.iter():
        e.tag = e.tag.removeprefix(namespace + "}")
    return m.group(1), namespace, root


def _one(e: Element, path: str) -> Element | None:
    """The child at `path`. Two where one belongs is a refusal: the bank may use the other."""
    at: Element | None = e
    for name in path.split("/"):
        if at is None:
            return None
        found = at.findall(name)
        if len(found) > 1:
            raise ConnectError("duplicate_field", f"The file gives {name} twice in one place")
        at = found[0] if found else None
    return at


def _text(e: Element, path: str) -> str:
    at = _one(e, path)
    return _said(at) if at is not None else ""


def _said(e: Element) -> str:
    if len(e.text or "") > 1000:
        raise ConnectError("too_large", "A field in the file is far longer than the format allows")
    return (e.text or "").strip()


def _need(e: Element, path: str) -> Element:
    at = _one(e, path)
    if at is None:
        raise ConnectError("missing_field", f"The file has no {path}")
    return at


def _money(e: Element) -> tuple[int, str]:
    code = currency(e.get("Ccy"))
    return major((e.text or "").strip(), code), code


def _account(party: Element, account: str, agent: str, key: bytes) -> str:
    name = _one(party, f"{account}/Id")
    if name is not None and len(name) != 1:
        raise ConnectError("bad_account", "The file names an account in two ways")
    number = _text(party, f"{account}/Id/IBAN") or _text(party, f"{account}/Id/Othr/Id")
    return destination(number, key, _bank(party, agent))


def _bank(e: Element, agent: str) -> str:
    """The national bank code when there is one, because other formats carry that, or the BIC."""
    names = (f"{agent}/FinInstnId/{x}" for x in ("ClrSysMmbId/MmbId", "BICFI", "BIC"))
    return next(filter(None, (_text(e, x) for x in names)), "")


def _remittance(e: Element) -> tuple[str, str | None]:
    """The words sent along, and the one invoice they are for if there is exactly one."""
    words = [_said(x) for x in e.findall("RmtInf/Ustrd")]
    formal = [_said(x) for path in ("RfrdDocInf/Nb", "CdtrRefInf/Ref")
              for x in e.findall(f"RmtInf/Strd/{path}")]  # fmt: skip
    text = free_text(*words, *formal)
    return text, formal[0] or None if len(formal) == 1 else invoice_in(" ".join(words))


def _shape(e: Element, skip: tuple[str, ...] = ()) -> list[Any]:
    """Everything an element says, whatever its spacing, for a digest."""
    inside = [_shape(x) for x in e if x.tag not in skip]
    return [e.tag, sorted(e.attrib.items()), (e.text or "").strip(), inside]


# ---- pain.001 ----


def _check_counts(e: Element, payments: list[Element], needed: bool) -> None:
    count, total = _text(e, "NbOfTxs"), _text(e, "CtrlSum")
    if (count or needed) and count != str(len(payments)):
        raise ConnectError("control_total", "The number of payments is not what the file says")
    if total:
        if not re.fullmatch(r"[0-9]{1,18}(\.[0-9]{1,17})?", total):
            raise ConnectError("control_total", "The control sum is not a number")
        if Decimal(total) != _sum(payments):
            raise ConnectError("control_total", "The payments do not add up to the control sum")


def _sum(payments: Iterable[Element]) -> Decimal:
    """The plain sum of the amounts, across currencies, which is how the format defines it."""
    return sum((Decimal(_text(p, "Amt/InstdAmt")) for p in payments), Decimal(0))


def _open(data: bytes) -> tuple[str, Element, Element]:
    _, namespace, root = _document(data, "pain.001")
    root.attrib.clear()  # only ever a schema location
    for e in root.iter():
        if "}" in e.tag or any("}" in a for a in e.attrib):
            raise ConnectError("unsupported", "The file holds elements of another format")
        if (e.tail or "").strip():
            raise ConnectError("bad_xml", "The file has words outside any field")
        if e.tag not in _NUMBERS:
            screen([e.text, *e.attrib.values()])
    return namespace, root, _need(root, "CstmrCdtTrfInitn")


def _payments(body: Element, ask: Ask, key: bytes) -> Iterator[tuple[Element, FilePayment]]:
    header = _need(body, "GrpHdr")
    for b, batch in enumerate(body.findall("PmtInf"), 1):
        common = _shape(batch, ("CdtTrfTxInf", *_COUNTS))
        for n, tx in enumerate(batch.findall("CdtTrfTxInf"), 1):
            at = f"batch {b}, payment {n}"
            with place(at):
                if _text(batch, "PmtMtd") != "TRF":
                    raise ConnectError("unsupported", "Only credit transfers can be checked")
                ids = {
                    "end_to_end": _text(tx, "PmtId/EndToEndId"),
                    "batch": _text(batch, "PmtInfId"),
                    "message": _text(header, "MsgId"),
                }
                yield tx, FilePayment(at, _payment(batch, tx, ids, common, ask, key))


def _payment(
    batch: Element, tx: Element, ids: dict[str, str], common: list[Any], ask: Ask, key: bytes
) -> Reading:
    if len(_need(tx, "Amt")) != 1:
        raise ConnectError("amount", "The file gives one payment two amounts")
    amount, code = _money(_need(tx, "Amt/InstdAmt"))
    words, invoice = _remittance(tx)
    given = ids["end_to_end"] if ids["end_to_end"] != "NOTPROVIDED" else ""
    levels = [x.text for e in (tx, batch) for x in e.findall("PmtTpInf/SvcLvl/Cd")]
    behind = _text(tx, "UltmtCdtr/Nm")
    intent = intent_for(
        ask,
        amount_minor=amount,
        currency=code,
        payee=free_text(_text(_need(tx, "Cdtr"), "Nm")) or "unnamed",
        rail=_RAIL.get(levels[0] or "", "wire") if levels else "wire",
        account=_account(tx, "CdtrAcct", "CdtrAgt", key),
        method=_account(batch, "DbtrAcct", "DbtrAgt", key),
        reference=invoice or given or None,
        purpose=words,
        # a yes is for this instruction exactly, down to the fields nobody compares
        facts={"instruction": digest([common, _shape(tx)])},
    )
    notes = ("The money is meant for someone other than the account holder",) if behind else ()
    return Reading("iso20022", "pain.001", intent, ids=ids, notes=notes)


def _read(
    data: bytes, ask: Ask, key: bytes
) -> tuple[str, Element, list[tuple[Element, FilePayment]]]:
    namespace, root, body = _open(data)
    txs = body.findall("PmtInf/CdtTrfTxInf")
    found = list(_payments(body, ask, key))
    if not found:
        raise ConnectError("empty", "The file holds no payments")
    _check_counts(_need(body, "GrpHdr"), txs, needed=True)
    for n, batch in enumerate(body.findall("PmtInf"), 1):
        with place(f"batch {n}"):
            _check_counts(batch, batch.findall("CdtTrfTxInf"), needed=False)
    for what in ("intent", "end_to_end"):
        names = [p.reading.intent.id if what == "intent" else p.reading.ids[what]
                 for _, p in found]  # fmt: skip
        names = [x for x in names if x not in ("", "NOTPROVIDED")]
        if len(set(names)) != len(names):
            raise ConnectError("same_payment_twice", "Two payments in the file are for one debt",
                               "Give each its own EndToEndId and invoice number")  # fmt: skip
    return namespace, root, found


def read_pain001(data: bytes, ask: Ask, *, key: bytes) -> tuple[FilePayment, ...]:
    """Every payment in the file, or a refusal of the whole file."""
    return tuple(p for _, p in _read(data, ask, key)[2])


def write_approved(
    data: bytes,
    decisions: Mapping[str, Decision],
    ask: Ask,
    *,
    key: bytes,
    now: int,
    message_id: str | None = None,
) -> bytes:
    """The same file with only the approved payments in it. `decisions` is keyed by intent id.

    The payments are read again from `data`, so a file changed after the decision loses its
    approvals. The message id is kept, which lets a bank refuse the same file sent twice: give
    a new `message_id` when a payment from it is approved later and sent on its own."""
    namespace, root, found = _read(data, ask, key)

    def approved(p: FilePayment) -> bool:
        i, d = p.reading.intent, decisions.get(p.reading.intent.id)
        return (
            d is not None
            and d.approved
            and d.intent == i.id
            and d.intent_digest == digest(i.bound())
            and d.decided_at <= now < d.expires_at
        )

    keep = [(e, p) for e, p in found if approved(p)]
    if not keep:
        raise ConnectError("nothing_approved", "No payment in the file has a valid approval")
    kept = {id(e) for e, _ in keep}
    body, header = root[0], _need(root[0], "GrpHdr")
    for batch in body.findall("PmtInf"):
        for tx in batch.findall("CdtTrfTxInf"):
            if id(tx) not in kept:
                batch.remove(tx)
        if batch.find("CdtTrfTxInf") is None:
            body.remove(batch)
        else:
            _recount(batch)
    _recount(header, body.findall("PmtInf/CdtTrfTxInf"))
    if message_id is not None:
        if not 1 <= len(message_id) <= 35:
            raise ConnectError("bad_field", "A message id has 1 to 35 characters")
        _need(header, "MsgId").text = message_id
    root.set("xmlns", namespace)
    out: bytes = ET.tostring(root, encoding="UTF-8", xml_declaration=True)
    if [p.reading.intent for p in read_pain001(out, ask, key=key)] != [
        p.reading.intent for _, p in keep
    ]:
        raise ConnectError("write_failed", "The new file does not match what was approved")
    return out


def _recount(e: Element, payments: list[Element] | None = None) -> None:
    payments = e.findall("CdtTrfTxInf") if payments is None else payments
    for name, value in zip(_COUNTS, (len(payments), _sum(payments)), strict=True):
        if (at := e.find(name)) is not None:
            at.text = str(value)


# ---- pain.002 and pacs.002 ----


def read_pacs002(data: bytes, sent: Iterable[FilePayment] = ()) -> tuple[Outcome, ...]:
    """What the bank says became of payments, ready for `Scrumple.settle`.

    `sent` is `read_pain001` of the file that went to the bank. It turns the bank's ids into
    ours, and spreads a status given once for a whole file or batch. A payment the bank names
    and `sent` does not have keeps the bank's id, and `settle` refuses it: look into it."""
    _, _, root = _document(data, "pain.002", "pacs.002")
    body, known = root[0], tuple(sent)
    at = moment(_text(body, "GrpHdr/CreDtTm"))
    by_id = {p.reading.ids["end_to_end"]: p for p in known}
    out: dict[str, Outcome] = {}

    def say(e: Element, code: str, name: str, p: FilePayment | None) -> None:
        status: Status = _STATUS.get(code, "unknown")
        paid = next((x for x in e.findall("OrgnlTxRef/Amt/InstdAmt")), None)
        paid = e.find("OrgnlTxRef/IntrBkSttlmAmt") if paid is None else paid
        i = p.reading.intent if p else None
        amount, money = (i.amount_minor, i.currency) if i else (0, "")
        if paid is not None:
            amount, money = _money(paid)
            amount = rescale(amount, places(money), places(money, i.scale if i else None))
        if status == "succeeded" and not money:
            status = "unknown"  # settling a paid amount of zero would hand the budget back
        reason = _text(e, "StsRsnInf/Rsn/Cd") if len(e.findall("StsRsnInf")) == 1 else ""
        o = Outcome(i.id if i else name, status, amount, money, code=reason or code, at=at)
        if out.setdefault(o.intent, o) != o:
            raise ConnectError("conflict", "The file gives one payment two different answers")

    for e in body.iter("TxInfAndSts"):
        name = _text(e, "OrgnlEndToEndId")
        say(e, _text(e, "TxSts"), free_text(name) or "unnamed", by_id.get(name))
    for e in body.findall("OrgnlPmtInfAndSts"):
        for p in known:
            i = p.reading.intent.id
            if p.reading.ids["batch"] == _text(e, "OrgnlPmtInfId") and i not in out:
                say(e, _text(e, "PmtInfSts"), "", p)
    for e in body.findall("OrgnlGrpInfAndSts"):
        for p in known:
            i = p.reading.intent.id
            if p.reading.ids["message"] == _text(e, "OrgnlMsgId") and i not in out:
                say(e, _text(e, "GrpSts"), "", p)
    return tuple(out.values())


# ---- camt.053 and camt.054 ----


def read_camt(
    data: bytes,
    *,
    key: bytes,
    sent: Iterable[FilePayment] = (),
    payees: Mapping[str, str] | None = None,
) -> tuple[BankEntry, ...]:
    """Every booked or pending entry, for `reconcile`. `sent` as in `read_pacs002`, so entries
    carry our payment ids. `payees` maps the names banks print to your own ids.

    Entries marked as information only are left out, because no money moved. A batch becomes
    one entry for each payment when their amounts add up, and stays one entry when not."""
    _, _, root = _document(data, "camt.053", "camt.054")
    made = moment(_text(root[0], "GrpHdr/CreDtTm"))
    ours = {p.reading.ids["end_to_end"]: p.reading.intent.id for p in sent}
    out: list[tuple[str, BankEntry]] = []
    for s in [*root[0].findall("Stmt"), *root[0].findall("Ntfctn")]:
        own = _text(s, "Acct/Id/IBAN") or _text(s, "Acct/Id/Othr/Id")
        account = destination(own, key, _bank(s, "Acct/Svcr") or "own")
        for n, entry in enumerate(s.findall("Ntry"), 1):
            with place(f"entry {n}"):
                for e in _entry(entry, made, key, ours, payees or {}):
                    out.append((account, e))
    return with_ids(out)


def _entry(
    e: Element, made: int, key: bytes, ours: Mapping[str, str], payees: Mapping[str, str]
) -> Iterator[BankEntry]:
    state = _text(e, "Sts/Cd") or _text(e, "Sts")
    if state == "INFO":
        return
    if state not in ("BOOK", "PDNG", "FUTR"):
        raise ConnectError("unsupported", "An entry has a status we do not know")
    amount, code = _money(_need(e, "Amt"))
    when = [_text(e, f"{d}/{p}") for d in ("BookgDt", "ValDt") for p in ("Dt", "DtTm")]
    at = next((moment(x) for x in when if x), made)
    for d, part in _parts(e, amount, code):
        out = _out(_text(d, "CdtDbtInd") or _text(e, "CdtDbtInd"))
        party, agent = ("Cdtr", "CdtrAgt") if out else ("Dbtr", "DbtrAgt")
        name = free_text(_text(d, f"RltdPties/{party}/Nm")
                         or _text(d, f"RltdPties/{party}/Pty/Nm"))  # fmt: skip
        words, invoice = _remittance(d)
        reason = _text(d, "RtrInf/Rsn/Cd")
        back = "Returned" if d.find("RtrInf") is not None or _reversed(e) else ""
        given = _text(d, "Refs/EndToEndId")
        yield BankEntry(
            id="",
            amount_minor=part if out else -part,
            currency=code,
            at=at,
            account=_other(d, party, agent, key),
            intent=ours.get(given),
            rail_ref=bank_label(_text(d, "Refs/AcctSvcrRef") or _text(e, "AcctSvcrRef")),
            reference=invoice or (None if given == "NOTPROVIDED" else bank_label(given)),
            payee=payees.get(name, name) or None,
            text=free_text(back, reason, words, _text(d, "AddtlTxInf"), _text(e, "AddtlNtryInf")),
            status="posted" if state == "BOOK" else "pending",
        )


def _parts(e: Element, amount: int, code: str) -> list[tuple[Element, int]]:
    """The payments inside one entry, if the file says enough to split it exactly."""
    details = e.findall("NtryDtls/TxDtls")
    if len(details) == 1:
        return [(details[0], amount)]
    found = [_one(d, "Amt") if d.find("Amt") is not None else _one(d, "AmtDtls/TxAmt/Amt")
             for d in details]  # fmt: skip
    amounts = [_money(x) for x in found if x is not None]
    whole = len(amounts) == len(details) and all(c == code for _, c in amounts)
    way = {_text(d, "CdtDbtInd") for d in details} <= {"", _text(e, "CdtDbtInd")}
    if details and whole and way and sum(a for a, _ in amounts) == amount:
        return [(d, a) for d, (a, _) in zip(details, amounts, strict=True)]
    return [(e, amount)]


def _reversed(e: Element) -> bool:
    return _text(e, "RvslInd") in ("true", "1")


def _out(code: str) -> bool:
    if code not in ("DBIT", "CRDT"):
        raise ConnectError("bad_field", "An entry does not say which way the money went")
    return code == "DBIT"


def _other(d: Element, party: str, agent: str, key: bytes) -> str | None:
    """The other side's account, or None when the file gives too little to name it surely."""
    view = Element("view")
    for path in (f"RltdPties/{party}Acct", f"RltdAgts/{agent}"):
        if (x := _one(d, path)) is not None:
            view.append(copy.copy(x))
    try:
        return _account(view, f"{party}Acct", agent, key)
    except ConnectError:
        return None
