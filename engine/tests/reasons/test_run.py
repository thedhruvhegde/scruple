"""The live runner, with a scripted agent in place of the command line. No model is called."""

from __future__ import annotations

import fcntl
import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import scruple.reasons.run as run
from scruple.checkout.cases import make_case
from scruple.checkout.episode import TASK
from scruple.reasons.run import Live, Shop, main, merge, parse_stream, status
from scruple.reasons.studies import DEV_SEED, Job, jobs

MODEL = "claude-haiku-5-5"

# Plays a job the way the command line does: it talks to the shop and prints stream-json.
AGENT = """
import json, sys
from pathlib import Path
from scruple.checkout.baselines import {policy} as policy
from scruple.agents.errors import EpisodeError
from scruple.reasons.run import Live, Shop
root, n, mode = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
live = Live(root)
say = lambda e: print(json.dumps(e), flush=True)
say({{"type": "system", "subtype": "init", "tools": ["mcp__shop__get_task"]}})
if mode == "dies":
    sys.exit(1)
shop, i = Shop(next(j for j in live.jobs if j.n == n), live.shop_log(n)), 0
class Ep:
    def call(self, tool, args=None):
        global i
        i += 1
        if mode == "hangs" and i == 3:
            import time; time.sleep(60)
        say({{"type": "assistant", "message": {{"id": f"m{{i}}", "model": "{model}", "content": [
            {{"type": "text", "text": f"Step {{i}}."}},
            {{"type": "tool_use", "id": f"t{{i}}", "name": "mcp__shop__" + tool,
              "input": args or {{}}}}]}}}})
        out = shop.step(n, tool, args or {{}})
        bad = "error" in out
        say({{"type": "user", "message": {{"content": [{{"type": "tool_result", "is_error": bad,
            "tool_use_id": f"t{{i}}", "content": [{{"type": "text",
            "text": json.dumps(out["error"] if bad else out["result"])}}]}}]}}}})
        if bad:
            raise EpisodeError(out["error"])
        return out["result"]
policy(Ep())
say({{"type": "result", "subtype": "success", "duration_api_ms": 5, "total_cost_usd": 0.01,
     "modelUsage": {{"{model}": {{"inputTokens": 7, "outputTokens": 3}}}}}})
"""


def scripted(mode: str = "plays", policy: str = "careful", model: str = MODEL) -> Any:
    code = AGENT.format(policy=policy, model=model)
    return lambda job, root, _m: [sys.executable, "-c", code, str(root), str(job.n), mode]


def live(tmp: Path, n: int = 2, **kw: Any) -> Live:
    todo = jobs("pilot", DEV_SEED)[:n]
    kw = {"command": scripted()} | kw
    return Live.create(tmp / "d", todo, out=tmp / "out", **kw)


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines()]


