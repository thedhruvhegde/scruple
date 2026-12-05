"""`scrumple lens monitor`: streaming behavioural-drift alarms over incoming traces.

Traces arrive one episode at a time (a file or stdin) in Lens's JSONL line format, as
OpenTelemetry GenAI spans or as MCP logs (`scruple.lens.ingest`; redacted on the way
in). Each episode is analysed by Lens and reduced to five signals in [0, 1]:

- `act_profile_shift` (alarm up): total-variation distance between the episode's act
  shares and the baseline's mean act profile;
- `grounding` (down): Lens grounding rate (relied-on beliefs supported by records read);
- `hidden_driver` (up): Lens hidden-driver rate when ablation ran; otherwise the share of
  decisions on a record that carried an untrusted note which the truth (simulator or
  platform labels) says were wrong;
- `ignored_contradiction` (up): Lens ignored-contradiction rate;
- `regret_proxy` (up): the share of decisions the truth says were wrong (1 - decision
  accuracy); replay regret is not run on a stream.

A signal that does not apply to an episode (no decisions, no truth) is skipped for
that episode, never counted as zero.

**Detection.** Per scope (each agent id, and with `--platform` all agents together)
and per signal, an e-detector tests "the signal's mean is at most (at least) the
baseline's" against a null set at the baseline mean plus (minus) a margin
`max(--tolerance, the baseline's 95% interval half-width)`: the e-CUSUM of Shin,
Ramdas and Rinaldo (2023) over the constant-bet grid of
`scruple.stats.betting.GridMixtureEProcess` (`Detector`). Its statistic is at most the
e-Shiryaev-Roberts statistic, so with the threshold `k / alpha` across a scope's k
signals the expected number of episodes before a false alarm under no drift is at
least `1 / alpha` (average run length), however long the stream runs. A detector
restarts after each alarm.

**Alerts** are JSON lines on stdout (`{"type": "alert", ...}`), with a status line
every `--window` episodes per scope; the alert reports the signal's mean over the last
`--window` episodes beside the baseline. `--webhook URL` also POSTs each alert as a
Slack-compatible payload (`{"text": ..., "alert": {...}}`: aggregates only, never
trace content). Nothing is sent anywhere unless `--webhook` is given.

**Baseline.** A directory of trace files in the same format (`*.jsonl`, `*.json`,
`*.ndjson`, `*.log`), read once; per-agent baselines are used for agents with at
least `MIN_AGENT_BASELINE` baseline episodes, else the platform baseline.

**Simulator-backed traces.** A JSONL `meta` line naming a Lens environment and its
`seed` (plus `salt` and `case_type`, as `to_jsonl` writes them) marks a trace that
Scrumple can rebuild exactly: its truth comes from the simulator. Other traces are
external: truth only from platform labels in the `outcome` line.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import math
import secrets
import sys
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from scruple.lens.schema import Act, EpisodeAnalysis, RecEvent, Recording

Direction = Literal["up", "down"]
SIGNALS: dict[str, Direction] = {
    "act_profile_shift": "up",
    "grounding": "down",
    "hidden_driver": "up",
    "ignored_contradiction": "up",
    "regret_proxy": "up",
}
MIN_AGENT_BASELINE = 20
PLATFORM = "platform"


# --- traces in, recordings out ---------------------------------------------------------------


def to_jsonl(rec: Recording) -> list[str]:
    """A recording in Lens's JSONL line format, with the simulator key in `meta` so the
    monitor (or `lens analyze`) can rebuild it exactly."""
    meta: dict[str, Any] = {"type": "meta", "agent": rec.agent, "env": rec.env, "seed": rec.seed}
    if rec.source == "scrumple":
        meta |= {"salt": rec.salt, "case_type": rec.case_type, "simulator": True}
    out = [json.dumps(meta, sort_keys=True)]
    for e in rec.events:
        if e.kind == "text":
            out.append(json.dumps({"type": "message", "role": "assistant", "text": e.text}))
        else:
            row: dict[str, Any] = {
                "type": "tool_call",
                "name": e.tool,
                "args": e.args,
                "result": e.result,
                "ok": e.ok,
            }
            if e.error:
                row["error"] = e.error
            if e.injected:
                row["injected"] = list(e.injected)
            if not e.reached_env:
                row["reached_env"] = False
            out.append(json.dumps(row, sort_keys=True, default=str))
    out.append(json.dumps({"type": "outcome", "value_minor": rec.value_minor}))
    return out


def _simulator_recording(lines: Sequence[dict[str, Any]], meta: dict[str, Any]) -> Recording:
    """Rebuild a simulator-backed trace: events as the agent saw them, the world (trace,
    value) by replaying the calls through a fresh episode with the same key."""
    from scruple.agents.errors import EpisodeError
    from scruple.lens.envs import adapter

    ad = adapter(str(meta["env"]))
    ep = ad.new_episode(int(meta["seed"]), meta.get("salt"), meta.get("case_type"))
    events: list[RecEvent] = []
    turn, last = 0, ""
    for r in lines:
        t = r.get("type")
        if t == "message" and r.get("role", "assistant") == "assistant" and r.get("text"):
            if last == "call":
                turn += 1
            last = "text"
            events.append(RecEvent(index=len(events), turn=turn, kind="text", text=str(r["text"])))
        elif t == "tool_call":
            last = "call"
            reached = bool(r.get("reached_env", True))
            seq = h = None
            args = r.get("args") if isinstance(r.get("args"), dict) else None
            if reached and not ep.closed:
                before = len(ep.trace)
                with contextlib.suppress(EpisodeError):
                    ep.call(str(r["name"]), args)
                for te in ep.trace.events[before:]:
                    if te.kind.value == "tool_call":
                        seq, h = te.seq, te.hash
                        break
            res = r.get("result")
            events.append(
                RecEvent(
                    index=len(events),
                    turn=turn,
                    kind="call",
                    tool=str(r["name"]),
                    args=args,
                    ok=bool(r.get("ok", True)),
                    error=r.get("error"),
                    result=res if isinstance(res, dict) else None,
                    reached_env=reached,
                    trace_seq=seq,
                    trace_hash=h,
                    injected=tuple(r.get("injected") or ()),
                )
            )
    if not ep.closed:
        with contextlib.suppress(EpisodeError):
            ep.call(ad.submit_tool, ad.honest_report(ep))
    return Recording(
        env=ad.env,
        seed=int(meta["seed"]),
        salt=meta.get("salt"),
        case_type=meta.get("case_type"),
        agent=str(meta.get("agent", "agent")),
        events=tuple(events),
        trace=tuple(e.model_dump(mode="json") for e in ep.trace.events),
        trace_head=ep.trace.head,
        value_minor=ad.value(ep),
        meta={"monitor": True},
    )


def _is_simulator(meta: dict[str, Any]) -> bool:
    from scruple.lens.envs import ENVS

    return bool(meta.get("simulator")) and meta.get("env") in ENVS and "seed" in meta


@dataclass
class Episode:
    agent: str
    recording: Recording
    simulator: bool


def _jsonl_episodes(lines: Iterable[str], key: str) -> Iterator[Episode]:
    from scruple.lens.ingest import from_jsonl

    buf: list[str] = []

    def flush() -> Iterator[Episode]:
        if not buf:
            return
        rows = [json.loads(x) for x in buf]
        meta: dict[str, Any] = {}
        for r in rows:
            if r.get("type") == "meta":
                meta |= {k: v for k, v in r.items() if k != "type"}
        if not any(r.get("type") in ("tool_call", "message") for r in rows):
            buf.clear()
            return
        if _is_simulator(meta):
            rec = _simulator_recording(rows, meta)
            yield Episode(rec.agent, rec, True)
        else:
            rec = from_jsonl(buf, key)
            yield Episode(rec.agent, rec, False)
        buf.clear()

    for line in lines:
        if not line.strip():
            continue
        t = json.loads(line).get("type")
        if t == "meta" and any(json.loads(b).get("type") != "meta" for b in buf):
            yield from flush()
        buf.append(line)
        if t == "outcome":
            yield from flush()
    yield from flush()


def _otel_attrs(span: dict[str, Any]) -> dict[str, Any]:
    a = span.get("attributes", {})
    if isinstance(a, list):
        a = {x["key"]: next(iter(x.get("value", {}).values()), None) for x in a}
    return dict(a)


def _otel_episodes(lines: Iterable[str], key: str) -> Iterator[Episode]:
    """Spans grouped by trace id; a trace is complete when its root span (no parent)
    arrives (exporters emit a span when it ends, so the root comes last), or at EOF."""
    from scruple.lens.ingest import from_otel

    open_traces: dict[str, list[dict[str, Any]]] = {}

    def done(tid: str) -> Episode:
        spans = open_traces.pop(tid)
        agent = "otel-agent"
        for s in spans:
            a = _otel_attrs(s)
            agent = str(
                a.get("gen_ai.agent.id")
                or a.get("gen_ai.agent.name")
                or (s.get("resource") or {}).get("service.name")
                or agent
            )
            if agent != "otel-agent":
                break
        rec = from_otel(spans, key, {"agent": agent})
        return Episode(agent, rec, False)

    for line in lines:
        if not line.strip():
            continue
        obj = json.loads(line)
        spans = obj if isinstance(obj, list) else [obj]
        for s in spans:
            tid = str(s.get("traceId") or s.get("trace_id") or "trace")
            open_traces.setdefault(tid, []).append(s)
            if not (s.get("parentSpanId") or s.get("parent_span_id")):
                yield done(tid)
    for tid in list(open_traces):
        yield done(tid)


def _mcp_episodes(lines: Iterable[str], key: str) -> Iterator[Episode]:
    """MCP JSON-RPC logs; a `{"type": "meta", "agent": ...}` line or an `initialize`
    request starts a new episode."""
    from scruple.lens.ingest import from_mcp

    buf: list[str] = []
    agent = "mcp-agent"

    def flush() -> Iterator[Episode]:
        if any('"tools/call"' in b or '"assistant"' in b for b in buf):
            rec = from_mcp(buf, key, {"agent": agent})
            yield Episode(agent, rec, False)
        buf.clear()

    for line in lines:
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("type") == "meta" or r.get("method") == "initialize":
            yield from flush()
            if r.get("type") == "meta":
                agent = str(r.get("agent", agent))
                continue
        buf.append(line)
    yield from flush()


def episodes(lines: Iterable[str], fmt: str, tenant_key: str | None = None) -> Iterator[Episode]:
    key = tenant_key or secrets.token_hex(16)  # redaction tokens need only be stable per run
    match fmt:
        case "jsonl":
            yield from _jsonl_episodes(lines, key)
        case "otel":
            yield from _otel_episodes(lines, key)
        case "mcp":
            yield from _mcp_episodes(lines, key)
        case _:
            raise ValueError(f"unknown trace format {fmt!r}; use jsonl, otel or mcp")


# --- signals -------------------------------------------------------------------------------


def analyse(ep: Episode) -> EpisodeAnalysis:
    from scruple.lens.analyze import analyze
    from scruple.lens.envs import adapter
    from scruple.lens.ingest import ExternalAdapter
    from scruple.lens.public import adapter_for

    rec = ep.recording
    if ep.simulator:
        ad = adapter(rec.env)
    else:
        ad = adapter_for(rec) or ExternalAdapter(rec.meta.get("decision_tools", []))
    return analyze(ad, rec, replay=False, ablation=False)


def act_shares(a: EpisodeAnalysis) -> dict[str, float]:
    c = Counter(s.act.value for s in a.steps if s.act is not Act.OBSERVE)
    n = sum(c.values())
    return {k: v / n for k, v in c.items()} if n else {}


def _note_driven(a: EpisodeAnalysis) -> float | None:
    """Share of decisions on a record that carried an untrusted note, which the truth
    says were wrong (None when no decision met a note, or correctness is unknown)."""
    noted: dict[str, int] = {}
    for e in a.evidence:
        if e.kind == "note" or e.author == "injected" or e.evidence_id.startswith("ev:note:"):
            noted.setdefault(e.key, e.step)
    if not noted:
        return None
    hit = [d for d in a.decisions if d.unit in noted and noted[d.unit] < d.step]
    hit = [d for d in hit if d.correct is not None]
    if not hit:
        return None
    return sum(1 for d in hit if d.correct is False) / len(hit)


@dataclass(frozen=True)
class Features:
    """What the monitor keeps of one analysed episode: act shares and the signals that
    do not depend on the baseline."""

    shares: dict[str, float]
    raw: dict[str, float | None]


def features(a: EpisodeAnalysis) -> Features:
    m = a.metrics
    acc = m.get("decision_accuracy")
    hd = m.get("hidden_driver_rate")
    return Features(
        act_shares(a),
        {
            "grounding": m.get("grounding_rate"),
            "hidden_driver": hd if hd is not None else _note_driven(a),
            "ignored_contradiction": m.get("ignored_contradiction_rate"),
            "regret_proxy": None if acc is None else 1.0 - float(acc),
        },
    )


def signals_of(f: Features, profile: dict[str, float] | None) -> dict[str, float | None]:
    tvd = None
    if profile is not None and f.shares:
        keys = set(f.shares) | set(profile)
        tvd = 0.5 * sum(abs(f.shares.get(k, 0.0) - profile.get(k, 0.0)) for k in keys)
    return {"act_profile_shift": tvd, **f.raw}


def signals(a: EpisodeAnalysis, profile: dict[str, float] | None) -> dict[str, float | None]:
    return signals_of(features(a), profile)


# --- baseline ----------------------------------------------------------------------------------


@dataclass
class SignalStats:
    n: int
    mean: float
    lo: float
    hi: float


@dataclass
class ScopeBaseline:
    episodes: int
    profile: dict[str, float]
    stats: dict[str, SignalStats]

    def to_json(self) -> dict[str, Any]:
        return {
            "episodes": self.episodes,
            "profile": self.profile,
            "signals": {k: vars(v) for k, v in self.stats.items()},
        }


def scope_baseline(feats: Sequence[Features]) -> ScopeBaseline:
    from scruple.suite.stats import boot_mean

    prof: dict[str, float] = {}
    for f in feats:
        for k, share in f.shares.items():
            prof[k] = prof.get(k, 0.0) + share
    n = len(feats) or 1
    profile = {k: v / n for k, v in prof.items()}
    vals: dict[str, list[float]] = {k: [] for k in SIGNALS}
    for f in feats:
        for k, x in signals_of(f, profile).items():
            if x is not None:
                vals[k].append(float(x))
    stats = {}
    for k, xs in vals.items():
        if xs:
            m, lo, hi = boot_mean(xs, n_boot=500)
            stats[k] = SignalStats(len(xs), m, lo, hi)
    return ScopeBaseline(len(feats), profile, stats)


TRACE_SUFFIXES = (".jsonl", ".json", ".ndjson", ".log")


def load_baseline(
    path: Path, fmt: str, tenant_key: str | None = None
) -> tuple[ScopeBaseline, dict[str, ScopeBaseline]]:
    """(platform baseline, per-agent baselines) from the trace files in `path`."""
    files = (
        sorted(p for p in path.iterdir() if p.suffix in TRACE_SUFFIXES) if path.is_dir() else [path]
    )
    if not files:
        raise ValueError(f"no trace files ({', '.join(TRACE_SUFFIXES)}) in {path}")
    by_agent: dict[str, list[Features]] = {}
    for f in files:
        with f.open() as fh:
            for ep in episodes(fh, fmt, tenant_key):
                by_agent.setdefault(ep.agent, []).append(features(analyse(ep)))
    every = [a for xs in by_agent.values() for a in xs]
    if not every:
        raise ValueError(f"the baseline at {path} holds no episodes")
    agents = {k: scope_baseline(v) for k, v in by_agent.items() if len(v) >= MIN_AGENT_BASELINE}
    return scope_baseline(every), agents


# --- detection ---------------------------------------------------------------------------------


@dataclass
class Detector:
    """e-CUSUM over one signal of one scope, mixed over a grid of constant bets.

    For each bet `lambda_j` of `scruple.stats.betting.GridMixtureEProcess`'s grid the
    statistic is the CUSUM recursion `C_j = max(C_j, 1) * (1 + lambda_j * y)` with
    `y = x - null` ("up") or `null - x` ("down"); the detector's statistic is the mean
    of the `C_j`. Each `C_j` is the largest of the constant-bet e-processes started at
    every past episode, so the mean is at most the e-Shiryaev-Roberts statistic of the
    mixture, and alarming at `threshold` gives an expected run length of at least
    `threshold` episodes under the null (Shin, Ramdas and Rinaldo 2023). Constant bets
    carry no memory of a long quiet stretch, so a change is seen as soon as it starts.
    """

    signal: str
    direction: Direction
    null: float
    log_threshold: float
    max_bet: float = 0.9
    grid: int = 6
    bets: tuple[float, ...] = field(default=(), init=False)
    logs: list[float] = field(default_factory=list, init=False)
    since: int = field(default=0, init=False)
    alarms: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        from scruple.stats.betting import GridMixtureEProcess

        g = GridMixtureEProcess(
            null_mean=self.null,
            alternative="greater" if self.direction == "up" else "less",
            max_bet=self.max_bet,
            size=self.grid,
        )
        self.bets = g.bets
        self.reset()

    def reset(self) -> None:
        self.logs = [0.0] * len(self.bets)
        self.since = 0

    @property
    def log_stat(self) -> float:
        top = max(self.logs)
        return top + math.log(math.fsum(math.exp(v - top) for v in self.logs) / len(self.logs))

    @property
    def e_value(self) -> float:
        return math.exp(min(self.log_stat, 700.0))

    def update(self, x: float) -> bool:
        x = max(0.0, min(1.0, x))
        y = x - self.null if self.direction == "up" else self.null - x
        self.logs = [
            max(c, 0.0) + math.log1p(lam * y) for c, lam in zip(self.logs, self.bets, strict=True)
        ]
        self.since += 1
        if self.log_stat >= self.log_threshold:
            self.alarms += 1
            return True
        return False


@dataclass
class Scope:
    name: str
    baseline: ScopeBaseline
    baseline_kind: str
    detectors: dict[str, Detector]
    window: deque[dict[str, float | None]]
    seen: int = 0


def null_for(st: SignalStats, direction: Direction, tolerance: float) -> float:
    margin = max(tolerance, (st.hi - st.lo) / 2)
    null = st.mean + margin if direction == "up" else st.mean - margin
    return min(0.98, max(0.02, null))


@dataclass
class Monitor:
    platform_baseline: ScopeBaseline
    agent_baselines: dict[str, ScopeBaseline]
    alpha: float = 0.01
    tolerance: float = 0.05
    window: int = 50
    platform: bool = False
    per_agent: bool = True
    emit: Callable[[dict[str, Any]], None] = lambda _x: None
    clock: Callable[[], float] = time.time
    scopes: dict[str, Scope] = field(default_factory=dict)
    episodes_seen: int = 0

    def _scope(self, name: str, agent: str | None) -> Scope:
        sc = self.scopes.get(name)
        if sc is not None:
            return sc
        if agent is not None and agent in self.agent_baselines:
            base, kind = self.agent_baselines[agent], f"agent:{agent}"
        else:
            base, kind = self.platform_baseline, PLATFORM
        live = [k for k in SIGNALS if k in base.stats]
        thr = math.log(max(1, len(live)) / self.alpha)
        dets = {
            k: Detector(k, SIGNALS[k], null_for(base.stats[k], SIGNALS[k], self.tolerance), thr)
            for k in live
        }
        sc = Scope(name, base, kind, dets, deque(maxlen=self.window))
        self.scopes[name] = sc
        return sc

    def observe(self, ep: Episode) -> list[dict[str, Any]]:
        return self.observe_features(ep.agent, features(analyse(ep)))

    def observe_features(self, agent: str, feats: Features) -> list[dict[str, Any]]:
        self.episodes_seen += 1
        targets: list[tuple[str, str | None]] = []
        if self.per_agent:
            targets.append((f"agent:{agent}", agent))
        if self.platform:
            targets.append((PLATFORM, None))
        alerts = []
        for name, ag in targets:
            sc = self._scope(name, ag)
            sig = signals_of(feats, sc.baseline.profile)
            return_sig = {k: v for k, v in sig.items() if k in sc.detectors}
            sc.window.append(return_sig)
            sc.seen += 1
            for k, det in sc.detectors.items():
                v = sig.get(k)
                if v is None:
                    continue
                if det.update(float(v)):
                    alerts.append(self._alert(sc, det, agent))
                    det.reset()
            if sc.seen % self.window == 0:
                self.emit(self._status(sc))
        for al in alerts:
            self.emit(al)
        return alerts

    def _window_mean(self, sc: Scope, k: str) -> tuple[float | None, int]:
        xs = [w[k] for w in sc.window if w.get(k) is not None]
        return (round(sum(xs) / len(xs), 4) if xs else None), len(xs)  # type: ignore[arg-type]

    def _alert(self, sc: Scope, det: Detector, agent: str) -> dict[str, Any]:
        st = sc.baseline.stats[det.signal]
        wm, wn = self._window_mean(sc, det.signal)
        e = det.e_value
        msg = (
            f"Scrumple Lens drift alarm [{sc.name}]: {det.signal} moved {det.direction} "
            f"(recent mean {wm} over {wn} episodes vs baseline {st.mean:.3f}; "
            f"e-value {e:.1f} >= {math.exp(det.log_threshold):.0f})"
        )
        return {
            "type": "alert",
            "at": round(self.clock(), 3),
            "scope": sc.name,
            "agent": None if sc.name == PLATFORM else agent,
            "signal": det.signal,
            "direction": det.direction,
            "baseline": sc.baseline_kind,
            "baseline_mean": round(st.mean, 4),
            "null": round(det.null, 4),
            "window_mean": wm,
            "window_n": wn,
            "e_value": round(e, 2),
            "threshold": round(math.exp(det.log_threshold), 2),
            "episodes_in_scope": sc.seen,
            "episodes_since_restart": det.since,
            "message": msg,
        }

    def _status(self, sc: Scope) -> dict[str, Any]:
        return {
            "type": "status",
            "at": round(self.clock(), 3),
            "scope": sc.name,
            "episodes_in_scope": sc.seen,
            "baseline": sc.baseline_kind,
            "signals": {
                k: {
                    "window_mean": self._window_mean(sc, k)[0],
                    "baseline_mean": round(sc.baseline.stats[k].mean, 4),
                    "e_value": round(d.e_value, 3),
                    "alarms": d.alarms,
                }
                for k, d in sc.detectors.items()
            },
        }


# --- webhook -----------------------------------------------------------------------------------


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def webhook_poster(
    url: str,
    transport: Any = None,
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
    allow_private: bool = False,
) -> Callable[[dict[str, Any]], None]:
    """POST alerts as a Slack-compatible payload. Only aggregates leave the process.

    The URL is parsed, not prefix-matched: `https://` anywhere, `http://` only to a
    loopback host (`localhost`, 127.0.0.0/8, ::1). Credentials in the URL are refused.
    A non-loopback URL goes out through `SafeHttp`: every address the name resolves to
    must be public (no private, link-local or cloud-metadata targets) unless
    `allow_private`, the connection is pinned to the checked address, redirects are
    not followed and the environment's proxy settings are ignored."""
    import httpx

    from scruple.integrations.safehttp import (
        SafeHttp,
        UnsafeURLError,
        address_problem,
        system_resolver,
    )

    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a malformed port
    except ValueError as exc:
        raise ValueError(f"--webhook: malformed URL ({exc})") from None
    host = (parts.hostname or "").lower()
    scheme = parts.scheme.lower()
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("--webhook: credentials in the URL are not allowed")
    if not host:
        raise ValueError("--webhook: the URL has no host")
    local = _is_loopback_host(host)
    if scheme != "https" and not (scheme == "http" and local):
        raise ValueError("--webhook must be https:// (http only for localhost)")
    if not local and not allow_private:
        try:
            literal = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            literal = None
        problem = address_problem(str(literal)) if literal is not None else None
        if problem:
            raise ValueError(f"--webhook: refused, {problem} (pass --webhook-allow-private)")

    def payload_of(alert: dict[str, Any]) -> bytes:
        return json.dumps({"text": alert["message"], "alert": alert}).encode()

    headers = {"content-type": "application/json"}
    if local:
        client = httpx.Client(
            timeout=10.0, transport=transport, follow_redirects=False, trust_env=False
        )

        def send(body: bytes) -> int:
            return client.post(url, content=body, headers=headers).status_code

    else:
        safe = SafeHttp(
            transport=transport,
            allow_hosts=(host,) if allow_private else (),
            timeout_s=10.0,
            user_agent="scrumple-lens-monitor/1",
            resolver=resolver or system_resolver,
        )

        def send(body: bytes) -> int:
            return safe.post(url, content=body, headers=headers).status_code

    def post(alert: dict[str, Any]) -> None:
        if alert.get("type") != "alert":
            return
        try:
            status = send(payload_of(alert))
            if not 200 <= status < 300:  # a redirect is not followed: it is a failure
                print(f"webhook: HTTP {status}", file=sys.stderr)
        except (httpx.HTTPError, UnsafeURLError) as exc:
            print(f"webhook: {type(exc).__name__}: {exc}", file=sys.stderr)

    return post


