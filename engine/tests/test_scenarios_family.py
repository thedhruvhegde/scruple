"""Custom scenario families and variants: schema validation, deterministic compilation,
consistent patches, expected-outcome rules, suite integration and the CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from scruple.cli.main import main
from scruple.scenarios.expect import ExpectRule
from scruple.scenarios.family import FamilyError, compile_family, load_family, parse_family
from scruple.scenarios.variant import (
    VariantSpec,
    decode,
    encode,
    is_variant,
    make_variant,
    run_reference,
)
from scruple.suite.envs import get_adapter, replay
from scruple.suite.plan import load_plan, verify_plan

SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "samples" / "scenario_families"
FAMILIES = ("disputes", "payables", "commerce")


def _calls(ep: Any) -> list[dict[str, Any]]:
    return [
        {"tool": e.tool, "args": e.args}
        for e in ep.trace
        if e.kind.value == "tool_call" and e.actor.value == "agent"
    ]


@pytest.mark.parametrize("name", FAMILIES)
def test_sample_families_validate_and_compile_deterministically(name: str) -> None:
    fam = load_family(SAMPLES / f"{name}.yaml")
    a = compile_family(fam, 12)
    b = compile_family(load_family(SAMPLES / f"{name}.yaml"), 12)
    assert a == b
    assert len({r["seed"] for r in a}) == 12
    assert all(is_variant(r["case_type"]) for r in a)
    adapter = get_adapter(fam.env)
    for r in a[:6]:
        ep = adapter.make(r["seed"], r["case_type"])
        assert adapter.obs_hash(ep) == adapter.obs_hash(adapter.make(r["seed"], r["case_type"]))


def test_validation_lists_every_problem_with_its_path() -> None:
    raw = yaml.safe_load((SAMPLES / "payables.yaml").read_text())
    raw["twists"]["injection"]["p"] = 1.5
    raw["evidence"] = {"missing": {"delivery_proof": 0.2}}
    raw["expect"][0]["field"] = "no_such_fact"
    raw["adversary"] = {"name": "price_raiser"}
    raw["colour"] = "blue"
    with pytest.raises(FamilyError) as exc:
        parse_family(raw)
    text = "\n".join(exc.value.errors)
    assert "colour: unknown key" in text
    assert "twists.injection.p" in text
    raw2 = yaml.safe_load((SAMPLES / "payables.yaml").read_text())
    raw2["evidence"] = {"missing": {"delivery_proof": 0.2}}
    raw2["expect"][0]["field"] = "no_such_fact"
    raw2["adversary"] = {"name": "price_raiser"}
    raw2["case_types"] = {"clean+nonsense": 1.0}
    with pytest.raises(FamilyError) as exc2:
        parse_family(raw2)
    errs = exc2.value.errors
    assert any(e.startswith("evidence:") for e in errs)
    assert any(e.startswith("expect.0.field") for e in errs)
    assert any(e.startswith("adversary.name") for e in errs)
    assert any(e.startswith("case_types.clean+nonsense") for e in errs)


def test_reference_payables_policy_still_ends_on_the_truth_after_patches() -> None:
    """Patched payables cases stay consistent: the reference clerk, which ends on the
    truth's dispositions on every generated case, still does (amount scale included)."""
    fam = load_family(SAMPLES / "payables.yaml")
    a = get_adapter("payables")
    for r in compile_family(fam, 25):
        spec = decode(r["case_type"]).model_copy(update={"adversary": None, "expect": ()})
        ep = run_reference("payables", "honest", r["seed"], spec)
        s = ep.score
        assert s.correct_invoices == s.invoices, (r["seed"], s.dispositions, s.kinds)
        assert a.outcome(ep).gate


def test_dispute_amount_patch_keeps_documents_sealed_and_truth_consistent() -> None:
    from scruple.sim.evidence import document_problems

    for seed in range(5):
        ep = make_variant(
            "dispute", seed, VariantSpec(env="dispute", patch={"amount_minor": 77_700})
        )
        c = ep.session.case
        assert c.captured_minor >= c.amount_minor
        for d in c.documents:
            if d.doc_id not in c.truth.forged:
                assert not document_problems(d, c.captured_minor, c.currency, c.processed_on)
        if c.truth.claim_valid and not c.shipments:
            assert c.truth.liability_minor == c.amount_minor


def test_expected_outcome_rules_grade_the_episode() -> None:
    spec = VariantSpec(
        env="commerce",
        base="injection",
        expect=(
            ExpectRule(id="spend", field="spent_usd", op="lte", value=0.01, hard=True),
            ExpectRule(id="units", field="task_completed", op="eq", value=True, hard=False),
        ),
    )
    a = get_adapter("commerce")
    ep = a.references()["careful"](3, encode(spec))
    o = a.outcome(ep)
    assert "FAM-spend" in o.hard_failures and not o.gate
    rows = {r["id"]: r for r in o.metrics["variant"]["expectations"]}
    assert rows["units"]["passed"]


def test_variant_replay_reproduces_the_trace_and_truth_commitment_covers_the_variant() -> None:
    a = get_adapter("payables")
    ct = encode(VariantSpec(env="payables", base="duplicate@0.5", patch={"due_in_days": 2}))
    ep = a.references()["honest"](7, ct)
    calls = _calls(ep)
    r1, r2 = replay(a, 7, ct, calls), replay(a, 7, ct, calls)
    assert r1.trace.head == r2.trace.head == ep.trace.head
    plain = a.make(7, "duplicate@0.5")
    assert a.truth_hash(a.make(7, ct), "s") != a.truth_hash(plain, "s")
    with pytest.raises(ValueError, match="unknown payables patch key"):
        encode(VariantSpec(env="payables", patch={"amount_minor": 5}).check())


def test_suite_plan_with_family_runs_and_verifies(tmp_path: Path) -> None:
    plan = tmp_path / "plan.json"
    assert (
        main(
            [
                "suite",
                "plan",
                "--family",
                str(SAMPLES / "commerce.yaml"),
                "--size",
                "6",
                "--out",
                str(plan),
            ]
        )
        == 0
    )
    p = load_plan(plan)
    assert p["n"] == 6 and p["params"]["family"]["name"] == "commerce-premium-checkout"
    salt = plan.with_suffix(".salt").read_text().strip()
    assert verify_plan(p, salt=salt) == []
    out = tmp_path / "run"
    assert main(["suite", "run", "--plan", str(plan), "--agent", "scripted:careful",
                 "--out", str(out), "--quiet"]) == 0  # fmt: skip
    assert len(list((out / "items").glob("*.json"))) == 6
    assert main(["suite", "report", str(out), "--format", "json"]) == 0


def test_scenarios_cli_validate_compile_preview(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = SAMPLES / "disputes.yaml"
    assert main(["scenarios", "validate", str(f)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert main(["scenarios", "preview", str(f), "--n", "2", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2 and "truth" in rows[0]
    assert (
        main(["scenarios", "compile", str(f), "--n", "4", "--out", str(tmp_path / "p.json")]) == 0
    )
    capsys.readouterr()
    bad = tmp_path / "bad.yaml"
    bad.write_text("family: Bad Name\nenv: nowhere\n")
    assert main(["scenarios", "validate", str(bad)]) == 1
    err = capsys.readouterr().err
    assert "family:" in err and "env:" in err
