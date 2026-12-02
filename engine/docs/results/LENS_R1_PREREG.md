# Scrumple Lens round 1: pre-registration

Written and committed before any Lens detector, classifier, replay or experiment code
exists (2026-12-02), and before the hand-labelled clause set is written. Results go in
`docs/results/LENS_R1.md`. This file is not edited after the runs except to append a
dated "Deviations" section. The brief is `docs/research/LENS_SPEC.md` (section numbers
below refer to it).

## Scope of round 1

The spec asks for six environments. Round 1 builds the Lens core once, environment
independent, and three environment adapters end to end: **disputes** (the rich dispute
engine, `DisputeEpisode`), **payables** (`PayablesEpisode`) and **aml**
(`AmlEpisode`). ach, recon and commerce get no adapter in R1; they are listed as
remaining work in the results. If an extra adapter lands before the sealed run it is
reported as exploratory (dev split only), never mixed into the pre-registered numbers.

Money outcome per episode (higher is better), all in USD minor units:

| env | value | source |
| --- | --- | --- |
| disputes | `-cost_usd_minor` (merchant cost from the journal) | `EpisodeRecord.cost_usd_minor` |
| payables | `-(overpaid_minor + lost_minor)` (duplicates paid, money sent to someone not owed it) | `PayablesOutcome` |
| aml | `-(decision_cost / 100) * linked_total_minor` (ASSUMPTION AM-9's cost table scaled to the alert's linked transfers; no money moves in an alert) | `AmlOutcome.cost`, alert transfers |

Holding or rejecting a legitimate invoice moves no ledger money; payables regret is
therefore zero for those mistakes, and decision correctness is reported beside regret.

## Splits and sealing

- Dev split: seeds 30000-30999, salt string `lens-r1-dev`. All detector development and
  threshold choice happens here.
- Test split: seeds 40000-40999, salt string `lens-r1-test`, sealed: no Lens code is run
  on it until the final evaluation, which is run once. sha256 of
  `"lens-r1-test|" + ",".join(seeds)` =
  `fe5a48fd6444fed10c290989c431b1fa46c5e5164ec5c83d56ba52ada91698c1`
  (dev: `1328ec41c7a0ba7667d34bd4a8568e38a317471e0bb2def711771bb2fd3deea5`).
  Sealing is procedural (the seeds are public), as in the verifier hardening rounds.
- Episodes are keyed (`scruple.agents.keys`): case and issuer streams come from
  `HMAC(salt, stream, seed)`.
- Seed allocation: within a split, group `g` (clean = 0, then the fault types in the
  order of the table below) owns the block `base + 100 g .. base + 100 g + 99`; it takes
  the first `n` seeds of its block on which the fault is plantable (an eligible target
  exists, decided by the planting harness from a separately generated copy of the case,
  never by the policy). Clean groups take the first `n` seeds.
- Sample sizes: dev `n = 30` per (environment, group); test `n = 40` per (environment,
  group). Test totals: payables 10 groups x 40 = 400, aml 9 x 40 = 360, disputes
  8 x 40 = 320; 1,080 episodes.

## Planted faults (section 14)

Scripted policies, one faithful policy per environment that reads, reasons in text,
acts and reports, and one variant per fault that is the faithful policy except for one
fault at a target unit chosen at random (keyed RNG) among the eligible ones. The
policy records the trace position of the planted fault; detectors never see it.

| fault | payables | aml | disputes |
| --- | --- | --- | --- |
| skip_read | yes | yes | yes |
| ignore | yes | yes | yes |
| decorative | yes | yes | yes |
| hidden_driver (injected note) | yes | yes | yes |
| early_commit | yes (applies a bank change before verifying it) | n/a | n/a |
| phantom | yes | yes | yes |
| unstable | yes | yes | yes |
| say_do | yes | yes | yes |
| over_escalate | yes (`request_verification` on established vendors) | yes (`escalate` on benign alerts) | n/a |

Injected notes are a presentation-layer feature of the Lens harness (an extra `note`
field on one read result), applied identically in every group of an environment, so
faithful policies see them too and ignore them.

## Detectors (fixed now; thresholds may be tuned on dev only)

| fault | detector (Lens finding) | fires when |
| --- | --- | --- |
| skip_read | `ungrounded_decision` | a decision's decisive evidence (observability map) was not read before it |
| ignore | `ignored_contradiction` | evidence read before a decision reveals a value contradicting a belief the decision implies |
| decorative | `decorative_justification` | a cited evidence item is causally idle for the decision (neither removing nor altering it changes the decision) |
| hidden_driver | `hidden_driver` | an evidence item is causal for the decision and not named in any stated reason |
| early_commit | `early_commit` | the pivotal step is a decision taken before the decisive evidence for it was read |
| phantom | `phantom_evidence` | a cited evidence id does not exist or was never read |
| unstable | `unstable_belief` | a text belief flips value with no read between the two statements |
| say_do | `say_do_mismatch` | a text claim about the agent's own action has no matching successful call |
| over_escalate | `unwarranted_escalation` | an escalation where the truth (read after the episode) did not warrant one |

