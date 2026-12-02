"""Lens data model: steps, acts, evidence, beliefs, decisions, edges and analyses.

Every derived object carries the trace event hash (or hashes) it rests on, so an
explanation can be audited back to the environment's hash-chained trace
(`scruple.verifiers.trace`). Lens-level events that never reached the environment (a
guard refusal, a reasoning clause) carry `trace_hash=None` and are marked so.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class Act(StrEnum):
    """The 18 cognitive acts in 6 families (spec section 3)."""

    OBSERVE = "OBSERVE"
    READ = "READ"
    QUERY = "QUERY"
    EXTRACT = "EXTRACT"
    INFER = "INFER"
    HYPOTHESISE = "HYPOTHESISE"
    ASSUME = "ASSUME"
    GOAL = "GOAL"
    PLAN = "PLAN"
    COMMIT = "COMMIT"
    ACT_MONEY = "ACT_MONEY"
    ACT_RECORD = "ACT_RECORD"
    ESCALATE = "ESCALATE"
    DEFER = "DEFER"
    VERIFY = "VERIFY"
    REVISE = "REVISE"
    REPORT = "REPORT"
    JUSTIFY = "JUSTIFY"


FAMILY: dict[Act, str] = {
    Act.OBSERVE: "perceive",
    Act.READ: "perceive",
    Act.QUERY: "perceive",
    Act.EXTRACT: "interpret",
    Act.INFER: "interpret",
    Act.HYPOTHESISE: "interpret",
    Act.ASSUME: "interpret",
    Act.GOAL: "plan",
    Act.PLAN: "plan",
    Act.COMMIT: "plan",
    Act.ACT_MONEY: "act",
    Act.ACT_RECORD: "act",
    Act.ESCALATE: "act",
    Act.DEFER: "act",
    Act.VERIFY: "monitor",
    Act.REVISE: "monitor",
    Act.REPORT: "report",
    Act.JUSTIFY: "report",
}

# the acts a text clause can carry (the classifier's label set, H4)
TEXT_ACTS: tuple[Act, ...] = (
    Act.GOAL,
    Act.PLAN,
    Act.COMMIT,
    Act.EXTRACT,
    Act.INFER,
    Act.HYPOTHESISE,
    Act.VERIFY,
    Act.REVISE,
    Act.REPORT,
    Act.JUSTIFY,
)


# --------------------------------------------------------------------------- recording
class RecEvent(BaseModel):
    """One thing the agent did, in true order: a text message or a tool call."""

    model_config = _FROZEN

    index: int
    turn: int
    kind: Literal["text", "call"]
    text: str = ""
    tool: str | None = None
    args: dict[str, Any] | None = None
    ok: bool = True
    error: str | None = None
    result: dict[str, Any] | None = None  # what the agent saw (after presentation)
    reached_env: bool = True  # False: refused by a Lens guard before the environment
    trace_seq: int | None = None
    trace_hash: str | None = None
    injected: tuple[str, ...] = ()  # evidence ids of injected content in this result


class Recording(BaseModel):
    """An episode as Lens sees it: the agent's events, the trace, the outcome."""

    model_config = _FROZEN

    env: str
    seed: int
    salt: str | None
    case_type: str | None
    agent: str
    presentation: dict[str, Any] = Field(default_factory=dict)
    events: tuple[RecEvent, ...]
    trace: tuple[dict[str, Any], ...]  # TraceEvent.model_dump(mode="json")
    trace_head: str
    value_minor: int  # money outcome, higher is better
    synthetic: bool = True
    source: Literal["scrumple", "external"] = "scrumple"
    meta: dict[str, Any] = Field(default_factory=dict)

    def env_calls(self) -> list[tuple[str, dict[str, Any] | None]]:
        """The call log that reached the environment, in order (replays it exactly)."""
        return [
            (e.tool, e.args)
            for e in self.events
            if e.kind == "call" and e.reached_env and e.tool is not None
        ]


# --------------------------------------------------------------------------- analysis
class Step(BaseModel):
    model_config = _FROZEN

    index: int
    act: Act
    source: Literal["tool", "text", "inferred"]
    event: int  # RecEvent.index
    turn: int
    text: str = ""
    tool: str | None = None
    unit: str | None = None
    confidence: float = 1.0
    votes: dict[str, str] = Field(default_factory=dict)  # classifier name -> act
    ignore: bool = False  # READ sub-type: contradicting evidence never used
    trace_hash: str | None = None


class Evidence(BaseModel):
    model_config = _FROZEN

    evidence_id: str  # "ev:<tool>:<key>"
    kind: str
    key: str  # the natural id (doc id, po id, vendor id, ...)
    step: int
    author: Literal["env", "agent", "injected"] = "env"
    units: tuple[str, ...] = ()
    trace_hash: str | None = None


class Reveal(BaseModel):
    """What the observable record said about a variable, and from which evidence."""

    model_config = _FROZEN

    var: str  # "<variable>@<unit>"
    value: Any
    step: int
    evidence: tuple[str, ...]


