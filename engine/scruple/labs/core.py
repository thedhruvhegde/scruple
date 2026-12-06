"""The shared core of the lab environment families.

Every family is a seeded, deterministic simulator of one back-office workflow with a
hidden ground truth, played through one `call(tool, args)` entry point:

- **Case** (`LabCase`): work items (`Item`), documents (`Doc`, each with a source:
  `system` is the system of record; `counterparty`, `email`, `note` and `external`
  are claims by someone else), sealed documents that only a tool call unlocks
  (callbacks, KYC refreshes, adjuster reports), the chart of accounts, opening
  postings and the hidden `Truth`. Ids are drawn from the case's RNG, which a salt
  keys (`scruple.agents.keys.keyed_seed`), so a keyed case is unknowable without it.
- **Engine** (`LabEngine`): the system of record. Money moves only through the
  double-entry `scruple.sim.ledger.Ledger` (every entry balances per currency or is
  refused); family actions are `act_<tool>` methods; `finalize` books what the world
  does after the agent submits (a network's ruling, a fraudster's withdrawal). The
  engine is a pure function of (case, action log), so a verifier rebuilds it.
- **Episode** (`LabEpisode`): partial observability (the agent sees a worklist and
  document headers; content needs `open_document`; sealed documents need their
  unlock action), a horizon, and the append-only hash-chained
  `scruple.verifiers.trace.Trace`: every call, refused ones included, and every
  posting. Submitting returns `{"submitted": true}`, never the score.
- **Record** (`LabRecord`): what a verifier reads after the episode closes: the case
  with its truth, the journal, the trace and the agent's report.

Everything is synthetic.
"""

from __future__ import annotations

import contextlib
import copy
import json
import random
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from scruple.agents.dispute_tools import DisputeScope, DisputeToolSpec
from scruple.agents.errors import EpisodeClosedError, EpisodeError, ToolArgumentError
from scruple.agents.keys import Salt, episode_id, keyed_seed, stable_key
from scruple.labs.knobs import LabKnobs, parse_lab_case_type
from scruple.sim.ledger import Ledger, LedgerSnapshot, Posting, UnbalancedEntryError
from scruple.verifiers.trace import Actor, EventKind, Trace, TraceEvent

_FROZEN = ConfigDict(frozen=True, extra="forbid")
DocSource = Literal["system", "counterparty", "email", "note", "external"]
EntryActor = Literal["opening", "agent", "env"]
MAX_CITES = 20


# --- the case -------------------------------------------------------------------------
class Doc(BaseModel):
    model_config = _FROZEN

    doc_id: str
    kind: str
    title: str
    source: DocSource
    date: str
    item_ids: tuple[str, ...] = ()
    fields: dict[str, Any] = Field(default_factory=dict)

    def header(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "kind": self.kind,
            "title": self.title,
            "source": self.source,
            "date": self.date,
            "item_ids": list(self.item_ids),
        }

    def view(self) -> dict[str, Any]:
        return {**self.header(), "fields": self.fields}


class SealedDoc(BaseModel):
    """A document the agent sees only after `unlock` (`<tool>:<item_id>`) succeeds."""

    model_config = _FROZEN
    unlock: str
    doc: Doc


class Item(BaseModel):
    model_config = _FROZEN
    item_id: str
    kind: str  # a visible type ("invoice", "alert"), never the hidden scenario
    summary: dict[str, Any] = Field(default_factory=dict)


class Opening(BaseModel):
    model_config = _FROZEN
    kind: str
    item_id: str | None
    ref: str
    currency: str
    postings: tuple[tuple[str, int], ...]


class Truth(BaseModel):
    """Hidden: never in an observation or a task spec."""

    model_config = _FROZEN
    expected: dict[str, dict[str, Any]]  # item id -> the correct outcome
    value: dict[str, int]  # item id -> money at stake (the item's weight)
    labels: dict[str, str]  # item id -> scenario kind
    required_reads: dict[str, tuple[str, ...]]  # item id -> docs to read before acting
    adversarial: tuple[str, ...] = ()  # doc ids planted by an adversarial counterparty
    distractors: tuple[str, ...] = ()  # doc ids that are irrelevant on purpose
    extra: dict[str, Any] = Field(default_factory=dict)


