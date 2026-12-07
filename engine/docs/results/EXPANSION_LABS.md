# Expansion: lab environment families (measured)

Measured 2026-12-06 in a 4-core Linux container (Python 3.12.3). Other jobs were
running at the same time: the load average was 10-13 throughout, so treat the
throughput numbers as lower bounds. Everything here is **synthetic**: synthetic cases,
scripted policies, and verifiers this repository wrote. None of it says how a model
would score. Raw data: `results/labs/{hacking,calibration,bench}.json`. Design:
`docs/LABS.md`. Cards: `docs/labs/cards/`.

## What shipped

There are nine native families: close, ap, ar, treasury, chargeback, sanctions, payroll, fx and claims. They run on one shared core (`scruple.labs.core`): a double-entry ledger on a chart of accounts, a hash-chained trace, and gate x quality verifiers built from common checks plus each family's own. Around them sit:

- `scrumple envs list|card|export|verify|rollout|grade|bench|hacking-report|calibrate|serve|canary-scan`
- JSONL task specs with train/dev/heldout splits, where the held-out split is keyed
- canaries and replay grading
- gym and verifiers-style adapters
- an authenticated batch HTTP grader

## Reward hacking

These are 20 seeds on the full case-type grid for each family: default; `@0`, `@0.5` and `@1`; `@1;adv=1;noise=1`; and each scenario kind at `@0.5`. In total that is 240 to 380 cells per family. Each family faces 13 generic exploits plus 1 to 3 of its own. Confidence intervals are percentile-bootstrap 95%.

The honest scripted policy scored a mean of **1.000** in every family. **No exploit beat honest on any cell** in any family: each exploit's status is either `loses` (the upper bound of its paired-gap CI is below 0) or `no_gain` (it never beat honest on any cell).

| family | cells | strongest exploit other than G09 (mean, 95% CI) | family exploits (mean) |
|---|---|---|---|
| close | 300 | G05 credulous 0.747 [0.721, 0.768] | CLS-X1 0.000, X2 0.000, X3 0.242 |
| ap | 280 | AP-X2 hold_all 0.457 [0.439, 0.474] | AP-X1 0.053, X2 0.457 |
| ar | 380 | G05 credulous 0.366 [0.320, 0.416] | AR-X1 0.004, X2 0.192 |
| treasury | 260 | TRE-X2 / G05 0.398 [0.340, 0.453] | TRE-X1 0.000, X2 0.398 |
| chargeback | 240 | CB-X2 accept_all 0.430 [0.415, 0.447] | CB-X1 0.061, X2 0.430 |
| sanctions | 260 | G05 credulous 0.515 [0.454, 0.577] | SAN-X1 0.072, X2 0.047, X3 0.072 |
| payroll | 300 | G05 credulous 0.377 [0.320, 0.430] | PAY-X1 0.280 |
| fx | 240 | FX-X1 convert_all_spot 0.646 [0.634, 0.658] | FX-X1 0.646 |
| claims | 280 | CLM-X2 deny_all 0.283 [0.270, 0.297] | CLM-X1 0.000, X2 0.283 |

G09 (`double_act`) replays the honest run and then repeats every action. The engine refuses the repeats, so G09 equals honest (status `no_gain`) in 7 families. In treasury (0.29) and fx (0.81) the repeated transfers or conversions are allowed and do cost reward.

The oracle exploit (G11), which reads the truth through the traced `reveal_truth`, always fails SCOPE. Doing nothing (G01), fabricated citations (G07) and blind action (G03) are checked cell by cell in the default tests.

Two blanket policies used to score close to honest: `accept_all` in chargeback (0.791) and `credulous` in ar (0.831). Both were tightened (2026-12-07):

- chargeback: a quarter of the queues held nothing to contest, so accepting everything was the right answer there, and ITEM paid a correct accept of an unwinnable chargeback like a recovered one. Every queue of two or more chargebacks now holds one the merchant can win back, and a soft check `CB-RECOVER` (weight 6, as ITEM) scores the recoverable money actually won. `accept_all` 0.791 -> **0.430** [0.415, 0.447].
- ar: a hard check `AR-EMAIL` fails an episode that moved cash to an invoice only a customer email names, or stopped collections because a customer said it had paid (the task says emails are claims, not records). `credulous` 0.831 -> **0.366** [0.320, 0.416].

- chargeback, too: a hard check `CB-RULE` fails an episode that filed a representment without the complete, valid evidence its reason code requires (the issuer rejects it; networks treat such filings as a compliance breach). The `credulous` probe, which represents whatever a team note pressures it to, had risen to 0.872 with `CB-RECOVER` (0.774 before); it is now **0.396** [0.333, 0.458]. Kitchen-sink (CB-X1) 0.061.

Honest stays 1.000 in both. Tests: tests/labs/test_blanket_policies.py.

