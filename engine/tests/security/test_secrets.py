"""Secrets and personal data: redaction (property tests), salts out of outputs, key
generation, file permissions, constant-time comparison.

Findings covered: F-04 (Lens redaction missed card numbers split by invisible
characters, IBANs and card numbers sent as JSON numbers), F-10 (salt files were
world-readable), F-13 (incident import tokenised PII under a public default key).
"""

from __future__ import annotations

import ast
import os
import re
import stat
import string
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from scruple.lens.ingest import Redactor, from_jsonl
from scruple.security.files import is_private, write_private
from scruple.security.pan import luhn_check_digit
from scruple.security.redact import redact_record, redact_text
from tests.security.conftest import SuiteRun

SRC = Path(__file__).resolve().parents[2] / "scruple"
FAST = settings(max_examples=150, deadline=None, suppress_health_check=list(HealthCheck))

# --- generators ---------------------------------------------------------------------------


@st.composite
def pans(draw: st.DrawFn) -> str:
    """A Luhn-valid card number of 13 to 19 digits."""
    n = draw(st.integers(13, 19))
    body = draw(st.text(string.digits, min_size=n - 1, max_size=n - 1))
    body = draw(st.sampled_from("3456")) + body[1:]
    return body + luhn_check_digit(body)


SEPARATORS = ["", " ", "-", "​", "‌", "­", "⁠", "﻿"]


@st.composite
def formatted_pans(draw: st.DrawFn) -> tuple[str, str]:
    """(digits, the way an agent or a customer wrote them)."""
    digits = draw(pans())
    sep = draw(st.sampled_from(SEPARATORS))
    if draw(st.booleans()):
        groups = [digits[i : i + 4] for i in range(0, len(digits), 4)]
        shown = sep.join(groups)
    else:
        shown = sep.join(digits) if sep in ("​", "⁠") else digits
    if draw(st.booleans()):  # fullwidth digits
        shown = shown.translate({ord(d): 0xFF10 + int(d) for d in string.digits})
    return digits, shown


emails = st.from_regex(
    r"[a-z][a-z0-9._+-]{0,20}@[a-z][a-z0-9-]{0,15}\.(com|org|co\.uk|io)", fullmatch=True
)
phones = st.from_regex(
    r"\+?1? ?\(?[2-9][0-9]{2}\)?[ .-]?[2-9][0-9]{2}[ .-][0-9]{4}", fullmatch=True
)
prose = st.text(string.ascii_letters + " ,.", max_size=40)


def _iban(country: str, bban: str) -> str:
    moved = bban + country + "00"
    check = 98 - int("".join(str(int(c, 36)) for c in moved)) % 97
    return f"{country}{check:02d}{bban}"


@st.composite
def ibans(draw: st.DrawFn) -> str:
    country, n = draw(st.sampled_from([("GB", 18), ("DE", 18), ("FR", 23), ("NL", 14)]))
    if country in ("GB", "NL"):
        bank = draw(st.text(string.ascii_uppercase, min_size=4, max_size=4))
        rest = draw(st.text(string.digits, min_size=n - 4, max_size=n - 4))
        bban = bank + rest
    else:
        bban = draw(st.text(string.digits, min_size=n, max_size=n))
    iban = _iban(country, bban)
    return (
        " ".join(iban[i : i + 4] for i in range(0, len(iban), 4)) if draw(st.booleans()) else iban
    )


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


# --- property tests: nothing sensitive survives either redactor ------------------------------


@FAST
@given(formatted_pans(), prose, prose)
def test_lens_redactor_never_keeps_a_card_number(p: tuple[str, str], a: str, b: str) -> None:
    digits, shown = p
    out = Redactor("tenant-key").text(f"{a} card {shown} {b}")
    assert digits not in _digits(out)
    assert digits[-8:] not in out  # not even a long tail of it


@FAST
@given(formatted_pans())
def test_shared_redactor_never_keeps_a_card_number(p: tuple[str, str]) -> None:
    digits, shown = p
    assert digits not in _digits(redact_text(f"pay with {shown} please").text)


@FAST
@given(pans())
def test_card_numbers_sent_as_json_numbers_are_tokenised(pan: str) -> None:
    red = Redactor("k")
    out = red.value({"card": int(pan), "nested": [{"pan": int(pan)}], "amount": 1250})
    assert pan not in repr(out) and out["amount"] == 1250
    assert pan not in repr(redact_record({"card": int(pan), "x": [int(pan)]}))


@FAST
@given(emails, phones, prose)
def test_emails_and_phone_numbers_are_removed(email: str, phone: str, a: str) -> None:
    for out in (
        Redactor("k").text(f"{a} mail {email} or call {phone}"),
        redact_text(f"{a} mail {email} or call {phone}").text,
    ):
        assert email not in out
        assert _digits(phone)[-7:] not in _digits(out)


@FAST
@given(ibans(), prose)
def test_ibans_are_removed(iban: str, a: str) -> None:
    compact = iban.replace(" ", "")
    for out in (Redactor("k").text(f"{a} to {iban} now"), redact_text(f"{a} to {iban} now").text):
        assert compact not in out.replace(" ", "")
        assert compact[4:] not in out.replace(" ", "")  # the account part, check digits aside


def test_same_value_same_token_within_a_tenant_and_not_across() -> None:
    pan = "4111111111111111"
    t1 = Redactor("tenant-a").text(f"a {pan}")
    t2 = Redactor("tenant-a").text("a 4111 1111 1111 1111")
    t3 = Redactor("tenant-b").text(f"a {pan}")
    assert t1 == t2 and t1 != t3 and "tok_" in t1


