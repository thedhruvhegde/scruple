"""docs/net/CONNECT.md says what the code does. To rewrite its generated parts:
`python -m tests.connect.test_connect_docs`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from scruple.connect.outbound import CONCLUDES
from scruple.connect.packs.nacha_entry import PACK as NACHA
from scruple.connect.packs.visa_agentic import PACK as VISA

from .bank_files import CAMT, OTHER, PAIN, status
from .purchase import ASK, context, order, payload

DOC = Path(__file__).parents[2] / "docs/net/CONNECT.md"
NAMES = {
    "jws": ("Signed token", "jws"), "ucp": ("UCP signal", "ucp_signal"),
    "ap2": ("AP2 payment receipt", "ap2_receipt"),
    "x402": ("x402 payment identifier", "x402_payment_id"),
    "mpp": ("MPP `Payment-Receipt` header", "payment_receipt_header"), "html": ("Page", "html"),
}  # fmt: skip


def _concludes() -> str:
    head = (
        "| Shape | Function | The other side can conclude | It cannot conclude |\n|"
        + 4 * "---|"
        + "\n"
    )
    return head + "\n".join(
        f"| {NAMES[k][0]} | `{NAMES[k][1]}` | {can} | {cannot} |"
        for k, (can, cannot) in CONCLUDES.items()
    )


def _packs() -> str:
    out = []
    for p in (VISA, NACHA):
        out += [f"### {p.title}", "", f"`{p.id}`, from <{p.url}>, dated {p.published}.", "",
                "| Clause | In the source | What it checks |", "|---|---|---|"]  # fmt: skip
        out += [f"| `{c.id}` | {c.source} | {c.says} |" for c in p.clauses]
        out += ["", "Not covered:", "", *(f"- {n}" for n in p.not_covered), ""]
    return "\n".join(out).strip()


def written(text: str) -> str:
    for name, body in (("concludes", _concludes()), ("packs", _packs())):
        text = re.sub(
            rf"<!-- {name} -->.*?<!-- /{name} -->",
            f"<!-- {name} -->\n\n{body}\n\n<!-- /{name} -->".replace("\\", "\\\\"),
            text, flags=re.S)  # fmt: skip
    return text


def test_generated_tables_are_current() -> None:
    assert written(DOC.read_text()) == DOC.read_text()


def test_every_example_runs_and_prints_what_it_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paid = "<OrgnlEndToEndId>E2E-1</OrgnlEndToEndId><TxSts>ACSC</TxSts>"
    for name, data in {
        "payments.xml": PAIN, "statement.xml": CAMT,
        "status.xml": status(f"<TxInfAndSts>{paid}</TxInfAndSts>"),
        "suppliers.csv": f"No,Name,IBAN,Checked\nV-1,Shop Example,{OTHER},2026-12-01\n".encode(),
        "invoices.csv": b"No,Supplier,Total,Date,Order\nPO-7,V-1,42.00,2026-12-20,ORD-1\n",
    }.items():  # fmt: skip
        (tmp_path / name).write_bytes(data)
    monkeypatch.chdir(tmp_path)
    code = "\n".join(re.findall(r"```python\n(.*?)```", DOC.read_text(), re.S))
    space: dict[str, Any] = {}
    exec(compile(code, str(DOC), "exec"), space)
    space["server"].server_close()
    spec = order()
    for protocol in ("ap2", "mastercard", "visa"):
        limits, reading = space["signed"](protocol, payload(protocol, spec), context(spec), ASK,
                                          budget=10_000)  # fmt: skip
        assert (limits.total_minor, reading.intent.amount_minor) == (10_000, 4200)
    assert capsys.readouterr().out.split("\n")[:-1] == re.findall(r"print\(.*\)  # (.*)", code)


def test_every_reader_has_a_row() -> None:
    table = DOC.read_text().split("## What is supported")[1]
    here = Path(__file__).parents[2] / "scruple/connect"
    shared = {"__init__", "model", "wire", "gateway"}
    missing = [f.stem for f in here.glob("*.py") if f.stem not in shared
               and f"`{f.stem}`" not in table]  # fmt: skip
    assert missing == []


def test_plain_words() -> None:
    text = DOC.read_text()
    assert not re.search("[\u2013\u2014]| - ", text)
    assert "tested against a live provider" in text.replace("\n", " ")


if __name__ == "__main__":
    DOC.write_text(written(DOC.read_text()))