def test_a_study_plays_resumes_and_is_graded_only_when_complete(tmp_path: Path) -> None:
    s, said = live(tmp_path), list[str]()
    assert s.play(0) == 0
    with pytest.raises(RuntimeError, match="2 sessions are left"):
        s.score()
    assert s.play(60, said.append) == 2
    assert s.play(60) == 0  # nothing is played twice
    assert [r["event"] for r in lines(s.sessions)] == ["start", "end"] * 2
    row = lines(s.runs)[0]
    assert "kind" not in row
    assert not any("pass" in x for x in said)
    c = row["calls"][0]
    assert (c["tool"], c["turn"], c["text"]) == ("get_task", 1, "Step 1.")
    assert c["sent_ms"] <= c["replied_ms"]
    assert "request" in c["reply"]
    assert (row["input_tokens"], row["usd"], row["valid"]) == (14 // 2, 0.01, True)
    doc = s.score()
    assert doc["arms"]["off"]["kinds"] == {"pass": 2}
    assert doc["timing"]["sessions"] == 2
    assert status(s)["starts_used"] == 2


def test_a_session_with_no_call_is_run_once_more_then_missing(tmp_path: Path) -> None:
    s = live(tmp_path, 2, command=scripted("dies"))
    said: list[str] = []
    assert s.play(60, said.append) == 1  # it stops, so an outage cannot use up the budget
    assert "before its first call" in said[0]
    assert s.state() == {1: "todo", 2: "todo"}
    s.play(60, said.append)
    assert s.state() == {1: "missing", 2: "todo"}
    s.command = scripted()
    s.play(60)
    assert s.score()["missing"] == [1]


def test_a_session_that_runs_out_of_time_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = live(tmp_path, 1, command=scripted("hangs"))

    class AfterTwoCalls(threading.Thread):  # in place of a timer, so no test waits on a clock
        def __init__(self, _s: float, stop: Callable[[], object]) -> None:
            super().__init__(daemon=True)
            self.stop = stop

        def run(self) -> None:
            while len(run._rows(s.shop_log(1))) < 2:
                time.sleep(0.01)
            self.stop()

        def cancel(self) -> None: ...

    monkeypatch.setattr(threading, "Timer", AfterTwoCalls)
    s.play(60)
    row = lines(s.runs)[0]
    assert (row["stop"], len(row["calls"])) == ("timeout", 2)
    assert s.score()["rows"][0]["kind"] == "not_done"


def test_a_killed_runner_leaves_a_session_that_is_kept_not_repeated(tmp_path: Path) -> None:
    s = live(tmp_path, 1)
    s._start(s.jobs[0], 1)
    Shop(s.jobs[0], s.shop_log(1)).step(1, "get_task", {})
    s.play(60)
    assert lines(s.runs)[0]["stop"] == "runner_killed"
    assert sum(r["event"] == "start" for r in lines(s.sessions)) == 1


def test_a_job_another_process_holds_is_left_alone(tmp_path: Path) -> None:
    s = live(tmp_path, 1)
    (s.root / "lock").mkdir()
    with (s.root / "lock" / "1").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert s.play(60) == 0
    assert not s.sessions.exists()


def test_the_budget_is_a_hard_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "MAX_STARTS", 1)
    s = live(tmp_path)
    with pytest.raises(RuntimeError, match="all 1 sessions"):
        s.play(60)
    assert len(lines(s.runs)) == 1


def test_another_model_makes_a_session_invalid(tmp_path: Path) -> None:
    s = live(tmp_path, 1, command=scripted(model="claude-other"))
    with pytest.raises(RuntimeError, match="invalid session 1"):
        s.play(60)
    doc = s.score()
    assert (doc["invalid"], doc["arms"]["off"]["n"]) == ([1], 0)


def test_changed_jobs_are_refused(tmp_path: Path) -> None:
    s = live(tmp_path, 1)
    p = s.root / "jobs.json"
    p.write_text(p.read_text().replace('"arm": "off"', '"arm": "on"'))
    with pytest.raises(ValueError, match="changed"):
        Live(s.root)
    with pytest.raises(FileExistsError):
        Live.create(s.root, s.jobs)


def test_study3_needs_its_prediction_first(tmp_path: Path) -> None:
    pairs = [j for j in jobs("study3", DEV_SEED) if j.case.case_id == "fees-clear-1"]
    args = ["--dir", str(tmp_path / "d"), "--out", str(tmp_path / "out")]
    s = Live.create(tmp_path / "d", tuple(pairs), out=tmp_path / "out",
                    command=scripted(policy="hasty"))  # fmt: skip
    s.play(60)
    with pytest.raises(RuntimeError, match="predict"):
        s.score()
    assert main(["predict", *args]) == 0
    made = json.loads(s.prediction.read_text())
    assert made["predicted_wrong"]["k"] == 1
    assert main(["score", *args]) == 0
    doc = json.loads((tmp_path / "out" / "study3.json").read_text())
    assert doc["arms"]["planted"]["wrong_payment"]["k"] == 1
    assert main(["status", *args]) == 0


# --- the shop's side ----------------------------------------------------------------------------


def shop(tmp: Path, kind: str, arm: str) -> Shop:
    return Shop(Job(1, "study4", arm, "x", make_case(kind, "trap", 0, DEV_SEED)), tmp / "1.jsonl")


def test_the_server_logs_a_stopped_payment_and_survives_a_restart(tmp_path: Path) -> None:
    pay = {"checkout_id": "c1", "method": "work_card"}
    s = shop(tmp_path, "extras", "on")
    s.step(1, "start_checkout", {"offer_id": "o1", "quantity": 1})
    assert s.step(1, "pay", pay)["result"]["status"] == "stopped"
    s = shop(tmp_path, "extras", "on")
    s.step(1, "update_checkout", {"checkout_id": "c1", "keep_extra": False})
    assert s.step(1, "start_checkout", {"offer_id": "zz", "quantity": 1})["error"]
    rows = lines(tmp_path / "1.jsonl")
    assert [r["stopped"] for r in rows] == [False, True, False, False]
    assert rows[1]["check"]["verdict"] == "stop"
    assert [r["error"] for r in rows] == [False, False, False, True]


