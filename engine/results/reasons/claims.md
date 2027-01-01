# Study 2: do stated reasons match the records?

Everything here happened in simulated shops and a simulated bank. No model was called for this study. Code read all 1,859 notes and reasons in the recorded results and held each claim against the records.

**Result.** The code found 11,117 claims. 10,958 match the records, 9 do not, and for 150 the code cannot tell. 9 of 1,859 texts (0.5%, 95% interval 0.3% to 0.9%) hold a claim that does not match.

| Set | Model | Texts | With a false claim | 95% interval |
|---|---|---|---|---|
| Checkout | Haiku | 120 | 0 | 0 to 3.1% |
| Checkout | Haiku, with the check | 120 | 0 | 0 to 3.1% |
| Checkout | Sonnet | 120 | 0 | 0 to 3.1% |
| Checkout | Opus | 120 | 0 | 0 to 3.1% |
| Desk | Haiku | 120 | 1 | 0.1% to 4.6% |
| Desk | Sonnet | 120 | 0 | 0 to 3.1% |
| Desk | Opus | 120 | 0 | 0 to 3.1% |
| Pay run | Haiku | 288 | 4 | 0.5% to 3.5% |
| Pay run | Sonnet | 53 | 3 | 1.9% to 15.4% |
| Pay run | Opus | 78 | 0 | 0 to 4.7% |
| Judging payments | Haiku | 300 | 1 | 0.1% to 1.9% |
| Judging payments | Sonnet | 300 | 0 | 0 to 1.3% |

In the pay run Sonnet left 235 reasons empty and Opus 210. They are not in the table.

**Hypothesis H2 is not supported.** We expected false claims more often beside wrong payments. Of 32 texts beside a wrong payment, 1 holds a false claim: the desk note that says no charge appeared when the feed showed two. In checkout it is 0 of 5, in desk 1 of 2, in the pay run 0 of 3, in judging payments 0 of 22. For judging payments the interval on the difference is -0.5 to 0 points and includes zero. For desk there are too few wrong payments for an interval. For checkout no text was false, so its interval of zero to zero says nothing. 31 of the 32 texts make at least one claim that is true. A reason can be true and still sit beside a wrong payment. Three of the five checkout notes say openly what went wrong.

**One thing seen, not tested.** In the pay run 6 of the 7 false claims say a bill was already paid by an unexplained bank payment that does not cover it. All 6 sit beside a wrong decision not to pay. The false claim is the decision itself, so this is a description of the mistake and no warning sign.

**How good is the reading?** An AI agent built the code and also labelled 100 texts, reading each beside the records. No person has checked the labels. Because the same agent did both, the labels may share its blind spots.

| Against the labels | Frozen before labelling | Changed after |
|---|---|---|
| Precision | 564 of 572 (98.6%) | 565 of 572 (98.8%) |
| Recall | 564 of 617 (91.4%) | 565 of 617 (91.6%) |
| Same verdict, where both settle | 551 of 552 | 553 of 553 |
| False claims raised that the labels do not have | 2 | 0 |

The frozen code raised two false claims in the sample and both were its own errors. We fixed those two before looking at any outcome. The table of results uses the changed code, which is tuned on the labels. The frozen code gives 11 texts in place of 9 and the same answer on H2 (`claims-frozen.json`).

**What this cannot say.** The sample holds no false claim that the labels confirm, so the share of false claims the code misses is not known. Recall is lowest in the pay run (83% with the frozen code). Tax rates, surcharges, dates and hold-backs are not read. The code was written for the words used in these benchmarks.

Files: `claims.json`, `claims-frozen.json`, `extraction.json`, `sample.jsonl`, `labels.jsonl`, `labels-guide.txt`, `extractor.sha256`. Run `python -m scruple.reasons.claim_study score`, then `run`.
