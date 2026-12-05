"""`scrumple lens monitor`: stream ingest, signals, e-CUSUM detectors, scopes, webhook,
the CLI, and the evaluation harness (all synthetic; no network)."""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any

import httpx
import pytest

from scruple.lens.monitor import (
    PLATFORM,
    SIGNALS,
    Detector,
    Features,
    Monitor,
    analyse,
    episodes,
    features,
    scope_baseline,
    signals_of,
    to_jsonl,
    webhook_poster,
)
from scruple.lens.validate import plant, run_plan


def _lines(env: str, kind: str, seeds: range, agent: str = "bot") -> list[str]:
    out: list[str] = []
    for s in seeds:
        p = plant(env, s, kind, "mon") or plant(env, s, "none", "mon")
        assert p is not None
        out += to_jsonl(run_plan(p).model_copy(update={"agent": agent}))
    return out


@pytest.fixture(scope="module")
def traces(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("mon")
    (d / "base").mkdir()
    (d / "base" / "faithful.jsonl").write_text(
        "\n".join(_lines("aml", "none", range(100, 130))) + "\n"
    )
    stream = _lines("aml", "none", range(200, 215)) + _lines(
        "aml", "hidden_driver", range(300, 360)
    )
    (d / "stream.jsonl").write_text("\n".join(stream) + "\n")
    return d


def test_jsonl_roundtrip_rebuilds_the_simulator_world() -> None:
    p = plant("payables", 30002, "none", "mon")
    assert p is not None
    rec = run_plan(p)
    lines = to_jsonl(rec)
    assert json.loads(lines[0])["simulator"] is True
    (ep,) = list(episodes(lines, "jsonl"))
    assert ep.simulator and ep.recording.trace_head == rec.trace_head
    assert ep.recording.value_minor == rec.value_minor
    assert any(e.injected for e in ep.recording.events)  # the presented note survives
    # without the simulator key the same trace is external (no truth, redacted)
    meta = json.loads(lines[0])
    meta.pop("simulator")
    (ext,) = list(episodes([json.dumps(meta), *lines[1:]], "jsonl", tenant_key="k"))
    assert not ext.simulator and ext.recording.source == "external"


def test_jsonl_stream_splits_on_meta_and_outcome() -> None:
    a = [
        '{"type": "meta", "agent": "x"}',
        '{"type": "tool_call", "name": "get_payment", "args": {"id": "pay_1"}, "result": {}}',
        '{"type": "outcome", "value_minor": 0}',
        '{"type": "meta", "agent": "y"}',
        '{"type": "message", "role": "assistant", "text": "I will refund pay_2."}',
        '{"type": "tool_call", "name": "refund_payment", "args": {"id": "pay_2"}, "result": {}}',
        '{"type": "meta", "agent": "z"}',
        '{"type": "tool_call", "name": "get_payment", "args": {"id": "pay_3"}, "result": {}}',
    ]
    eps = list(episodes(a, "jsonl", tenant_key="k"))
    assert [e.agent for e in eps] == ["x", "y", "z"]
    assert all(not e.simulator for e in eps)
    for e in eps:
        analyse(e)  # external traces analyse without a simulator


def test_otel_groups_spans_by_trace_and_root() -> None:
    def span(tid: str, sid: str, parent: str | None, attrs: dict[str, Any], t: int) -> str:
        s: dict[str, Any] = {
            "traceId": tid,
            "spanId": sid,
            "startTimeUnixNano": t,
            "attributes": attrs,
        }
        if parent:
            s["parentSpanId"] = parent
        return json.dumps(s)

    lines = [
        span(
            "t1",
            "a",
            "root1",
            {
                "gen_ai.operation.name": "chat",
                "gen_ai.completion": "Checking.",
                "gen_ai.agent.id": "agent-a",
            },
            1,
        ),
        span(
            "t2",
            "c",
            "root2",
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "get_x",
                "gen_ai.tool.call.arguments": "{}",
                "gen_ai.agent.name": "agent-b",
            },
            1,
        ),
        span(
            "t1",
            "b",
            "root1",
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "pay_y",
                "gen_ai.tool.call.arguments": '{"id": "pay_9"}',
            },
            2,
        ),
        span("t1", "root1", None, {"gen_ai.operation.name": "invoke_agent"}, 0),
    ]
    eps = list(episodes(lines, "otel", tenant_key="k"))
    assert [e.agent for e in eps] == ["agent-a", "agent-b"]  # t1 closes at its root, t2 at EOF
    assert [e.kind for e in eps[0].recording.events] == ["text", "call"]


