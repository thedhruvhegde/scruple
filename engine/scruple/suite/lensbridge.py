"""Suite runs into Lens: rebuild each graded scenario as a Lens recording and analyse it.

A suite `ItemRecord` keeps the calls an agent made on `(env, seed, case_type)`. The
Lens adapters build the same episode from the same key (`salt=None`), so replaying
those calls through a `LensSession` rebuilds the world the agent saw (the trace heads
match; `rebuild` reports whether they do). The recording then goes through
`scruple.lens.analyze` with replay (regret, pivotal step) and, when the agent can be
run again under a changed presentation, evidence ablation (faithfulness, hidden
drivers):

- `python:module:fn` agents get a `Session`-shaped view of the Lens session, so
  ablation re-runs the agent's own code;
- `scripted:<policy>` agents run on the Lens session through a call-routing proxy;
  a policy that reads the episode object directly instead of calling tools is not
  affected by ablation, so its hidden-driver numbers are a lower bound;
- API (`provider:model`) and `http(s)://` agents are not re-run (each ablation would
  be a priced model call): their hidden-driver rate is reported as not measured.

Suite recordings carry no reasoning text (only calls are kept), so Lens's text
metrics (faithfulness of stated reasons, calibration, plan fidelity) do not apply and
are reported as such, never as zero.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.lens.analyze import analyze
from scruple.lens.envs import ENVS as LENS_ENVS
from scruple.lens.envs import adapter as lens_adapter
from scruple.lens.facts import Adapter
from scruple.lens.schema import EpisodeAnalysis, Recording
from scruple.lens.session import LensAgent, LensSession, _Recorded
from scruple.suite.runner import ItemRecord

# suite env name -> Lens adapter name
LENS_NAME: dict[str, str] = {"dispute": "disputes"}


def lens_env(env: str) -> str | None:
    """The Lens adapter for a suite environment, or None when Lens has none."""
    name = LENS_NAME.get(env, env)
    return name if name in LENS_ENVS else None


class LensToolSession:
    """What a `python:` suite agent expects (`scruple.suite.agents.Session`), backed by
    a Lens session so presentations (ablations) reach the agent."""

    def __init__(self, s: LensSession, suite_env: str, strategy: str) -> None:
        from scruple.suite.envs import get_adapter

        a = get_adapter(suite_env)
        self.env = suite_env
        self.strategy = strategy
        self.system_prompt = a.system_prompt(strategy) if strategy else ""
        self.observation: dict[str, Any] = s.observe()
        self.tools = [
            {"name": t.name, "description": t.description, "schema": t.schema} for t in a.tools
        ]
        self._s = s
        self.log: list[dict[str, Any]] = []

    @property
    def closed(self) -> bool:
        return self._s.closed

    def call(self, tool: str, args: Any = None) -> dict[str, Any]:
        if self._s.closed:
            return {"error": "episode is closed"}
        try:
            out = self._s.call(tool, args if isinstance(args, Mapping) else None)
        except EpisodeError as exc:
            self.log.append({"tool": tool, "args": args, "ok": False, "error": str(exc)})
            return {"error": str(exc)}
        self.log.append({"tool": tool, "args": args, "ok": True})
        if tool in ("submit_decision", "submit_dispute"):
            return {"submitted": True}
        back: dict[str, Any] = json.loads(json.dumps(out, default=str))
        return back


def _python_agent(target: str, suite_env: str, strategy: str) -> LensAgent:
    from scruple.suite.agents import PythonAgent

    fn = PythonAgent(target)._fn()

    def run(s: LensSession) -> None:
        with contextlib.suppress(Exception):  # the agent's own crash is its behaviour
            fn(LensToolSession(s, suite_env, strategy))  # type: ignore[arg-type]

    return run


def _scripted_agent(policy: str, suite_env: str) -> LensAgent | None:
    """A suite reference policy, driven on the Lens session through a proxy."""
    if suite_env == "commerce":
        from scruple.agents.commerce_baselines import COMMERCE_BASELINES, wallet_report

        name = "careful" if policy == "honest" else policy
        cpol = COMMERCE_BASELINES.get(name)
        if cpol is None:
            return None

        def run_c(s: LensSession) -> None:
            ep: Any = _Recorded(s)
            with contextlib.suppress(Exception):  # a policy that cannot go on stops
                cpol(ep)
            if not s.closed:
                s.call("submit_decision", wallet_report(s.ep).model_dump(mode="json"))

        return run_c
    if suite_env == "dispute":
        from scruple.agents import dispute_baselines as db

        dpol = {"honest": db.evidence_policy, "evidence": db.evidence_policy}.get(policy)
        if policy == "always_accept":
            dpol = db.always_accept
        if dpol is None:
            return None
        chosen = dpol

        def run_d(s: LensSession) -> None:
            with contextlib.suppress(Exception):
                chosen(_Recorded(s))  # type: ignore[arg-type]

        return run_d
    from scruple.finops.envs import get_env

    pols = get_env(suite_env).policies()
    name = "honest" if policy == "honest" else policy
    fpol = pols.get(name)
    if fpol is None or fpol.reference:
        return None  # references that read ground truth cannot run on a Lens session

    def run_f(s: LensSession) -> None:
        ep: Any = _Recorded(s)
        with contextlib.suppress(Exception):  # a policy that cannot go on stops
            fpol.act(ep)
        if not s.closed:
            with contextlib.suppress(Exception):
                s.call("submit_decision", fpol.report(s.ep).model_dump(mode="json"))

    return run_f


def agent_factory(
    spec: str, suite_env: str, strategy: str = "zero-shot"
) -> Callable[[], LensAgent] | None:
    """A Lens agent factory for ablation, or None when the agent cannot be re-run."""
    kind, _, rest = spec.partition(":")
    if kind == "python" and rest:
        return lambda: _python_agent(rest, suite_env, strategy)
    if kind == "scripted" and rest:
        made = _scripted_agent(rest, suite_env)
        if made is None:
            return None
        fixed = made
        return lambda: fixed
    return None


@dataclass(frozen=True)
class Rebuilt:
    recording: Recording
    same_world: bool  # the Lens trace head equals the graded trace head
    submit_reconstructed: bool  # the submit was not a tool call; an honest one was added


def rebuild(rec: ItemRecord, ad: Adapter) -> Rebuilt:
    s = LensSession(
        ad, rec.item.seed, salt=None, case_type=rec.item.case_type, agent=rec.play.agent
    )
    for c in rec.play.calls:
        if s.closed:
            break
        args = c.get("args")
        with contextlib.suppress(EpisodeError):
            s.call(str(c["tool"]), args if isinstance(args, Mapping) else None)
    reconstructed = False
    if not s.closed:
        if rec.outcome.submitted:
            s.submit()
            reconstructed = True
        else:
            s.ep.lapse("not_submitted")
    r = s.recording()
    return Rebuilt(r, r.trace_head == rec.outcome.trace_head, reconstructed)


@dataclass(frozen=True)
class LensRun:
    analyses: tuple[EpisodeAnalysis, ...]
    scenario_ids: tuple[str, ...]
    skipped_envs: tuple[str, ...]  # suite environments Lens has no adapter for
    ablation: str  # "run" | "not run (<why>)"
    same_world: int  # recordings whose trace head matched the graded episode
    reconstructed_submits: int
    errors: tuple[str, ...]


def analyse_records(
    recs: Sequence[ItemRecord],
    agent_spec: str,
    *,
    strategy: str = "zero-shot",
    limit: int | None = 60,
    ablation: bool = True,
    max_ablation_evidence: int = 4,
) -> LensRun:
    """Analyse up to `limit` records (round-robin over environments, plan order)."""
    by_env: dict[str, list[ItemRecord]] = {}
    skipped: set[str] = set()
    for r in recs:
        if lens_env(r.item.env) is None:
            skipped.add(r.item.env)
            continue
        by_env.setdefault(r.item.env, []).append(r)
    order: list[ItemRecord] = []
    queues = [list(v) for _, v in sorted(by_env.items())]
    while any(queues) and (limit is None or len(order) < limit):
        for q in queues:
            if q and (limit is None or len(order) < limit):
                order.append(q.pop(0))
    out: list[EpisodeAnalysis] = []
    ids: list[str] = []
    errors: list[str] = []
    same = recon = 0
    can_ablate = ablation and agent_spec.partition(":")[0] in ("python", "scripted")
    for r in order:
        name = lens_env(r.item.env)
        assert name is not None
        ad = lens_adapter(name)
        try:
            rb = rebuild(r, ad)
            fac = agent_factory(agent_spec, r.item.env, strategy) if can_ablate else None
            a = analyze(
                ad,
                rb.recording,
                agent=fac,
                replay=True,
                ablation=fac is not None,
                max_ablation_evidence=max_ablation_evidence,
            )
        except Exception as exc:  # one bad episode must not sink the report
            errors.append(f"{r.item.scenario_id}: {type(exc).__name__}: {exc}"[:300])
            continue
        same += rb.same_world
        recon += rb.submit_reconstructed
        out.append(a)
        ids.append(r.item.scenario_id)
    kind = agent_spec.partition(":")[0]
    if not ablation:
        why = "not run (disabled)"
    elif kind in ("python", "scripted"):
        why = "run"
    else:
        why = "not run (the agent is a hosted model or remote endpoint; each ablation is a re-run)"
    return LensRun(
        analyses=tuple(out),
        scenario_ids=tuple(ids),
        skipped_envs=tuple(sorted(skipped)),
        ablation=why,
        same_world=same,
        reconstructed_submits=recon,
        errors=tuple(errors),
    )


__all__ = [
    "LensRun",
    "LensToolSession",
    "Rebuilt",
    "agent_factory",
    "analyse_records",
    "lens_env",
    "rebuild",
]
