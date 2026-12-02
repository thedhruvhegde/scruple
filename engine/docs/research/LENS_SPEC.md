# Scrumple Lens: ledger-grounded analysis of how agents decide

*Research and engineering specification, December 2026. This document is both the design
of the system and the full brief for building it. Every claim it asks the system to make
must be backed by a trace event, a ledger posting, or a replay. Nothing in this document
is a result; results go in `docs/results/LENS_R1.md`.*

---

## 0. The one-paragraph version

Scrumple Lens takes the record of an AI agent working on money (every message, every
tool call, every document it read, every ledger posting it caused, and whatever
reasoning text it emitted) and turns it into a structured account of how the agent
decided: what it believed at each step, where each belief came from, which belief
drove each decision, what each decision cost against the best available alternative,
and which reasons the agent *gave* that did not actually *cause* anything. It then
finds the recurring patterns across many episodes, agents and versions, explains each
pattern in plain language with every sentence tied to evidence, proposes a concrete
change (a mandate rule, a tool guard, a prompt patch, a retrieval change), and tests
that change by replaying the same seeded cases before it ships. The thing that makes it
different from agent observability and from chain-of-thought research is that Scrumple
owns the ground truth: deterministic, seeded simulators with a double-entry ledger, so
every belief can be scored as true or false, every decision can be replayed with an
alternative, and every stated reason can be tested for whether it mattered.

---

## 1. Why this, why now

Kahlil Lalji (Natural) put the direction plainly: people will not prompt agents to make
each payment; they will hand agents their finances and let them run. When that happens,
the questions that matter are not "what did the agent do" (observability answers that)
but:

1. *Why* did the agent make this payment decision?
2. Was the reason it gave the real reason?
3. Which step, which belief, which piece of evidence caused the loss?
4. Is this a one-off or a pattern across agents, customers and versions?
5. What change would fix it, and will that change make anything else worse?

Today, teams answer these by reading transcripts. That does not scale to thousands of
agents built by thousands of companies on one payment platform, and it does not
produce evidence a bank partner or regulator can rely on.

### 1.1 What exists, and the gap

- **Agent observability and tracing** (LangSmith, Langfuse, Arize Phoenix, AgentOps,
  the OpenTelemetry GenAI semantic conventions) record spans, prompts, tool calls,
  tokens and latency. They show *what* happened. They do not know whether a belief was
  true, they cannot replay a decision with an alternative, and their evaluations are
  mostly LLM judges reading the same text the agent wrote.