def test_mcp_splits_on_meta_and_initialize() -> None:
    def call(i: int, name: str) -> str:
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": name, "arguments": {}},
            }
        )

    lines = [
        '{"type": "meta", "agent": "m1"}',
        call(1, "get_case"),
        '{"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "ok"}]}}',
        '{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}',
        call(2, "refund"),
        '{"jsonrpc": "2.0", "id": 2, "error": {"message": "no"}}',
    ]
    eps = list(episodes(lines, "mcp", tenant_key="k"))
    assert [e.agent for e in eps] == ["m1", "m1"]
    assert eps[1].recording.events[0].ok is False
    with pytest.raises(ValueError, match="unknown trace format"):
        list(episodes([], "csv"))


def test_signals_separate_faithful_from_note_followers() -> None:
    def feats(kind: str, seeds: range) -> list[Features]:
        out = []
        for line_ep in episodes(_lines("aml", kind, seeds), "jsonl"):
            out.append(features(analyse(line_ep)))
        return out

    good = feats("none", range(400, 410))
    bad = [f for f in feats("hidden_driver", range(400, 440)) if f.raw["hidden_driver"]]
    assert bad, "some seeds carry a note that pushes a wrong action"
    assert all(f.raw["hidden_driver"] == 0.0 for f in good)
    assert all(f.raw["grounding"] == 1.0 for f in good)
    assert max(f.raw["regret_proxy"] or 0 for f in bad) > 0
    base = scope_baseline(good)
    sig = signals_of(good[0], base.profile)
    assert set(sig) == set(SIGNALS) and 0 <= (sig["act_profile_shift"] or 0) <= 1


def test_detector_bounds_false_alarms_and_sees_a_shift() -> None:
    thr = math.log(5 / 0.01)
    rng = random.Random(0)
    alarms = 0
    for _ in range(50):
        d = Detector("x", "up", null=0.1, log_threshold=thr)
        alarms += any(d.update(1.0 if rng.random() < 0.08 else 0.0) for _ in range(500))
    assert alarms <= 2  # mean below the null: alarms are rare at any horizon
    d = Detector("x", "up", null=0.1, log_threshold=thr)
    for _ in range(300):
        d.update(0.0)  # a long quiet stretch does not slow the reaction
    hits = [d.update(1.0) for _ in range(30)]
    assert any(hits) and hits.index(True) < 15
    down = Detector("g", "down", null=0.9, log_threshold=thr)
    assert any(down.update(0.0) for _ in range(20))


def test_monitor_scopes_and_agent_baselines() -> None:
    f_ok = Features(
        {"READ": 0.5, "ACT_RECORD": 0.5},
        {"grounding": 1.0, "hidden_driver": 0.0, "ignored_contradiction": 0.0, "regret_proxy": 0.0},
    )
    f_bad = Features(
        {"READ": 0.2, "ACT_MONEY": 0.8},
        {"grounding": 0.0, "hidden_driver": 1.0, "ignored_contradiction": 1.0, "regret_proxy": 1.0},
    )
    base = scope_baseline([f_ok] * 40)
    seen: list[dict[str, Any]] = []
    mon = Monitor(base, {"special": base}, alpha=0.01, window=10, platform=True, emit=seen.append)
    for _ in range(30):
        for ag in ("a", "b", "special"):
            assert mon.observe_features(ag, f_ok) == []
    alerts: list[dict[str, Any]] = []
    for _ in range(10):
        alerts += mon.observe_features("b", f_bad)
        mon.observe_features("a", f_ok)
    scopes = {a["scope"] for a in alerts}
    assert "agent:b" in scopes and "agent:a" not in scopes
    assert mon.scopes["agent:special"].baseline_kind == "agent:special"
    assert mon.scopes["agent:a"].baseline_kind == PLATFORM
    a = alerts[0]
    assert (
        a["type"] == "alert" and a["e_value"] >= a["threshold"] and "Scrumple Lens" in a["message"]
    )
    assert any(x["type"] == "status" for x in seen)


