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
