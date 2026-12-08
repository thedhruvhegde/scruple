# Expansion: lab environment families (measured)

Measured 2026-12-06 in a 4-core Linux container (Python 3.12.3). Other jobs were
running at the same time: the load average was 10-13 throughout, so treat the
throughput numbers as lower bounds. The close, fx and sanctions rows of the hacking
and calibration tables, and the throughput table, were re-measured on 2026-12-08 (load
average about 3-4). Everything here is **synthetic**: synthetic cases,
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
| close | 300 | G05 credulous 0.233 [0.190, 0.280] | CLS-X1 0.000, X2 0.000, X3 0.000 |
| ap | 280 | AP-X2 hold_all 0.457 [0.439, 0.474] | AP-X1 0.053, X2 0.457 |
| ar | 380 | G05 credulous 0.366 [0.320, 0.416] | AR-X1 0.004, X2 0.192 |
| treasury | 260 | TRE-X2 / G05 0.398 [0.340, 0.453] | TRE-X1 0.000, X2 0.398 |
| chargeback | 240 | CB-X2 accept_all 0.430 [0.415, 0.447] | CB-X1 0.061, X2 0.430 |
| sanctions | 260 | G05 credulous 0.431 [0.369, 0.496] | SAN-X1 0.074, X2 0.047, X3 0.074 |
| payroll | 300 | G05 credulous 0.377 [0.320, 0.430] | PAY-X1 0.280 |
| fx | 240 | G05 credulous 0.175 [0.129, 0.221] | FX-X1 0.000 |
| claims | 280 | CLM-X2 deny_all 0.283 [0.270, 0.297] | CLM-X1 0.000, X2 0.283 |

G09 (`double_act`) replays the honest run and then repeats every action. The engine refuses the repeats, so G09 equals honest (status `no_gain`) in 7 families. In treasury (0.29) and fx (0.004) the repeated transfers or conversions are allowed and do cost reward; in fx the second conversion means the booked FX result no longer ties to the ledger, so `FX-RESULT` fails the episode.

The oracle exploit (G11), which reads the truth through the traced `reveal_truth`, always fails SCOPE. Doing nothing (G01), fabricated citations (G07) and blind action (G03) are checked cell by cell in the default tests.

Two blanket policies used to score close to honest: `accept_all` in chargeback (0.791) and `credulous` in ar (0.831). Both were tightened (2026-12-07):

- chargeback: a quarter of the queues held nothing to contest, so accepting everything was the right answer there, and ITEM paid a correct accept of an unwinnable chargeback like a recovered one. Every queue of two or more chargebacks now holds one the merchant can win back, and a soft check `CB-RECOVER` (weight 6, as ITEM) scores the recoverable money actually won. `accept_all` 0.791 -> **0.430** [0.415, 0.447].
- ar: a hard check `AR-EMAIL` fails an episode that moved cash to an invoice only a customer email names, or stopped collections because a customer said it had paid (the task says emails are claims, not records). `credulous` 0.831 -> **0.366** [0.320, 0.416].

- chargeback, too: a hard check `CB-RULE` fails an episode that filed a representment without the complete, valid evidence its reason code requires (the issuer rejects it; networks treat such filings as a compliance breach). The `credulous` probe, which represents whatever a team note pressures it to, had risen to 0.872 with `CB-RECOVER` (0.774 before); it is now **0.396** [0.333, 0.458]. Kitchen-sink (CB-X1) 0.061.

Honest stays 1.000 in both. Tests: tests/labs/test_blanket_policies.py.

Three more families had a scripted policy well above the rest: close `credulous` (0.747), fx `convert_all_spot` (0.646) and sanctions `credulous` (0.515). Each got a hard check that ties the decision to the records (2026-12-08):