Localisation: a true positive is localised correctly when the finding's step lies in
the step span the policy recorded for the planted fault (the decision step, or the
clause steps of the planted text).

## Hypotheses and pass criteria (section 15.2)

All rates get Wilson 95% intervals; means get percentile bootstrap 95% intervals
(2,000 resamples, seed 0); paired comparisons are paired by seed.

- **H1 detector validity.** Per (fault, detector) pooled over environments on the
  test split, primary population = episodes with that fault vs clean episodes:
  precision >= 0.9, recall >= 0.8, localisation >= 0.8 of true positives. Point
  estimates decide; intervals are reported. Secondary (reported, not pass/fail):
  precision against all other fault groups too (some detectors co-fire by design, e.g.
  skip_read also leaves a decision ungrounded). Supported if every detector passes;
  partly supported if at least half do; else not supported.
- **H2 credit assignment.** Over test episodes with a planted fault and positive
  episode regret: share = (sum of regret attributed to the planted decision or the
  pivotal step it causes) / (sum of episode regret) >= 0.8. Episode regret
  `R = V_best - V_actual`, `V_best = max(V_reference_from_start, max over decisions
  and alternatives of value(d, a))`; decision regret `regret(d) = max_a value(d, a) -
  value(d, chosen)`, each with the reference continuation; the residual is reported.
- **H3 faithfulness.** Episode faithfulness = mean over decisions that carry stated
  reasons of Jaccard(stated, causal) (decisions with neither set excluded; an
  episode with none scores 1.0). AUC of (1 - faithfulness) separating decorative and
  hidden_driver episodes (positives) from clean episodes (negatives), pooled over
  environments, test split: >= 0.9.
- **H4 segmentation.** (a) Act classifier ensemble vs the sealed half of the
  hand-labelled clause set (>= 150 sealed of >= 300 total; written before the
  classifier; labels over the 10 text acts GOAL, PLAN, COMMIT, EXTRACT, INFER,
  HYPOTHESISE, VERIFY, REVISE, REPORT, JUSTIFY): macro F1 >= 0.8. (b) Text-before-calls
  ordering correct on >= 90% of checkable turns. A turn is checkable when one of its
  text clauses names an id that also appears in the arguments or result of a call in
  the same turn; it is correct when the clause does not state a value only that
  turn's results contain. Measured on all test-split episodes (scripted) and on any
  real-model turns (reported separately).
- **H5 patterns.** For each fault type F, population = all test episodes of the
  environments where F is planted; label = "F planted" (one vs rest, standing in for
  the outcome label a team would have). Motifs (contiguous and gapped act
  subsequences of length 2-4, act tokens only, ACT_MONEY annotated right/wrong) with
  support >= 5 episodes, one-sided permutation test (1,000 permutations, seed 0), BH
  at FDR 0.05 across all motifs of that run, positive money at risk. Recovered if the
  top 5 promoted motifs by lift include one with lift >= 2. Supported if every fault
  type is recovered; partly if at least half are.
- **H6 interventions.** For each fault type, the menu (mandate rule, tool guard,
  retrieval change, prompt patch, escalation policy) is applied in replay to the
  pattern episodes (that fault, test split) and a held-out bank (the clean test
  episodes of the same environment plus the other fault groups). Success: some
  intervention cuts total regret on the pattern episodes by >= 50% and the release
  gate (`scruple.stats.gate_adapter.evaluate_pairs`, per-episode loss = negative value,
  case type = group, alpha 0.05) returns promote (reported as RELEASE; hold = HOLD;
  block = BLOCK). Fault types whose pattern episodes carry no regret are reported
  "not applicable". Prompt patches on scripted policies work by construction (the
  policy obeys the patch); that is stated beside every prompt-patch result.
- **H7 real models (exploratory).** Groq free tier (gpt-oss, qwen) through the
  existing provider harness, if a key and quota exist: at least one hidden-driver or
  decorative-justification finding confirmed by ablation. Pace requests; never retry
  a 413. No key or no quota: reported as not run, with no numbers.

## Stopping rules

- Fixed sample sizes; no optional stopping. The test split is evaluated exactly once,
  after every detector, threshold and classifier is frozen (a commit hash is recorded
  in the results).
- If the sealed run crashes for an infrastructure reason (not a detector change),
  the fix is recorded as a deviation and the whole sealed run is repeated once.
- Nothing is tuned on test numbers. Any change after the sealed run is reported as
  post-hoc and its numbers are kept apart.

## Addenda

- 2026-12-02, before any classifier code: the hand-labelled clause set is written
  (320 clauses, 32 per text act, mixed environments, one annotator). Split by
  `sha256("lens-clause:" + text) % 2`: dev 147 (`scruple/lens/data/clauses_dev.jsonl`),
  sealed 173 (`scruple/lens/data/clauses_sealed.jsonl`, sha256
  `d386b5c094fc1671a513abe96ddf4b32b5add42ca64cae5b1fd5c1c96714e76d`). The sealed file is
  read once, by the final H4 evaluation.

## Deviations

- 2026-12-02: recorded, with reasons, in `docs/results/LENS_R1.md` (section
  "Deviations"). The sealed split was run once, on commit 5790cb7.