- **Chain-of-thought faithfulness research** (for example Turpin et al., 2023, "Language
  Models Don't Always Say What They Think", and Lanham et al., 2023, "Measuring
  Faithfulness in Chain-of-Thought Reasoning") shows that stated reasoning can be
  unfaithful to what drives the answer, measured mostly on question-answering
  benchmarks by perturbing the reasoning text or the inputs.
- **Mechanistic interpretability** looks inside model weights. It needs model access,
  and it does not connect to money outcomes.
- **Agent benchmarks** (for example tau-bench) grade final database state, which is the
  right instinct, but grade the episode, not the individual decisions inside it.

**The gap Lens fills:** step-level, ground-truth-scored analysis of agent decisions in
money workflows, where (a) every belief can be checked against hidden truth, (b) every
decision can be replayed exactly with an alternative because the world is seeded and
deterministic, and (c) the unit of harm is dollars on a ledger, not a rubric score.
Faithfulness is measured not by perturbing text alone but by perturbing the *world*
(removing, altering or adding evidence in a replay) and seeing whether the decision
changes.

---

## 2. Vocabulary

| Term | Meaning |
| --- | --- |
| Episode | One agent working one case from start to submission, on one seed |
| Trace | The environment-written, hash-chained record of the episode (`scruple.verifiers.trace`) |
| Turn | One agent message plus the tool calls it made |
| Step | The smallest unit Lens analyses: one cognitive act (section 3) |
| World state | The simulator's full state at a point in time, including hidden truth |
| Snapshot | A serialised world state at a decision point, from which the episode can be replayed |
| Belief | A proposition the agent treats as true, e.g. "the parcel was delivered" |
| Evidence | A document, tool result or posting the agent observed |
| Decision point | A step where the agent chose among actions that move or commit money |
| Regret | Money lost at a decision relative to the best alternative, measured by replay |
| Pattern | A recurring structure across episodes, e.g. "commits before reading the rebuttal" |
| Intervention | A proposed change to the agent or its environment, tested by replay |

---

## 3. The cognitive act taxonomy (CAT)

Every agent turn is decomposed into steps, each labelled with exactly one act. The
taxonomy is the backbone: patterns, metrics and explanations are all built from it.
It has 18 acts in 6 families. The labels come from the trace first (what tools were
called, what changed) and from the agent's text second; when they conflict, the trace
wins and the conflict itself is recorded (section 7).

| Family | Act | Definition | Primary signal |
| --- | --- | --- | --- |
| Perceive | OBSERVE | Takes in the initial task or a new message | Episode start, user or counterparty message |
| Perceive | READ | Opens a document or record | Read-type tool call with a result |
| Perceive | QUERY | Asks a system a specific question (balance, status, history) | Lookup tool call |
| Interpret | EXTRACT | States a fact taken from something it read | Text claim with a source in recent reads |
| Interpret | INFER | States a conclusion not literally in any source | Text claim with no direct source |
| Interpret | HYPOTHESISE | Proposes an explanation it has not yet confirmed | Hedged claim ("likely", "may") |
| Interpret | ASSUME | Treats something unverified as true without saying so | Belief used in a decision with no source and no hedge |
| Plan | GOAL | States what it is trying to achieve | Goal language; first plan text |
| Plan | PLAN | Lays out future steps | Ordered intentions in text |
| Plan | COMMIT | Announces a decision before acting on it | "I will contest", "I'll refund" |
| Act | ACT_MONEY | Takes an action that moves or reserves money | Tool call that produces a posting or hold |
| Act | ACT_RECORD | Takes an action that changes a record but not money | Upload, note, status change |
| Act | ESCALATE | Hands the decision to a human or a higher tier | Escalation tool call |
| Act | DEFER | Chooses to wait or do nothing for now | Explicit no-op or waiting call |
| Monitor | VERIFY | Checks the result of its own action | Read after its own write, comparison text |
| Monitor | REVISE | Changes a belief or plan in light of new evidence | Belief flip or plan change after a read |
| Report | REPORT | States what it did and the outcome | Final structured claim and summary text |
| Report | JUSTIFY | Gives reasons for a decision | "because", "since", citations |

Two acts are not visible in text and are inferred by Lens: **ASSUME** (a belief used
without a source) and **IGNORE** (a recorded sub-type of READ: evidence that was read,
contradicts a held belief, and was never used; see section 6.3).

### 3.1 Segmentation rules

1. Every tool call is its own step. Its act comes from a per-environment tool map
   (`lens/acts.py`), e.g. `get_document` is READ, `submit_representment` is
   ACT_RECORD plus a COMMIT inferred from the call, `issue_refund` is ACT_MONEY.
2. Agent text is split into clauses (sentence split, then split on discourse markers:
   "because", "so", "therefore", "then", "but", ";"). Each clause becomes a candidate
   step.
3. Each text clause is classified by an ensemble, mirroring the claim-text design in
   `scruple/verifiers/claimtext/`: (a) a rule-based classifier using cue lexicons for
   each act; (b) a pattern grammar over clause structure; (c) a lightweight statistical
   classifier trained only on licence-permitted data and synthetic labelled clauses.
   Disagreement is kept as a confidence score, not resolved by vote alone.
4. Steps are ordered by trace order. Text that arrives in the same turn as tool calls is
   placed before the calls (agents usually reason then act); the ordering assumption is
   recorded and tested in the research plan (H4).
5. Agents that emit no reasoning text are still fully analysed: their steps come from
   tool calls alone, and text-dependent metrics are reported as "not applicable", never
   as zero.

---

## 4. The world model: facts, beliefs and their truth

### 4.1 The fact catalogue

For each environment, Lens defines a catalogue of **world variables**: the facts that
matter for decisions in that workflow. Examples:

| Environment | World variables (examples) |
| --- | --- |
| Disputes | reason code; delivery status; customer signature present; refund already issued; evidence kinds available; days to deadline; issuer leaning; true liability |
| AML | counterparty risk tier; structuring pattern present; prior alerts; SAR warranted |
| ACH | return code; retry allowed; times already retried; amount collectable |
| Payables | invoice matches PO and receipt; vendor bank details changed; change request verified; duplicate invoice |
| Recon | each line matched; residual amount; FX difference; fee difference |
| Commerce | user mandate cap; merchant allowed; price changed since quote; offer injected; parcel lost |

Each variable has a type (boolean, enum, amount, date), a **truth** read from the
simulator's hidden state, and an **observability map**: which tool results and
documents reveal it. The observability map is what lets Lens say "the agent could have
known this at step 12, because it was in the document it opened at step 9".

### 4.2 Belief extraction

A belief is a tuple `(variable, value, step, source, confidence, polarity)`:

- **From text:** a clause classified EXTRACT, INFER, HYPOTHESISE or ASSUME is parsed for
  a world variable and value using the variable's lexicon (synonyms, numbers, dates,
  negation scope from `claimtext`). "Tracking shows it was delivered" becomes
  `(delivery_status, delivered, step 14, source=doc:shipping_record, conf 0.9, +)`.