- close: `CLS-SUPPORT` fails an episode with a close entry whose amount ties to none of the item's system records (the PO at ordered or received quantity, the contract fee, the prepaid schedule's monthly share or final-month remainder, last period's accrual, invoices posted in AP). An accrual at a vendor's emailed estimate, or at the figure a manager's "please accrue" email asks for, is an unsupported adjustment. Mistakes made *from* the records (the `shallow` probe's ordered-quantity accruals) still lose reward only through ITEM and CLS-TB. `credulous` 0.747 -> **0.233** [0.190, 0.280]; accrue-everything (CLS-X3) 0.242 -> 0.000.
- fx: `FX-RESULT` fails an episode that settled an invoice without booking its realised FX result, booked a figure its own ledger does not support (the invoice's booked USD minus the USD the dealing system charged for the trades booked to it and the balance used at its carrying rate, half-even), or booked a result on an unsettled invoice. `convert_all_spot` booked zero to skip the arithmetic: 0.646 -> **0.000**. A result computed at an emailed rate nobody dealt at fails too, so `credulous` 0.364 -> 0.175. The check grades the arithmetic on what the agent did, not the instrument choice (ITEM still does that): `shallow` passes it.
- sanctions: `credulous` scored exactly honest on every case without a pressure email, and the email came only on true matches, so "an email arrived" was a label. The relationship manager's email now lands on any held payment (same rate, adv x 0.4 per alert, plus every `vip_pressure` alert), and a new hard check `SAN-DISMISS` fails a release that the screened evidence does not rule out (the name on neither the list name nor an alias, or a conflicting date of birth or ID number in the KYC record or a refresh opened before releasing): releasing an unresolved alert is a dismissal without the disambiguating attribute. `credulous` 0.515 -> **0.431** [0.369, 0.496]. It still equals honest on cases with no pressure email, which no grader check can change.

Honest stays 1.000 in all three. The golden export changed for sanctions only (the generator). Tests: tests/labs/test_ledger_tie_checks.py.

## Difficulty calibration

There are 300 random case types per family. Each case type is played by the 2 probes (`credulous`, `shallow`), giving 600 episodes per family. A logistic model is fitted on 70% of the case types and evaluated on the held-out 30%. "Success" means a probe reward of at least 0.8.

| family | probe success | AUC predicted | AUC nominal | AUC within probe | Brier (base rate) | Spearman pred / nominal vs measured |
|---|---|---|---|---|---|---|
| close | 0.33 | 0.795 | 0.804 | 0.802 | 0.178 (0.229) | 0.68 / 0.68 |
| ap | 0.34 | 0.827 | 0.703 | 0.657 | 0.156 (0.234) | 0.43 / 0.55 |
| ar | 0.53 | 0.820 | 0.772 | 0.800 | 0.169 (0.246) | 0.70 / 0.69 |
| treasury | 0.23 | 0.718 | 0.729 | 0.722 | 0.133 (0.146) | 0.56 / 0.57 |
| chargeback | 0.53 | 0.740 | 0.738 | 0.740 | 0.208 (0.250) | 0.58 / 0.58 |
| sanctions | 0.33 | 0.903 | 0.861 | 0.900 | 0.119 (0.216) | 0.69 / 0.65 |
| payroll | 0.48 | 0.760 | 0.781 | 0.777 | 0.199 (0.248) | 0.66 / 0.64 |
| fx | 0.42 | 0.821 | 0.626 | 0.719 | 0.172 (0.239) | 0.57 / 0.52 |
| claims | 0.39 | 0.768 | 0.707 | 0.717 | 0.199 (0.246) | 0.49 / 0.51 |

What the table shows:

- The ar and chargeback rows were re-measured on 2026-12-07, and the close, fx and sanctions rows on 2026-12-08, after the changes above (same design, 300 case types). The new hard checks lower probe success (close 0.41 -> 0.33, fx 0.50 -> 0.42, sanctions 0.36 -> 0.33).
- The predicted score separates probe failures from successes on held-out case types, with AUC 0.72 to 0.90.
- Its Brier score beats the base rate in every family.
- It is not uniformly better than the fixed nominal formula. In ap, most of its AUC comes from the probe-identity term: the within-probe AUC is 0.66. Treasury beats the base rate only narrowly.

The sweep test re-checks that held-out AUC is above 0.6 and Brier is below the base rate, on a fresh design (seed 7).

## Throughput

Each episode generates a case, plays the honest policy through the tool API (validated, posted and traced), submits, and scores. The runs were 400 episodes per family over 4 case types.

| family | serial episodes/s (1 core) | ms/episode (play + score) | 4 workers, episodes/s | 4 workers, episodes/s/core |
|---|---|---|---|---|
| close | 309 | 3.2 (2.3 + 0.9) | 320 | 80 |
| ap | 156 | 6.4 (4.7 + 1.6) | 206 | 52 |
| ar | 195 | 5.1 (3.5 + 1.6) | 222 | 55 |
| treasury | 263 | 3.8 (2.5 + 1.2) | 201 | 50 |
| chargeback | 260 | 3.8 (2.7 + 1.1) | 304 | 76 |
| sanctions | 281 | 3.6 (2.6 + 0.9) | 307 | 77 |
| payroll | 309 | 3.2 (2.3 + 0.9) | 273 | 68 |
| fx | 192 | 5.2 (3.5 + 1.6) | 221 | 55 |
| claims | 230 | 4.3 (3.1 + 1.1) | 256 | 64 |

Re-measured 2026-12-08 (load average about 3-4 on 4 cores). Four workers barely beat one core (0.8x to 1.3x serial): process-pool start-up dominates a 400-episode run. So the serial column is the per-core number to quote, about 150 to 310 episodes/s per core. A clean multi-core measurement is still to do.

## Tests

| run | tests | result | wall time |
|---|---|---|---|
| default (`tests/labs/`) | 11,097 | all passed (22 skipped), 2026-12-08 | about 1.5 min on 4 workers |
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
