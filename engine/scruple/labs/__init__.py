"""Lab-facing environment families: licensable, verifiable RL environments for AI labs
and data vendors (docs/LABS.md).

Modules (import them directly):

- `knobs`: case types and difficulty knobs
- `core`: the shared episode machinery (case, engine, episode, record, client)
- `checks`: the ledger-anchored common checks and verifier construction
- `family`: the `Family` bundle (runtime, grading, policies, exploits, card metadata)
- `families.*`: one module per family
- `registry`: the catalogue (`FAMILIES`, plus the finance-ops `LEGACY` environments)
- `exploits`: generic and family exploit policies; the reward-hacking report
- `difficulty`: nominal, measured and predicted difficulty; calibration
- `export`: JSONL task specs, manifests, contamination controls, replay grading
- `gym`: a Gymnasium-style and a verifiers-style interface
- `grader`: the HTTP remote grader (batching, auth, live episodes)
- `bench`: throughput benchmarks
- `cards`: environment cards
- `cli`: `scrumple envs ...`

Everything is synthetic.
"""
