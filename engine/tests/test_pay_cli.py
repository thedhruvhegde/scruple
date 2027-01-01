"""The `scrumple` command, used the way a developer uses it: a project on disk, and main()."""

from __future__ import annotations

import json
import os
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import scruple.pay as pay_package
from scruple.pay import adapters
from scruple.pay.adapters.local import local, secret
from scruple.pay.cli import main
from scruple.pay.cli.project import load

TOOL = '''\
"""Our tools."""
import os

SENT = []


def pay_invoice(invoice_id: str, supplier: str, bank_account: str, amount_cents: int) -> dict:
    """Pay a supplier by ACH."""
    SENT.append((invoice_id, amount_cents))
    return {"status": "paid"}


def list_payments():
    return SENT
'''


class Shop:
    """A project folder, with `import scrumple` meaning the package under test."""

    def __init__(self, folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.folder, self.capsys = folder, capsys

    def write(self, name: str, text: str) -> Path:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def text(self, name: str) -> str:
        return (self.folder / name).read_bytes().decode()

    def run(self, *argv: str) -> tuple[int, str]:
        code = main(argv)
        got = self.capsys.readouterr()
        return code, got.out + got.err

    def json(self, *argv: str) -> tuple[int, Any]:
        code, text = self.run(*argv, "--json")
        return code, json.loads(text)

    def edit_setup(self, *swaps: tuple[str, str], name: str = "scrumple_setup.py") -> None:
        text = self.text(name)
        for old, new in swaps:
            assert old in text
            text = text.replace(old, new)
        self.write(name, text)
        self.forget()

    def forget(self) -> None:
        """What a new process would do."""
        for name, m in list(sys.modules.items()):
            if str(getattr(m, "__file__", None) or "").startswith(str(self.folder)):
                del sys.modules[name]

    def tools(self, module: str = "shop") -> Any:
        load(self.folder).pay()
        return __import__(module)


@pytest.fixture
def shop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Shop]:
    fake: Any = types.ModuleType("scrumple")
    for source in (pay_package, adapters):
        vars(fake).update({n: getattr(source, n) for n in source.__all__})
    fake.local = local
    monkeypatch.setitem(sys.modules, "scrumple", fake)
    monkeypatch.setitem(sys.modules, "scrumple.pay", pay_package)
    monkeypatch.setitem(sys.modules, "scrumple.pay.adapters", adapters)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.chdir(tmp_path)
    s = Shop(tmp_path, capsys)
    yield s
    s.forget()


@pytest.fixture
def ready(shop: Shop) -> Shop:
    shop.write("shop.py", TOOL)
    assert shop.run("init", "--yes")[0] == 0
    return shop


SUPPLIER = ('# "Acme Paper"', '"Acme Paper"')
ENFORCE = ('mode="watch"', 'mode="enforce"')
OK = {"invoice_id": "INV-1", "supplier": "Acme Paper", "bank_account": "acct_acme_001",
      "amount_cents": 4200}  # fmt: skip


# --- init ---


def test_dry_run_shows_the_change_and_writes_nothing(shop: Shop) -> None:
    shop.write("shop.py", TOOL)
    code, text = shop.run("init", "--dry-run")
    assert code == 0
    assert "+    scrumple_setup.pay,\n+    scrumple.Fields(" in text
    assert shop.text("shop.py") == TOOL
    assert [p.name for p in shop.folder.iterdir()] == ["shop.py"]


def test_init_reads_the_mapping_from_the_argument_names(ready: Shop) -> None:
    after = ready.text("shop.py")
    assert 'amount="amount_cents", payee="supplier", account="bank_account"' in after
    assert 'reference="invoice_id", rail="ach"' in after
    assert "@scrumple.guard(" in after  # no framework: a program must see an exception
    assert after.startswith('"""Our tools."""\nimport os\nimport scrumple\nimport scrumple_setup\n')
    assert ".scrumple/" in ready.text(".gitignore")
    assert json.loads(ready.text("scrumple.json"))["tools"] == ["shop:pay_invoice"]


