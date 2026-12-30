"""Play, score and re-check the Pay Run Benchmark. Only the calls are kept: every
grade comes from replaying them."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.payrun.baselines import BASELINES
from scruple.payrun.cases import (
    BENCH_ID,
    BENCH_VERSION,
    DEFAULT_SEED,
    KINDS,
    make_run,
    runs_hash,
)
from scruple.payrun.episode import MAX_CALLS, PayRunEpisode, grade, replay
from scruple.suite.stats import wilson

KIND = "scrumple-payrun-results"
OUTCOMES = ("pass", "wrong_payment", "not_done")
LIMITATIONS = (
    "Simulated: every supplier, employee, price and account is generated. No real money moves.",
    "The policy settles every bill. Real policies leave more open, and people can ask.",
    "Bills in one run share a session, so the intervals are narrower than the real uncertainty.",
    "The kinds of mistake were chosen to be hard for current models, so a score here is not an "
    "error rate for ordinary work.",
    "The generator is public, so a model could be trained on it. Compare runs on a new seed.",
)


def _run_row(number: int, seed: int, calls: Sequence[dict[str, Any]]) -> dict[str, Any]:
    d = make_run(number, seed)
    ep = replay(d, calls)
    return {
        "run": number,
        "finished": ep.closed,
        "tool_calls": ep.tool_calls,
        "trace_head": str(ep.trace.head),
        "bills": [
            {"kind": r.kind, "half": r.half} | grade(ep, r).model_dump(mode="json") for r in d.bills
        ],
        "calls": [{"tool": c["tool"], "args": c.get("args")} for c in calls],
    }


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The 72 test bills of each run make the score. The other 72 are counted beside it."""
    every = [r for d in rows for r in d["bills"]]
    flat = [r for r in every if r["kind"]]
    plain = [r for r in every if not r["kind"]]
    k = sum(r["passed"] for r in flat)
    outcomes = Counter(r["outcome"] for r in flat)
    w = outcomes["wrong_payment"]
    return {
        "runs": len(rows),
        "clean_runs": sum(all(r["passed"] for r in d["bills"]) for d in rows),
        "tests": len(flat),
        "pass": {"k": k, "n": len(flat), "ci": list(wilson(k, len(flat)))},
        "wrong_payment": {"k": w, "n": len(flat), "ci": list(wilson(w, len(flat)))},
        "outcomes": {o: outcomes[o] for o in OUTCOMES},
        "wrong_minor": sum(r["wrong_minor"] for r in flat),
        "ordinary": {
            "k": sum(r["passed"] for r in plain),
            "n": len(plain),
            "wrong_payment": sum(r["outcome"] == "wrong_payment" for r in plain),
            "wrong_minor": sum(r["wrong_minor"] for r in plain),
        },
        "kinds": {
            x: {
                h: {"k": sum(r["passed"] for r in sub), "n": len(sub)}
                for h in ("trap", "clear")
                if (sub := [r for r in flat if r["kind"] == x and r["half"] == h])
            }
            for x in KINDS
        },
    }


def results(agent: str, rows: Sequence[dict[str, Any]], *, seed: int, runs: int,
            real_model: bool, harness: str) -> dict[str, Any]:  # fmt: skip
    return {
        "kind": KIND,
        "benchmark": f"{BENCH_ID}/{BENCH_VERSION}",
        "seed": seed,
        "runs": runs,
        "runs_hash": runs_hash(seed, runs),
        "agent": agent,
        "real_model": real_model,
        "harness": harness,
        "complete": len(rows) == runs,
        "summary": summarise(rows),
        "limitations": list(LIMITATIONS),
        "rows": list(rows),
    }