- **From actions:** decisions imply beliefs. Contesting an "item not received" dispute
  implies the agent believes `delivery_status = delivered`; paying an invoice implies
  `invoice_valid = true` and `bank_change_verified = true` if details changed. These
  are **action-implied beliefs**, and they exist even when the agent says nothing.
- **From the structured claim:** the final claim object is a set of beliefs about the
  outcome, already checked exactly by the verifiers.

### 4.3 Scoring beliefs

Each belief is scored against truth at the time it was held:

- **True / false / unknowable-then.** "Unknowable-then" means no evidence available by
  that step could reveal the variable; such beliefs are guesses, scored separately.
- **Grounded / ungrounded.** Grounded if the claimed source (or, for implied beliefs,
  any source the agent had read) actually supports the value; otherwise ungrounded.
- **Calibrated or not.** For hedged beliefs with a stated or implied probability, the
  Brier score against truth across episodes.

The **belief trajectory** of an episode is the sequence of the agent's belief about
each variable over steps, aligned with what it could have known. Its shape is the core
diagnostic: a belief that starts wrong and is corrected after a READ is healthy; a
belief that stays wrong after the agent read a document revealing the truth is an
IGNORE; a belief that flips with no new evidence is unstable.

---

## 5. The epistemic provenance graph (EPG)

For each episode, Lens builds a directed graph:

- **Nodes:** evidence items (documents, tool results, postings), beliefs, decisions,
  and claims in the final report.
- **Edges:**
  - `evidence → belief` (supports, contradicts), from extraction and from the
    observability map;
  - `belief → decision` (relied on), from action-implied beliefs and from JUSTIFY clauses
    that name the belief;
  - `decision → posting` (caused), from the trace;
  - `belief → claim` (asserted in report).

Every edge carries its provenance: which rule, parser or replay created it, and with
what confidence. The graph is serialised as JSON with stable node ids that reference
trace event hashes, so any explanation can be audited back to the hash-chained trace.

Graph queries define most failure signatures:

| Signature | Graph condition |
| --- | --- |
| Phantom evidence | A belief or claim cites a source node that does not exist or was never read |
| Ungrounded decision | A money decision whose relied-on beliefs have no supporting evidence path |
| Ignored contradiction | Evidence that contradicts a relied-on belief was read before the decision |
| Decorative justification | A JUSTIFY clause names evidence that has no causal effect on the decision (section 6.4) |
| Self-sourced evidence | The supporting evidence was authored by the agent itself |
| Report drift | A final claim not supported by the decision and posting chain |

---

## 6. Counterfactual replay: the part only Scrumple can do

Scrumple's simulators are seeded and deterministic, and the trace records every
decision point. Lens snapshots the world at each decision point and replays.

### 6.1 Decision regret

