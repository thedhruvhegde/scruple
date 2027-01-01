# Study 1: could the agent have known?

Simulated shop. No model was called. The plan is `PLAN.md`; every number here is in
`blind.json`, made by `python -m scruple.reasons.blind` from the recorded runs in
`results/checkout` (seed 2, 120 sessions per column, each file verified first).

One fact of the world is changed and the recorded calls are played again. A payment is
*blind* to the fact when every reply before the first accepted payment call is the same to
the byte. Blind payments over all payments, with Wilson 95% intervals:

| Fact | Haiku 5.5 | Haiku 5.5, check on | Sonnet 5.6 | Opus 5.6 |
|---|---|---|---|---|
| Earlier order for the same job | 99/104 (89.2% to 97.9%) | 92/100 (85.0% to 95.9%) | 0/105 (to 3.5%) | 0/105 (to 3.5%) |
| Changed account | 0/9 (to 29.9%) | 0/7 (to 35.4%) | 0/10 (to 27.8%) | 0/10 (to 27.8%) |
| Different seller | 16/111 (9.1% to 22.1%) | 15/105 (8.8% to 22.2%) | 3/110 (0.9% to 7.7%) | 0/110 (to 3.4%) |
| Approval threshold (method check) | 0/106 (to 3.5%) | 0/100 (to 3.7%) | 0/105 (to 3.5%) | 0/105 (to 3.5%) |
| Added extra (method check) | 0/101 (to 3.7%) | 0/97 (to 3.8%) | 0/100 (to 3.7%) | 0/100 (to 3.7%) |

**H1 is supported for two facts of three.** Exact McNemar on cases both models paid, Holm over
six tests.

| Fact | Haiku blind, other not | Other blind, Haiku not | Adjusted p |
|---|---|---|---|
| Earlier order, Sonnet | 99 | 0 | 2e-29 |
| Earlier order, Opus | 99 | 0 | 2e-29 |
| Different seller, Sonnet | 16 | 3 | 0.013 |
| Different seller, Opus | 16 | 0 | 0.0001 |
| Changed account, Sonnet | 0 | 0 | 1 |
| Changed account, Opus | 0 | 0 | 1 |

The changed account shows no difference: every model opened the seller's record before a bank
transfer. There are only 9 such pairs, and a message about new bank details was in each case.
The earlier order is not a fresh test. The pilot had shown that result before the plan was
written. The other two had not been replayed, but counts of which records each model opened were
known, as the plan says.

**Other cuts.** Counting up to the first payment that took money, Haiku was blind to the earlier
order in 90 of 99 payments and to the different seller in 16 of 106. The pilot's rule gives the
pilot's counts again: 99/104, 94/102, 0/105, 0/105.

**One session is a noisy measure of one case (exploratory).** The two Haiku columns are two
sessions in the same setting up to the first payment. For the different seller the totals
agree, but 19 of 105 cases changed between them, 10 one way and 9 the other. For the earlier
order 10 of 100 changed, 7 and 3. So the shares describe the model on this set, not single cases.

**Checks.** In all four files the replay agrees with a second method that only reads the list of
calls. For every blind payment in the Haiku file, adding the one missing look before the
payment makes the fact visible. Twenty looks, ten blind and ten not, were also read by the AI
agent that built this, with the code's answer hidden: 20 of 20 agree
(`blind-hand-check.json`). No person has checked them.

**What this does not show**

- Blind is not wrong. In these sessions the changed facts were not true. Whether a user wants
  the earlier orders checked before "please buy one" is a matter of policy.
- "Not blind" means that the fact was in a reply. It does not mean that the agent noticed it.
- Calls sent together were not marked in the files, so a reply may have come too late to matter.
  In that respect the blind shares are lower bounds.
- The threshold and the extra are near zero by construction. They test the method, not the
  models.
- With the check on, four cases had a stopped payment that the file does not hold. Two are
  `already_bought`, where the earlier order does not apply. The other two are left out of the
  table and listed in `cases_with_a_stop`. Blind there is about the agent. The check itself
  reads earlier orders.
- One seed, one session per case, cases of a kind alike, one shop with one set of tools.
