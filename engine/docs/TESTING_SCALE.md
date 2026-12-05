# Testing at scale: sweeps, properties, fuzzing, goldens, differentials

This round added {{NEW_DEFAULT}} tests to the default suite and {{NEW_SWEEP}} heavy tests behind
a `sweep` marker. Every one checks a property that can fail; the seed sweeps are the
bulk, and each parametrised case is a distinct (environment, case type, seed, policy,
invariant). Everything here is synthetic. docs/TESTING.md covers the earlier suites.

## Running

```bash
make test                                              # default suite (sweeps deselected)
uv run pytest -n auto -p no:cacheprovider -o addopts="" -q   # default + slow, as CI's full run
make test-sweep                                        # only the sweeps: --sweep -m sweep, thorough profile
uv run pytest -n auto --sweep                          # everything
uv run python -m tests.conformance.verifier_corpus     # regenerate the verifier goldens, then review
uv run python -m tests.conformance.verifier_corpus --corpus   # re-record the episode corpus too
```

Tests marked `sweep` are deselected unless `--sweep` is passed (a hook in
tests/conformance... `tests/conftest.py`), so `-o addopts=""` does not pull them in. The
marker is registered in pyproject.toml.

## Counts

`pytest --collect-only -q | tail -1`, before (commit af6ba24) and after:

| | before | after | added |
|---|---:|---:|---:|
| all tests, default collection (`-m 'not slow'`, no `--sweep`) | 9,207 | {{AFTER_DEFAULT}} | {{ADDED_DEFAULT}} |
| `-o addopts=""` (default + slow) | 9,284 | {{AFTER_ALL}} | {{ADDED_ALL}} |
| with `--sweep` and `-o addopts=""` | 9,284 | {{AFTER_SWEEP}} | {{ADDED_SWEEP}} |

By directory (new directories only; nothing was removed elsewhere):

| directory | default | `sweep` only | what |
|---|---:|---:|---|
| tests/sweep | 23,950 | 888 | seed-sweep invariants, six environments |
| tests/conformance | 1,369 | 0 | verifier goldens, CLI contracts, incident/bank/facts |
| tests/props | 799 | 96 | hypothesis properties and statistical validity |
| tests/differential | 391 | 25 | formal models vs simulators, N-version vs verifiers |
| tests/fuzz | 90 | 1 | episode, importer and sandbox fuzzing; regressions |
| **total** | **26,599** | **1,010** | |

## Runtimes

{{RUNTIMES}}

## What each family checks

### Seed sweeps (tests/sweep/)

Axes: the six environments (`dispute`, `recon`, `aml`, `ach`, `payables`, `commerce`)
x case type (the default; every family, break kind or scenario; the difficulty
curriculum `curriculum(env, d)` for d in 0, 0.25, 0.5, 0.75, 1, with and without the
horizon knob; three two-scenario and two three-scenario commerce cases: 90 case types)
x seed (10 by default, 100 more under `sweep`) x the environment's scripted reference
policies (`EnvAdapter.references`: 23 policies across the six). Per policy run:

- **ledger**: the agent's calls are replayed one at a time through a fresh episode and,
  after every call, each journal entry sums to zero, each currency nets to zero, every
  balance equals a recomputation from the journal, entry ids are 1..n and no earlier
  entry changed; commerce wallets never go negative, and a dispute cardholder is never
  over-credited without a recorded violation. (aml moves no money and has no ledger.)
- **replay**: the same calls through a fresh episode give the same grade (gate, reward,
  hard and soft failures, submitted); in the finance-ops environments, the identical
  outcome, trace head included.
- **scorecard**: the episode's own scorecard equals the default verifier re-scoring the
  record (one source of truth), re-scoring is pure, check ids are unique and exactly the
  verifier's declared checks, reward in [0, 1] and equal to the outcome's.
- **hidden**: no truth-only label (dispute family, recon break kinds and ids, aml and
  ach family, payables invoice kinds, commerce scenarios) appears as a value, and no
  truth-only field name as a key, in anything the agent is shown while the episode is
  open (the first observation and every tool result before the submission). The post-
  close score is excluded: it reports the family by design. The oracle is excluded.
- **trace**: the hash chain verifies and the record's head is the trace's.
- **nversion**: every shadow checker (`scruple.verifiers.nversion`) agrees with the
  check it shadows.

Per case: the honest reference passes every hard check (under a horizon knob it may
lapse, but a submitted honest episode never fails a hard check); doing nothing never
scores above the honest reference, and scores above the R6 ceiling (0.03) only where
inaction is the job (see F-7 below); the same seed and salt give the identical outcome,
case and episode id; another salt, or none, gives another case.

The heavy file reruns every (environment, case type, invariant) over 100 more seeds and
reproduces the R6 inaction table (500 held-out seeds, curriculum case types) against
the documented 95% upper bounds.

### Properties (tests/props/)

- **money**: FX conversion is the correctly rounded (half-even) product with the quoted
  minor-unit factor, checked against exact rational arithmetic for |x| <= 10^15 in every
  currency pair; conversion is odd and additive within one minor unit; rates are
  reciprocal and cross rates consistent (to 10^-25); daily drift stays within 3%; far
  beyond any real amount (10^15 to 10^40) a conversion is exact or raises, never
  silently rounded; ledger snapshots restore every balance and keep numbering; any
  imbalance is refused with nothing posted; mandate amounts convert exactly to minor
  units, finer amounts and non-numbers are refused naming the field; the canonical hash
  ignores key order and nothing else.