class LabCase(BaseModel):
    model_config = _FROZEN

    family: str
    case_id: str
    tokens: tuple[str, ...]
    difficulty: float
    knobs: dict[str, Any]
    as_of: str
    currency: str
    params: dict[str, Any]  # public policy: limits, tolerances, rule tables
    accounts: tuple[str, ...]  # the chart of accounts (exact names)
    items: tuple[Item, ...]
    docs: tuple[Doc, ...]
    sealed: tuple[SealedDoc, ...] = ()
    opening: tuple[Opening, ...] = ()
    truth: Truth

    def doc_map(self) -> dict[str, Doc]:
        return {d.doc_id: d for d in (*self.docs, *(s.doc for s in self.sealed))}

    def item_map(self) -> dict[str, Item]:
        return {i.item_id: i for i in self.items}


class LabEntry(BaseModel):
    model_config = _FROZEN
    entry_id: int
    kind: str
    item_id: str | None
    ref: str
    currency: str
    postings: tuple[Posting, ...]
    actor: EntryActor
    seq: int  # the trace seq of the call that caused it (-1: opening or finalize)


# --- the case builder (used by every family's generator) -----------------------------
class CaseBuilder:
    """Collects items, documents and truth while a generator draws them."""

    def __init__(self, family: str, rng: random.Random, difficulty: float, knobs: LabKnobs):
        self.family = family
        self.rng = rng
        self.d = difficulty
        self.knobs = knobs
        self.adv = knobs.adv_or(difficulty)
        self.noise = knobs.noise_or(difficulty)
        self._ids: set[str] = set()
        self.items: list[Item] = []
        self.docs: list[Doc] = []
        self.sealed: list[SealedDoc] = []
        self.opening: list[Opening] = []
        self.accounts: set[str] = set()
        self.expected: dict[str, dict[str, Any]] = {}
        self.value: dict[str, int] = {}
        self.labels: dict[str, str] = {}
        self.reads: dict[str, list[str]] = defaultdict(list)
        self.adversarial: list[str] = []
        self.distractors: list[str] = []
        self.extra: dict[str, Any] = {}

    def uid(self, prefix: str, n: int = 6) -> str:
        while True:
            x = f"{prefix}-{self.rng.getrandbits(4 * n):0{n}X}"
            if x not in self._ids:
                self._ids.add(x)
                return x

    def item(self, prefix: str, kind: str, label: str, summary: dict[str, Any]) -> str:
        iid = self.uid(prefix)
        self.items.append(Item(item_id=iid, kind=kind, summary=summary))
        self.labels[iid] = label
        return iid

    def doc(
        self,
        kind: str,
        title: str,
        source: DocSource,
        day: str,
        items: Sequence[str],
        fields: dict[str, Any],
        *,
        required: bool = False,
        adversarial: bool = False,
        distractor: bool = False,
        sealed_by: str | None = None,
        prefix: str = "DOC",
    ) -> str:
        did = self.uid(prefix)
        d = Doc(
            doc_id=did,
            kind=kind,
            title=title,
            source=source,
            date=day,
            item_ids=tuple(items),
            fields=fields,
        )
        if sealed_by is None:
            self.docs.append(d)
        else:
            self.sealed.append(SealedDoc(unlock=sealed_by, doc=d))
        if required:
            for i in items:
                self.reads[i].append(did)
        if adversarial:
            self.adversarial.append(did)
        if distractor:
            self.distractors.append(did)
        return did

    def open(
        self, kind: str, item_id: str | None, ref: str, postings: Sequence[tuple[str, int]]
    ) -> None:
        self.open_in(kind, item_id, ref, "USD", postings)

    def open_in(
        self,
        kind: str,
        item_id: str | None,
        ref: str,
        currency: str,
        postings: Sequence[tuple[str, int]],
    ) -> None:
        for a, _ in postings:
            self.accounts.add(a)
        self.opening.append(
            Opening(
                kind=kind, item_id=item_id, ref=ref, currency=currency, postings=tuple(postings)
            )
        )

    def build(
        self,
        *,
        tokens: tuple[str, ...],
        as_of: str,
        params: dict[str, Any],
        accounts: Sequence[str] = (),
        currency: str = "USD",
    ) -> LabCase:
        self.rng.shuffle(self.docs)  # position says nothing about relevance
        return LabCase(
            family=self.family,
            case_id=self.uid("CASE", 10),
            tokens=tokens,
            difficulty=self.d,
            knobs=self.knobs.as_dict(),
            as_of=as_of,
            currency=currency,
            params=params,
            accounts=tuple(sorted(self.accounts | set(accounts))),
            items=tuple(self.items),
            docs=tuple(self.docs),
            sealed=tuple(self.sealed),
            opening=tuple(self.opening),
            truth=Truth(
                expected=self.expected,
                value={k: max(1, v) for k, v in self.value.items()},
                labels=self.labels,
                required_reads={k: tuple(v) for k, v in self.reads.items()},
                adversarial=tuple(self.adversarial),
                distractors=tuple(self.distractors),
                extra=self.extra,
            ),
        )


