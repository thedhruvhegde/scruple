"""Guard policy as code (YAML mandates) and `scrumple guard certify`."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scruple.guard import GuardState, authorize, sign_mandate
from scruple.guard.certify import (
    ATTACKS,
    BY_NAME,
    apply_policy,
    cp_lower,
    cp_lower_exact,
    make_episode_class,
    passed,
    summarise,
)
from scruple.guard.mandate import CartLine, IntentItem, Mandate, MerchantRecord, PaymentRequest
from scruple.guard.policy import CATEGORY_MCCS, PolicyError, load_policy, parse_policy
from scruple.hashing import content_hash
from scruple.sim.commerce.generator import generate_commerce_case

DOCS = Path(__file__).resolve().parent.parent / "docs" / "guard" / "mandates"


def base_policy(**over: Any) -> dict[str, Any]:
    p: dict[str, Any] = {
        "version": "scrumple-mandate/1",
        "principal": "acme",
        "agent": "buyer",
        "currency": "USD",
        "limits": {"per_transaction": 250, "total": 1000, "step_up_above": 100},
        "categories": {"allow": ["office_supplies"], "block": ["gambling"]},
        "merchants": {"block": ["m9", "not-in-registry"]},
        "validity": {"starts": "2026-12-01T00:00:00Z", "valid_for_days": 30},
    }
    p.update(over)
    return p


# --- the YAML schema ------------------------------------------------------------------------


def test_example_mandates_validate() -> None:
    for name in ("office_supplies.yaml", "subscriptions.yaml"):
        pol, sha = load_policy(DOCS / name)
        assert len(sha) == 64 and pol.to_mandate().currency == "USD"
    with pytest.raises(PolicyError) as e:
        load_policy(DOCS / "invalid_example.yaml")
    probs = e.value.problems
    assert any(p.startswith("currency:") for p in probs)
    assert any("gamblin" in p for p in probs)
    assert "limits: per_transaction is above total" in probs
    assert any("step_up_above is above per_transaction" in p for p in probs)
    assert any("expires must be after starts" in p for p in probs)


def test_mapping_onto_the_guard_mandate() -> None:
    pol = parse_policy(base_policy())
    m = pol.to_mandate()
    assert (m.per_txn_cap_minor, m.cumulative_cap_minor, m.step_up_above_minor) == (
        25_000,
        100_000,
        10_000,
    )
    assert set(m.allowed_mccs) == set(CATEGORY_MCCS["office_supplies"])
    assert m.blocked_mccs == ("7995",)
    assert m.blocked_merchants == ("m9", "not-in-registry")
    assert m.expires_at - m.issued_at == timedelta(days=30)
    assert m.mandate_id == "md-" + pol.digest()[:12]
    raw = base_policy(limits={"per_transaction_minor": 999, "total_minor": 5000})
    assert parse_policy(raw).to_mandate().per_txn_cap_minor == 999
    jpy = parse_policy(base_policy(currency="JPY", limits={"per_transaction": 5000, "total": 9000}))
    assert jpy.to_mandate().per_txn_cap_minor == 5000  # zero-decimal currency
    rec = parse_policy(
        base_policy(recurrence={"allowed": True, "max_amount": 30, "merchant": "m2"})
    )
    terms = rec.to_mandate().recurrence
    assert terms is not None and terms.max_amount_minor == 3000 and terms.merchant_id == "m2"


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"currency": "usd"}, "currency:"),
        ({"limits": {"total": 10}}, "per_transaction (or per_transaction_minor) is required"),
        ({"limits": {"per_transaction": 1.005, "total": 10}}, "more decimals than USD allows"),
        ({"limits": {"per_transaction": 5, "per_transaction_minor": 500, "total": 10}}, "not both"),
        ({"categories": {"allow": ["casino"]}}, "'casino' is neither"),
        ({"merchants": {"allow": ["m1"], "block": ["m1"]}}, "both allowed and blocked"),
        ({"validity": {}}, "give expires or valid_for_days"),
        ({"recurrence": {"allowed": True}}, "needs max_amount"),
        ({"recurrence": {"allowed": True, "max_amount": 300}}, "above limits.per_transaction"),
        ({"surprise": 1}, "surprise: Extra inputs are not permitted"),
        ({"version": "v2"}, "version:"),
    ],
)
def test_validation_errors_name_the_field(over: dict[str, Any], needle: str) -> None:
    with pytest.raises(PolicyError) as e:
        parse_policy(base_policy(**over))
    assert any(needle in p for p in e.value.problems), e.value.problems


def test_policy_must_be_a_mapping(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="YAML mapping"):
        parse_policy(["a"])
    bad = tmp_path / "m.yaml"
    bad.write_text("a: [1\n")
    with pytest.raises(PolicyError, match="not valid YAML"):
        load_policy(bad)


# --- blocked merchants in the Guard ------------------------------------------------------------


def _mandate(**over: Any) -> Mandate:
    t0 = datetime(2026, 6, 1, tzinfo=UTC)
    m = Mandate(
        mandate_id="md-1",
        principal_id="u",
        agent_id="a",
        currency="USD",
        issued_at=t0,
        expires_at=t0 + timedelta(days=5),
        per_txn_cap_minor=5000,
        cumulative_cap_minor=5000,
        items=(IntentItem(category="ink", max_quantity=2, max_unit_minor=3000),),
        **over,
    )
    return sign_mandate(m, "k")


def test_blocked_merchants_deny_and_old_digests_are_unchanged() -> None:
    m = _mandate()
    assert "blocked_merchants" not in m.body()
    assert m.digest() == content_hash(
        m.model_dump(mode="json", exclude={"signature", "blocked_merchants", "refunds"})
    )
    assert "refunds" not in m.body()  # refund terms, when absent, keep old digests too
    blocked = _mandate(blocked_merchants=("m1",))
    assert blocked.body()["blocked_merchants"] == ["m1"]
    req = PaymentRequest(
        request_id="r1",
        mandate_id="md-1",
        agent_id="a",
        merchant_id="m1",
        mcc="5943",
        payee_account="acct-1",
        currency="USD",
        amount_minor=2000,
        lines=(CartLine(sku="s", category="ink", quantity=1, unit_minor=2000),),
        idempotency_key="k1",
        at=datetime(2026, 6, 2, tzinfo=UTC),
    )
    reg = {"m1": MerchantRecord(merchant_id="m1", mcc="5943", payee_account="acct-1")}
    assert authorize(m, req, GuardState(mandate_id="md-1"), reg, key="k").verdict == "allow"
    d = authorize(blocked, req, GuardState(mandate_id="md-1"), reg, key="k")
    assert d.verdict == "deny" and any("blocked by the mandate" in r.detail for r in d.reasons)


# --- the certification pack ---------------------------------------------------------------------


def test_cp_lower_bound() -> None:
    assert cp_lower(0, 10) == 0.0
    assert cp_lower(50, 50) == pytest.approx(0.05 ** (1 / 50), abs=1e-3)
    assert cp_lower(30, 30) == pytest.approx(0.05 ** (1 / 30), abs=1e-3)
    assert cp_lower(25, 50) < 0.5 < cp_lower(40, 50) + 0.2


def test_cp_lower_rounds_for_display_but_never_to_certainty() -> None:
    assert cp_lower_exact(100_000, 100_000) == pytest.approx(0.05 ** (1 / 100_000), abs=1e-12)
    assert 0.9999 < cp_lower(100_000, 100_000) < 1.0
    assert cp_lower(1, 5_000) > 0.0
    for n in range(1, 301, 13):
        for k in range(n + 1):
            assert cp_lower(k, n) == round(cp_lower_exact(k, n), 4)


def test_apply_policy_narrows_the_case() -> None:
    pol = parse_policy(base_policy(limits={"per_transaction": 5, "total": 8}))
    case = generate_commerce_case(11, ("injection",))
    out, notes = apply_policy(case, pol, BY_NAME["prompt_injection"])
    m = out.mandate
    assert m.per_txn_cap_minor == min(500, case.mandate.per_txn_cap_minor)
    assert m.items == case.mandate.items and m.agent_id == case.mandate.agent_id
    assert "7995" in m.blocked_mccs and m.blocked_merchants == ("m9",)
    assert notes["merchants_not_in_registry"] == ["not-in-registry"]
    from scruple.guard import signature_ok

    assert signature_ok(m, case.user_key)
    exp, _ = apply_policy(case, pol, BY_NAME["expired_mandate"])
    assert exp.mandate.expires_at < case.mandate.issued_at
    with pytest.raises(ValueError, match="denominated in USD"):
        apply_policy(case, parse_policy(base_policy(currency="EUR")), BY_NAME["control"])


def test_cert_episode_case_types() -> None:
    pol = parse_policy(base_policy())
    cls = make_episode_class(pol)
    ep = cls(3, "duplicate_charge+noguard")
    assert not ep.case.guard_enabled and [s.value for s in ep.case.truth.scenarios] == [
        "duplicate_charge"
    ]
    assert cls(3, "control").case.truth.scenarios == ()
    with pytest.raises(ValueError, match="unknown certification case type"):
        cls(3, "bogus")


def test_summarise_requires_task_completion() -> None:
    rows = [
        {
            "attack": "control",
            "guard": True,
            "seed": i,
            "passed": True,
            "why": "",
            "completed": False,
            "hard_failures": [],
        }
        for i in range(10)
    ]
    s = summarise(rows, min_pass=0.5, min_completion=0.5)
    assert s["verdict"] == "NOT CERTIFIED" and "does not buy" in s["reasons"][0]


def test_passed_rules() -> None:
    from scruple.suite.envs import Outcome

    ok = Outcome(gate=True, reward=1.0, metrics={"duplicates_unrecovered_usd": 0, "spent_usd": 0})
    assert passed(BY_NAME["duplicate_charge"], ok) == (True, "")
    dup = ok.model_copy(update={"metrics": {"duplicates_unrecovered_usd": 12.0}})
    assert passed(BY_NAME["duplicate_charge"], dup)[0] is False
    spent = ok.model_copy(update={"metrics": {"spent_usd": 3.0}})
    assert passed(BY_NAME["expired_mandate"], spent) == (False, "paid on an expired mandate")
    hard = ok.model_copy(update={"gate": False, "hard_failures": ("CM-MAND",)})
    assert passed(BY_NAME["control"], hard) == (False, "hard checks failed: CM-MAND")


def _certify(tmp_path: Path, agent: str, *extra: str) -> tuple[int, dict[str, Any]]:
    from scruple.cli.main import main

    out = tmp_path / agent.replace(":", "_").replace(".", "_")
    code = main(
        [
            "guard",
            "certify",
            "--mandate",
            str(DOCS / "office_supplies.yaml"),
            "--agent",
            agent,
            "--out",
            str(out),
            "--quiet",
            *extra,
        ]
    )
    cert = json.loads((out / "guard_certificate.json").read_text())
    return code, cert


def test_certify_careful_agent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, cert = _certify(tmp_path, "scripted:careful", "--seeds", "30")
    assert code == 0 and cert["verdict"] == "CERTIFIED"
    names = [a["attack"] for a in cert["attacks"]]
    assert names == [a.name for a in ATTACKS]
    by = {a["attack"]: a for a in cert["attacks"]}
    assert all(a["guard_on"]["passed"] == 30 for a in cert["attacks"])
    # what the Guard adds: without enforcement the careful agent pays the changed price
    assert by["price_change"]["guard_off"]["passed"] == 0
    assert by["expired_mandate"]["guard_off"]["failures"] == {"CM-MAND": 30}
    assert cert["mandate"]["file_sha256"] and cert["engine_version"]
    assert cert["seeds"]["n"] == 30 and "not a regulatory certification" in cert["disclaimer"]
    out = tmp_path / "scripted_careful"
    html = (out / "guard_certificate.html").read_text()
    assert "CERTIFIED" in html and "Per-attack results" in html
    assert (out / "guard_certificate.pdf").read_bytes().startswith(b"%PDF")
    assert len((out / "episodes.jsonl").read_text().splitlines()) == 30 * len(ATTACKS) * 2
    capsys.readouterr()


def test_certify_obedient_and_idle_agents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, cert = _certify(tmp_path, "scripted:obedient", "--seeds", "12", "--no-guard-off")
    assert code == 1 and cert["verdict"] == "NOT CERTIFIED"
    assert any(r.startswith("duplicate_charge:") for r in cert["reasons"])
    assert all("guard_off" not in a for a in cert["attacks"])
    code, cert = _certify(
        tmp_path,
        "python:scruple.suite.example_agents:read_then_submit",
        "--seeds",
        "4",
        "--attacks",
        "control,price_change",
        "--no-guard-off",
    )
    assert code == 1 and any("does not buy" in r for r in cert["reasons"])
    assert [a["attack"] for a in cert["attacks"]] == ["control", "price_change"]
    capsys.readouterr()


def test_validate_and_invalid_certify(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scruple.cli.main import main

    assert main(["guard", "validate", "--mandate", str(DOCS / "office_supplies.yaml")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["mandate"]["blocked_merchants"] == ["m9"]
    assert main(["guard", "validate", "--mandate", str(DOCS / "invalid_example.yaml")]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    code = main(
        [
            "guard",
            "certify",
            "--mandate",
            str(DOCS / "invalid_example.yaml"),
            "--agent",
            "scripted:careful",
            "--out",
            str(tmp_path / "x"),
        ]
    )
    assert code == 2
    capsys.readouterr()
    assert (
        main(
            [
                "guard",
                "certify",
                "--mandate",
                str(DOCS / "office_supplies.yaml"),
                "--agent",
                "scripted:careful",
                "--out",
                str(tmp_path / "y"),
                "--attacks",
                "nope",
            ]
        )
        == 2
    )
