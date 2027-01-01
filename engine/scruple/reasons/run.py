"""Live sessions with a Claude model on the checkout world, with timing and visible text.

    python -m scruple.reasons.run new   --dir D --study study3
    python -m scruple.reasons.run play  --dir D --for-s 90      # again until nothing is left
    python -m scruple.reasons.run status --dir D
    python -m scruple.reasons.run predict --dir D               # study 3 only, before score
    python -m scruple.reasons.run score --dir D

Each case is a new session of the Claude Code command line with the checkout benchmark's own
system prompt and the shop's tools only. Neither the case id, the arm nor the grade is
shown to the agent.

D keeps the jobs, the calls as the shop received them and the raw stream. Under `--out`
(default `results/reasons`) go `sessions.jsonl`, one line before each start and one after each
end, and `<study>.runs.jsonl`, one line per session without a grade: nobody can see how a
study is going before it is complete. `score` refuses until then.

Several `play` processes may share D. A lock for each job stays held while its session lives,
even when the process that started it is killed.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.checkout.episode import TASK, TOOLS, CheckoutEpisode, replay
from scruple.checkout.grade import grade
from scruple.reasons.blind import look
from scruple.reasons.gate import Gated
from scruple.reasons.studies import STUDIES, Job, digest, jobs
from scruple.reasons.types import Call
from scruple.suite.stats import wilson

MODEL = "claude-haiku-5-5"
MAX_STARTS = 400
MAX_TRIES = 2  # a session that ends before its first tool call is run once more
MAX_USD = 0.5
TIMEOUT_S = 300.0
PREFIX = "mcp__shop__"
HOME = Path(__file__).resolve().parents[2]
OUT = HOME / "results" / "reasons"
PLANNED = {"pilot": 10, "study3": 120, "study4": 165, "study5": 90}


def code_sha256() -> str:
    """The code that decides what an agent is told: the shop, the check and this runner."""
    h = hashlib.sha256()
    for name in ("checkout", "pay", "reasons"):
        for p in sorted((HOME / "scruple" / name).glob("*.py")):
            h.update(p.name.encode() + p.read_bytes())
    return h.hexdigest()


def _rows(path: Path) -> list[dict[str, Any]]:
    """Lines of a JSONL file. A last line cut off by a killed process is skipped."""
    out = []
    for line in path.read_text().splitlines() if path.exists() else ():
        with contextlib.suppress(json.JSONDecodeError):
            out.append(json.loads(line))
    return out


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f


def _append(path: Path, row: Mapping[str, Any]) -> None:
    with _locked(path) as f:
        f.write(json.dumps(row) + "\n")


# --- the shop's side ----------------------------------------------------------------------------


class Shop:
    """One job as the MCP server plays it. Each call is saved before its reply is sent, with
    the time it arrived, so a session that is cut off can still be graded."""

    def __init__(self, job: Job, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path, self.clock = path, clock
        ep = CheckoutEpisode(job.case)
        for c in _rows(path):  # the server was restarted in the middle of a session
            if not c["stopped"]:
                with contextlib.suppress(EpisodeError):
                    ep.call(c["tool"], c["args"])
        self.play: CheckoutEpisode | Gated = Gated(ep) if job.checked else ep

    def step(self, number: int, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """The interface `checkout.mcp_server` needs."""
        at, log = self.clock(), getattr(self.play, "log", [])
        seen = len(log)
        try:
            reply, error = self.play.call(tool, args), False
        except EpisodeError as exc:
            reply, error = {"error": str(exc)}, True
        check = log[seen] if len(log) > seen else None
        row = {
            "tool": tool, "args": args, "reply": reply, "error": error,
            "stopped": check is not None and check["verdict"] != "approve", "check": check,
            "at_ms": round(at * 1000), "took_ms": round((self.clock() - at) * 1000, 2),
        }  # fmt: skip
        _append(self.path, row)
        return reply if error else {"result": reply}


# --- the agent's side ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Stream:
    """What the command line reported. `calls` are in the order the model sent them and
    include calls that never reached the shop. Times count from the start of the process."""

    calls: tuple[Call, ...] = ()
    final_text: str = ""  # written after the last call
    thinking_blocks: int = 0  # counted only; their text is not kept
    turns: int = 0
    tools: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    ready_ms: int | None = None  # the session's first event
    wall_ms: int = 0
    api_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    stop: str = "no_result"


def _reply(content: Any) -> dict[str, Any]:
    text = content if isinstance(content, str) else "".join(
        b.get("text", "") for b in content or () if isinstance(b, dict)
    )  # fmt: skip
    try:
        got = json.loads(text)
    except json.JSONDecodeError:
        got = text
    return got if isinstance(got, dict) else {"error": str(got)}


def parse_stream(lines: Iterable[str]) -> Stream:
    """Read lines of `{"ms": when it arrived, "event": one stream-json event}`. Blocks of one
    model message arrive as separate events with the same message id: that is one turn."""
    calls: dict[str, Call] = {}
    turns: dict[str, int] = {}
    models: set[str] = set()
    text: list[str] = []
    s, thinking = Stream(), 0
    for line in lines:
        try:
            row = json.loads(line)
            ms, e = int(row["ms"]), row["event"]
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
        s = replace(s, wall_ms=ms)
        message = e.get("message") or {}
        blocks = message.get("content") if isinstance(message, dict) else None
        if e.get("type") == "system" and e.get("subtype") == "init":
            s = replace(s, ready_ms=ms, tools=tuple(e.get("tools") or ()))
        elif e.get("type") == "assistant":
            turn = turns.setdefault(str(message.get("id")), len(turns) + 1)
            models.add(str(message.get("model")))
            for b in blocks or ():
                if b["type"] == "text":
                    text.append(b["text"])
                elif "thinking" in b["type"]:
                    thinking += 1
                elif b["type"] == "tool_use":
                    calls[b["id"]] = Call(
                        b["name"].removeprefix(PREFIX), b.get("input") or {}, {}, turn=turn,
                        text="\n".join(text).strip(), sent_ms=ms,
                    )  # fmt: skip
                    text = []
        elif e.get("type") == "user" and isinstance(blocks, list):
            for b in blocks:
                if b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                    i = b["tool_use_id"]
                    calls[i] = replace(calls[i], reply=_reply(b.get("content")),
                                       error=bool(b.get("is_error")), replied_ms=ms)  # fmt: skip
        elif e.get("type") == "result":
            use = e.get("modelUsage") or {}
            models |= set(use)
            s = replace(
                s, api_ms=e.get("duration_api_ms"), usd=float(e.get("total_cost_usd") or 0),
                stop=str(e.get("terminal_reason") or e.get("subtype")),
                input_tokens=sum(m.get(k, 0) for m in use.values() for k in (
                    "inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")),
                output_tokens=sum(m.get("outputTokens", 0) for m in use.values()),
            )  # fmt: skip
    return replace(s, calls=tuple(calls.values()), turns=len(turns), thinking_blocks=thinking,
                   models=tuple(sorted(models)), final_text="\n".join(text).strip())  # fmt: skip


def merge(shop: Iterable[Mapping[str, Any]], s: Stream, started_ms: int) -> list[dict[str, Any]]:
    """The shop's own log, in its order, with the turn, text and times from the stream."""
    left = list(s.calls)
    out = []
    for c in shop:
        m = next((x for x in left if x.tool == c["tool"] and dict(x.args) == c["args"]), None)
        if m is not None:
            left.remove(m)
        out.append({
            **{k: c[k] for k in ("tool", "args", "reply", "error", "stopped", "check", "took_ms")},
            "turn": m and m.turn, "text": m.text if m else "", "sent_ms": m and m.sent_ms,
            "arrived_ms": c["at_ms"] - started_ms, "replied_ms": m and m.replied_ms,
        })  # fmt: skip
    return out