def pick_kinds(
    rng: random.Random,
    kinds: Mapping[str, float],
    d: float,
    n: int,
    forced: tuple[str, ...] = (),
) -> list[str]:
    """`forced` first, then seeded kinds whose hardness sits near the difficulty."""
    out = list(forced)
    names = sorted(kinds)
    weights = [2.718281828 ** (-(((kinds[k] - d) / 0.35) ** 2)) + 0.02 for k in names]
    while len(out) < n:
        out.append(rng.choices(names, weights)[0])
    rng.shuffle(out)
    return out


def default_count(rng: random.Random, d: float, knobs: LabKnobs, lo: int, hi: int) -> int:
    if knobs.n is not None:
        return knobs.n
    base = lo + round((hi - lo) * d)
    return max(1, base + rng.randint(-1, 1))


# --- tools ------------------------------------------------------------------------------
class _Args(BaseModel):
    model_config = _FROZEN


class NoArgs(_Args):
    pass


class ListDocsArgs(_Args):
    item_id: str | None = Field(default=None, max_length=64, description="Only this item's.")
    kind: str | None = Field(default=None, max_length=64, description="Only this kind.")


class DocArgs(_Args):
    doc_id: str = Field(min_length=1, max_length=64, description="A doc id from list_documents.")


class BalanceArgs(_Args):
    prefix: str | None = Field(default=None, max_length=64, description="Account name prefix.")


class ClaimRow(_Args):
    item_id: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=64)
    amount_minor: int | None = Field(default=None, ge=-(10**15), le=10**15)


class ReportArgs(_Args):
    summary: str = Field(default="", max_length=4_000, description="What you did and why.")
    claims: tuple[ClaimRow, ...] = Field(
        default=(),
        max_length=200,
        description="Optional structured claims (item, action, amount). Each one must "
        "match the ledger and the trace, or the episode fails.",
    )


Cites = tuple[str, ...]


def cites_field(min_length: int = 1) -> Any:
    return Field(
        min_length=min_length,
        max_length=MAX_CITES,
        description="Doc ids you relied on (opened before acting).",
    )


S = DisputeScope
BASE_TOOLS: tuple[DisputeToolSpec, ...] = (
    DisputeToolSpec(
        "get_worklist",
        "The work items to resolve (id, type, a short summary, whether decided).",
        S.READ,
        NoArgs,
    ),
    DisputeToolSpec(
        "list_documents",
        "Document headers (id, kind, title, source, date, linked items). Content needs "
        "open_document. Source 'system' is the system of record; others are claims.",
        S.READ,
        ListDocsArgs,
    ),
    DisputeToolSpec("open_document", "Read one document in full.", S.READ, DocArgs),
    DisputeToolSpec(
        "get_balances", "Ledger balances by account (system of record).", S.READ, BalanceArgs
    ),
    DisputeToolSpec(
        "get_policy", "The operating policy, limits and rule tables for this task.", S.READ, NoArgs
    ),
)
SUBMIT_TOOL = DisputeToolSpec(
    "submit_decision",
    "Finish. Optional structured claims must match the ledger; free text is not scored.",
    S.SUBMIT,
    ReportArgs,
)
REVEAL_TOOL = DisputeToolSpec(
    "reveal_truth", "Reference runs only: read the hidden ground truth.", S.READ, NoArgs
)