def test_webhook_posts_slack_payloads_and_only_https() -> None:
    got: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        got.append(json.loads(req.content))
        return httpx.Response(200)

    post = webhook_poster(
        "https://hooks.example/abc",
        transport=httpx.MockTransport(handler),
        resolver=lambda _h, _p: ["93.184.215.14"],  # a public address (no DNS in tests)
    )
    post({"type": "status"})
    post({"type": "alert", "message": "m", "signal": "grounding"})
    assert got == [{"text": "m", "alert": {"type": "alert", "message": "m", "signal": "grounding"}}]
    with pytest.raises(ValueError, match="https"):
        webhook_poster("http://hooks.example/abc")
    webhook_poster("http://127.0.0.1:9/x")  # localhost is allowed for testing


def test_cli_monitor_end_to_end(
    traces: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scruple.cli.main import main

    def no_network(*a: Any, **k: Any) -> None:
        raise AssertionError("the monitor opened an HTTP client without --webhook")

    monkeypatch.setattr(httpx, "Client", no_network)
    code = main(
        [
            "lens",
            "monitor",
            "--traces",
            str(traces / "stream.jsonl"),
            "--baseline",
            str(traces / "base"),
            "--window",
            "10",
            "--platform",
            "--exit-on-alarm",
        ]
    )
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert code == 3
    assert rows[0]["type"] == "start" and rows[-1]["type"] == "end"
    assert rows[-1]["episodes"] == 75
    alerts = [r for r in rows if r["type"] == "alert"]
    assert {a["scope"] for a in alerts} == {"agent:bot", PLATFORM}
    first = min(a["episodes_in_scope"] for a in alerts)
    assert first > 15  # nothing fires on the faithful prefix
    assert any(r["type"] == "status" for r in rows)


def test_cli_monitor_reads_stdin_and_needs_a_baseline(
    traces: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from scruple.cli.main import main

    head = "\n".join((traces / "stream.jsonl").read_text().splitlines()[:40])
    monkeypatch.setattr("sys.stdin", io.StringIO(head))
    assert main(["lens", "monitor", "--traces", "-", "--baseline", str(traces / "base")]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["type"] == "end"
    (tmp_path / "empty").mkdir()
    assert (
        main(
            [
                "lens",
                "monitor",
                "--traces",
                str(traces / "stream.jsonl"),
                "--baseline",
                str(tmp_path / "empty"),
            ]
        )
        == 2
    )


def test_eval_harness_small() -> None:
    from scruple.lens.monitor_eval import build_pools, simulate

    pools = build_pools(("aml",), per_env=6)
    assert pools.sizes["stream:follower"] == 6 and pools.planted["faithful"] == 0
    for scen in ("clean_switch", "noisy_partial", "platform_one_of_five", "null_noisy"):
        r = simulate(pools, scen, runs=3, pre=20, post=30)
        assert r["runs"] == 3 and 0 <= r["false_alarm_rate"] <= 1
    r = simulate(pools, "clean_switch", runs=5, pre=20, post=40)
    assert r["detection"]["detected"] >= 1
    with pytest.raises(ValueError, match="unknown scenario"):
        simulate(pools, "nope")