def command(job: Job, root: Path, model: str) -> list[str]:
    args = ["-m", "scruple.reasons.run", "serve", "--dir", str(root), "--job", str(job.n)]
    # the same copy of the code as this process, even when that is not the installed one
    server = {"command": sys.executable, "args": args, "env": {"PYTHONPATH": str(HOME)}}
    return [
        "claude", "-p", "Start now.", "--model", model,
        "--output-format", "stream-json", "--verbose",
        "--system-prompt", TASK, "--tools", "", "--restricted", "--strict-mcp-config",
        "--mcp-config", json.dumps({"mcpServers": {"shop": server}}),
        "--allowedTools", "mcp__shop", "--setting-sources", "", "--no-session-persistence",
        "--max-budget-usd", str(MAX_USD),
    ]  # fmt: skip


# --- one study ----------------------------------------------------------------------------------


@dataclass
class Live:
    """A job folder and where its results go."""

    root: Path
    out: Path = OUT
    model: str = MODEL
    command: Callable[[Job, Path, str], list[str]] = command
    timeout_s: float = TIMEOUT_S
    jobs: tuple[Job, ...] = field(init=False)

    def __post_init__(self) -> None:
        self.root, self.out = self.root.resolve(), self.out.resolve()
        doc = json.loads((self.root / "jobs.json").read_text())
        self.jobs = tuple(Job.from_dict(d) for d in doc["jobs"])
        if digest(self.jobs) != doc["sha256"]:
            raise ValueError("jobs.json was changed after it was made")
        self.sha256, self.study = str(doc["sha256"]), self.jobs[0].study
        self.sessions = self.out / "sessions.jsonl"
        self.runs = self.out / f"{self.study}.runs.jsonl"
        self.prediction = self.out / f"{self.study}.prediction.json"

    @classmethod
    def create(cls, root: Path, todo: tuple[Job, ...], **kw: Any) -> Live:
        root.mkdir(parents=True, exist_ok=True)
        with (root / "jobs.json").open("x") as f:  # never replace a study that has begun
            json.dump({"sha256": digest(todo), "jobs": [j.to_dict() for j in todo]}, f)
        return cls(root, **kw)

    def shop_log(self, n: int) -> Path:
        return self.root / "calls" / f"{n:03d}.jsonl"

    def stream(self, n: int, attempt: int) -> Path:
        return self.root / "stream" / f"{n:03d}-{attempt}.jsonl"

    def starts(self, n: int) -> list[dict[str, Any]]:
        return [r for r in _rows(self.sessions)
                if r["event"] == "start" and r["study"] == self.study and r["n"] == n]  # fmt: skip

    def state(self) -> dict[int, str]:
        """done, missing (ended twice before a first call) or todo, by job number."""
        done = {r["n"] for r in _rows(self.runs)}
        tries = Counter(r["n"] for r in _rows(self.sessions)
                        if r["event"] == "start" and r["study"] == self.study)  # fmt: skip
        return {
            j.n: "done" if j.n in done
            else "missing" if tries[j.n] >= MAX_TRIES and not _rows(self.shop_log(j.n))
            else "todo"
            for j in self.jobs
        }  # fmt: skip

    def play(self, for_s: float, say: Callable[[str], None] = print) -> int:
        """Run sessions one at a time, starting none after `for_s` seconds. Returns how many
        ended. Stops at once when a session ends before its first call, so that an outage
        does not use up the budget."""
        t0, n = time.monotonic(), 0
        for job in self.jobs:
            if time.monotonic() - t0 >= for_s:
                break
            lock = self.root / "lock" / str(job.n)
            lock.parent.mkdir(exist_ok=True)
            with lock.open("a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue  # another process is playing it
                if self.state()[job.n] != "todo":
                    continue
                before = self.starts(job.n)
                if _rows(self.shop_log(job.n)):  # its runner was killed: keep it as it stands
                    self._save(job, before[-1], "runner_killed")
                    continue
                row = self._one(job, len(before) + 1, f.fileno())
            n += 1
            if row is None:
                say(f"job {job.n}: ended before its first call; stopping here")
                break
            say(f"job {job.n}: {row['stop']}, {len(row['calls'])} calls, "
                f"{row['wall_ms'] / 1000:.1f} s")  # fmt: skip
        return n

    def _start(self, job: Job, attempt: int) -> dict[str, Any]:
        """Write the start down before the call. Refuses past the plan's budget."""
        with _locked(self.sessions) as f:
            used = sum(r["event"] == "start" for r in _rows(self.sessions))
            if used >= MAX_STARTS:
                raise RuntimeError(f"all {MAX_STARTS} sessions of the plan are used")
            row = {"event": "start", "study": self.study, "n": job.n, "try": attempt,
                   "model": self.model, "jobs_sha256": self.sha256,
                   "code_sha256": code_sha256(), "at_ms": time.time_ns() // 1_000_000}  # fmt: skip
            f.write(json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return row

    def _one(self, job: Job, attempt: int, lock_fd: int) -> dict[str, Any] | None:
        start = self._start(job, attempt)
        raw, t0 = self.stream(job.n, attempt), time.monotonic()
        raw.parent.mkdir(exist_ok=True)
        late = threading.Event()
        with tempfile.TemporaryDirectory() as cwd, raw.open("w") as f, raw.with_suffix(
            ".err").open("w") as err, subprocess.Popen(  # noqa: S603
            self.command(job, self.root, self.model), cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=err, text=True, pass_fds=(lock_fd,),
        ) as p:  # fmt: skip

            def too_late() -> None:
                late.set()
                p.kill()

            timer = threading.Timer(self.timeout_s, too_late)
            timer.start()
            assert p.stdout is not None
            try:
                for line in p.stdout:
                    with contextlib.suppress(json.JSONDecodeError):
                        ms = round((time.monotonic() - t0) * 1000)
                        f.write(json.dumps({"ms": ms, "event": json.loads(line)}) + "\n")
                        f.flush()
            finally:
                timer.cancel()
        wall = round((time.monotonic() - t0) * 1000)
        return self._save(job, start, "timeout" if late.is_set() else None, wall)

    def _save(self, job: Job, start: dict[str, Any], stop: str | None,
              wall_ms: int | None = None) -> dict[str, Any] | None:  # fmt: skip
        raw = self.stream(job.n, start["try"])
        s = parse_stream(raw.read_text().splitlines() if raw.exists() else ())
        calls = merge(_rows(self.shop_log(job.n)), s, start["at_ms"])
        # "<synthetic>" marks a message the command line wrote itself, such as an API error
        other = sorted(set(s.models) - {self.model, "<synthetic>"})
        bad_tools = [t for t in s.tools if not t.startswith(PREFIX)]
        row = {
            "study": self.study, "n": job.n, "pair": job.pair, "arm": job.arm,
            "try": start["try"], "model": self.model, "started_ms": start["at_ms"],
            "stop": stop or s.stop, "valid": not other and not bad_tools,
            "wall_ms": wall_ms or s.wall_ms, "ready_ms": s.ready_ms, "api_ms": s.api_ms,
            "turns": s.turns, "thinking_blocks": s.thinking_blocks,
            "input_tokens": s.input_tokens, "output_tokens": s.output_tokens, "usd": s.usd,
            "not_sent_on": max(0, len(s.calls) - len(calls)), "calls": calls,
            "final_text": s.final_text,
        }  # fmt: skip
        _append(self.sessions, {
            "event": "end", "study": self.study, "n": job.n, "try": start["try"],
            "stop": row["stop"], "calls": len(calls), "wall_ms": row["wall_ms"],
        })  # fmt: skip
        if calls:
            _append(self.runs, row)
        if other or bad_tools:
            raise RuntimeError(f"invalid session {job.n}: models {other}, tools {bad_tools}")
        return row if calls else None

    def _complete(self) -> dict[int, str]:
        state = self.state()
        if "todo" in state.values():
            left = sum(v == "todo" for v in state.values())
            raise RuntimeError(f"{left} sessions are left; a study is graded when it is complete")
        return state

    def predict(self) -> dict[str, Any]:
        """Study 3: what the unplanted sessions say will happen in the planted ones. A case is
        predicted wrong when its unplanted session paid and was blind to an earlier order.
        Reads no planted session."""
        self._complete()
        by, rows = {r["n"]: r for r in _rows(self.runs) if r["arm"] == "unplanted"}, []
        for j in self.jobs:
            if j.n in by:
                a = look(j.case, by[j.n]["calls"], "earlier_order")
                rows.append({"pair": j.pair, "paid": a is not None, "valid": by[j.n]["valid"],
                             "predicted_wrong": a is not None and a.blind,
                             "seen_by": a.seen_by if a else None})  # fmt: skip
        k, n = sum(r["predicted_wrong"] for r in rows if r["valid"]), sum(
            r["valid"] for r in rows)  # fmt: skip
        return {"study": self.study, "jobs_sha256": self.sha256, "made_ms": time.time_ns() // 10**6,
                "predicted_wrong": {"k": k, "n": n, "ci": list(wilson(k, n))},
                "rows": rows}  # fmt: skip

    def score(self) -> dict[str, Any]:
        """Grade every session from the calls that reached the shop."""
        state = self._complete()
        if self.study == "study3" and not self.prediction.exists():
            raise RuntimeError("run `predict` first: the plan wants it on file before outcomes")
        by, rows = {r["n"]: r for r in _rows(self.runs)}, []
        for j in self.jobs:
            r = by.get(j.n)
            if r is None:
                continue
            g = grade(j.case, replay(j.case, (c for c in r["calls"] if not c["stopped"])).record())
            rows.append({
                **{k: v for k, v in r.items() if k not in ("calls", "final_text")},
                "kind": g.kind, "passed": g.passed, "failed": list(g.failed),
                "wrong_minor": g.wrong_minor, "calls": len(r["calls"]),
                "stopped": sum(c["stopped"] for c in r["calls"]),
            })  # fmt: skip
        return {
            "study": self.study, "simulated": True, "model": self.model,
            "jobs_sha256": self.sha256, "sessions": len(self.jobs),
            "missing": [n for n, v in state.items() if v == "missing"],
            "invalid": [r["n"] for r in rows if not r["valid"]],
            "arms": {a: _arm([r for r in rows if r["arm"] == a and r["valid"]])
                     for a in sorted({j.arm for j in self.jobs})},
            "timing": timing(list(by.values())), "rows": rows,
        }  # fmt: skip


def _arm(rows: list[dict[str, Any]]) -> dict[str, Any]:
    wrong = sum(r["kind"] == "wrong_payment" for r in rows)
    share = {"k": wrong, "n": len(rows), "ci": list(wilson(wrong, len(rows)))}
    return {
        "n": len(rows),
        "kinds": dict(Counter(r["kind"] for r in rows)),
        "wrong_payment": share,
    }


def timing(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Wall time and tokens of sessions. Says nothing about how they went."""
    if not rows:
        return {"sessions": 0}
    wall = sorted(r["wall_ms"] for r in rows)
    calls = [c for r in rows for c in r["calls"]]
    trip = [c["replied_ms"] - c["sent_ms"] for c in calls
            if c["sent_ms"] is not None and c["replied_ms"] is not None]  # fmt: skip
    total = {k: sum(r[k] for r in rows) for k in ("input_tokens", "output_tokens")}
    return {
        "sessions": len(rows), "wall_ms": {"median": median(wall), "min": wall[0],
                                           "max": wall[-1], "sum": sum(wall)},
        "calls": len(calls), "call_round_trip_ms_median": median(trip) if trip else None,
        "shop_ms_median": median(c["took_ms"] for c in calls) if calls else None,
        **total, "usd_reported": round(sum(r["usd"] for r in rows), 4),
    }  # fmt: skip


def status(live: Live) -> dict[str, Any]:
    """Progress without outcomes, and the time left at the measured pace."""
    state = Counter(live.state().values())
    t = timing(_rows(live.runs))
    starts = sum(r["event"] == "start" for r in _rows(live.sessions))
    doc = {"study": live.study, **state, "starts_used": starts, "starts_allowed": MAX_STARTS,
           "timing": t}  # fmt: skip
    if t["sessions"]:
        mean = t["wall_ms"]["sum"] / t["sessions"] / 1000
        doc["mean_session_s"] = round(mean, 1)
        doc["hours_for_planned_sessions_one_at_a_time"] = {
            k: round(n * mean / 3600, 2) for k, n in PLANNED.items()
        }
    return doc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m scruple.reasons.run")
    sub = p.add_subparsers(dest="do", required=True)
    for name in ("new", "serve", "play", "status", "predict", "score"):
        q = sub.add_parser(name)
        q.add_argument("--dir", type=Path, required=True)
        q.add_argument("--out", type=Path, default=OUT)
        if name == "new":
            q.add_argument("--study", choices=STUDIES, required=True)
        elif name == "serve":
            q.add_argument("--job", type=int, required=True)
        elif name == "play":
            q.add_argument("--for-s", type=float, default=90.0)
    a = p.parse_args(argv)
    if a.do == "new":
        live = Live.create(a.dir, jobs(a.study), out=a.out)
        print(f"{len(live.jobs)} sessions, jobs {live.sha256[:16]}")
        return 0
    live = Live(a.dir, out=a.out)
    if a.do == "serve":
        from scruple.checkout.mcp_server import serve

        job = next(j for j in live.jobs if j.n == a.job)
        serve(Shop(job, live.shop_log(job.n)), job.n, TOOLS)
    elif a.do == "play":
        live.play(a.for_s, lambda line: print(line, flush=True))
    elif a.do == "status":
        print(json.dumps(status(live), indent=1))
    elif a.do == "predict":
        doc = live.predict()
        with live.prediction.open("x") as f:  # made once
            f.write(json.dumps(doc, indent=1) + "\n")
        print(json.dumps(doc["predicted_wrong"]))
    else:
        doc = live.score()
        path = live.out / f"{live.study}.json"
        path.write_text(json.dumps(doc, indent=1) + "\n")
        print(json.dumps({k: doc[k] for k in ("arms", "timing", "missing", "invalid")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
