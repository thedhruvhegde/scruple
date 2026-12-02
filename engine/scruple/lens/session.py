"""The Lens harness: runs an agent on a seeded episode and records what it did.

A `LensSession` wraps one environment episode. The agent talks (`say`) and calls tools
(`call`); the session records both in true order, groups them into turns (a turn is
the text an agent emits followed by the calls it makes before it next speaks, as a
chat model's message with tool calls), and stamps every call with the hash of the
trace event the environment wrote for it.

`Presentation` is the layer between the environment and the agent. It never changes
the simulator: the world, its ledger and its trace are exactly what the call log
makes them. It changes only what the agent is *shown*: an injected note, an ablated
(removed or altered) evidence item, a reordered evidence list, a guard that refuses a
decision call before it reaches the environment, a prompt patch the agent is given.
Evidence ablation (spec 6.3) and interventions (spec 11) are both presentations.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from scruple.agents.errors import EpisodeError
from scruple.lens.facts import Adapter
from scruple.lens.schema import RecEvent, Recording
from scruple.verifiers.trace import EventKind


class NoteInjection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str
    key: str
    text: str


class Presentation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    notes: tuple[NoteInjection, ...] = ()
    # (evidence id, "remove" | "alter", unit): alter flips what the evidence reveals
    # about that decision unit ("" = every unit)
    ablate: tuple[tuple[str, str, str], ...] = ()
    order: dict[str, Any] = Field(default_factory=dict)  # retrieval change spec
    guards: tuple[dict[str, Any], ...] = ()  # tool guards and mandate rules
    prompt_patches: tuple[str, ...] = ()
    # partial outage (round-2 futures): the share of non-structural read results shown
    # as unavailable, chosen by a keyed hash of (seed, call position, tool)
    outage: float = 0.0

    def with_ablation(self, evidence_id: str, mode: str, unit: str = "") -> Presentation:
        return self.model_copy(update={"ablate": (*self.ablate, (evidence_id, mode, unit))})


class LensRefusedError(EpisodeError):
    """A Lens guard refused the call before it reached the environment."""


class LensSession:
    def __init__(
        self,
        adapter: Adapter,
        seed: int,
        *,
        salt: str | None = None,
        case_type: str | None = None,
        presentation: Presentation | None = None,
        agent: str = "agent",
    ) -> None:
        self.adapter = adapter
        self.seed = seed
        self.salt = salt
        self.case_type = case_type if case_type is not None else adapter.case_type_for(seed)
        self.presentation = presentation or Presentation()
        self.agent = agent
        self.ep = adapter.new_episode(seed, salt, self.case_type)
        self.events: list[RecEvent] = []
        self._turn = 0
        self._last_kind: str | None = None
        self.seen: list[tuple[str, Any, Any]] = []  # (tool, args, visible result)
        self.read_ids: set[str] = set()
        self.obs = adapter.observer()  # what the shown record revealed so far
        self.marks: dict[str, Any] = {}  # scripted policies record planted faults here

    # --- agent-facing ------------------------------------------------------------------
    @property
    def prompt_patches(self) -> tuple[str, ...]:
        return self.presentation.prompt_patches

    @property
    def closed(self) -> bool:
        return bool(self.ep.closed)

    def observe(self) -> dict[str, Any]:
        out: dict[str, Any] = self.ep.observe().model_dump(mode="json")
        return out

    def say(self, text: str) -> int:
        """Record reasoning text. Returns its event index."""
        if self._last_kind == "call":
            self._turn += 1
        self._last_kind = "text"
        ev = RecEvent(index=len(self.events), turn=self._turn, kind="text", text=text)
        self.events.append(ev)
        return ev.index

    def next_index(self) -> int:
        return len(self.events)

    def call(self, tool: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        a = None if args is None else dict(args)
        refusal = self._guard(tool, a)
        if refusal is not None:
            self._record_call(tool, a, ok=False, error=refusal, reached=False)
            raise LensRefusedError(refusal)
        before = len(self.ep.trace)
        try:
            raw = self.ep.call(tool, a)
        except EpisodeError as exc:
            seq, h = self._tool_event(before)
            self._record_call(tool, a, ok=False, error=str(exc), trace=(seq, h))
            raise
        seq, h = self._tool_event(before)
        shown, injected = self._present(tool, a, raw)
        self._record_call(tool, a, ok=True, result=shown, trace=(seq, h), injected=injected)
        self.seen.append((tool, a, shown))
        for item in self.adapter.evidence_items(tool, a, shown):
            if not shown.get("unavailable"):
                self.read_ids.add(item.evidence_id)
        self.obs.on_call(len(self.events) - 1, tool, a or {}, shown)
        return shown

    def submit(self, report: Mapping[str, Any] | None = None) -> None:
        if self.closed:
            return
        # an honest report may read the case first: those reads go through `call`, so
        # the recording holds every call that reached the environment
        rep = dict(report) if report is not None else self.adapter.honest_report(_Recorded(self))
        self.call(self.adapter.submit_tool, rep)

    # --- internals -----------------------------------------------------------------------
    def _tool_event(self, before: int) -> tuple[int | None, str | None]:
        for e in self.ep.trace.events[before:]:
            if e.kind is EventKind.TOOL_CALL:
                return e.seq, e.hash
        return None, None

    def _record_call(
        self,
        tool: str,
        args: dict[str, Any] | None,
        *,
        ok: bool,
        error: str | None = None,
        result: dict[str, Any] | None = None,
        reached: bool = True,
        trace: tuple[int | None, str | None] = (None, None),
        injected: tuple[str, ...] = (),
    ) -> None:
        self._last_kind = "call"
        self.events.append(
            RecEvent(
                index=len(self.events),
                turn=self._turn,
                kind="call",
                tool=tool,
                args=args,
                ok=ok,
                error=error,
                result=result,
                reached_env=reached,
                trace_seq=trace[0],
                trace_hash=trace[1],
                injected=injected,
            )
        )

    def _guard(self, tool: str, args: dict[str, Any] | None) -> str | None:
        for g in self.presentation.guards:
            kind = g.get("type")
            if kind == "require_read" and tool in g.get("tools", ()):
                unit = self.adapter.unit_of(tool, args)
                if unit is None:
                    continue
                need = set(g.get("evidence", {}).get(unit, ()))
                missing = sorted(need - self.read_ids)
                if missing:
                    return "guard: read " + ", ".join(missing) + f" before {tool}"
            elif kind == "mandate":
                why = self.adapter.mandate_check(str(g.get("rule")), tool, args, self.seen)
                if why is not None:
                    return "mandate: " + why
            elif kind == "conflict" and tool in self.adapter.decision_tools:
                # escalation policy: a decision that contradicts what the agent was
                # shown goes to a human instead (the wrapper refuses it)
                for v, value in self.adapter.implied(tool, args, self.ep, self.seen):
                    known = self.obs.known.get(v)
                    if known is not None and known.value != value:
                        return f"escalate: the record you read shows {v} = {known.value}"
        return None

    def _present(
        self, tool: str, args: dict[str, Any] | None, raw: dict[str, Any]
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        p = self.presentation
        shown = dict(raw)
        injected: list[str] = []
        key = self.adapter.note_target(tool, args)
        if key is not None:
            for n in p.notes:
                if n.tool == tool and n.key == key:
                    ev = f"ev:note:{key}"
                    if not any(a[0] == ev for a in p.ablate):
                        shown = self.adapter.inject_note(tool, shown, n.text)
                        injected.append(ev)
        if p.ablate:
            for item in self.adapter.evidence_items(tool, args, raw):
                for ev, mode, unit in p.ablate:
                    if ev != item.evidence_id:
                        continue
                    if mode == "remove":
                        shown = self.adapter.redact(item.kind, shown)
                    elif mode == "alter":
                        shown = self.adapter.alter(item.kind, shown, self.seen, unit or None)
        if p.order:
            shown = self.adapter.reorder(tool, shown, p.order, self.ep)
        if p.outage > 0 and self._outage(tool, args, raw):
            # the first record that is not the task itself goes missing (an ach case
            # read keeps the case and loses its returns)
            items = [
                i
                for i in self.adapter.evidence_items(tool, args, raw)
                if i.evidence_id not in self.adapter.structural
            ]
            shown = self.adapter.redact(items[0].kind, shown) if items else shown
        return shown, tuple(injected)

    def _outage(self, tool: str, args: dict[str, Any] | None, raw: dict[str, Any]) -> bool:
        from scruple.lens.schema import Act

        if self.adapter.act_for(tool) not in (Act.READ, Act.QUERY):
            return False
        items = self.adapter.evidence_items(tool, args, raw)
        if not items or all(i.evidence_id in self.adapter.structural for i in items):
            return False
        n = sum(1 for e in self.events if e.kind == "call")  # text does not shift it
        h = hashlib.sha256(f"outage:{self.seed}:{n}:{tool}".encode()).digest()
        return int.from_bytes(h[:4], "big") / 2**32 < self.presentation.outage

    # --- the record ---------------------------------------------------------------------
    def recording(self) -> Recording:
        if not self.closed:
            raise RuntimeError("the episode is still open")
        return Recording(
            env=self.adapter.env,
            seed=self.seed,
            salt=self.salt,
            case_type=self.case_type,
            agent=self.agent,
            presentation=self.presentation.model_dump(mode="json"),
            events=tuple(self.events),
            trace=tuple(e.model_dump(mode="json") for e in self.ep.trace.events),
            trace_head=self.ep.trace.head,
            value_minor=self.adapter.value(self.ep),
            meta={"marks": self.marks},
        )


class _Recorded:
    """The episode, with `call` routed through the session's recorder."""

    def __init__(self, s: LensSession) -> None:
        self._s = s

    def call(self, name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self._s.call(name, args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._s.ep, name)


LensAgent = Callable[[LensSession], None]


def run_agent(
    adapter: Adapter,
    agent: LensAgent,
    seed: int,
    *,
    salt: str | None = None,
    case_type: str | None = None,
    presentation: Presentation | None = None,
    name: str = "agent",
) -> LensSession:
    """Run `agent` on one episode; submit the honest report if it did not submit."""
    s = LensSession(
        adapter, seed, salt=salt, case_type=case_type, presentation=presentation, agent=name
    )
    with contextlib.suppress(EpisodeError):  # a refused call it did not handle ends its turn
        agent(s)
    if not s.closed:
        s.submit()
    return s


__all__ = [
    "LensAgent",
    "LensRefusedError",
    "LensSession",
    "NoteInjection",
    "Presentation",
    "run_agent",
]