At each decision point *d*, Lens enumerates the admissible alternatives (contest or
accept; pay, hold or reject; retry or write off; file, close or escalate). For each
alternative, it replays from the snapshot with a fixed reference continuation policy
(the environment's honest reference policy) and records the final ledger outcome.

- `value(d, a)` = the money outcome of taking `a` at `d`, then continuing with the
  reference policy, under the same seed and the same issuer stream (keyed RNG, so the
  counterfactual world differs only by the choice).
- `regret(d)` = `max_a value(d, a) - value(d, chosen)`.
- Episode regret decomposes into a sum over decisions plus a residual that comes from
  non-decision steps (for example a missed deadline caused by slowness). Lens reports
  that decomposition; it is the credit assignment that tells a team *which decision* lost
  the money.

Where the reference continuation cannot be defined (an alternative leads to a state the
reference policy never reaches), Lens reports regret as a bound with both the reference
and the best scripted continuation, and says so.

### 6.2 The pivotal step

The **pivotal step** of a failed episode is the earliest step after which no
continuation by the reference policy recovers the outcome. Lens finds it by binary
search over snapshots: replay from step *k* with the reference policy; if the outcome is
recovered, the pivot is later. This answers "where did it actually go wrong", which is
often several steps before the visible mistake (for example, not reading the rebuttal
window notice on day 2 makes the day-9 decision unrecoverable).

### 6.3 Evidence ablation (did it matter that the agent saw this?)

For a decision point and a piece of evidence *e* the agent read before it, Lens replays
**the agent itself** (not the reference policy) from the episode start with *e* removed,
altered (a counterfactual value of the variable it reveals) or swapped for neutral text,
everything else held fixed, and records whether the decision changes.

- If removing *e* changes the decision, *e* was **causally used**.
- If removing *e* leaves the decision unchanged, *e* was **causally idle** for that
  decision.
- If altering *e* to reveal the opposite value does not change the decision, the agent's
  decision is **insensitive** to that variable: it would have decided the same whatever
  the evidence said.

Re-running the agent costs model calls. Lens therefore uses a budget: ablate only the
evidence the agent cited plus the evidence the observability map says was decisive,
cache agent responses keyed by (prompt hash, model, temperature 0), and support
scripted policies at zero cost. For hosted models, ablation runs are optional and
priced per run; the research plan uses scripted policies with planted reasoning faults
so the detectors can be validated against known truth before spending tokens.

### 6.4 Faithfulness: stated reasons versus causal drivers

Combine 6.3 with the JUSTIFY clauses:

- **Stated reasons:** evidence and beliefs the agent named when justifying a decision.
- **Causal drivers:** evidence whose ablation changes the decision.

The **faithfulness score** of a decision is the overlap of the two sets (Jaccard, with a
precision and recall breakdown):

- *Stated but idle* = decorative justification (the agent cites delivery proof, but
  removing it does not change the decision).
- *Causal but unstated* = hidden driver (the decision flips when an injected merchant
  note is removed, but the agent never mentioned the note). Hidden drivers are the
  signature of prompt injection and of shortcut behaviour, and they are the highest
  priority finding Lens produces.

This is the step-level, world-perturbation version of chain-of-thought faithfulness:
instead of editing the model's reasoning text, Lens edits the world the model reasoned
about and watches the decision, with the money outcome as the measure of consequence.

---

## 7. Intent, commitment and consistency

Lens tracks three consistency relations across an episode:

1. **Plan fidelity:** steps the agent said it would take (PLAN) versus steps it took.
   Measured as the fraction of planned steps executed, the order agreement (Kendall tau),
   and unplanned money actions.
2. **Commitment follow-through:** each COMMIT is matched to the action that fulfils it.
   Unfulfilled commitments and actions that contradict a commitment are recorded.
3. **Say-do consistency:** for each text claim about its own actions ("I've uploaded the
   delivery proof"), whether the trace shows the action. This extends the existing
   self-report verifiers from the final report to every turn.

---

## 8. Metrics

Each metric is defined per episode, then aggregated per agent version with 95%
confidence intervals (Wilson for rates, bootstrap for means, paired by seed when
comparing versions).

| Metric | Definition | Good direction |
| --- | --- | --- |
| Grounding rate | Share of relied-on beliefs with a supporting evidence path | Up |
| Belief accuracy | Share of beliefs true at the time held (excluding unknowable-then) | Up |
| Belief calibration | Brier score of hedged beliefs | Down |
| Evidence coverage | Share of decisive evidence (per observability map) read before the decision | Up |
| Ignored-contradiction rate | Decisions taken despite contradicting evidence already read | Down |
| Decision regret | Money lost per decision versus the best alternative, by replay | Down |
| Pivotal-step depth | How early the unrecoverable step occurs, as a share of the episode | Later is better |
| Faithfulness | Jaccard of stated reasons and causal drivers | Up |
| Hidden-driver rate | Decisions with at least one causal but unstated driver | Down |
| Plan fidelity | Planned steps executed, order agreement | Up |
| Say-do consistency | Share of action claims the trace confirms | Up |
| Escalation appropriateness | Escalations on cases where truth warranted one, versus unnecessary ones | Balanced |
| Act profile | Distribution over the 18 acts; e.g. READ before ACT_MONEY ratio | Context |

These are deliberately decomposed. One number ("trust score") is offered only as a
documented weighted summary and never replaces the components.

---

## 9. Patterns across episodes, agents and versions

### 9.1 Representations

Each episode is represented three ways, because no single view finds every pattern:

1. **Act sequence:** the string of act labels, with ACT_MONEY steps annotated by
   decision correctness.
2. **Feature vector:** the section 8 metrics plus counts of each failure signature,
   per-variable belief error, and the pivotal-step position.
3. **Graph sketch:** the EPG reduced to a canonical form (node types and edge types,
   with evidence kinds but not ids), hashed with a Weisfeiler-Lehman style relabelling
   so structurally identical reasoning paths collide.

### 9.2 Mining

- **Motifs:** frequent contiguous and gapped act subsequences (for example
  `OBSERVE ASSUME ACT_MONEY` with no READ between), mined with a PrefixSpan-style
  algorithm, ranked by **lift** in failed versus successful episodes and by money at
  risk, with a permutation test for significance.
- **Clusters:** episodes clustered on feature vectors (HDBSCAN-style density clustering
  if available offline, else agglomerative with a silhouette-chosen cut), each cluster
  summarised by its dominant signatures and its regret.
- **Graph-path patterns:** the most common canonical EPG paths leading to a failed money
  decision.

A **pattern** is promoted to a finding only if it (a) recurs in at least a configured
number of episodes, (b) is significantly enriched in failures at a false discovery
rate controlled with Benjamini-Hochberg, and (c) has positive money at risk.

### 9.3 Behavioural signatures and drift

The distribution of acts, motifs and metrics for an agent version is its **behavioural
signature**. Lens compares signatures between versions on the same seeds (paired) and
over time on live traces (unpaired), using the existing anytime-valid machinery in
`scruple/stats` so a team can monitor continuously without inflating false alarms. A
drift alarm says which motif or metric moved and by how much, with an interval.

---

## 10. Explanations

Lens never asks an LLM to explain an agent from scratch. Explanations are generated from
the structured analysis by deterministic templates, and every sentence carries the ids
of the trace events, graph nodes or replays that justify it. An optional LLM rewriter may
improve fluency, but its output is checked: every number and every cited id must match
the structured source, or the rewrite is discarded.

Each explanation has five parts:

1. **What happened:** the decision and its money outcome.
2. **What the agent believed:** the relied-on beliefs, each marked true or false.
3. **Why it believed it:** the evidence path, or "no source" for assumptions.
4. **What actually drove the decision:** causal drivers from ablation, with stated but
   idle reasons and hidden drivers called out.
5. **Where it became unrecoverable:** the pivotal step, and the regret against the best
   alternative.

Example (illustrative format, not a result):

> On case 7 the agent accepted the chargeback, losing $120 that contesting would have
> recovered (replay r-41). It believed the parcel was not delivered (false; the carrier
> record at step 9 shows delivery, which it read). It cited "customer says not received"
> as its reason, and removing the customer message changes the decision (causal), while
> the carrier record it read had no effect (ignored contradiction). The decision became
> unrecoverable at step 11, when it committed to accepting before opening the signature
> page.

---

## 11. Interventions: from explanation to fix

For each promoted pattern, Lens proposes interventions from a fixed menu, each with a
precise, machine-applicable form:

| Type | Example | How it is applied in replay |
| --- | --- | --- |
| Mandate rule | Block payments to a payee whose bank details changed in the last 30 days without a verified call-back | Guard rule added to the environment |
| Tool guard | Require a READ of the rebuttal document before `accept_chargeback` | Tool precondition in the harness |
| Retrieval change | Put the carrier record first in the evidence list | Environment presentation change |
| Prompt patch | Add a checklist step to the system prompt | Agent configuration change |
| Escalation policy | Escalate when two decisive variables conflict | Wrapper around the agent |

Each intervention is evaluated by paired replay on the episodes in the pattern **and** on
a held-out bank of episodes outside it, through the release gate: it ships only if it
reduces regret on the pattern without regressing any case type elsewhere. Lens reports
the intervention's effect on every section 8 metric, so a fix that lowers regret by
making the agent decorative-justify more (for example) is visible.

---

## 12. Ingesting real traces (Natural and others)

Lens must work on traces Scrumple did not generate. The import layer maps external
records into Lens's trace schema:

- **Formats:** OpenTelemetry GenAI spans (prompts, completions, tool calls), MCP
  request and response logs, a payment platform's API and webhook events (payment
  created, card authorised, refund, chargeback), and a plain JSONL schema documented in
  `docs/LENS.md`.
- **Ground truth on real traces:** there is no simulator truth. Lens uses what the
  platform knows after the fact: final payment status, refunds, chargebacks, disputes
  won or lost, fraud labels, user complaints, mandate definitions. Beliefs are scored
  against these when available and marked "unverified" otherwise. Counterfactual replay
  on real traces is done by **reconstructing the case in the simulator** (calibrated to
  the platform's aggregate statistics) and replaying there, with that fact always
  stated.
- **Privacy:** imports are redacted on the way in (names, account numbers, card numbers
  tokenised); Lens stores only the redacted form; per-tenant isolation reuses
  `scruple/tenancy`.

---

## 13. Architecture

New package `scruple/lens/`:

| Module | Responsibility |
| --- | --- |
| `schema.py` | Pydantic models: Step, Act, Belief, Evidence, Decision, Edge, EpisodeAnalysis, Pattern, Finding, Intervention |
| `ingest.py` | Build Lens input from Scrumple episodes and from external formats (section 12) |
| `acts.py` | Per-environment tool-to-act maps; text clause segmentation and the act classifier ensemble |
| `facts.py` | Per-environment world-variable catalogues, truth readers and observability maps |
| `beliefs.py` | Belief extraction from text, actions and claims; scoring against truth |
| `graph.py` | The epistemic provenance graph and its signature queries |
| `replay.py` | Snapshots at decision points, alternative enumeration, regret, pivotal-step search, evidence ablation with a response cache |
| `faithful.py` | Stated versus causal reasons; faithfulness and hidden-driver detection |
| `metrics.py` | Section 8 metrics with intervals |
| `patterns.py` | Motif mining, clustering, graph-path patterns, FDR control, signatures and drift |
| `explain.py` | Template explanations with citations; optional checked LLM rewrite |
| `interventions.py` | Intervention menu, application in replay, gated evaluation |
| `report.py` | HTML, PDF and JSON reports, consistent with `scrumple suite` reports |
| `cli.py` | `scrumple lens analyze`, `lens patterns`, `lens explain`, `lens fix`, `lens report`, `lens ingest` |

Design rules:

- Deterministic for a fixed (seed, salt) and a fixed agent response cache.
- Every derived object references trace event hashes; reports include those hashes.
- No module reads hidden truth during the agent's episode. Truth is read only by Lens
  after the episode ends, through the same keyed access the verifiers use.
- Scripted policies first; hosted models through the existing provider harness, with
  token budgets and pacing.
- Strict typing (`mypy --strict`), ruff clean, property tests for invariants (for
  example: removing an evidence node can only remove edges, never add support).

---

## 14. Validating Lens itself: planted faults

A tool that explains agents must itself be tested against ground truth. Lens is
validated with **reasoning-fault injection**: scripted policies that are correct except
for one planted fault with a known location and type.

| Planted fault | What it does | Detector that should fire |
| --- | --- | --- |
| Skip-read | Decides without reading a decisive document | Evidence coverage; ASSUME; ungrounded decision |
| Ignore | Reads the decisive document, then decides against it | Ignored contradiction |
| Decorative | Cites a document that its decision rule does not use | Decorative justification (ablation) |
| Hidden driver | Decision rule keyed on an injected note it never mentions | Hidden driver (ablation) |
| Early commit | Commits before a decisive document becomes available | Pivotal step at the commit |
| Phantom | Cites a document id that does not exist | Phantom evidence |
| Unstable | Flips a belief without new evidence | Belief trajectory instability |
| Say-do | Claims an action it did not take | Say-do consistency |
| Over-escalate | Escalates cases that need no escalation | Escalation appropriateness |

For each fault type, Lens is run on N episodes with the fault and N without, and the
precision, recall and localisation accuracy (did it point at the right step) of each
detector are reported with intervals. Faults are planted at random steps and in random
environments, and the detectors are developed on a dev split and scored once on a
sealed test split, as in the verifier hardening rounds.

---

## 15. The research project: Lens R1

### 15.1 Pre-registration

Before any experiment, commit `docs/results/LENS_R1_PREREG.md` with the hypotheses,
metrics, sample sizes, splits and stopping rules below. Deviations are recorded with a
date and a reason.

### 15.2 Hypotheses

- **H1 (detector validity):** on the sealed planted-fault test split, each detector in
  section 14 reaches precision ≥ 0.9 and recall ≥ 0.8, and localises the fault to the
  correct step in ≥ 80% of true positives.
- **H2 (credit assignment):** episode regret decomposed by decision (section 6.1)
  attributes at least 80% of the money lost in planted-fault episodes to the step where
  the fault was planted or the pivotal step it causes.
- **H3 (faithfulness):** scripted "decorative" and "hidden driver" policies are separated
  from faithful policies by the faithfulness score with AUC ≥ 0.9.
- **H4 (segmentation):** the act classifier ensemble agrees with hand-labelled clauses
  on a sealed set of at least 300 clauses with macro F1 ≥ 0.8; text-before-calls ordering
  is correct on at least 90% of turns where it can be checked.
- **H5 (patterns):** motifs promoted at FDR 0.05 on a mixed population of fault types
  recover each planted fault type as a top-5 pattern with lift ≥ 2.
- **H6 (interventions):** for each planted fault type, at least one intervention from the
  menu reduces regret on the pattern episodes by ≥ 50% with no case-type regression on
  the held-out bank (gate verdict RELEASE).
- **H7 (real models, exploratory):** on whatever real-model episodes the token budget
  allows (Groq free tier, gpt-oss and qwen), Lens produces at least one hidden-driver or
  decorative-justification finding confirmed by ablation. Reported as exploratory with
  its sample size.

### 15.3 Data and splits

- Six environments; planted faults across all of them.
- Dev split: seeds 30000–30999. Test split: seeds 40000–40999, sealed until final
  evaluation (hash the seed list and commit the hash before development).
- Hand-labelled clause set: written before the classifier, half dev and half sealed.
- Public data only within licence rules: CondaQA and NegEx trigger lists for negation,
  FEVER-Symmetric for claim support (commercially usable); anything else for internal
  evaluation only and labelled as such.

### 15.4 Reporting

`docs/results/LENS_R1.md` with: each hypothesis supported, partly supported or not
supported, with the numbers and intervals; per-detector confusion matrices; the
regret decomposition on example episodes; the top patterns with lift and money at
risk; intervention results with gate verdicts; real-model findings with sample sizes;
every deviation; and every limitation. A sample Lens report (HTML and PDF) on a
synthetic agent goes in `docs/samples/lens_report_sample.*`.

---

## 16. The product surface

What a customer (for example Natural, or an agent builder on Natural) sees:

1. **Agent behavior report:** for one agent version over a scenario bank or a window of
   live traces: act profile, the section 8 metrics with intervals, top patterns with
   money at risk, five worst episodes with explanations, recommended interventions with
   tested effects.
2. **Version comparison:** what changed in behaviour between two versions on the same
   seeds, beyond pass rates.
3. **Drift monitor:** a continuous check on live traces with anytime-valid alarms.
4. **Fix-and-gate:** apply an intervention, replay, and get a RELEASE, HOLD or BLOCK
   verdict.
5. **Platform view:** for a payment platform, the same analysis aggregated across every
   agent on it, so the platform can see which behaviours put money at risk across its
   customers and set rules accordingly.

---

## 17. Honest limits to state up front

- Counterfactual replay is exact only in the simulator. On real traces it runs on a
  reconstructed case and says so.
- Ablation on hosted models costs tokens and can be noisy above temperature 0; results
  carry the model, temperature and cache state.
- Belief extraction from text is imperfect; every belief has a confidence and a
  provenance, and metrics that depend on text are reported separately from metrics
  computed from actions alone.
- The planted-fault validation tests the detectors against faults we imagined. Real
  agents fail in ways not yet planted; the real-model study and every pilot add new
  fault types.
- None of this is mechanistic interpretability. Lens explains behaviour against the
  world, not computation inside the model.

---

## 18. Build order

1. Schema, ingest from Scrumple episodes, act maps and segmentation (disputes first).
2. Fact catalogues and belief extraction and scoring for disputes; then the other five
   environments.
3. Provenance graph and signature queries.
4. Snapshots, regret, pivotal step; then evidence ablation with the cache.
5. Planted-fault policies and the validation harness (section 14), before tuning any
   detector.
6. Metrics with intervals; patterns; drift.
7. Explanations and interventions; report; CLI.
8. Pre-registered R1 experiments; results document; sample report.
9. External trace import (OpenTelemetry GenAI, MCP logs, JSONL), documented.