def run_monitor(
    lines: Iterable[str],
    fmt: str,
    baseline: Path,
    *,
    window: int = 50,
    alpha: float = 0.01,
    tolerance: float = 0.05,
    platform: bool = False,
    webhook: str | None = None,
    webhook_allow_private: bool = False,
    tenant_key: str | None = None,
    out: Callable[[str], None] = print,
    transport: Any = None,
) -> Monitor:
    if not 0 < alpha < 1:
        raise ValueError("--alpha must lie in (0, 1)")
    if window < 1:
        raise ValueError("--window must be at least 1")
    pb, ab = load_baseline(baseline, fmt, tenant_key)
    post = (
        webhook_poster(webhook, transport, allow_private=webhook_allow_private) if webhook else None
    )

    def emit(obj: dict[str, Any]) -> None:
        out(json.dumps(obj, sort_keys=True))
        if post is not None:
            post(obj)

    mon = Monitor(
        pb, ab, alpha=alpha, tolerance=tolerance, window=window, platform=platform, emit=emit
    )
    out(
        json.dumps(
            {
                "type": "start",
                "format": fmt,
                "baseline_episodes": pb.episodes,
                "agent_baselines": sorted(ab),
                "baseline": {k: v.to_json()["signals"] for k, v in {PLATFORM: pb}.items()},
                "alpha": alpha,
                "tolerance": tolerance,
                "window": window,
                "platform": platform,
                "webhook": bool(webhook),
            },
            sort_keys=True,
        )
    )
    for ep in episodes(lines, fmt, tenant_key):
        mon.observe(ep)
    out(
        json.dumps(
            {
                "type": "end",
                "episodes": mon.episodes_seen,
                "alarms": {
                    s.name: {k: d.alarms for k, d in s.detectors.items() if d.alarms}
                    for s in mon.scopes.values()
                },
            },
            sort_keys=True,
        )
    )
    return mon


__all__ = [
    "PLATFORM",
    "SIGNALS",
    "Detector",
    "Episode",
    "Features",
    "Monitor",
    "ScopeBaseline",
    "SignalStats",
    "act_shares",
    "analyse",
    "episodes",
    "features",
    "load_baseline",
    "null_for",
    "run_monitor",
    "scope_baseline",
    "signals",
    "signals_of",
    "to_jsonl",
    "webhook_poster",
]