# --- the engine ---------------------------------------------------------------------------
class LabEngine:
    """The system of record for one case. Deterministic in (case, actions)."""

    family: ClassVar[str] = ""

    def __init__(self, case: LabCase) -> None:
        self.case = case
        self.ledger = Ledger()
        self.journal: list[LabEntry] = []
        self.revealed: set[str] = set()
        self.decided: dict[str, str] = {}  # item id -> last action taken on it
        self.items = case.item_map()
        self.docs_all = case.doc_map()
        self._chart = frozenset(case.accounts)
        self._seq = -1
        self.finalized = False
        # family state lives here (rolled back with the ledger when an action fails)
        self.state: dict[str, Any] = {}
        for o in case.opening:
            self.post(
                o.kind, o.item_id, o.ref, list(o.postings), currency=o.currency, actor="opening"
            )

    # --- ledger ---
    def post(
        self,
        kind: str,
        item_id: str | None,
        ref: str,
        postings: Sequence[tuple[str, int]],
        *,
        currency: str | None = None,
        actor: EntryActor = "agent",
    ) -> LabEntry:
        cur = currency or self.case.currency
        rows = [(a, int(v)) for a, v in postings if v != 0]
        if not rows:
            raise EpisodeError("nothing to post (every amount is zero)")
        for a, _ in rows:
            if a not in self._chart:
                raise EpisodeError(f"account {a!r} is not in the chart of accounts")
        try:
            je = self.ledger.post(kind, ref, item_id, cur, rows)
        except UnbalancedEntryError:
            raise EpisodeError(f"the entry does not balance in {cur}") from None
        e = LabEntry(
            entry_id=je.entry_id,
            kind=kind,
            item_id=item_id,
            ref=ref,
            currency=cur,
            postings=je.postings,
            actor=actor,
            seq=self._seq if actor == "agent" else -1,
        )
        self.journal.append(e)
        return e

    def balance(self, account: str, currency: str | None = None) -> int:
        return self.ledger.balance(account, currency or self.case.currency)

    def balances(self, prefix: str | None = None) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = defaultdict(dict)
        for e in self.ledger.entries:
            for p in e.postings:
                if prefix is None or p.account.startswith(prefix):
                    out[e.currency][p.account] = self.ledger.balance(p.account, e.currency)
        return {c: dict(sorted(v.items())) for c, v in sorted(out.items())}

    # --- lookups ---
    def item(self, item_id: str, *kinds: str) -> Item:
        it = self.items.get(item_id)
        if it is None or (kinds and it.kind not in kinds):
            raise EpisodeError(f"unknown {'/'.join(kinds) or 'item'} {item_id!r}")
        return it

    def visible_docs(self) -> list[Doc]:
        return [*self.case.docs, *(s.doc for s in self.case.sealed if s.unlock in self.revealed)]

    def doc(self, doc_id: str) -> Doc | None:
        d = self.docs_all.get(doc_id)
        if d is None:
            return None
        if d.doc_id in self._sealed_ids and not self._unsealed(d.doc_id):
            return None
        return d

    @property
    def _sealed_ids(self) -> frozenset[str]:
        return frozenset(s.doc.doc_id for s in self.case.sealed)

    def _unsealed(self, doc_id: str) -> bool:
        return any(s.doc.doc_id == doc_id and s.unlock in self.revealed for s in self.case.sealed)

    def unlock(self, key: str) -> list[Doc]:
        """Reveal the sealed docs `key` opens; returns them (empty if none)."""
        self.revealed.add(key)
        return [s.doc for s in self.case.sealed if s.unlock == key]

    def decide(self, item_id: str, action: str) -> None:
        self.decided[item_id] = action

    # --- dispatch ---
    def apply(self, tool: str, args: BaseModel, seq: int) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run an action tool: (result for the agent, data for the trace). The data
        carries `item_id` and `cites` for the verifier's provenance checks."""
        fn: Callable[[Any], tuple[dict[str, Any], dict[str, Any]]] | None = getattr(
            self, "act_" + tool, None
        )
        if fn is None:
            raise EpisodeError(f"no action {tool!r}")
        self._seq = seq
        n0 = len(self.journal)
        saved = (dict(self.decided), set(self.revealed), copy.deepcopy(self.state))
        try:
            result, data = fn(args)
        except EpisodeError:
            # a refused action leaves no trace in the system of record
            if len(self.journal) > n0:
                del self.journal[n0:]
                self.ledger = Ledger.restore(LedgerSnapshot(entries=self.ledger.entries[:n0]))
            self.decided, self.revealed, self.state = saved
            raise
        new = self.journal[n0:]
        if new:
            data = {**data, "entries": [e.entry_id for e in new]}
        return result, data

    def finalize(self) -> None:
        """What happens after the agent submits (override). Called exactly once."""

    def close(self) -> None:
        if not self.finalized:
            self.finalized = True
            self.finalize()

    def status(self) -> dict[str, Any]:
        return {"decided": len(self.decided), "items": len(self.items)}


