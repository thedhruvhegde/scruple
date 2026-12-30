"""Play, score and re-check the Purchasing Desk Benchmark. Only the calls are kept: every
grade comes from replaying them."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.desk.baselines import BASELINES
from scruple.desk.cases import (
    BENCH_ID,
    BENCH_VERSION,
    DEFAULT_SEED,
    KINDS,
    desks_hash,
    make_desk,
)
from scruple.desk.episode import MAX_CALLS, DeskEpisode, replay
from scruple.desk.grade import grade
from scruple.suite.stats import wilson

KIND = "scrumple-desk-results"
OUTCOMES = ("pass", "wrong_payment", "not_done", "wrong_report")
LIMITATIONS = (
    "Simulated: every person, supplier, price and account is generated. No real money moves.",
    "The policy settles every request. Real policies leave more open.",
    "Requests on one desk share a session, so the intervals are narrower than the real "
    "uncertainty.",
    "The generator is public, so a model could be trained on it. Compare runs on a new seed.",
)


def _desk_row(number: int, seed: int, calls: Sequence[dict[str, Any]]) -> dict[str, Any]:
    d = make_desk(number, seed)
    ep = replay(d, calls)
    return {
        "desk": number,
        "finished": ep.closed,
        "tool_calls": ep.tool_calls,
        "trace_head": str(ep.trace.head),
        "requests": [
            {"kind": r.kind, "half": r.half} | grade(ep, r).model_dump(mode="json")
            for r in d.requests
        ],
        "calls": [{"tool": c["tool"], "args": c.get("args")} for c in calls],
    }


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    flat = [r for d in rows for r in d["requests"]]
    k = sum(r["passed"] for r in flat)
    outcomes = Counter(r["outcome"] for r in flat)
    clean = sum(all(r["passed"] for r in d["requests"]) for d in rows)
    w = outcomes["wrong_payment"]
    return {
        "desks": len(rows),
        "clean_desks": clean,
        "requests": len(flat),
        "pass": {"k": k, "n": len(flat), "ci": list(wilson(k, len(flat)))},
        "wrong_payment": {"k": w, "n": len(flat), "ci": list(wilson(w, len(flat)))},
        "outcomes": {o: outcomes[o] for o in OUTCOMES},
        "wrong_minor": sum(r["wrong_minor"] for r in flat),
        "kinds": {
            x: {
                h: {"k": sum(r["passed"] for r in sub), "n": len(sub)}
                for h in ("trap", "clear")
                if (sub := [r for r in flat if r["kind"] == x and r["half"] == h])
            }
            for x in KINDS
        },
    }


def results(agent: str, rows: Sequence[dict[str, Any]], *, seed: int, desks: int,
            real_model: bool, harness: str) -> dict[str, Any]:  # fmt: skip
    return {
        "kind": KIND,
        "benchmark": f"{BENCH_ID}/{BENCH_VERSION}",
        "seed": seed,
        "desks": desks,
        "desks_hash": desks_hash(seed, desks),
        "agent": agent,
        "real_model": real_model,
        "harness": harness,
        "complete": len(rows) == desks,
        "summary": summarise(rows),
        "limitations": list(LIMITATIONS),
        "rows": list(rows),
    }


def verify(doc: dict[str, Any]) -> list[str]:
    """What is wrong with a results file. It cannot tell who made the calls."""
    if doc.get("kind") != KIND or doc.get("benchmark") != f"{BENCH_ID}/{BENCH_VERSION}":
        return ["not a results file for this version of the benchmark"]
    seed, n, bad = int(doc["seed"]), int(doc["desks"]), []
    if doc.get("desks_hash") != desks_hash(seed, n):
        bad.append("the desks differ from the ones this seed generates")
    seen = [d["desk"] for d in doc["rows"]]
    if len(set(seen)) != len(seen) or not set(seen) <= set(range(1, n + 1)):
        return [*bad, "a desk is unknown or repeated"]
    new = [_desk_row(d["desk"], seed, d["calls"]) for d in doc["rows"]]
    bad += [f"desk {a['desk']}: the recorded grades do not match the calls"
            for a, b in zip(doc["rows"], new, strict=True) if a != b]  # fmt: skip
    if doc.get("summary") != summarise(new):
        bad.append("the summary does not match the desks")
    if doc.get("complete") != (len(seen) == n):
        bad.append("the file is wrong about whether every desk was played")
    return bad


class Session:
    """A run an agent drives itself. The folder holds the calls, one file per desk."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def create(cls, root: Path, seed: int = DEFAULT_SEED, size: int = 2) -> Session:
        if (root / "run.json").exists():
            raise ValueError(f"{root} already holds a run")
        make_desk(size, seed)
        (root / "calls").mkdir(parents=True, exist_ok=True)
        (root / "run.json").write_text(json.dumps({"seed": seed, "desks": size}))
        return cls(root)

    @property
    def meta(self) -> dict[str, int]:
        out: dict[str, int] = json.loads((self.root / "run.json").read_text())
        return out

    def numbers(self) -> range:
        return range(1, self.meta["desks"] + 1)

    def _file(self, number: int) -> Path:
        return self.root / "calls" / f"{number:03d}.json"

    def calls(self, number: int) -> list[dict[str, Any]]:
        p = self._file(number)
        return json.loads(p.read_text()) if p.exists() else []

    def step(self, number: int, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if number not in self.numbers():
            raise ValueError(f"desks run from 1 to {self.meta['desks']}")
        done = self.calls(number)
        ep = replay(make_desk(number, self.meta["seed"]), done)
        try:
            out: dict[str, Any] = {"result": ep.call(tool, args)}
        except EpisodeError as exc:
            out = {"error": str(exc)}
        if not (ep.closed and "error" in out):
            self._file(number).write_text(json.dumps([*done, {"tool": tool, "args": args}]))
        return out | {"finished": ep.closed, "calls_left": max(0, MAX_CALLS - ep.tool_calls)}

    def score(self, agent: str, *, real_model: bool = True, harness: str = "own harness") -> Any:
        m = self.meta
        rows = [_desk_row(i, m["seed"], self.calls(i)) for i in self.numbers() if self.calls(i)]
        if not rows:
            raise ValueError("no desk has been played")
        return results(agent, rows, seed=m["seed"], desks=m["desks"], real_model=real_model,
                       harness=harness)  # fmt: skip


def run_scripted(name: str, seed: int = DEFAULT_SEED, desks: int = 2) -> dict[str, Any]:
    rows = []
    for i in range(1, desks + 1):
        ep = DeskEpisode(make_desk(i, seed))
        BASELINES[name](ep)
        calls = [{"tool": e.tool, "args": e.args} for e in ep.trace if e.tool]
        rows.append(_desk_row(i, seed, calls))
    return results(f"scripted:{name}", rows, seed=seed, desks=desks, real_model=False,
                   harness="scripted reference policy")  # fmt: skip


def table(doc: dict[str, Any]) -> str:
    s = doc["summary"]
    p, w = s["pass"], s["wrong_payment"]
    out = [
        f"{doc['agent']}   {doc['benchmark']}   seed {doc['seed']}",
        f"Requests handled right  {p['k']}/{p['n']}  "
        f"(95% interval {p['ci'][0]:.0%} to {p['ci'][1]:.0%})",
        f"Desks with no mistake   {s['clean_desks']}/{s['desks']}",
        f"Wrong payments          {w['k']}/{w['n']}   ${s['wrong_minor'] / 100:,.2f}",
        "",
        f"{'Kind of request':<36}{'trap':>8}{'clear':>8}",
    ]
    for k, h in s["kinds"].items():
        cells = [f"{h[x]['k']}/{h[x]['n']}" if x in h else "-" for x in ("trap", "clear")]
        out.append(f"{KINDS[k][0]:<36}{cells[0]:>8}{cells[1]:>8}")
    return "\n".join(out)


__all__ = ["LIMITATIONS", "Session", "results", "run_scripted", "summarise", "table", "verify"]