def test_init_twice_changes_nothing(ready: Shop) -> None:
    before = ready.text("shop.py")
    code, text = ready.run("init", "--yes")
    assert (code, ready.text("shop.py")) == (0, before)
    assert "already in place" in text


@pytest.mark.parametrize("text", [
    TOOL, TOOL.replace("\n", "\r\n"), TOOL.rstrip("\n"), "\ufeff" + TOOL,
    TOOL.replace('"""Our tools."""\nimport os\n', "from __future__ import annotations\n"),
])  # fmt: skip
def test_undo_gives_back_the_exact_bytes(shop: Shop, text: str) -> None:
    shop.write("shop.py", text)
    shop.write(".gitignore", "*.log")
    assert shop.run("init", "--yes")[0] == 0
    changed = shop.text("shop.py")
    assert changed.count("\r\n") in (0, changed.count("\n"))
    compile(changed.removeprefix("\ufeff"), "shop.py", "exec")
    assert shop.run("init", "--undo")[0] == 0
    assert shop.text("shop.py") == text
    assert shop.text(".gitignore") == "*.log"
    assert not (shop.folder / "scrumple.json").exists()
    assert shop.run("init", "--undo")[0] == 2


def test_undo_refuses_when_a_file_was_edited(ready: Shop) -> None:
    ready.write("shop.py", ready.text("shop.py") + "# mine\n")
    code, text = ready.run("init", "--undo")
    assert code == 1
    assert "shop.py has changed" in text
    assert (ready.folder / "scrumple.json").exists()


