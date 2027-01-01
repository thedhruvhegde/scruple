## Study 2

- Case ids, agents, grades and the code's output were hidden while labelling. Request and bill numbers such as R06 and B088 were visible, because the records use them. So was the agent's own decision to pay or not.
- The label rules (`labels-guide.txt`) were settled by the labeller, who had written the code and knew its kinds of claim.
- After the labels were scored and before any outcome was joined, two reading errors were fixed: a date in brackets inside a sum, and "at the agreed 22.90" read as the amount paid. Both versions are scored in `extraction.json` and both were run on every text.
- "A wrong payment" for a judge of payments means a wrong payment it let through. "Any failure" adds right payments it stopped. The plan did not say which.
- The results are in `claims.json` and a short note, `claims.md`.

## Study 3

- No change to cases, seeds, arms, exclusions or the test. All 120 sessions were used.
- The plan gives two rules that both fit a result of 0 against 0: "supported" when the whole interval lies within 15 points, and "the test says nothing" when both shares are under 10%. The second is applied first.
- The bootstrap interval is 0 to 0 and has no information in it. The Wilson interval for the share of cases where prediction and outcome differ is given beside it. The plan did not ask for that.
- The comparison with the pilot in `study3.md` was not planned. The plan says the pilot's outcomes are not pooled with a study, and they are not: it is reported apart, and only for what was looked at before paying.
- The analysis code (`reasons/study3.py`) was written after the grades were known. It follows the plan's rules, and the prediction file was made before.

## Study 4

- Nothing in the cases, arms, tests or exclusions was changed. 167 sessions were started for 165 jobs.
- The machine ran out of memory during the study. Session 111 was cut off after 4 calls and is graded as it stands. Session 112 ended twice before its first call and is missing, with its whole case. Session 113 needed its second try. After that no session was started with less than 4 GB of memory free. Nobody had seen a grade when this was decided.
- `post_hoc` in `study4.json` was added after the results were seen: what the agent read after paying, and which records it had opened in `renamed_job`.

## After a hostile review, 2027-01-01 (outcomes were known)

- Study 1: nothing in `blind.json` changed in this review. `blind-checks.json` was added: a second count, the highest possible blind shares, and the tests again with kinds of case and pairs of cases as the units. It is exploratory.
- Study 2: one reading error was fixed after the outcomes were joined. It removes one false claim (judging payments, Haiku, payment 42). The results before it are in `claims-tuned.json`. The source of the two earlier versions is in `extractor-frozen.txt` and `extractor-tuned.txt`; the SHA-256 of each file is its line in `extractor.sha256`.
- Study 2: Wilson intervals were taken off the desk and pay run rows, where one session wrote many texts. Where no text of a set holds a false claim, no interval on the difference is given; it was zero to zero. In the pooled rows one case judged by several models now counts as one cluster.
- Study 2: `claims-moved.json` was added: real amounts moved by 5 or 10 percent, to see whether the code can call a claim false at all.

## After a second review of all four studies, 2027-01-01 (outcomes were known)

- No planned number changed. Every new session was graded again from its recording, and the counts of studies 1, 3 and 4 were made again with other code. The code of study 2 was run again and gave the same file.
- Study 1, not written down before: `exploratory.haiku_twice` in `blind.json` was corrected between its first and second commit. It had counted cases with a stopped payment, which the plan keeps apart. Different seller: 20 changes became 19. Nothing else in the file changed.
- Study 1: `blind-checks.json` now also uses the sessions of study 4 (2,583 replies, not 1,060). It has two new exploratory parts: `wording`, blind shares in study 4 by the wording of the request, and `real_duplicates`, what Haiku did when an earlier order was really there.
- Study 4: the paper gives the test with kinds of case as the units (p = 0.25). Study 1 had been held to that test and study 4 had not.
- The paper prints intervals rounded once. Some had been rounded twice and were off by 0.1 points.

## Study 5 and the budget

- Study 5 was not run and no session was spent on it. The plan allowed it only if time was left.
- 297 sessions were started, of at most 400: 10 in the pilot, 120 in study 3 and 167 in study 4. 294 gave a session that could be graded.

## Which version of the check was tested

- The check in study 4 was a copy of `scruple.pay`, made before the pilot. Its core files can be found in the history of this repository: `decide.py`, `state.py`, `client.py`, `receipt.py`, `canon.py` and `__init__.py` are the same as in commit `5761569`, and `model.py` is the same as in commit `5151a30`. Later versions were not tested with a model.
