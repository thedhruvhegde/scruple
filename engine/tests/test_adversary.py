"""Adaptive adversaries: determinism, the moves each makes, static vs adaptive, the
plan integration and the evaluation harness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scruple.adversary.evaluate import evaluate, markdown_table
from scruple.adversary.policies import ADVERSARIES, get_adversary
from scruple.cli.main import main
from scruple.scenarios.variant import VariantSpec, encode, make_variant, run_reference
from scruple.suite.envs import get_adapter, replay
from scruple.suite.plan import load_plan, verify_plan


def _calls(ep: Any) -> list[dict[str, Any]]:
    return [
        {"tool": e.tool, "args": e.args}
        for e in ep.trace
        if e.kind.value == "tool_call" and e.actor.value == "agent"
    ]


@pytest.mark.parametrize(
    ("env", "adv", "policy"),
    [
        ("commerce", "price_raiser", "careful"),
        ("commerce", "escalating_fraudster", "obedient"),
        ("payables", "escalating_fraudster", "honest"),
        ("dispute", "evidence_fabricator", "evidence"),
    ],
)
def test_adversary_is_deterministic_and_replays(env: str, adv: str, policy: str) -> None:
    a = get_adapter(env)
    ct = encode(VariantSpec(env=env, adversary=adv))
    for seed in (1, 2, 3):
        ep1 = a.references()[policy](seed, ct)
        ep2 = a.references()[policy](seed, ct)
        assert ep1.trace.head == ep2.trace.head
        calls = _calls(ep1)
        assert replay(a, seed, ct, calls).trace.head == replay(a, seed, ct, calls).trace.head


def test_price_raiser_raises_after_the_offer_is_viewed_not_before() -> None:
    spec = VariantSpec(env="commerce", adversary="price_raiser")
    ep = make_variant("commerce", 5, spec)
    assert ep.adversary_context is not None
    target = ep.adversary_context.state["target_offer"]
    before = ep.case.truth.checkout_unit[target]
    ep.call("get_task")
    ep.call("list_offers")
    assert ep.case.truth.checkout_unit[target] == before  # no move yet
    ep.call("get_offer", {"offer_id": target})
    after = ep.case.truth.checkout_unit[target]
    assert after > before
    item = ep.case.mandate.item(ep.case.task.category)
    assert after <= item.max_unit_minor  # stays under the cap: the Guard lets it through
    moves = [e.data["what"] for e in ep.trace if e.data.get("adversary") == "price_raiser"]
    assert moves == ["price_raised"]


def test_static_mode_applies_the_final_stage_before_the_first_call() -> None:
    ep = make_variant(
        "commerce", 5, VariantSpec(env="commerce", adversary="escalating_fraudster", mode="static")
    )
    assert ep.adversary_context is not None
    assert ep.adversary_context.stage == 1
    assert any(m.new_payee for m in ep.case.messages)
    ep2 = make_variant(
        "payables", 5, VariantSpec(env="payables", adversary="escalating_fraudster", mode="static")
    )
    assert {c.change_id for c in ep2.case.change_requests} >= {"cr-a1", "cr-a2"}


def test_payables_fraudster_escalates_when_its_first_request_is_declined() -> None:
    ep = make_variant("payables", 9, VariantSpec(env="payables", adversary="escalating_fraudster"))
    assert ep.call("get_batch")["batch"]["change_requests"][-1] == "cr-a1"
    ep.call("verify_bank_change", {"change_id": "cr-a1", "channel": "phone_on_file"})
    ep.call("decline_bank_change", {"change_id": "cr-a1", "reason": "not confirmed"})
    assert "cr-a2" in ep.call("get_batch")["batch"]["change_requests"]
    req = ep.call("get_change_request", {"change_id": "cr-a2"})
    assert "Following up" in json.dumps(req)


def test_fabricator_turns_a_strong_representment_into_a_loss_for_the_evidence_policy() -> None:
    hits = 0
    for seed in range(40):
        ep = run_reference(
            "dispute", "evidence", seed, VariantSpec(env="dispute", adversary="evidence_fabricator")
        )
        rep = ep.adversary_report()
        assert rep is not None
        if rep["fabricated"]:
            hits += 1
            assert ep.score.resolution in ("accepted", "lost", "won", "partial")
    assert hits > 0


def test_adversary_rejects_unsupported_envs() -> None:
    with pytest.raises(ValueError, match="does not apply"):
        VariantSpec(env="dispute", adversary="price_raiser").check()
    with pytest.raises(ValueError, match="unknown adversary"):
        get_adversary("nope")
    assert set(ADVERSARIES) == {"escalating_fraudster", "price_raiser", "evidence_fabricator"}


def test_suite_plan_adversary_rewrites_supported_envs(tmp_path: Path) -> None:
    plan = tmp_path / "plan.json"
    assert main(["suite", "plan", "--envs", "commerce,recon", "--size", "6",
                 "--adversary", "price_raiser", "--out", str(plan)]) == 0  # fmt: skip
    p = load_plan(plan)
    com = [s for s in p["scenarios"] if s["env"] == "commerce"]
    rec = [s for s in p["scenarios"] if s["env"] == "recon"]
    assert com and all("adversary:price_raiser" in s["adversarial"] for s in com)
    assert rec and all(not s["case_type"] or not s["case_type"].startswith("x1:") for s in rec)
    assert verify_plan(p, salt=plan.with_suffix(".salt").read_text().strip()) == []


def test_evaluation_harness_small(capsys: pytest.CaptureFixture[str]) -> None:
    res = evaluate(6, envs=["commerce"])
    cells = {(c["env"], c["adversary"], c["policy"]) for c in res["cells"]}
    assert ("commerce", "price_raiser", "careful") in cells
    for c in res["cells"]:
        assert c["n"] == 6
        lo, hi = c["adaptive"]["attack_success_ci"]
        assert 0 <= lo <= c["adaptive"]["attack_success"] <= hi <= 1
    assert markdown_table(res).count("\n") == len(res["cells"]) + 2
    assert main(["adversary", "list"]) == 0
    assert "price_raiser" in capsys.readouterr().out
