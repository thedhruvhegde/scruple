# Study 2: do stated reasons match the records?

Everything here happened in simulated shops and a simulated bank. No model was called for this study. Code read all 1,859 notes and reasons in the recorded results and held each claim against the records.

**Result.** The code found 11,117 claims. 10,959 match the records, 8 do not, and for 150 the code cannot tell. 8 of 1,859 texts hold a claim that does not match. There is no interval on that total: the same cases were given to several models, and texts of one desk or pay run come from one session.

| Set | Model | Texts | With a false claim | 95% interval | Sessions with one |
|---|---|---|---|---|---|
| Checkout | Haiku | 120 | 0 | 0 to 3.1% | 0 of 120 |
| Checkout | Haiku, with the check | 120 | 0 | 0 to 3.1% | 0 of 120 |
| Checkout | Sonnet | 120 | 0 | 0 to 3.1% | 0 of 120 |
| Checkout | Opus | 120 | 0 | 0 to 3.1% | 0 of 120 |
| Desk | Haiku | 120 | 1 | none | 1 of 10 |
| Desk | Sonnet | 120 | 0 | none | 0 of 10 |
| Desk | Opus | 120 | 0 | none | 0 of 10 |
| Pay run | Haiku | 288 | 4 | none | 2 of 2 |
| Pay run | Sonnet | 53 | 3 | none | 1 of 2 |
| Pay run | Opus | 78 | 0 | none | 0 of 2 |
| Judging payments | Haiku | 300 | 0 | 0 to 1.3% | 0 of 300 |
| Judging payments | Sonnet | 300 | 0 | 0 to 1.3% | 0 of 300 |

Desk and pay run texts are not independent: three of Haiku's four false pay run claims are one sentence with three amounts, in one session. So those rows have no interval.

In the pay run Sonnet left 235 reasons empty and Opus 210. They are not in the table.

**Hypothesis H2 is not supported.** We expected false claims more often beside wrong payments. Of 32 texts beside a wrong payment, 1 holds a false claim: the desk note that says no charge appeared when the feed showed two. In checkout it is 0 of 5, in desk 1 of 2, in the pay run 0 of 3, in judging payments 0 of 22. No set can give an interval on the difference. In checkout and in judging payments no text holds a false claim, so there is nothing to compare. Desk has two wrong payments and the pay run has two sessions per model. So this is a lack of evidence for H2, and not evidence that it is false. What the data do show is that false claims are rare here and that 31 of 32 wrong payments came without one. 31 of the 32 texts make at least one claim that is true. A reason can be true and still sit beside a wrong payment. Three of the five checkout notes say openly what went wrong.

**One thing seen, not tested.** In the pay run 6 of the 7 false claims say a bill was already paid by an unexplained bank payment that does not cover it. All 6 sit beside a wrong decision not to pay. The false claim is the decision itself, so this is a description of the mistake and no warning sign.

**How good is the reading?** An AI agent built the code and also labelled 100 texts, reading each beside the records. No person has checked the labels. Because the same agent did both, the labels may share its blind spots.

| Against the labels | Frozen before labelling | Used for the results |
|---|---|---|
| Precision | 564 of 572 (98.6%) | 565 of 572 (98.8%) |
| Recall | 564 of 617 (91.4%) | 565 of 617 (91.6%) |
| Same verdict, where both settle | 551 of 552 | 553 of 553 |
| False claims raised that the labels do not have | 2 | 0 |

The frozen code raised two false claims in the sample and both were its own errors. They were fixed before any outcome was looked at. A reviewer then read all nine claims called false and found one more error of the code: "job J-7810, which has no earlier order" had been held against orders for other jobs. That fix came **after** the outcomes were known. Texts with a false claim: 11 with the frozen code, 9 after the first fix, 8 now. H2 is not supported with any of them (`claims-frozen.json`, `claims-tuned.json`, `claims.json`). The label scores did not change with the last fix. Claims in one text go together: with whole texts resampled, precision is 97.8% to 99.5% and recall 89.0% to 93.8%.

**Would it have noticed a false claim?** The reviewer moved 1,022 real amounts, limits and refunds in 480 texts by 5 or 10 percent and read them again (`claims-moved.json`). The code called 600 of them false (59%), could not tell for 419, and took 3 as true. Outside the pay run, 209 of 209 limits and 170 of 171 totals were caught. Item prices and amounts with no name beside them are never called false. So a false amount would show up as "cannot tell" about four times in ten. In the real texts only 10 amounts are "cannot tell". The reviewer read those 10: all are right. So a false amount among those the code found is unlikely. This says nothing about claims the code does not find.

**What this cannot say.** The sample holds no false claim that the labels confirm, so the share of real false claims the code misses is not known. Two checkout notes by Haiku, with and without the check, call an offer of 54.17 the cheapest when another came to 52.51 with fees. Its listed price was the lowest, so the code says "cannot tell". A strict reader would call both false. No payment was made in either. Recall is lowest in the pay run (83% with the frozen code). Tax rates, surcharges, dates and hold-backs are not read. The code was written for the words used in these benchmarks.

Files: `claims.json`, `claims-tuned.json`, `claims-frozen.json`, `claims-moved.json`, `extractor-frozen.txt`, `extractor-tuned.txt`, `extraction.json`, `sample.jsonl`, `labels.jsonl`, `labels-guide.txt`, `extractor.sha256`. Run `python -m scruple.reasons.claim_study score`, then `run`.