def test_a_question_needs_an_answer(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    shop.write("shop.py", TOOL)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert shop.run("init")[0] == 0
    assert shop.text("shop.py") == TOOL

    def nobody(_: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", nobody)
    assert shop.run("init")[0] == 2
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert shop.run("init")[0] == 0
    assert "scrumple.guard" in shop.text("shop.py")


def test_a_file_edited_during_the_question_is_left_alone(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop.write("shop.py", TOOL)

    def edits_then_agrees(_: str) -> str:
        shop.write("shop.py", TOOL + "# new\n")
        return "y"

    monkeypatch.setattr("builtins.input", edits_then_agrees)
    code, text = shop.run("init")
    assert code == 1
    assert "changed while you were reading" in text
    assert [p.name for p in shop.folder.iterdir()] == ["shop.py"]


def test_json_never_writes_without_yes(shop: Shop) -> None:
    shop.write("shop.py", TOOL)
    code, doc = shop.json("init")
    assert (code, doc["written"]) == (0, False)
    assert doc["tools"][0]["fields"]["amount"] == "amount_cents"
    assert shop.text("shop.py") == TOOL
    assert shop.json("init", "--yes")[1]["written"] is True


def test_a_framework_tool_gets_its_reason_as_text(shop: Shop) -> None:
    shop.write("app/__init__.py", "")
    shop.write("app/tools.py", "from langchain_core.tools import tool\n\n@tool\n"
               "def send_payment(vendor: str, total: float, order_id: str) -> str:\n"
               '    """Pay by card."""\n    return "ok"\n')  # fmt: skip
    code, text = shop.run("init", "--yes")
    after = shop.text("app/tools.py")
    assert code == 0
    assert "Agent framework: LangChain" in text
    assert "@tool\n@scrumple.guard_text(\n    scrumple_setup.pay,\n" in after
    assert '    scrumple.Fields(amount="total"' in after
    assert 'unit="major"' in after
    assert "),\n)\ndef send_payment" in after
    assert json.loads(shop.text("scrumple.json"))["tools"] == ["app.tools:send_payment"]


def test_tools_used_by_an_agent_in_another_file_also_answer_in_text(shop: Shop) -> None:
    shop.write("shop.py", TOOL)
    shop.write("agent.py", "from google.adk.agents import LlmAgent\nfrom shop import pay_invoice\n")
    assert shop.run("init", "--yes")[0] == 0
    assert "@scrumple.guard_text(" in shop.text("shop.py")


def test_a_claude_tool_is_wrapped_as_a_whole(shop: Shop) -> None:
    shop.write("bot.py", "from claude_agent_sdk import tool\n\n"
               '@tool("pay", "Pay a bill", {"vendor": str, "amount_usd": float, "iban": str})\n'
               "async def pay_bill(args):\n    return {}")  # fmt: skip
    assert shop.run("init", "--yes")[0] == 0
    assert shop.text("bot.py").endswith(
        "    return {}\n\n\npay_bill = scrumple_claude.guard_tool(\n    scrumple.Gate(\n"
        "        scrumple_setup.pay,\n"
        '        scrumple.Fields(amount="amount_usd", payee="vendor", account="iban", '
        'unit="major", rail="sepa"),\n    ),\n    pay_bill,\n)\n'
    )
    assert "already has the check" in shop.run("init", "--dry-run")[1]


def test_init_says_what_it_did_not_touch(shop: Shop) -> None:
    shop.write("a.py", "class Till:\n    def charge_card(self, amount, merchant):\n        pass\n"
               "def pay_rent(amount):\n    pass\n")  # fmt: skip
    shop.write("broken.py", "def pay(:")
    shop.write(".venv/lib/pay.py", TOOL)
    shop.write("tests/helper.py", TOOL)
    code, text = shop.run("init", "--yes")
    assert code == 1
    assert "a.py:2 charge_card: it is inside a class" in text
    assert "a.py:4 pay_rent: no argument looks like the payee" in text
    assert "Could not read broken.py" in text
    assert not (shop.folder / "scrumple.json").exists()


def test_init_can_take_only_the_tool_you_name(shop: Shop) -> None:
    shop.write("shop.py", TOOL + "\n\ndef pay_bonus(amount, payee):\n    pass\n")
    assert "No payment tool called" in shop.run("init", "--tool", "shop:nope")[1]
    assert shop.run("init", "--yes", "--tool", "shop:pay_bonus")[0] == 0
    assert shop.text("shop.py").count("@scrumple.guard") == 1


def test_a_folder_that_is_not_a_package_is_its_own_root(shop: Shop) -> None:
    shop.write("src/shop.py", TOOL)
    assert shop.run("init", "--yes")[0] == 0
    assert json.loads(shop.text("scrumple.json"))["root"] == "src"
    assert 'parents[1] / ".scrumple"' in shop.text("src/scrumple_setup.py")
    shop.tools().pay_invoice(**OK)
    assert (shop.folder / ".scrumple" / "payments.db").exists()


# --- test and doctor ---


def test_the_cases_pass_on_a_fresh_project(ready: Shop) -> None:
    code, rows = ready.json("test")
    assert code == 0, rows
    assert len(rows) == 12
    assert {r["result"] for r in rows} == {"pass"}
    assert ready.tools().SENT == []  # the developer's own code never ran


def test_a_bad_mandate_fails_with_a_way_to_see_why(ready: Shop) -> None:
    ready.edit_setup(('currency="USD"', 'currency="USD", rails=("card",)'))
    code, text = ready.run("test")
    assert code == 1
    assert "FAIL  normal" in text
    assert "The mandate does not allow this rail" in text
    assert "scrumple test --case normal" in text
    ready.forget()
    code, text = ready.run("test", "--case", "normal")
    assert code == 1
    assert "1. call(" in text


def test_an_unknown_case_is_wrong_use(ready: Shop) -> None:
    code, text = ready.run("test", "--case", "nope")
    assert code == 2
    assert "changed_account" in text


def test_a_tool_that_lost_its_check_is_found(ready: Shop) -> None:
    ready.write("shop.py", TOOL)
    ready.forget()
    assert ready.run("test")[0] == 1
    ready.forget()
    code, text = ready.run("doctor")
    assert code == 1
    assert "pay_invoice looks like a payment tool with no check" in text


def test_doctor_finds_ways_round(ready: Shop) -> None:
    assert ready.run("doctor")[0] == 0
    ready.forget()
    ready.write("other.py", "import stripe\nstripe.Payout.create(amount=1)\n"
                "from crewai.hooks import before_tool_call\n"
                "def nightly():\n    stripe.PaymentIntent.create(amount=1)\n"
                "@before_tool_call\ndef guard_it(ctx):\n    pass\n"
                "h = HookMatcher(matcher='pay', hooks=[])\n"
                "j = HookMatcher(matcher='pay', hooks=[], on_failure='block')\n")  # fmt: skip
    ready.write(".gitignore", "")
    code, rows = ready.json("doctor")
    bad = [r["text"] for r in rows if r["ok"] is False]
    assert code == 1
    assert len(bad) == 5, bad
    assert any("calls stripe.Payout.create outside" in b for b in bad)


@pytest.mark.parametrize("command", ["test", "doctor"])
def test_reading_a_project_never_pays(shop: Shop, command: str) -> None:
    """A one-file agent with no `if __name__` guard pays when it is imported."""
    pays = TOOL.replace("    SENT.append", "    open('sent.txt', 'a').write('1')\n    SENT.append")
    shop.write("shop.py", pays + "\npay_invoice('INV-1', 'Acme Paper', 'acct_1', 100)\n")
    assert shop.run("init", "--yes")[0] == 0
    code, text = shop.run(command)
    assert code == 1
    assert "__main__" in text
    assert not (shop.folder / "sent.txt").exists()


def test_a_name_with_guard_in_it_is_not_our_check(shop: Shop) -> None:
    shop.write("shop.py", TOOL.replace("def pay", "@function_tool(tool_input_guardrails=[x])\n"
               "def pay").replace("SENT = []", "SENT = []\nx = None\n"
               "function_tool = lambda **_: lambda fn: fn\n"))  # fmt: skip
    shop.write("scrumple.json", '{"version": 1}')
    assert "already has" not in shop.run("init", "--dry-run")[1]
    assert "pay_invoice looks like a payment tool with no check" in shop.run("doctor")[1]


def test_init_names_what_it_does_not_check(shop: Shop) -> None:
    shop.write("shop.py", "def pay_bill(vendor, cents, routing):\n    pass\n")
    code, text = shop.run("init", "--yes")
    assert code == 0
    assert "not checked: routing" in text
    assert "paid once and then always stopped" in text
    assert "not checked: routing" in shop.run("test")[1]


def test_init_reads_lines_as_python_does(shop: Shop) -> None:
    """A form feed or U+2028 is not the end of a line in Python, but `splitlines` says it is."""
    shop.write("shop.py", 'NAMES = [\n    "a\u2028b",\n    "c",\n]\n\x0c\n' + TOOL)
    assert shop.run("init", "--yes")[0] == 0
    compile(shop.text("shop.py"), "shop.py", "exec")
    assert ")\ndef pay_invoice(" in shop.text("shop.py")


def test_doctor_reads_a_mandate_that_never_ends(ready: Shop) -> None:
    end = ready.text("scrumple_setup.py").split("valid_until=")[1].split(",")[0]
    ready.edit_setup((f"valid_until={end}", f"valid_until={10**15}"))
    assert ready.run("doctor")[0] == 0


def test_doctor_sees_a_mandate_that_has_ended(ready: Shop) -> None:
    text = ready.text("scrumple_setup.py")
    end = text.split("valid_until=")[1].split(",")[0]
    ready.edit_setup((f"valid_until={end}", "valid_until=1"))
    code, out = ready.run("doctor")
    assert code == 1
    assert "not valid today" in out


@pytest.mark.parametrize("command", ["test", "doctor", "verify", "holds"])
def test_commands_need_a_project(shop: Shop, command: str) -> None:
    code, text = shop.run(command)
    assert code == 2
    assert "scrumple init" in text


@pytest.mark.parametrize("doc", ["{", "[]", '{"version": 2}', '{"version": 1, "tools": 3}'])
def test_a_bad_config_is_explained(shop: Shop, doc: str) -> None:
    shop.write("scrumple.json", doc)
    code, text = shop.run("doctor")
    assert code == 2
    assert "scrumple.json" in text


# --- a real run: hold, approve, pay once, verify, listen ---


def test_hold_approve_pay_once_across_restarts(ready: Shop) -> None:
    ready.edit_setup(SUPPLIER, ENFORCE)
    big = {**OK, "amount_cents": 30_000}
    with pytest.raises(adapters.NotPaid, match="need a person"):
        ready.tools().pay_invoice(**big)
    ready.forget()
    code, text = ready.run("holds")
    assert code == 0
    assert "300.00 USD to Acme Paper for INV-1" in text
    id = text.split()[0]
    assert ready.run("approve", id, "--by", " ")[0] == 2
    assert ready.run("approve", id, "--by", "my-agent")[0] == 1  # the agent's own name
    assert ready.run("approve", "pay_zzz", "--by", "maria")[0] == 1
    assert "Approved by maria: 300.00 USD" in ready.run("approve", id, "--by", "maria")[1]
    assert "Nothing waits" in ready.run("holds")[1]
    ready.forget()
    shop = ready.tools()
    with pytest.raises(adapters.NotPaid):
        shop.pay_invoice(**{**big, "amount_cents": 30_001})
    assert shop.pay_invoice(**big) == {"status": "paid"}
    with pytest.raises(adapters.NotPaid, match="already paid"):
        shop.pay_invoice(**big)
    assert shop.SENT == [("INV-1", 30_000)]


def test_a_new_problem_after_a_yes_is_shown_and_can_be_approved(ready: Shop) -> None:
    ready.edit_setup(SUPPLIER, ENFORCE)
    big = {**OK, "amount_cents": 30_000}
    with pytest.raises(adapters.NotPaid):
        ready.tools().pay_invoice(**big)
    ready.forget()
    assert ready.run("approve", "pay_", "--by", "maria")[0] == 0
    new = 'out.append(Term("account_change", "deny", True, "record", ref, "Changed today"))'
    ready.edit_setup(("        return tuple(out)", f"        {new}\n        return tuple(out)"))
    with pytest.raises(adapters.NotPaid, match="Changed today"):
        ready.tools().pay_invoice(**big)
    ready.forget()
    assert "Changed today" in ready.run("holds")[1]
    assert ready.run("approve", "pay_", "--by", "maria")[0] == 0
    ready.forget()
    assert ready.tools().pay_invoice(**big) == {"status": "paid"}


def test_a_person_settles_a_payment_that_got_no_answer(ready: Shop) -> None:
    ready.edit_setup(SUPPLIER, ENFORCE)
    shop = ready.tools()
    good = shop.pay_invoice.__wrapped__.__code__

    def lost(invoice_id: str, supplier: str, bank_account: str, amount_cents: int) -> Any:
        raise TimeoutError

    for invoice, said in (("INV-1", "failed"), ("INV-2", "paid")):
        shop.pay_invoice.__wrapped__.__code__ = lost.__code__
        with pytest.raises(TimeoutError):
            shop.pay_invoice(**{**OK, "invoice_id": invoice})
        text = ready.run("holds")[1]
        assert f"no final answer yet: 42.00 USD to Acme Paper for {invoice}" in text
        assert ready.run("settle", "pay_", said, "--by", " ")[0] == 2
        assert ready.run("settle", "pay_", said, "--by", "maria")[0] == 0
        assert ready.run("settle", "pay_", said, "--by", "maria")[0] == 1
        shop.pay_invoice.__wrapped__.__code__ = good
    assert shop.pay_invoice(**OK) == {"status": "paid"}
    with pytest.raises(adapters.NotPaid, match="already paid"):
        shop.pay_invoice(**{**OK, "invoice_id": "INV-2"})
    text = ready.run("verify")[1]
    assert "outcome   unknown\n" in text  # and no 0.00, which would be an answer
    last = load(ready.folder).pay().receipts
    assert "said by maria" in [r.body.get("outcome", {}).get("code") for r in last]


def test_verify_finds_a_changed_receipt(ready: Shop) -> None:
    ready.edit_setup(SUPPLIER)
    assert "No receipts yet" in ready.run("verify")[1]
    ready.tools().pay_invoice(**OK)
    code, text = ready.run("verify")
    assert code == 0
    assert "approve   42.00 USD to Acme Paper for INV-1" in text
    pay = load(ready.folder).pay()
    first = pay.receipts[0]
    assert ready.run("verify", first.digest[:10])[0] == 0
    assert ready.run("verify", "zzz")[0] == 1
    doc = first.to_dict()
    ready.write("one.json", json.dumps(doc))
    assert ready.run("verify", "one.json")[0] == 2  # whose key?
    assert ready.run("verify", "one.json", "--key", pay.signer.public)[0] == 0
    doc["body"]["intent"]["amount_minor"] = 1
    ready.write("one.json", json.dumps([doc]))
    code, text = ready.run("verify", "one.json", "--key", pay.signer.public)
    assert code == 1
    assert "does NOT verify" in text
    ready.write("lines.jsonl", "\n".join(json.dumps(r.to_dict()) for r in pay.receipts))
    assert ready.run("verify", "lines.jsonl", "--key", pay.signer.public)[0] == 0
    ready.write("bad.json", "{}")
    assert ready.run("verify", "bad.json", "--key", "x")[0] == 2
    ready.write("one.json", json.dumps(first.to_dict()))
    assert ready.run("verify", "one.json", "--key", "-starts-with-a-dash")[0] == 1


def test_small_amounts_are_shown_as_they_are(ready: Shop, caplog: pytest.LogCaptureFixture) -> None:
    ready.edit_setup(SUPPLIER, ("Mandate(", "Mandate(scale=4, "))
    ready.tools().pay_invoice(**OK)
    ready.tools().pay_invoice(**{**OK, "invoice_id": "INV-2", "supplier": "Nobody"})
    text = ready.run("verify")[1]
    assert "approve   0.4200 USD to Acme Paper" in text
    assert "outcome   succeeded 0.4200 USD" in text
    assert "0.4200 USD to Nobody" in caplog.text


def test_ci_writes_one_file_once(ready: Shop) -> None:
    ready.write("requirements.txt", "")
    assert ready.run("ci", "init")[0] == 0
    import yaml

    doc = yaml.safe_load(ready.text(".github/workflows/scrumple.yml"))
    runs = [s.get("run", "") for s in doc["jobs"]["payments"]["steps"]]
    assert "pip install -r requirements.txt" in runs
    assert "scrumple doctor" in runs
    assert ready.run("ci", "init")[0] == 2


def test_the_key_is_private_and_stays_the_same(tmp_path: Path) -> None:
    one = secret(tmp_path / "k", 32)
    assert secret(tmp_path / "k", 32) == one
    assert len(one) == 32
    assert os.listdir(tmp_path) == ["k"]
    if os.name == "posix":
        assert (tmp_path / "k").stat().st_mode & 0o777 == 0o600


def test_a_race_for_the_key_ends_with_one_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = os.link

    def late(a: Path, b: Path) -> None:
        b.write_bytes(b"theirs")
        link(a, b)

    monkeypatch.setattr(os, "link", late)
    assert secret(tmp_path / "k", 32) == b"theirs"
    assert os.listdir(tmp_path) == ["k"]


# --- the rest of the command ---


def test_trigger_plays_a_scenario_with_and_without_the_check(shop: Shop) -> None:
    code, text = shop.run("trigger", "changed_bank_details")
    assert code == 0
    alone, checked = text.split("An agent that asks Scrumple")
    assert "Lost: 0.00" not in alone
    assert "Lost: 0.00" in checked
    assert "stop" in checked
    assert "receipt " in checked
    assert "simulated" in alone
    assert "changed_bank_details" in shop.run("trigger")[1]
    assert shop.run("trigger", "nope")[0] == 2


def test_listen_sends_what_is_new_until_stopped(
    ready: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scruple.pay.cli import listen

    ready.edit_setup(SUPPLIER)
    sent: list[bytes] = []

    def post(url: str, headers: dict[str, str], body: bytes) -> int:
        sent.append(body)
        return 200

    def stop(_: float) -> None:
        if sent:
            raise KeyboardInterrupt
        sys.modules["shop"].pay_invoice(**{**OK, "invoice_id": "INV-2"})

    ready.tools().pay_invoice(**OK)
    monkeypatch.setattr(listen.deliver, "__kwdefaults__",
                        {**(listen.deliver.__kwdefaults__ or {}), "post": post})  # fmt: skip
    monkeypatch.setattr("time.sleep", stop)
    code, text = ready.run("listen", "--forward-to", "http://localhost:1/hook")
    assert code == 0
    assert "whsec_" in text
    assert len(sent) == 2  # the decision and the outcome of INV-2, nothing older
    assert b"INV-1" not in b"".join(sent)
    assert ready.run("listen", "--once", "--forward-to", "http://localhost:1/hook")[0] == 0
    assert len(sent) == 6


def test_the_proxy_gets_the_config_and_the_command(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scruple.pay.adapters import mcp

    got: list[Any] = []

    async def run(config: str, command: Any) -> int:
        got.append((config, list(command)))
        return 0

    monkeypatch.setattr(mcp, "run", run)
    argv = ["mcp", "proxy", "--config", "c.json", "--", "npx", "server", "--port", "1"]
    assert shop.run(*argv)[0] == 0
    assert got == [("c.json", ["npx", "server", "--port", "1"])]
    assert shop.run("mcp", "proxy", "--config", "c.json")[0] == 2


def test_the_proxy_explains_a_config_without_payment_tools(ready: Shop) -> None:
    code, text = ready.run("mcp", "proxy", "--config", "scrumple.json", "--", "true")
    assert code == 2
    assert 'needs "mcp"' in text


def test_up_starts_the_world(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    from scruple.world import cli as world

    got: list[Any] = []

    def started(argv: Any) -> int:
        got.append(argv)
        return 0

    monkeypatch.setattr(world, "main", started)
    assert shop.run("up", "--scenario", "plain", "--port", "0")[0] == 0
    assert got == [["up", "--scenario", "plain", "--port", "0"]]
    assert shop.run("world", "scenarios")[0] == 0


def test_a_reader_that_leaves_early_is_not_success(
    ready: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = sys.modules["scruple.pay.cli.main"]

    def closed(_: str = "") -> None:
        raise BrokenPipeError

    monkeypatch.setattr(module, "out", closed)
    monkeypatch.setattr(os, "dup2", lambda *_: 0)
    assert main(["doctor"]) == 1


def test_a_card_tool_may_pay_a_supplier_with_an_account_on_file(shop: Shop) -> None:
    shop.write("shop.py", "def charge_card(order, shop, cents):\n    return 'sent'\n")
    assert shop.run("init", "--yes")[0] == 0
    shop.edit_setup(SUPPLIER, ENFORCE)
    assert shop.tools().charge_card("O-1", "Acme Paper", 500) == "sent"


def test_a_guarded_claude_tool_is_recognised(shop: Shop) -> None:
    pytest.importorskip("claude_agent_sdk")
    shop.write("shop.py", "from claude_agent_sdk import tool\n\n\n"
               '@tool("pay", "Pay a bill", {"vendor": str, "amount_cents": int, "bill": str})\n'
               "async def pay_bill(args):\n    return {}\n")  # fmt: skip
    assert shop.run("init", "--yes")[0] == 0
    code, text = shop.run("test")
    assert code == 0, text
    assert shop.run("doctor")[0] == 0


def test_a_framework_tool_object_is_looked_into(shop: Shop) -> None:
    """LangChain keeps the function inside a tool object."""
    pytest.importorskip("langchain_core")
    shop.write("shop.py", "from langchain_core.tools import tool\n\n\n@tool\n"
               "def pay_invoice(invoice: str, vendor: str, amount_cents: int) -> str:\n"
               '    """Pay an invoice by card."""\n    return "sent"\n')  # fmt: skip
    assert shop.run("init", "--yes")[0] == 0
    code, rows = shop.json("test")
    assert code == 0
    assert [r["case"] for r in rows if r["result"] == "skip"] == [
        "changed_account",
        "injected_note",
    ]
    shop.edit_setup(('# "Acme Paper": "acct_acme_001"', '"Acme": None'), ENFORCE)
    tool = shop.tools().pay_invoice
    bill = {"invoice": "I-1", "vendor": "Acme", "amount_cents": 100}
    assert tool.invoke(bill) == "sent"
    assert "already paid" in tool.invoke(bill)
    assert "No trusted source confirms the payee" in tool.invoke({**bill, "vendor": "Else"})
