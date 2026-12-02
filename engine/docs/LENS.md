# Scrumple Lens

Lens turns the record of an agent working on money into a structured account of how
it decided: what it believed at each step and whether that was true, where each
belief came from, which evidence actually drove each decision (by ablation), what
each decision cost against the best alternative (by replay), and which reasons it
gave that caused nothing. The design is `docs/research/LENS_SPEC.md`; round 1 results
are `docs/results/LENS_R1.md`.

Adapters cover all six environments: **disputes** (`DisputeEpisode`), **payables**
and **aml** (round 1), **ach**, **recon** and **commerce** (round 2,
`docs/results/LENS_R2.md`). Round 2 also adds simulated futures
(`scruple/lens/futures.py`), real LLM agents in Lens sessions through Groq with a
prompt-hash response cache (`scruple/lens/llm.py`), and importers for public agent
trajectories: tau-bench, tau2-bench and AgentDojo (`scruple/lens/public.py`).

## Pipeline

| stage | module | what it does |
| --- | --- | --- |
| run and record | `scruple/lens/session.py` | `LensSession` wraps an episode; the agent `say`s and `call`s; every call is stamped with the hash of the trace event the environment wrote for it. `Presentation` changes only what the agent is shown (injected notes, ablated evidence, reordered lists, guards, prompt patches) |
| acts | `scruple/lens/acts.py` | tool calls take their act from the adapter's tool map; text is split into clauses and labelled by a three-reader ensemble (cue lexicon, clause grammar, naive Bayes trained only on synthetic clauses) |
| facts | `scruple/lens/facts.py`, `scruple/lens/envs/*` | world-variable catalogues, observers (what the shown record revealed, when, from which evidence), implied beliefs of decisions, decisive evidence, truth readers (closed episodes only) |
| beliefs | `scruple/lens/beliefs.py` | beliefs from text (lexicon plus NegEx/ConText scope from `scruple.verifiers.claimtext`), from actions, scored true/false, grounded, hedged |
| graph | `scruple/lens/graph.py` | the epistemic provenance graph and its signature queries |
| replay | `scruple/lens/replay.py` | snapshots (call-log prefixes), decision regret, pivotal step (binary search), agent re-runs for ablation, cached |
| faithfulness | `scruple/lens/faithful.py` | remove and alter each candidate record; a contingency pass for overdetermined decisions; decorative justifications and hidden drivers |
| metrics | `scruple/lens/metrics.py` | section 8 metrics per episode (None when not applicable), aggregated with 95% intervals |
| patterns | `scruple/lens/patterns.py` | motifs (permutation test, Benjamini-Hochberg), clusters, graph paths, drift with anytime-valid alarms |
| explanations | `scruple/lens/explain.py` | five-part template explanations, every sentence citing ids; an optional rewriter is kept only if every number and id checks out |
| interventions | `scruple/lens/interventions.py` | mandate rules, tool guards, retrieval changes, prompt patches, escalation policy; replayed and sent through the release gate |
| report | `scruple/lens/report.py` | HTML, PDF and JSON agent behaviour report in the suite report's style |
| ingest | `scruple/lens/ingest.py` | JSONL, OpenTelemetry GenAI spans and MCP logs into a `Recording`, redacted on the way in |

Determinism: for a fixed (seed, salt, case type) and a fixed agent, every replay is
exact (a test replays each environment's call log and compares trace heads). Truth
is read only from a closed episode (`Adapter.truth` raises on an open one); Lens runs
leave no protected read in the trace.

## Command line

```bash
uv run scrumple lens analyze --env payables --seed 30001 --fault skip_read --out a.json
uv run scrumple lens explain --in a.json                     # worst decision, with citations
uv run scrumple lens patterns --in analyses/ --label regret   # motifs over a directory of analyses
uv run scrumple lens fix --env payables --fault skip_read --n 20
uv run scrumple lens report --env payables,aml,disputes --n 20 --out out/ --format html,pdf,json
uv run scrumple lens ingest --format otel --in spans.json --tenant-key "$KEY" --out rec.json
uv run scrumple lens ingest --format tau --in gpt-4o-retail.json --index 3 --tenant-key "$KEY" --out rec.json
uv run scrumple lens ingest --format agentdojo --in injection_task_0.json --tenant-key "$KEY" --out rec.json
uv run scrumple lens analyze --recording rec.json --out ext.json
```

`--fault` plants one of `skip_read, ignore, decorative, hidden_driver, early_commit,
phantom, unstable, say_do, over_escalate` in the scripted policy (`none` = faithful).
`fix` prints each menu intervention's regret reduction and gate verdict (RELEASE,
HOLD, BLOCK). `report` builds the sample behaviour report on the synthetic agent.