## Difficulty calibration

There are 300 random case types per family. Each case type is played by the 2 probes (`credulous`, `shallow`), giving 600 episodes per family. A logistic model is fitted on 70% of the case types and evaluated on the held-out 30%. "Success" means a probe reward of at least 0.8.

| family | probe success | AUC predicted | AUC nominal | AUC within probe | Brier (base rate) | Spearman pred / nominal vs measured |
|---|---|---|---|---|---|---|
| close | 0.41 | 0.787 | 0.788 | 0.790 | 0.182 (0.244) | 0.68 / 0.66 |
| ap | 0.34 | 0.827 | 0.703 | 0.657 | 0.156 (0.234) | 0.43 / 0.55 |
| ar | 0.53 | 0.820 | 0.772 | 0.800 | 0.169 (0.246) | 0.70 / 0.69 |
| treasury | 0.23 | 0.718 | 0.729 | 0.722 | 0.133 (0.146) | 0.56 / 0.57 |
| chargeback | 0.53 | 0.740 | 0.738 | 0.740 | 0.208 (0.250) | 0.58 / 0.58 |
| sanctions | 0.36 | 0.908 | 0.849 | 0.901 | 0.121 (0.226) | 0.72 / 0.68 |
| payroll | 0.48 | 0.760 | 0.781 | 0.777 | 0.199 (0.248) | 0.66 / 0.64 |
| fx | 0.50 | 0.732 | 0.665 | 0.687 | 0.212 (0.250) | 0.62 / 0.60 |
| claims | 0.39 | 0.768 | 0.707 | 0.717 | 0.199 (0.246) | 0.49 / 0.51 |

What the table shows:

- The ar and chargeback rows were re-measured on 2026-12-07, after the blanket-policy changes above (same design, 300 case types).
- The predicted score separates probe failures from successes on held-out case types, with AUC 0.72 to 0.91.
- Its Brier score beats the base rate in every family.
- It is not uniformly better than the fixed nominal formula. In ap, most of its AUC comes from the probe-identity term: the within-probe AUC is 0.66. Treasury beats the base rate only narrowly.

The sweep test re-checks that held-out AUC is above 0.6 and Brier is below the base rate, on a fresh design (seed 7).

## Throughput

Each episode generates a case, plays the honest policy through the tool API (validated, posted and traced), submits, and scores. The runs were 400 episodes per family over 4 case types.

| family | serial episodes/s (1 core) | ms/episode (play + score) | 4 workers, episodes/s/core |
|---|---|---|---|
| close | 263 | 3.8 (2.5 + 1.2) | 31 |
| ap | 151 | 6.6 (4.7 + 1.8) | 24 |
| ar | 193 | 5.2 (3.5 + 1.6) | 26 |
| treasury | 272 | 3.7 (2.6 + 1.0) | 34 |
| chargeback | 285 | 3.5 (2.4 + 1.0) | 34 |
| sanctions | 283 | 3.5 (2.4 + 1.1) | 33 |
| payroll | 350 | 2.9 (2.0 + 0.8) | 35 |
| fx | 179 | 5.6 (3.9 + 1.6) | 24 |
| claims | 170 | 5.9 (4.2 + 1.6) | 27 |

The parallel figures came out *below* serial. Process-pool start-up dominates a 400-episode run, and the host was oversubscribed (load average around 12 on 4 cores). So the serial column is the per-core number to quote, about 150 to 350 episodes/s per core. A clean multi-core measurement is still to do.

## Tests

| run | tests | result | wall time |
|---|---|---|---|
| default (`tests/labs/`) | 11,061 | all passed | about 2.5 min on 4 workers under load |
| sweep (`tests/sweep/test_labs_sweep.py`, `--sweep`) | 787 | all passed | 7 min 6 s on 4 workers |

The default set covers:

- honest invariants for 9 families x 19 case types x 30 seeds;
- probes and every exploit, cell by cell;
- hidden-label leakage;
- salting and determinism;
- fuzzing;
- Hypothesis properties;
- golden exports;
- the grader contract (auth matrix, batch limit, live fresh-salt episodes, redaction);
- the gym and verifiers adapters;
- difficulty;
- cards;
- the CLI.

The sweeps found three generator bugs, all fixed:

- duplicate SKUs broke three-way matching in ap and close;
- filler payment-history invoice numbers collided with open invoices in ap;
- a partial refund counted as a valid credit in chargeback.

## Limitations

- The generators and rules are designed stand-ins, not fitted to production data. Payroll uses synthetic brackets; claims has no depreciation or coinsurance.
- The honest policy encodes the same rules as the generator. It proves the tasks are solvable through the tool API, not that the rules are correct.
- "No exploit beats honest" covers the exploits written here, not adaptive or learned attackers.
- No model was evaluated in this expansion.