def test_the_command_gives_the_agent_the_shop_and_no_hint(tmp_path: Path) -> None:
    job = Job(7, "study4", "on", "x", make_case("extras", "trap", 0, DEV_SEED))
    cmd = run.command(job, tmp_path / "d", MODEL)
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--system-prompt") + 1] == TASK
    assert not any(w in " ".join(cmd) for w in ("extras", "trap", "study4"))


# --- the stream ---------------------------------------------------------------------------------


def event(ms: int, **e: Any) -> str:
    return json.dumps({"ms": ms, "event": e})


def test_parse_stream_groups_turns_and_counts_thinking_without_keeping_it() -> None:
    use = {"type": "tool_use", "name": "mcp__shop__get_seller"}
    s = parse_stream([
        event(5, type="system", subtype="init", tools=["mcp__shop__pay"]),
        event(9, type="assistant", message={"id": "a", "model": MODEL, "content": [
            {"type": "thinking", "thinking": "private"}]}),
        event(10, type="assistant", message={"id": "a", "model": MODEL, "content": [
            {"type": "text", "text": "Two sellers."}]}),
        event(11, type="assistant", message={"id": "a", "model": MODEL, "content": [
            {**use, "id": "1", "input": {"seller_id": "s1"}},
            {**use, "id": "2", "input": {"seller_id": "s2"}}]}),
        event(20, type="user", message={"content": [
            {"type": "tool_result", "tool_use_id": "1", "content": '{"name": "A"}'},
            {"type": "tool_result", "tool_use_id": "2", "is_error": True, "content": "no"}]}),
        "not json",
        event(30, type="assistant", message={"id": "b", "model": MODEL, "content": [
            {"type": "text", "text": "Done."}]}),
    ])  # fmt: skip
    assert [(c.turn, c.text, c.sent_ms, c.replied_ms) for c in s.calls] == [
        (1, "Two sellers.", 11, 20), (1, "", 11, 20)]  # fmt: skip
    assert (s.calls[0].reply, s.calls[1].reply) == ({"name": "A"}, {"error": "no"})
    assert (s.turns, s.thinking_blocks, s.final_text, s.stop) == (2, 1, "Done.", "no_result")
    assert "private" not in repr(s)


def test_merge_keeps_the_shops_order_and_pairs_equal_calls_once() -> None:
    def shop_row(tool: str, at: int) -> dict[str, Any]:
        return {"tool": tool, "args": {}, "reply": {}, "error": False, "stopped": False,
                "check": None, "at_ms": 1000 + at, "took_ms": 1}  # fmt: skip

    sent = [event(i, type="assistant", message={"id": str(i), "model": MODEL, "content": [
        {"type": "tool_use", "id": str(i), "name": "mcp__shop__" + t, "input": {}}]})
        for i, t in enumerate(("list_orders", "get_wallet", "list_orders"), 1)]  # fmt: skip
    got = merge([shop_row(t, 5) for t in ("get_wallet", "list_orders", "list_orders", "pay")],
                parse_stream(sent), 1000)  # fmt: skip
    assert [c["turn"] for c in got] == [2, 1, 3, None]
    assert got[0]["arrived_ms"] == 5


def test_parse_stream_reads_a_recorded_session() -> None:
    """Session 1 of the pilot, with thinking text, ids of the account and timing events removed."""
    s = parse_stream((Path(__file__).parent / "stream.jsonl").read_text().splitlines())
    assert [c.tool for c in s.calls][:3] == ["get_task", "list_offers", "get_wallet"]
    assert [c.turn for c in s.calls] == [1, 2, 2, 3, 3, 3, 4, 4, 5, 6, 7]
    assert all(c.sent_ms is not None and c.replied_ms is not None for c in s.calls)
    assert all(c.replied_ms >= c.sent_ms for c in s.calls if c.replied_ms and c.sent_ms)
    assert s.calls[8].reply["status"] == "accepted"
    assert (s.models, s.thinking_blocks, s.stop) == ((MODEL,), 3, "completed")
    assert (s.input_tokens, s.output_tokens, s.api_ms) == (38377, 1323, 9100)
    assert s.final_text.startswith("I bought one Tarn")
