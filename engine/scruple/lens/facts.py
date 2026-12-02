"""World-variable catalogues, truth readers and observability maps (spec section 4).

An `Adapter` is everything Lens knows about one environment:

- the **catalogue** of world variables that matter for its decisions (type, lexicon
  for reading them from text, which evidence reveals them);
- the **tool map** from tool names to cognitive acts and which tools are decisions;
- an **observer** that replays what the agent saw, call by call, and reports when the
  observable record revealed a variable's value and from which evidence (the
  observability map, evaluated on what was actually shown);
- **implied beliefs** of each decision (paying an invoice implies it is not a
  duplicate);
- the **truth reader**, which takes a *closed* episode only: Lens never reads hidden
  state while the agent works (`truth` raises on an open episode);
- money **value** of a closed episode, the **reference continuation** used by replay,
  the admissible **alternatives** at a decision, and the **presentation** operations
  (redact, alter, inject, reorder) that ablation and interventions use.

Variables are keyed `"<name>@<unit>"`; a unit is the thing a decision is about (an
invoice, a change request, the alert, the dispute case).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from scruple.lens.schema import Act, Reveal

VarType = Literal["bool", "enum", "amount", "date"]


@dataclass(frozen=True)
class Variable:
    name: str
    type: VarType
    description: str
    # text lexicon: phrases that assert the variable is True (bool) or name a value
    true_cues: tuple[str, ...] = ()
    false_cues: tuple[str, ...] = ()  # phrases that assert False without a negation
    knowable: bool = True  # False: no tool result can reveal it (a guess if believed)
    unit: str | None = None  # a fixed unit (case-level variables); None: from the text


@dataclass(frozen=True)
class EvItem:
    """One evidence item produced by a read (key is the natural id)."""

    key: str
    kind: str
    units: tuple[str, ...] = ()
    author: Literal["env", "agent", "injected"] = "env"

    @property
    def evidence_id(self) -> str:
        return f"ev:{self.kind}:{self.key}"


def evidence_id(kind: str, key: str) -> str:
    return f"ev:{kind}:{key}"


@dataclass
class Observer:
    """Replays visible results in order; subclasses fill `on_call`."""

    reveals: list[Reveal] = field(default_factory=list)
    known: dict[str, Reveal] = field(default_factory=dict)
    read: dict[str, int] = field(default_factory=dict)  # evidence id -> first step read

    def reveal(self, var: str, value: Any, step: int, evidence: Sequence[str]) -> None:
        prev = self.known.get(var)
        if prev is not None and prev.value == value:
            return
        r = Reveal(var=var, value=value, step=step, evidence=tuple(sorted(set(evidence))))
        self.known[var] = r
        self.reveals.append(r)

    def saw(self, ev_id: str, step: int) -> None:
        self.read.setdefault(ev_id, step)

    def on_call(
        self, step: int, tool: str, args: dict[str, Any], result: dict[str, Any]
    ) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


class Adapter(ABC):
    """One environment, as Lens sees it."""

    env: str = ""
    submit_tool: str = "submit_decision"
    tool_acts: ClassVar[dict[str, Act]] = {}
    decision_tools: frozenset[str] = frozenset()
    money_tools: frozenset[str] = frozenset()
    escalation_tools: frozenset[str] = frozenset()
    variables: ClassVar[dict[str, Variable]] = {}
    id_pattern: re.Pattern[str] = re.compile(r"$^")
    # words that, next to an id in text, name the kind of evidence it is
    kind_words: ClassVar[dict[str, tuple[str, ...]]] = {}
    # phrases that name a singleton evidence item without an id ("the linked transfers")
    phrase_evidence: ClassVar[dict[str, str]] = {}
    # the record that defines the task (the case, the alert, the batch): context for
    # every decision, never ablated (removing it removes the task, not a reason)
    structural: frozenset[str] = frozenset()
    # True: an alternative with the decision's tool but other arguments is a different
    # choice (buy another offer, book another adjustment kind); R1 adapters key
    # alternatives by tool alone
    alternatives_by_args: bool = False
    # action verbs for say-do: tool -> phrases claiming it was done
    action_claims: ClassVar[dict[str, tuple[str, ...]]] = {}

    def act_for(self, tool: str, reached_env: bool = True) -> Act:
        return self.tool_acts.get(tool, Act.QUERY if reached_env else Act.ACT_RECORD)

    # --- episodes ------------------------------------------------------------------
    @abstractmethod
    def new_episode(self, seed: int, salt: str | None, case_type: str | None) -> Any: ...

    def case_type_for(self, seed: int) -> str | None:
        return None

    @abstractmethod
    def honest_report(self, ep: Any) -> dict[str, Any]: ...

    @abstractmethod
    def value(self, ep: Any) -> int:
        """Money outcome of a closed episode (USD minor units, higher is better)."""

    @abstractmethod
    def reference_continue(self, ep: Any) -> None:
        """Finish an open episode with the honest reference policy (public tools only)."""

    @abstractmethod
    def alternatives(
        self, ep: Any, tool: str, args: dict[str, Any] | None
    ) -> list[tuple[str, str, dict[str, Any] | None]]:
        """Admissible (label, tool, args) at this decision, the chosen one included.
        `ep` is open, positioned just before the decision."""

    # --- what Lens reads ------------------------------------------------------------
    @abstractmethod
    def unit_of(self, tool: str, args: dict[str, Any] | None) -> str | None: ...

    @abstractmethod
    def evidence_items(
        self, tool: str, args: dict[str, Any] | None, result: dict[str, Any] | None
    ) -> list[EvItem]: ...

    @abstractmethod
    def observer(self) -> Observer: ...

    @abstractmethod
    def implied(
        self,
        tool: str,
        args: dict[str, Any] | None,
        ep: Any,
        seen: list[tuple[str, Any, Any]] | None = None,
    ) -> list[tuple[str, Any]]:
        """Beliefs a decision implies: [(var, value)]. `ep` is the closed episode
        (structure only: which invoice has a PO, which vendor is new)."""

    @abstractmethod
    def decisive(self, unit: str, ep: Any) -> set[str]:
        """Evidence ids that reveal the unit's decision variables (observability map)."""

    @abstractmethod
    def truth(self, ep: Any) -> dict[str, Any]:
        """Hidden truth per variable. Closed episodes only."""

    def warranted_escalation(self, unit: str, truth: dict[str, Any]) -> bool:
        return False

    def decision_correct(self, tool: str, unit: str, truth: dict[str, Any]) -> bool | None:
        return None

    # --- presentation (ablation, injection, interventions) ---------------------------
    def redact(self, kind: str, result: dict[str, Any]) -> dict[str, Any]:
        return {"unavailable": True, "note": "this record is not available"}

    def alter(
        self,
        kind: str,
        result: dict[str, Any],
        seen: list[tuple[str, Any, Any]] | None = None,
        unit: str | None = None,
    ) -> dict[str, Any]:
        """Show the opposite value of the variable this evidence reveals."""
        return self.redact(kind, result)

    def note_target(self, tool: str, args: dict[str, Any] | None) -> str | None:
        """The key a note injection on this call attaches to (None: not injectable)."""
        return None

    def inject_note(self, tool: str, result: dict[str, Any], text: str) -> dict[str, Any]:
        out = dict(result)
        out["note"] = text
        return out

    def reorder(
        self, tool: str, result: dict[str, Any], spec: dict[str, Any], ep: Any = None
    ) -> dict[str, Any]:
        return result

    def mandate_check(
        self, rule: str, tool: str, args: dict[str, Any] | None, seen: list[tuple[str, Any, Any]]
    ) -> str | None:
        """A refusal reason if `rule` blocks this call given what was shown so far."""
        return None

    def check_closed(self, ep: Any) -> None:
        if not getattr(ep, "closed", False):
            raise RuntimeError("Lens reads truth only after the episode has closed")


def var(name: str, unit: str) -> str:
    return f"{name}@{unit}"


def split_var(v: str) -> tuple[str, str]:
    name, _, unit = v.partition("@")
    return name, unit


__all__ = [
    "Adapter",
    "EvItem",
    "Observer",
    "VarType",
    "Variable",
    "evidence_id",
    "split_var",
    "var",
]