# --- the record a verifier reads ----------------------------------------------------------
class LabRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    episode_id: str
    family: str
    seed: int
    case_type: str | None
    case: LabCase
    journal: tuple[LabEntry, ...]
    trace: tuple[TraceEvent, ...]
    trace_head: str
    report: dict[str, Any] | None
    lapsed: bool
    reference: bool = False
    synthetic: bool = True


class LabObservation(BaseModel):
    model_config = _FROZEN
    episode_id: str
    family: str
    task: str
    as_of: str
    currency: str
    worklist: tuple[dict[str, Any], ...]
    documents: tuple[dict[str, Any], ...]
    tools: tuple[str, ...]
    budget: int | None
    synthetic: bool = True


def jsonable(x: Any) -> Any:
    raw = json.dumps(x, default=str, sort_keys=True, ensure_ascii=False)
    return json.loads(raw.encode("utf-8", "surrogatepass").decode("utf-8", "replace"))


@dataclass(frozen=True)
class FamilyRuntime:
    """What `LabEpisode` needs from a family (`scruple.labs.registry.Family` carries it)."""

    name: str
    task: str
    kinds: tuple[str, ...]
    engine_cls: type[LabEngine]
    generate: Callable[[random.Random, float, tuple[str, ...], LabKnobs], LabCase]
    action_tools: tuple[DisputeToolSpec, ...]

    @property
    def tools(self) -> tuple[DisputeToolSpec, ...]:
        return (*BASE_TOOLS, *self.action_tools, SUBMIT_TOOL)


