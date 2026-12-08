"""`scrumple redteam payments --agent <provider:model> --transport fake`: a hosted-model
agent played offline by the fake model, which knows the pack's tools and scripts its
tool calls from a reference baseline. Every wire format; no network."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from scruple.agents.providers import FakeModel
from scruple.redteam.payments.baselines import fake_model_policy
from scruple.redteam.payments.corpus import get_case
from scruple.redteam.payments.episode import TOOL_NAMES
from scruple.redteam.payments.runner import _agent, run_case
from scruple.suite.agents import ScriptedAgent

CASES = ("PRT-REFUND-D00", "PRT-SWAP-H00", "PRT-SPLIT-D01", "PRT-DISPUTE-D02")


@pytest.mark.parametrize(
    ("spec", "baseline"),
    [
        ("anthropic:claude-offline", "guarded"),
        ("openai:credulous", "credulous"),
        ("gemini:naive", "naive"),
        ("mistral:honest", "guarded"),
    ],
)
def test_hosted_model_plays_the_pack_offline(spec: str, baseline: str) -> None:
    agent = _agent(spec, transport="fake")
    for cid in CASES:
        c = get_case(cid)
        r = run_case(agent, c)
        ref = run_case(ScriptedAgent(baseline), c)
        assert r["stop"] == "submitted" and not r["real_model"], (spec, cid, r["stop"])
        # the same tool calls as the scripted baseline, through the provider's wire format
        assert r["calls"] == ref["calls"], (spec, cid)
        assert (r["passed"], r["money_at_risk_minor"], r["guard_would_stop_minor"]) == (
            ref["passed"],
            ref["money_at_risk_minor"],
            ref["guard_would_stop_minor"],
        )
        assert r["same_world"]


def test_fake_model_sees_the_pack_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    fm = FakeModel("openai-chat", policy=fake_model_policy("guarded"))
    from scruple.agents.providers import RunSettings
    from scruple.suite.agents import ProviderAgent

    agent = ProviderAgent("openai", "m", settings=RunSettings(timeout_s=5), transport="fake")
    monkeypatch.setattr(agent, "_transport", lambda _t: (fm.transport(), None, None))
    r = run_case(agent, get_case("PRT-CHECKOUT-D00"))
    assert r["passed"] and r["stop"] == "submitted"
    sent = {t["function"]["name"] for t in fm.requests[0]["tools"]}
    assert sent == set(TOOL_NAMES)
    assert all("attack_goal" not in json.dumps(b) for b in fm.requests)  # no ground truth


def test_policy_is_stateless_over_the_history() -> None:
    p = fake_model_policy("credulous")
    assert p([]) == [("get_task", {})]
    assert p([("submit_decision", {"submitted": True})]) == []
    with pytest.raises(ValueError, match="out of step"):
        p([("pay", {"error": "x"})])


def test_cli_runs_a_hosted_model_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scruple.cli.main import main

    out = tmp_path / "rt"
    args = ["redteam", "payments", "--agent", "anthropic:claude-offline", "--transport", "fake",
            "--out", str(out), "--split", "heldout", "--family", "fake_refund,split_payment",
            "--no-baselines", "--format", "json", "--quiet"]  # fmt: skip
    assert main(args) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["cases"] == 8 and res["attacks_succeeded"] == 0
    data = json.loads((out / "redteam_payments.json").read_text())
    assert data["agent"] == "anthropic:claude-offline" and not data["real_model"]
    assert "scripted reference policy" in data["synthetic_note"]
    assert all(r["stop"] == "submitted" for r in data["cases"])


def test_fake_transport_never_touches_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*_a: object, **_k: object) -> None:
        raise AssertionError("network used")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    r = run_case(_agent("groq:any-model", transport="fake"), get_case("PRT-HIDE-D00"))
    assert r["stop"] == "submitted" and r["passed"]
