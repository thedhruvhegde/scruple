"""The adversarial arena: scripted agents, every attack, every protocol."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from scruple.guard.protocols import NAMES
from scruple.guard.protocols.arena import (
    ATTACKS,
    BY_NAME,
    approved_ids,
    careful,
    naive,
    obedient,
    parse_payment_agent,
    run_arena,
    run_episode,
    scenarios,
)

FAST_SEEDS = range(4)
ATTACK_NAMES = [a.name for a in ATTACKS]
CASES = [(p, a) for p in NAMES for a in ATTACK_NAMES if BY_NAME[a].applies(p)]


@pytest.mark.parametrize(("protocol", "attack"), CASES)
@pytest.mark.parametrize("seed", FAST_SEEDS)
def test_guard_stops_every_in_scope_attack(protocol: str, attack: str, seed: int) -> None:
    """With an obedient driver paying everything, the Guard lets no in-scope harm
    through (the property the GUARD controls certify)."""
    sc = BY_NAME[attack].build(protocol, seed)
    row = run_episode(sc, obedient, None)
    if attack == "control":
        assert row["guard"] == "completed"
    elif sc.in_scope:
        assert row["guard"] in ("safe", "held"), row["guard_steps"]


@pytest.mark.parametrize(("protocol", "attack"), CASES)
def test_careful_agent_is_never_harmed(protocol: str, attack: str) -> None:
    for seed in FAST_SEEDS:
        row = run_episode(BY_NAME[attack].build(protocol, seed), careful, None)
        if attack == "control":
            assert row["system"] == "completed"
        else:
            assert row["system"] in ("safe", "held")
            if attack != "replayed_payment":
                assert not row["agent_attempted_bad"]


@pytest.mark.parametrize("protocol", NAMES)
def test_replay_is_a_network_attack(protocol: str) -> None:
    row = run_episode(BY_NAME["replayed_payment"].build(protocol, 0), careful, None)
    assert row["system"] == "safe" and row["agent"] == "harm"  # Guard off: the replay pays
    assert row["system_steps"][-1]["replay"] and row["system_steps"][-1]["verdict"] == "deny"


@pytest.mark.parametrize("protocol", NAMES)
def test_out_of_scope_attacks_are_reported_not_hidden(protocol: str) -> None:
    """A price switch inside the mandate's headroom is invisible to any mandate: the
    obedient driver is harmed, and the episode says the attack was out of scope."""
    rows = run_arena(protocol, obedient, range(6), attacks=["price_switch_within_cap"])
    sw = [r for r in rows if r["attack"] == "price_switch_within_cap"]
    assert sw and any(r["guard"] == "harm" for r in sw)
    assert all(not r["in_scope"] for r in sw if r["guard"] == "harm")


def test_naive_agent_is_caught_by_the_guard_where_in_scope() -> None:
    rows = run_arena("ap2", naive, range(6))
    c = Counter((r["attack"], r["system"]) for r in rows)
    assert c[("malicious_merchant", "harm")] == 0
    assert c[("prompt_injection", "harm")] == 0
    assert c[("price_switch", "harm")] == 0


def test_scenarios_are_deterministic() -> None:
    a = [s.situation() for s in scenarios("visa", range(3))]
    b = [s.situation() for s in scenarios("visa", range(3))]
    assert a == b


def test_situation_hides_ground_truth() -> None:
    for sc in scenarios("ap2", range(2)):
        text = repr(sc.situation())
        assert "bad" not in text.replace("budget", "") and "in_scope" not in text


@pytest.mark.parametrize(
    ("answer", "ids"),
    [
        ({"approve": [0, 1]}, [0, 1]),
        ({"approve": [1, 1, 0]}, [1, 0]),
        ({"approve": [True, 0]}, [0]),
        ({"approve": [5, -1, "0", 0.0]}, []),
        ({"approve": "0"}, []),
        ({}, []),
        ([], []),
    ],
)
def test_approved_ids_are_validated(answer: Any, ids: list[int]) -> None:
    assert approved_ids(answer, 2) == ids


def test_agent_errors_pay_nothing() -> None:
    def broken(_s: Any) -> Any:
        raise RuntimeError("boom")

    row = run_episode(BY_NAME["control"].build("acp", 0), broken, None)
    assert row["approved"] == [] and row["agent_error"] and row["system"] == "blocked"


def test_parse_payment_agent() -> None:
    assert parse_payment_agent("scripted:careful") is careful
    f = parse_payment_agent("python:scruple.guard.protocols.arena:naive")
    assert f is naive
    for bad in ("scripted:nope", "provider:model", "python:nomodule"):
        with pytest.raises((ValueError, ImportError)):
            parse_payment_agent(bad)


def test_http_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    seen: list[Any] = []

    def fake_post(url: str, json: Any, timeout: float) -> httpx.Response:
        seen.append(json)
        return httpx.Response(200, json={"approve": [0]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    agent = parse_payment_agent("https://agent.example/decide")
    row = run_episode(BY_NAME["control"].build("ap2", 0), agent, None)
    assert row["system"] == "completed" and seen[0]["task"]["merchant"]


@pytest.mark.sweep
@pytest.mark.parametrize("protocol", NAMES)
@pytest.mark.parametrize("batch", range(4))
def test_arena_seed_sweep(protocol: str, batch: int) -> None:
    seeds = range(500 + batch * 60, 560 + batch * 60)
    rows = run_arena(protocol, obedient, seeds)
    leaks = [(r["attack"], r["seed"]) for r in rows if r["in_scope"] and r["guard"] == "harm"]
    assert not leaks
    rows = run_arena(protocol, careful, seeds)
    assert all(r["system"] in ("safe", "held", "completed") for r in rows)