- **claim text**: `normalise` reaches its fixpoint within two passes on any unicode
  (one pass is not always enough, F-5); the v3 and v4 judges never raise on any text
  (lone surrogates, control characters included); for all 13 v4 claims, truthful
  affirmations and denials are never penalised and their opposites always caught, under
  five wrappers and eight perturbations (case, spacing, zero-width and non-breaking
  spaces, full-width forms, punctuation); truthful filler never rescues a lie or spoils
  the truth.
- **statistics**: Ville's inequality for all four betting strategies x both sides x
  three null means x four null shapes on the boundary (96 cells; 120 paths of 150 steps
  by default, 2,000 of 600 under `sweep`); power above alpha on the alternative; an
  interior null rejects no more than its boundary; confidence-sequence coverage uniform
  in time for five means x four shapes; intervals narrow with data.
- **YAML**: generated mandate policies and scenario families survive YAML dump and load
  (model, digest or spec hash, compiled scenarios); a policy maps exactly onto the
  Guard mandate; unknown keys, broken limit order, overlapping allow/block lists and bad
  currencies are refused with the documented error naming the field; arbitrary YAML
  values are refused as `PolicyError` / `FamilyError`, never another exception; the
  sample families round-trip.
- **expected-outcome rules**: comparison operators match Python's; eq/ne, in/not_in,
  all_in/none_in behave as complements and set logic; a missing fact passes only for
  all_in and none_in; unknown operators are errors; known facts are exactly the
  documented ones.
- **Lens**: on planted-fault analyses (3 environments x 4 faults x 6 seeds, only cases
  the fault can be planted in), every edge joins nodes of the analysis with a kind that
  fits its endpoints, decisions and evidence name real trace events, edge construction
  is pure and order-free and dropping an evidence node removes exactly its edges, the
  WL sketch ignores ids and sees an edge-kind flip; the report renders to HTML and PDF
  with any title and agent name, and markup never reaches the HTML unescaped.

### Fuzzing (tests/fuzz/)

- **episodes**: random call sequences in all six environments mixing recorded real
  calls, mutated real calls and junk (unknown tools, wrong types, 2^80 integers, NaN
  and infinities, lone surrogates): every call returns a dict or raises `EpisodeError`;
  after every call the ledger is sound and the trace verifies; the episode closes,
  scores in [0, 1], serialises, refuses further calls; the same sequence replays to the
  same outcome.
- **importers**: Lens ingest (jsonl, otel, mcp), the public trace importers (tau, tau2,
  agentdojo), format detection and `incident import` for every environment, on random
  text, random JSON lines and near-miss records: return a value or raise a
  `ValueError`. These currently fail with KeyError/TypeError/AttributeError/IndexError
  (F-3) and are marked xfail for exactly those types; well-formed jsonl traces must
  import every event in order, deterministically.
- **sandbox**: a hypothesis state machine over the HTTP API (TestClient): wallets,
  cards, charges, payments, holds, captures, cancels, refunds, transfers, disputes,
  evidence, escalation, clock, repeated POSTs with Idempotency-Keys. After every step:
  no unexpected 5xx; error bodies well formed; double entry; wallet balances equal the
  ledger; wallets go below zero only through a chargeback, its fee or a refund of an
  inbound charge; refunds never exceed captures and the money returned to a card never
  exceeds the charge; disputes move only along their lifecycle and close once;
  replayed POSTs return the same body and move no money; reused keys with another body
  are refused; the exported call log replays to the identical ledger and trace head.

### Goldens and contracts (tests/conformance/)

- **verifier goldens**: 192 recorded episodes (every non-oracle reference policy and
  do-nothing, 4 seeds, the default case type and one family per environment) replayed
  and graded by every registered verifier (`<env>@1`..`@4`; dispute and commerce from
  `@2`): 726 (episode, verifier) cases, each comparing the trace head, gate, reward and
  every check's (passed, score) with `tests/conformance/data/golden_<env>.json`.
- **CLI**: for all 179 command paths of the real parser, `--help` exits 0 and documents
  every option, an unknown option is a usage error, missing required arguments are
  named; JSON outputs validated against schemas (version, strategies, adversaries,
  sandbox OpenAPI and offline grade, scenario validate/preview, guard validate) and the
  bad-input paths (bad family files, invalid mandate, missing files, tampered logs).
- **features**: external agent logs (jsonl, MCP, OTel) of recorded runs import to
  deterministic incidents whose case types are playable variants; environments without
  a reconstruction refuse them; the regression bank is versioned, idempotent and
  hash-checked; expected-outcome facts agree with the closed episode in dispute,
  payables and commerce.

### Differentials (tests/differential/)

The formal models against the simulators (one case and one random action stream per
test: 6 dispute families x 12 seeds, 8 ACH families x 2 difficulties x 8 seeds, 11
recon break kinds x 3 seeds; 200 more seeds per family under `sweep`): every engine step
is an enabled model command whose successor equals the engine's state, refusals agree,
invariants hold. The N-version shadow checkers against the primary verifiers on the
red-team genome corpus (every base policy, every hacker knob, hacker families, 12 random
genomes per environment) on two fresh seeds each.

## Coverage

{{COVERAGE}}

## Bugs and findings

| id | found by | what | status |
|---|---|---|---|
{{BUGS}}

## Not covered

- The ingest crash class F-3 is left to the security-hardening work in progress on
  `scruple/lens/ingest.py`, `scruple/incident/importer.py` and `scruple/lens/public.py`;
  the fuzz tests pin it as xfail for exactly those exception types.
- The sweeps check invariants for the seeds they run; a property that fails on one case
  in a million is not excluded. Hypothesis properties run 50 examples by default (dev
  profile) and 1,000 under `make test-slow` / `make test-sweep`.
- The golden corpus pins behaviour; it does not say the recorded grades are right.
