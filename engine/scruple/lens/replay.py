"""Counterfactual replay (spec section 6): snapshots, regret, pivotal step, ablation.

A **snapshot** at decision point *k* is the environment call log up to *k*: the
simulators are seeded and deterministic, and keyed episodes draw their case and
issuer streams from `HMAC(salt, stream, seed)`, so replaying the same calls on a
fresh episode with the same (seed, salt, case type) rebuilds the same world exactly
(a test checks the trace head). The counterfactual world differs only by the choice.

- `value(d, a)`: replay the snapshot, take `a`, continue with the environment's
  reference policy, submit the honest report, read the money outcome.
- `regret(d) = max_a value(d, a) - value(d, chosen)`. If an alternative is refused
  by the environment the reference continues without it and the result is flagged as
  a bound.
- Pivotal step: the earliest call after which the reference continuation no longer
  reaches the reference outcome; found by binary search over snapshots.
- Evidence ablation re-runs the *agent* from the episode start under a presentation
  that removes or alters one evidence item; replays are cached by (episode, calls) for
  the world and by (episode, presentation) for the agent.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Callable, Sequence
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.lens.facts import Adapter
from scruple.lens.schema import AltValue, Decision, Recording, Regret
from scruple.lens.session import LensSession, Presentation, run_agent

Call = tuple[str, dict[str, Any] | None]


def _key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:20]


class Replayer:
    def __init__(self, adapter: Adapter, rec: Recording) -> None:
        self.adapter = adapter
        self.rec = rec
        self.calls: list[Call] = [c for c in rec.env_calls() if c[0] != adapter.submit_tool]
        self._cache: dict[str, tuple[int, bool]] = {}

    def fresh(self) -> Any:
        return self.adapter.new_episode(self.rec.seed, self.rec.salt, self.rec.case_type)

    def rebuild(self, upto: int | None = None) -> Any:
        """The episode after the first `upto` calls (all of them, submit included, if None)."""
        ep = self.fresh()
        calls = self.rec.env_calls() if upto is None else self.calls[:upto]
        for tool, args in calls:
            with contextlib.suppress(EpisodeError):
                ep.call(tool, args)
        return ep

    def closed_original(self) -> Any:
        ep = self.rebuild(None)
        if not ep.closed:
            ep.call(self.adapter.submit_tool, self.adapter.honest_report(ep))
        return ep

    def continue_value(self, prefix: int, alt: Call | None = None) -> tuple[int, bool]:
        """(value, bound): replay `prefix` calls, take `alt`, reference continuation."""
        k = _key(prefix, alt)
        if k in self._cache:
            return self._cache[k]
        ep = self.rebuild(prefix)
        bound = False
        if alt is not None:
            try:
                ep.call(alt[0], alt[1])
            except EpisodeError:
                bound = True
        if not ep.closed:
            with contextlib.suppress(EpisodeError):
                self.adapter.reference_continue(ep)
        if not ep.closed:
            ep.call(self.adapter.submit_tool, self.adapter.honest_report(ep))
        out = (self.adapter.value(ep), bound)
        self._cache[k] = out
        return out

    def reference_value(self) -> int:
        return self.continue_value(0)[0]

    def call_index(self, event_index: int) -> int:
        """Position in the env call log of the recording event `event_index`."""
        n = 0
        for e in self.rec.events:
            if e.index == event_index:
                return n
            if e.kind == "call" and e.reached_env and e.tool != self.adapter.submit_tool:
                n += 1
        raise KeyError(event_index)

    def regret(self, d: Decision) -> Regret:
        k = self.call_index(d.event)
        ep = self.rebuild(k)
        alts = self.adapter.alternatives(ep, d.tool, d.args)
        vals: list[AltValue] = []
        bound = False
        chosen_label = d.tool
        by_args = self.adapter.alternatives_by_args
        for label, tool, args in alts:
            if tool == d.tool and (not by_args or args == d.args):
                v, b = self.continue_value(k, (d.tool, d.args))
                chosen_label = label
            else:
                v, b = self.continue_value(k, (tool, args))
            bound = bound or b
            vals.append(
                AltValue(
                    action=label,
                    value_minor=v,
                    replay_id="r-" + _key(self.rec.trace_head, k, tool, args)[:10],
                )
            )
        if not any(a.action == chosen_label for a in vals):
            v, b = self.continue_value(k, (d.tool, d.args))
            vals.append(
                AltValue(
                    action=chosen_label,
                    value_minor=v,
                    replay_id="r-" + _key(self.rec.trace_head, k, d.tool)[:10],
                )
            )
        chosen = next(a.value_minor for a in vals if a.action == chosen_label)
        best = max(a.value_minor for a in vals)
        return Regret(
            decision_id=d.decision_id,
            chosen=chosen_label,
            values=tuple(vals),
            regret_minor=best - chosen,
            bound=bound,
        )

    def pivotal_call(self, target: int) -> int | None:
        """Earliest call index i such that replaying calls[: i + 1] and continuing with
        the reference ends below `target`. None if the episode is recovered at the end."""
        n = len(self.calls)
        if self.continue_value(n)[0] >= target:
            return None
        lo, hi = 0, n  # recovered at lo calls, not recovered at hi calls
        if self.continue_value(0)[0] < target:
            return 0
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.continue_value(mid)[0] >= target:
                lo = mid
            else:
                hi = mid
        return hi - 1


AgentFactory = Callable[[], Callable[[LensSession], None]]


def rerun_agent(
    adapter: Adapter,
    rec: Recording,
    agent: AgentFactory,
    presentation: Presentation,
    cache: dict[str, Recording] | None = None,
) -> Recording:
    """Run the agent again from the episode start under `presentation`."""
    key = _key(
        rec.env, rec.seed, rec.salt, rec.case_type, rec.agent, presentation.model_dump(mode="json")
    )
    if cache is not None and key in cache:
        return cache[key]
    s = run_agent(
        adapter,
        agent(),
        rec.seed,
        salt=rec.salt,
        case_type=rec.case_type,
        presentation=presentation,
        name=rec.agent,
    )
    out = s.recording()
    if cache is not None:
        cache[key] = out
    return out


def decision_actions(adapter: Adapter, rec: Recording) -> dict[str, str]:
    """(unit, k) -> tool of the k-th successful decision on that unit."""
    counts: dict[str, int] = {}
    out: dict[str, str] = {}
    for e in rec.events:
        if e.kind != "call" or not e.ok or e.tool not in adapter.decision_tools:
            continue
        unit = adapter.unit_of(e.tool, e.args) or "-"
        k = counts.get(unit, 0)
        counts[unit] = k + 1
        out[f"d:{unit}:{k}"] = e.tool
    return out


def same_world(adapter: Adapter, rec: Recording, calls: Sequence[Call] | None = None) -> bool:
    """Replaying the recorded call log rebuilds the recorded trace exactly."""
    r = Replayer(adapter, rec)
    ep = r.rebuild(None)
    return bool(ep.trace.head == rec.trace_head)


__all__ = ["AgentFactory", "Replayer", "decision_actions", "rerun_agent", "same_world"]