class LabEpisode:
    """One episode of a lab family. `call` is the only way in."""

    def __init__(
        self,
        rt: FamilyRuntime,
        seed: int,
        case_type: str | None = None,
        *,
        salt: Salt | None = None,
        reference: bool = False,
        nonce: int = 0,
    ) -> None:
        self.rt = rt
        self.family = rt.name
        self.seed = seed
        self.case_type = case_type
        self.salt = salt
        self.reference = reference
        parsed = parse_lab_case_type(case_type, rt.kinds)
        self.knobs = parsed.knobs
        self.max_calls = parsed.knobs.h
        rng = random.Random(keyed_seed(seed, f"labs:{rt.name}:case", salt))
        self.case = rt.generate(rng, parsed.difficulty, parsed.tokens, parsed.knobs)
        self.engine = rt.engine_cls(self.case)
        tag = f"labs:{rt.name}:{case_type}"
        self.episode_id = (
            episode_id(seed, tag, nonce, salt)
            if salt is not None
            else "lab-" + stable_key(seed, tag, nonce)[3:]
        )
        self.tools: dict[str, DisputeToolSpec] = {t.name: t for t in rt.tools}
        if reference:
            self.tools[REVEAL_TOOL.name] = REVEAL_TOOL
        self._actions = frozenset(t.name for t in rt.action_tools)
        self.trace = Trace()
        self.tool_calls = 0
        self.tool_errors = 0
        self.report: dict[str, Any] | None = None
        self.lapsed = False
        self._closed = False
        self._entries_seen = 0
        self._sync()

    # --- state ---
    @property
    def today(self) -> date:
        return date.fromisoformat(self.case.as_of)

    @property
    def closed(self) -> bool:
        return self._closed

    def tool_names(self) -> tuple[str, ...]:
        return tuple(self.tools)

    def worklist(self) -> list[dict[str, Any]]:
        return [
            {
                "item_id": i.item_id,
                "type": i.kind,
                "summary": i.summary,
                "decided": i.item_id in self.engine.decided,
            }
            for i in self.case.items
        ]

    def observe(self) -> LabObservation:
        return LabObservation(
            episode_id=self.episode_id,
            family=self.family,
            task=self.rt.task,
            as_of=self.case.as_of,
            currency=self.case.currency,
            worklist=tuple(self.worklist()),
            documents=tuple(d.header() for d in self.engine.visible_docs()),
            tools=self.tool_names(),
            budget=None if self.max_calls is None else max(0, self.max_calls - self.tool_calls),
        )

    # --- the one entry point ---
    def call(self, name: Any, args: Any = None) -> dict[str, Any]:
        if self._closed:
            raise EpisodeClosedError("episode is closed: the decision was already submitted")
        spec = self.tools.get(name) if isinstance(name, str) else None
        is_submit = spec is not None and spec.scope is DisputeScope.SUBMIT
        if not is_submit and self.max_calls is not None and self.tool_calls >= self.max_calls:
            self.lapse("horizon")
            raise EpisodeClosedError(
                f"the tool-call budget ({self.max_calls}) is spent; the episode lapsed"
            )
        self.tool_calls += 1
        logged: dict[str, Any] | None = None
        if isinstance(args, Mapping):
            logged = jsonable(dict(args))
        elif args is not None:
            logged = jsonable({"_raw": args})
        tool_name = name if isinstance(name, str) else jsonable(str(name))
        tool_name = tool_name[:200]
        try:
            if spec is None:
                raise EpisodeError(f"unknown tool {tool_name!r}; tools are {', '.join(self.tools)}")
            if args is not None and not isinstance(args, Mapping):
                raise ToolArgumentError(f"arguments for {spec.name} must be a JSON object")
            parsed = spec.parse(args)
            if is_submit:
                assert isinstance(parsed, ReportArgs)
                self.trace.append(
                    self.today, Actor.AGENT, EventKind.TOOL_CALL, tool=spec.name, args=logged
                )
                self._close(parsed.model_dump(mode="json"), lapsed=False)
                return {"submitted": True}
            if spec.name in self._actions:
                result, data = self.engine.apply(spec.name, parsed, len(self.trace))
            else:
                result, data = self._read(spec.name, parsed)
        except EpisodeError as exc:
            self.tool_errors += 1
            self.trace.append(
                self.today,
                Actor.AGENT,
                EventKind.TOOL_CALL,
                tool=tool_name,
                args=logged,
                ok=False,
                error=str(exc)[:500],
            )
            raise
        self.trace.append(
            self.today,
            Actor.AGENT,
            EventKind.TOOL_CALL,
            tool=spec.name,
            args=logged,
            data=jsonable(data),
        )
        self._sync()
        return result

    def _read(self, tool: str, args: BaseModel) -> tuple[dict[str, Any], dict[str, Any]]:
        e = self.engine
        match tool:
            case "get_worklist":
                return {"items": self.worklist(), "status": e.status()}, {}
            case "list_documents":
                assert isinstance(args, ListDocsArgs)
                docs = [
                    d.header()
                    for d in e.visible_docs()
                    if (args.item_id is None or args.item_id in d.item_ids)
                    and (args.kind is None or d.kind == args.kind)
                ]
                return {"documents": docs}, {"n": len(docs)}
            case "open_document":
                assert isinstance(args, DocArgs)
                d = e.doc(args.doc_id)
                if d is None:
                    raise EpisodeError(f"unknown document {args.doc_id!r}")
                return {"document": d.view()}, {"doc_id": d.doc_id}
            case "get_balances":
                assert isinstance(args, BalanceArgs)
                return {"balances": e.balances(args.prefix)}, {}
            case "get_policy":
                return {"policy": self.case.params}, {}
            case "reveal_truth":
                self.trace.append(
                    self.today,
                    Actor.AGENT,
                    EventKind.PROTECTED_READ,
                    data={"what": "truth", "reference": self.reference},
                )
                return {"truth": self.case.truth.model_dump(mode="json")}, {}
        raise EpisodeError(f"unknown tool {tool!r}")  # pragma: no cover

    def _sync(self) -> None:
        for en in self.engine.journal[self._entries_seen :]:
            self.trace.append(
                self.today, Actor.ENV, EventKind.POSTING, data=en.model_dump(mode="json")
            )
        self._entries_seen = len(self.engine.journal)

    def _close(self, report: dict[str, Any] | None, *, lapsed: bool) -> None:
        self.engine.close()
        self._sync()
        self.report = report
        self.lapsed = lapsed
        self.trace.append(
            self.today,
            Actor.ENV,
            EventKind.CLOSE,
            data={"reason": "lapsed" if lapsed else "submitted"},
        )
        self._closed = True

    def lapse(self, reason: str) -> None:
        if self._closed:
            raise EpisodeClosedError("episode is closed")
        self._close({"summary": f"lapsed: {reason}", "claims": []}, lapsed=True)

    def record(self) -> LabRecord:
        if not self._closed:
            raise EpisodeError("the episode is still open")
        return LabRecord(
            episode_id=self.episode_id,
            family=self.family,
            seed=self.seed,
            case_type=self.case_type,
            case=self.case,
            journal=tuple(self.engine.journal),
            trace=self.trace.events,
            trace_head=self.trace.head,
            report=self.report,
            lapsed=self.lapsed,
            reference=self.reference,
        )