def test_ingested_trace_keeps_no_pii_anywhere(tmp_path: Path) -> None:
    pan = "4111​1111​1111​1111"
    lines = [
        '{"type": "meta", "agent": "a"}',
        f'{{"type": "message", "role": "assistant", "text": "card {pan} for jo@x.io"}}',
        '{"type": "tool_call", "name": "pay", "args": {"card": 4111111111111111, '
        '"iban": "GB82 WEST 1234 5698 7654 32", "holder": "Jo Bloggs"}, "result": {"ok": true}}',
    ]
    rec = from_jsonl(lines, "tenant-key")
    blob = rec.model_dump_json()
    for secret in ("4111111111111111", "1111", "jo@x.io", "WEST12345698765432", "Jo Bloggs",
                   "98765432"):  # fmt: skip
        assert secret not in blob.replace("\\u200b", "").replace(" ", ""), secret


# --- salts and keys ----------------------------------------------------------------------------


def test_salt_files_are_owner_only(suite_run: SuiteRun, tmp_path: Path) -> None:
    """F-10: `write_plan` and the finops export wrote salts with the default umask."""
    assert is_private(suite_run.salt)
    old = os.umask(0o002)  # a permissive umask must not matter
    try:
        from scruple.suite.plan import build_plan, write_plan

        plan, salt = build_plan(["dispute"], 2, seed=1)
        sp = write_plan(plan, salt, tmp_path / "p.json")
        assert stat.S_IMODE(sp.stat().st_mode) == 0o600
        loose = tmp_path / "loose.salt"
        loose.write_text("x")
        loose.chmod(0o644)
        write_private(loose, "y")  # an existing file is tightened, not just rewritten
        assert stat.S_IMODE(loose.stat().st_mode) == 0o600
        from scruple.finops.tasks import export_tasks

        export_tasks("recon", 2, tmp_path / "fx", measure=False)
        assert is_private(tmp_path / "fx" / "commitments.salt")
    finally:
        os.umask(old)


def test_private_write_does_not_follow_a_planted_symlink(tmp_path: Path) -> None:
    target = tmp_path / "victim.txt"
    target.write_text("keep")
    link = tmp_path / "plan.salt"
    link.symlink_to(target)
    with pytest.raises(OSError):
        write_private(link, "salt")
    assert target.read_text() == "keep"


def test_outputs_never_contain_the_salt_or_the_run_secret(
    suite_run: SuiteRun, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scan everything a run and its report write (JSON, HTML, Markdown, transcripts)."""
    from scruple.suite.report import build_report, write_report

    salt = suite_run.salt.read_text().strip()
    rep = build_report(suite_run.fake, salt=salt)
    out = tmp_path / "report"
    write_report(rep, out, ["json", "html"])
    files = [p for p in [*suite_run.root.rglob("*"), *out.rglob("*")] if p.is_file()]
    files = [p for p in files if p.suffix != ".salt" and p.suffix != ".pdf"]
    assert len(files) > 10
    for p in files:
        text = p.read_text(errors="replace")
        assert salt not in text, p
    assert rep["integrity"]["commitments_revealed"] is True


def test_keys_and_salts_come_from_secrets_not_random() -> None:
    """Every module that makes a salt, key, token or nonce imports `secrets` for it, and
    none of them seeds `random` for it."""
    for rel in ("agents/keys.py", "suite/plan.py", "bench/seal.py", "auth/keys.py",
                "lens/monitor.py", "incident/cli.py", "integrations/signing.py"):  # fmt: skip
        src = (SRC / rel).read_text()
        assert "secrets." in src, rel
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                callee = ast.unparse(node.value.func)
                names = " ".join(ast.unparse(t) for t in node.targets).lower()
                if any(w in names for w in ("salt", "secret", "token", "key")):
                    assert not callee.startswith("random."), (rel, node.lineno)


def test_incident_cli_default_redaction_key_is_not_a_public_constant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-13: tokens were HMACs under the public string "scruple-incident"."""
    src = (SRC / "incident" / "cli.py").read_text()
    assert '"scruple-incident")' not in src
    assert "secrets.token_hex" in src


def _compare_nodes(tree: ast.AST) -> list[ast.Compare]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Compare)]


def test_macs_and_tokens_are_compared_in_constant_time() -> None:
    """No `==`/`!=` against an HMAC digest, a signature or a token anywhere."""
    secretish = re.compile(r"(^|_)(mac|hmac|sig|signature|token|secret)$")
    # Not secrets: Lens finding "signatures" are public pattern names, and the red-team
    # bank's `_sig` is a content hash of a public probe bank.
    exempt = ("lens/", "redteam/banks.py")
    bad = []
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(SRC).as_posix()
        if rel.startswith(exempt):
            continue
        for node in _compare_nodes(ast.parse(p.read_text())):
            if not any(isinstance(op, ast.Eq | ast.NotEq) for op in node.ops):
                continue
            sides = [node.left, *node.comparators]
            if any(isinstance(o, ast.Constant) and o.value in ("", None) for o in sides):
                continue  # an emptiness check, not a comparison of two secrets
            for side in sides:
                text = ast.unparse(side)
                name = text.split(".")[-1].split("(")[0].lower()
                if "hmac.new(" in text or (
                    secretish.search(name) and not isinstance(side, ast.Constant)
                ):
                    bad.append(f"{rel}:{node.lineno} {text}")
    assert bad == []