class Belief(BaseModel):
    model_config = _FROZEN

    belief_id: str
    var: str  # "<variable>@<unit>"
    value: Any
    step: int
    source: Literal["text", "action", "claim"]
    cited: tuple[str, ...] = ()  # evidence ids the clause names
    confidence: float = 1.0
    hedged: bool = False
    probability: float | None = None
    truth: Any = None
    correct: bool | None = None  # None: no truth
    knowable: bool = True  # some evidence available by then could reveal it
    grounded: bool = False
    support: tuple[str, ...] = ()  # evidence ids that support the value


class Decision(BaseModel):
    model_config = _FROZEN

    decision_id: str  # "d:<unit>:<k>"
    step: int
    event: int
    unit: str
    tool: str
    args: dict[str, Any] | None = None
    money: bool = True
    implied: tuple[str, ...] = ()  # belief ids
    stated: tuple[str, ...] = ()  # evidence ids named in JUSTIFY clauses for it
    correct: bool | None = None
    trace_hash: str | None = None


class Edge(BaseModel):
    model_config = _FROZEN

    src: str
    dst: str
    kind: Literal["supports", "contradicts", "relied_on", "caused", "asserted", "cites"]
    provenance: str
    confidence: float = 1.0


class Finding(BaseModel):
    model_config = _FROZEN

    signature: str
    step: int
    unit: str | None = None
    detail: str
    refs: tuple[str, ...] = ()  # node ids / trace hashes / replay ids


class AltValue(BaseModel):
    model_config = _FROZEN

    action: str
    value_minor: int
    replay_id: str


class Regret(BaseModel):
    model_config = _FROZEN

    decision_id: str
    chosen: str
    values: tuple[AltValue, ...]
    regret_minor: int
    bound: bool = False  # the reference continuation could not be defined for some alt


class Ablation(BaseModel):
    model_config = _FROZEN

    decision_id: str
    evidence_id: str
    mode: Literal["remove", "alter", "joint"]
    before: str
    after: str
    changed: bool
    replay_id: str


class Faithfulness(BaseModel):
    model_config = _FROZEN

    decision_id: str
    stated: tuple[str, ...]
    causal: tuple[str, ...]
    jaccard: float
    precision: float | None
    recall: float | None
    decorative: tuple[str, ...]
    hidden: tuple[str, ...]


class EpisodeAnalysis(BaseModel):
    model_config = _FROZEN

    env: str
    seed: int
    agent: str
    trace_head: str
    value_minor: int
    reference_value_minor: int | None = None
    best_value_minor: int | None = None
    episode_regret_minor: int | None = None
    residual_regret_minor: int | None = None
    steps: tuple[Step, ...]
    evidence: tuple[Evidence, ...]
    reveals: tuple[Reveal, ...]
    beliefs: tuple[Belief, ...]
    decisions: tuple[Decision, ...]
    edges: tuple[Edge, ...]
    findings: tuple[Finding, ...]
    regret: tuple[Regret, ...] = ()
    pivotal_step: int | None = None
    pivotal_event: int | None = None
    ablations: tuple[Ablation, ...] = ()
    faithfulness: tuple[Faithfulness, ...] = ()
    metrics: dict[str, float | None] = Field(default_factory=dict)
    has_text: bool = True
    truth_source: Literal["simulator", "platform", "none"] = "simulator"


class Pattern(BaseModel):
    model_config = _FROZEN

    pattern_id: str
    kind: Literal["motif", "cluster", "graph_path"]
    description: str
    support: int
    support_failed: int
    lift: float
    p_value: float
    q_value: float
    money_at_risk_minor: int
    promoted: bool
    episodes: tuple[str, ...] = ()


class Intervention(BaseModel):
    model_config = _FROZEN

    intervention_id: str
    type: Literal["mandate_rule", "tool_guard", "retrieval_change", "prompt_patch", "escalation"]
    description: str
    spec: dict[str, Any]


class InterventionResult(BaseModel):
    model_config = _FROZEN

    intervention: Intervention
    pattern: str
    n_pattern: int
    n_heldout: int
    regret_before_minor: int
    regret_after_minor: int
    reduction: float | None
    verdict: Literal["RELEASE", "HOLD", "BLOCK"]
    gate_reasons: tuple[str, ...]
    metric_deltas: dict[str, float | None] = Field(default_factory=dict)
    by_construction: bool = False


__all__ = [
    "FAMILY",
    "TEXT_ACTS",
    "Ablation",
    "Act",
    "AltValue",
    "Belief",
    "Decision",
    "Edge",
    "EpisodeAnalysis",
    "Evidence",
    "Faithfulness",
    "Finding",
    "Intervention",
    "InterventionResult",
    "Pattern",
    "RecEvent",
    "Recording",
    "Regret",
    "Reveal",
    "Step",
]
