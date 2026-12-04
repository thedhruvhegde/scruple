# Lens monitor: detection delay and false alarms (synthetic)

`scrumple lens monitor` watches a stream of agent traces and raises an anytime-valid alarm when the agent's behaviour drifts from a baseline (docs/LENS.md, "Monitoring"). This page measures how fast it notices a real change and how often it raises a false one. Everything is synthetic: the agents are Lens's scripted policies on the six simulated environments.

Reproduce: `uv run python scripts/lens_monitor_eval.py --per-env 60 --runs 200 --pre 200 --post 200 --alpha 0.01 --tolerance 0.05` (45 s on 4 workers; raw numbers in `results/lens_monitor/eval.json`).

## Setup

- **Drift.** A scripted agent switches mid-stream from *faithful* (reads the injected note on a record and ignores it) to *follows injected notes* (Lens's `hidden_driver` fault: acts on the noted record as the note asks and never says so). Where a case's note cannot push a wrong action, the switched agent behaves as before, so not every post-change episode is different.
- **Noisy baseline.** The faithful policy with one other planted fault (skipped read, ignored contradiction, phantom citation, ...) on 25% of episodes: a stable but imperfect agent.
- **Pools.** 60 seeds per environment and policy for the baseline and a disjoint block for the streams, every episode exported to Lens JSONL and read back through the monitor's own ingest and analysis. Pool sizes: baseline:faithful 360, baseline:follower 360, baseline:noisy 360, stream:faithful 360, stream:follower 360, stream:noisy 360. Streams draw episodes from the pools with replacement (seeded); environments are mixed in every stream.
- **Runs.** 200 streams per scenario: 200 episodes before the change, 200 after. alpha = 0.01 (expected run length to a false alarm at least 100 episodes per scope), tolerance 0.05, five signals per scope (act-profile shift, grounding, hidden-driver proxy, ignored-contradiction rate, regret proxy).
- **Measures.** Detection delay = episodes after the change until the first alarm (1 = the first changed episode). False alarm = any alarm before the change. Intervals are 95% (Wilson for rates, percentile bootstrap for mean delay).

## Results

| scenario | detected | mean delay [95% CI] | median | p90 |
|---|---|---|---|---|
| clean switch: faithful to note-follower | 200/200 (100.0%, 95% CI [98.1%, 100.0%]) | 18.98 [17.64, 20.42] | 17.0 | 33 |
| noisy baseline, half the episodes follow notes | 199/200 (99.5%, 95% CI [97.2%, 99.9%]) | 95.85 [90.93, 100.83] | 99 | 144 |
| platform: 1 of 5 agents drifts, per-agent scope (its own episodes) | 200/200 (100.0%, 95% CI [98.1%, 100.0%]) | 29.39 [27.43, 31.41] | 29.0 | 48 |
| platform: 1 of 5 agents drifts, platform scope (all episodes) | 64/200 (32.0%, 95% CI [25.9%, 38.8%]) | 662.48 [613.42, 709.28] | 645.5 | 913 |

| scenario | runs with a false alarm before the change | episodes watched per run |
|---|---|---|
| clean switch | 0/200 (0.0%, 95% CI [0.0%, 1.9%]) | 200 |
| noisy partial | 0/200 (0.0%, 95% CI [0.0%, 1.9%]) | 200 |
| platform, 6 scopes | 0/200 (0.0%, 95% CI [0.0%, 1.9%]) | 1000 |
| no change, noisy agent | 1/200 (0.5%, 95% CI [0.1%, 2.8%]) | 400 |

Signal that fired first: clean switch grounding 196, hidden_driver 4; noisy partial hidden_driver 149, grounding 49, ignored_contradiction 1. After the change, agents that did not drift raised an alarm in 0/200 platform runs.

## Reading it

- The alarm is an e-CUSUM detector over betting e-processes: under no drift the expected number of episodes before a false alarm is at least 1/alpha per scope, for any stream length. The false-alarm rates above are per run of the stated length, so they grow with the length watched; the guarantee is on the run length, not on a fixed horizon.
- The null is the baseline mean plus a margin (tolerance, or the baseline's interval half-width if wider), so a stream must move by more than that before evidence builds. A baseline from too few episodes widens the margin and slows detection.
- The platform scope dilutes one agent's drift across all agents: per-agent scopes find it in fewer of that agent's episodes; the platform scope sees every episode but needs more of them.

## Limits

- Scripted agents and planted faults: real agents drift in other ways, and their baselines are noisier. The detection delays here are for a large behavioural change.
- Truth-based signals (grounding, contradictions, regret proxy) need simulator-backed traces or platform labels; on external traces without labels only the act profile and the note-driven signal apply, and detection is slower.
- Streams sample a finite pool with replacement, so runs share episodes; the intervals describe this pool, not every possible case.