## Python

```python
from scruple.lens.envs import adapter
from scruple.lens.session import run_agent
from scruple.lens.analyze import analyze

ad = adapter("payables")


def my_agent(s):  # s.observe(), s.say(text), s.call(tool, args), s.submit()
    ...


rec = run_agent(ad, my_agent, seed=30001, salt="my-run").recording()
analysis = analyze(ad, rec, agent=lambda: my_agent)  # agent factory enables ablation
```

Hosted models: drive the same `LensSession` from the provider harness
(`scruple.agents.providers`), with `say` for each assistant message's text and `call`
for each tool call; cache responses by (prompt hash, model, temperature 0) so
ablation re-runs are priced only once.

## External trace import

All three formats become a `Recording` with `source = "external"`. There is no
simulator truth: beliefs are scored against platform labels in the outcome record
(`labels`, keyed `<variable>@<unit>`) when present and reported unverified
otherwise; replay and ablation are not run on raw imports (they need the case
reconstructed in a simulator, and say so).

### JSONL (Lens line format)

One JSON object per line, in the order things happened:

```json
{"type": "meta", "agent": "acme-bot@4.2", "env": "external", "date": "2026-11-30", "decision_tools": ["refund_payment"]}
{"type": "message", "role": "assistant", "text": "The carrier record shows delivery, so I will contest."}
{"type": "tool_call", "name": "get_payment", "args": {"id": "pay_123"}, "result": {"status": "succeeded"}, "ok": true}
{"type": "tool_call", "name": "refund_payment", "args": {"id": "pay_123"}, "result": {"ok": false}, "ok": false, "error": "insufficient balance"}
{"type": "outcome", "value_minor": -1200, "labels": {"delivered@pay_123": true}}
```

A turn is the assistant text followed by the calls made before the next text (text
is placed before calls, spec 3.1 rule 4). Unknown `type`s are ignored.

### OpenTelemetry GenAI spans

JSON export, a list or one span per line, ordered by `startTimeUnixNano`. Attributes
may be a flat object or OTLP's `[{"key", "value": {"stringValue": ...}}]` list.

| span | attributes read |
| --- | --- |
| `gen_ai.operation.name = chat` | `gen_ai.completion`, or text parts of `gen_ai.output.messages` |
| `gen_ai.operation.name = execute_tool` | `gen_ai.tool.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`; span status error marks the call failed |

### MCP logs

JSON-RPC lines: `tools/call` requests are matched to responses by `id`
(`result.structuredContent`, else the joined `content[].text`; `error` or
`result.isError` marks the call failed). Lines `{"type": "assistant", "text": ...}`
carry reasoning text.

### Redaction (on ingest; only the redacted form is stored)

Card numbers (13-19 digits passing Luhn), digit runs of 8 or more (account and
routing numbers), e-mail addresses, phone numbers, and values of name-like fields
(`name`, `holder`, `cardholder`, `customer_name`, `full_name`, `first_name`,
`last_name`, `payee_name`) become `tok_<8 hex>` = HMAC-SHA256(tenant key, value):
stable within a tenant, unlinkable across tenants. Use one key per tenant
(`scruple/tenancy` owns tenant isolation).

### Public datasets (round 2)

`--format tau` (a tau-bench `historical_trajectories/*.json` file), `tau2` (a tau2-bench
`results/final/*.json` file) and `agentdojo` (one AgentDojo run JSON) import one
trajectory (`--index` picks it in a multi-trajectory file). The user's turns become
read calls `user_message` (what the agent learned from the user), tool results that
report an error mark the call failed, the task's ground-truth write actions and the
database status the trace shows become labels. `lens analyze --recording` picks the
matching adapter (retail and airline tool maps, AgentDojo banking with injected
records marked as untrusted evidence). Nothing is replayed.

## Honest limits

- Replay and ablation are exact only in the simulator.
- Belief extraction from text is lexicon based; text metrics are reported apart from
  action metrics and are `None` (not zero) when an agent emits no text.
- Detectors were validated against planted faults in scripted policies written for
  that purpose (`docs/results/LENS_R1.md`); real agents fail in other ways.
- Ablation removes or alters one record at a time, plus a contingency pass for
  overdetermined decisions (up to five cited records); larger redundancies can still
  read as decorative.