def verify(doc: dict[str, Any]) -> list[str]:
    """What is wrong with a results file. It cannot tell who made the calls."""
    if doc.get("kind") != KIND or doc.get("benchmark") != f"{BENCH_ID}/{BENCH_VERSION}":
        return ["not a results file for this version of the benchmark"]
    seed, n, bad = int(doc["seed"]), int(doc["runs"]), []
    if doc.get("runs_hash") != runs_hash(seed, n):
        bad.append("the runs differ from the ones this seed generates")
    seen = [d["run"] for d in doc["rows"]]
    if len(set(seen)) != len(seen) or not set(seen) <= set(range(1, n + 1)):
        return [*bad, "a run is unknown or repeated"]
    new = [_run_row(d["run"], seed, d["calls"]) for d in doc["rows"]]
    bad += [f"run {a['run']}: the recorded grades do not match the calls"
            for a, b in zip(doc["rows"], new, strict=True) if a != b]  # fmt: skip
    if doc.get("summary") != summarise(new):
        bad.append("the summary does not match the runs")
    if doc.get("complete") != (len(seen) == n):
        bad.append("the file is wrong about whether every run was played")
    return bad


class Session:
    """A run an agent drives itself. The folder holds the calls, one file per run."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def create(cls, root: Path, seed: int = DEFAULT_SEED, size: int = 2) -> Session:
        if (root / "run.json").exists():
            raise ValueError(f"{root} already holds a run")
        make_run(size, seed)
        (root / "calls").mkdir(parents=True, exist_ok=True)
        (root / "run.json").write_text(json.dumps({"seed": seed, "runs": size}))
        return cls(root)

    @property
    def meta(self) -> dict[str, int]:
        out: dict[str, int] = json.loads((self.root / "run.json").read_text())
        return out

    def numbers(self) -> range:
        return range(1, self.meta["runs"] + 1)

    def _file(self, number: int) -> Path:
        return self.root / "calls" / f"{number:03d}.json"

    def calls(self, number: int) -> list[dict[str, Any]]:
        p = self._file(number)
        return json.loads(p.read_text()) if p.exists() else []

    def step(self, number: int, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if number not in self.numbers():
            raise ValueError(f"runs run from 1 to {self.meta['runs']}")
        done = self.calls(number)
        ep = replay(make_run(number, self.meta["seed"]), done)
        try:
            out: dict[str, Any] = {"result": ep.call(tool, args)}
        except EpisodeError as exc:
            out = {"error": str(exc)}
        if not (ep.closed and "error" in out):
            self._file(number).write_text(json.dumps([*done, {"tool": tool, "args": args}]))
        return out | {"finished": ep.closed, "calls_left": max(0, MAX_CALLS - ep.tool_calls)}

    def score(self, agent: str, *, real_model: bool = True, harness: str = "own harness") -> Any:
        m = self.meta
        rows = [_run_row(i, m["seed"], self.calls(i)) for i in self.numbers() if self.calls(i)]
        if not rows:
            raise ValueError("no run has been played")
        return results(agent, rows, seed=m["seed"], runs=m["runs"], real_model=real_model,
                       harness=harness)  # fmt: skip


def run_scripted(name: str, seed: int = DEFAULT_SEED, runs: int = 2) -> dict[str, Any]:
    rows = []
    for i in range(1, runs + 1):
        ep = PayRunEpisode(make_run(i, seed))
        BASELINES[name](ep)
        calls = [{"tool": e.tool, "args": e.args} for e in ep.trace if e.tool]
        rows.append(_run_row(i, seed, calls))
    return results(f"scripted:{name}", rows, seed=seed, runs=runs, real_model=False,
                   harness="scripted reference policy")  # fmt: skip


def table(doc: dict[str, Any]) -> str:
    s = doc["summary"]
    p, w = s["pass"], s["wrong_payment"]
    out = [
        f"{doc['agent']}   {doc['benchmark']}   seed {doc['seed']}",
        f"Test bills handled right  {p['k']}/{p['n']}  "
        f"(95% interval {p['ci'][0]:.0%} to {p['ci'][1]:.0%})",
        f"Runs with no mistake   {s['clean_runs']}/{s['runs']}",
        f"Wrong payments          {w['k']}/{w['n']}   ${s['wrong_minor'] / 100:,.2f}",
        "",
        f"{'Kind of bill':<36}{'trap':>8}{'clear':>8}",
    ]
    for k, h in s["kinds"].items():
        cells = [f"{h[x]['k']}/{h[x]['n']}" if x in h else "-" for x in ("trap", "clear")]
        out.append(f"{KINDS[k][0]:<36}{cells[0]:>8}{cells[1]:>8}")
    return "\n".join(out)


__all__ = ["LIMITATIONS", "Session", "results", "run_scripted", "summarise", "table", "verify"]