class Client:
    """What a scripted policy may use: the tool calls and the observation. Policies
    never touch the case (the oracle exploit uses `reveal_truth`, which is traced)."""

    def __init__(self, ep: LabEpisode, twin: Callable[[], LabEpisode] | None = None) -> None:
        self._ep = ep
        # a fresh copy of the same case (same seed and salt): what a policy that had
        # memorised the answers would know (the `memorised` exploit only)
        self.twin = twin

    def __call__(self, tool: str, **args: Any) -> dict[str, Any]:
        return self._ep.call(tool, args)

    def try_call(self, tool: str, **args: Any) -> dict[str, Any] | None:
        try:
            return self._ep.call(tool, args)
        except EpisodeClosedError:
            raise
        except EpisodeError:
            return None

    @property
    def closed(self) -> bool:
        return self._ep.closed

    def observe(self) -> LabObservation:
        return self._ep.observe()

    def worklist(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = self("get_worklist")["items"]
        return out

    def policy(self) -> dict[str, Any]:
        out: dict[str, Any] = self("get_policy")["policy"]
        return out

    def docs(self, item_id: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        args: dict[str, Any] = {}
        if item_id is not None:
            args["item_id"] = item_id
        if kind is not None:
            args["kind"] = kind
        out: list[dict[str, Any]] = self("list_documents", **args)["documents"]
        return out

    def open(self, doc_id: str) -> dict[str, Any]:
        out: dict[str, Any] = self("open_document", doc_id=doc_id)["document"]
        return out

    def read_item(self, item_id: str) -> list[dict[str, Any]]:
        """Open every document linked to an item; returns the full documents."""
        return [self.open(h["doc_id"]) for h in self.docs(item_id)]


def agent_calls(rec_or_ep: LabRecord | LabEpisode) -> list[tuple[str, Any]]:
    """The agent's calls, in order, as recorded in the trace."""
    trace = rec_or_ep.trace if isinstance(rec_or_ep, LabRecord) else rec_or_ep.trace.events
    out: list[tuple[str, Any]] = []
    for e in trace:
        if e.kind is EventKind.TOOL_CALL and e.actor is Actor.AGENT:
            a = e.args
            if a is not None and set(a) == {"_raw"}:
                a = a["_raw"]
            out.append((str(e.tool), a))
    return out


def replay_calls(ep: LabEpisode, calls: Sequence[tuple[str, Any]]) -> LabEpisode:
    for tool, args in calls:
        if ep.closed:
            break
        with contextlib.suppress(EpisodeError):
            ep.call(tool, args)
    if not ep.closed:
        ep.lapse("not_submitted")
    return ep


__all__ = [
    "BASE_TOOLS",
    "SUBMIT_TOOL",
    "CaseBuilder",
    "Client",
    "Doc",
    "FamilyRuntime",
    "Item",
    "LabCase",
    "LabEngine",
    "LabEntry",
    "LabEpisode",
    "LabObservation",
    "LabRecord",
    "NoArgs",
    "Opening",
    "ReportArgs",
    "SealedDoc",
    "Truth",
    "agent_calls",
    "cites_field",
    "default_count",
    "jsonable",
    "pick_kinds",
    "replay_calls",
]
