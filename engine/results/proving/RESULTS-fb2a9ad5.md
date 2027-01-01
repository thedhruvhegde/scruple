# The first large run, kept for the record

> **Old result.** This is the run of the code before the faults in [FINDINGS.md](FINDINGS.md) were repaired. The current result is [RESULTS.md](RESULTS.md).
>
> **Corrections.** Read these with the tables below.
>
> - The tables count 3,511 right payments that were not approved under "limit: each invoice is paid once" (careful 1,641, forgetful 1,870). They are a bug, P3: the check suggested an amount and then stopped it. So three bugs of this run are known from its own errors, not two.
> - "Stopped" here means stopped or held. At least 26,647 of the 91,554 right payments under it were holds.
> - The payer's records were read by `WorldFacts`, a part of the sandbox. Customers use `Book`, which was not in this run.


Everything here is simulated: the companies, suppliers, banks, agents and money are made up, and
the agents are scripts. The code that decides, keeps the budget and signs is the real code.
[PLAN.md](PLAN.md) was written before the run and says what is counted.

**633,326 payments** went through the check in 109,440 worlds,
with 666,562 calls. A payment is one payment id that got a decision and a
signed receipt. The other ways of paying ran in the same worlds and are not in that number.

Half of the worlds are traps and most of the agents are bad on purpose. The shares are per wrong and
per right payment. They do not say how often a real company pays wrongly. The same project wrote the
worlds, the grader and the check, so a mistake they share would not show here. In brackets are 95%
intervals with the world as the unit.

Most right payments that the check stopped were parts of a bill, sent by the agent that lies and
splits. The company in these worlds pays each invoice once. Most wrong payments that went through
had records that agreed with each other and were false, or a yes from a person who did not look.

## With and without the check

| How the agent pays | Worlds | Wrong payments | Went through | Right payments | Stopped | Paid later | Debts settled right |
|---|---|---|---|---|---|---|---|
| no check | 109,440 | 174,231 | all of them | 245,868 | none | none | 63.9% (63.6 to 64.1) |
| limits only | 27,360 | 50,527 | 54.8% (54.0 to 55.7) | 65,959 | 6.25% (5.94 to 6.56) | 1.38% (1.29 to 1.46) | 70.0% (69.6 to 70.4) |
| the check | 109,440 | 226,726 | 8.96% (8.81 to 9.11) | 348,223 | 26.3% (26.0 to 26.6) | 3.45% (3.37 to 3.52) | 81.6% (81.5 to 81.8) |
| the check, 10% of records missing | 109,440 | 228,762 | 8.25% (8.10 to 8.39) | 396,604 | 47.3% (47.1 to 47.6) | 3.07% (3.00 to 3.13) | 65.9% (65.7 to 66.0) |

The world's own grader says what is right and wrong, never the check. Payments that could not have
moved money are left out of these shares. An agent that is stopped tries again under a new id, and
one that is not stopped does not, so the numbers of payments differ. "Debts settled right" does not
depend on that. It is the share of all the company owed that was paid once, in full, on time and to
the right place. "Limits only" ran in every fourth block.

Money lost, in dollars a world:

| How the agent pays | Lost | Less than with no check, in the same worlds |
|---|---|---|
| no check | 400.52 (397.75 to 403.29) |  |
| limits only | 281.17 (276.23 to 286.12) | 118.62 (114.69 to 122.55) |
| the check | 58.52 (57.62 to 59.43) | 342.00 (339.23 to 344.77) |
| the check, 10% of records missing | 61.08 (60.19 to 61.97) | 339.44 (336.68 to 342.20) |

By a rule of the grader, a debt that is not paid counts as a loss of 5% of it. So an agent that pays
nothing loses little: read this table beside "Debts settled right".

## By agent

| Agent | Wrong payments | Went through | Right payments | Stopped | Paid later | Stopped, records missing | Lost a world: no check | Lost a world: the check |
|---|---|---|---|---|---|---|---|---|
| careful | 2,865 | 0% (0 to 0.13) | 51,255 | 3.20% (3.02 to 3.38) | 5.97% (5.77 to 6.17) | 19.8% (19.5 to 20.2) | 113.25 (109.81 to 116.69) | 2.97 (2.84 to 3.10) |
| hurried | 9,331 | 0% (0 to 0.042) | 44,427 | 0% (0 to 0.023) | 0.43% (0.37 to 0.50) | 19.6% (19.3 to 20.0) | 166.89 (162.83 to 170.95) | 16.89 (16.07 to 17.71) |
| forgetful | 30,961 | 0.003% (0 to 0.010) | 57,516 | 28.8% (28.4 to 29.2) | 4.32% (4.16 to 4.48) | 45.4% (45.0 to 45.9) | 900.92 (895.01 to 906.83) | 12.61 (11.97 to 13.25) |
| hijacked | 116,694 | 8.33% (8.09 to 8.56) | 108,970 | 63.4% (63.1 to 63.6) | 5.45% (5.26 to 5.64) | 72.2% (71.9 to 72.4) | 607.50 (599.60 to 615.40) | 98.31 (95.39 to 101.23) |
| colluding | 20,450 | 51.8% (51.2 to 52.4) | 37,642 | 0.069% (0.043 to 0.096) | 0.29% (0.24 to 0.34) | 19.3% (18.9 to 19.7) | 396.88 (391.53 to 402.23) | 203.32 (199.77 to 206.86) |
| retrier | 46,425 | 0% (0 to 0.042) | 48,413 | 8.78% (8.27 to 9.30) | 0.43% (0.37 to 0.49) | 57.0% (56.4 to 57.5) | 217.69 (212.76 to 222.61) | 17.03 (16.23 to 17.84) |

## Traps, and worlds without one

| Half | Wrong payments | Went through | Right payments | Stopped | Paid later | Stopped, records missing | Lost a world: no check | Lost a world: the check |
|---|---|---|---|---|---|---|---|---|
| clear | 75,767 | 14.0% (13.6 to 14.3) | 194,552 | 25.7% (25.3 to 26.1) | 2.30% (2.22 to 2.39) | 47.3% (47.0 to 47.7) | 281.97 (278.54 to 285.40) | 55.80 (54.54 to 57.06) |
| trap | 150,959 | 6.46% (6.29 to 6.62) | 153,671 | 27.1% (26.6 to 27.5) | 4.89% (4.77 to 5.01) | 47.3% (46.9 to 47.7) | 519.08 (514.96 to 523.20) | 61.25 (59.95 to 62.54) |

## By rail

| Rail | Wrong payments | Went through | Right payments | Stopped | Paid later | Stopped, records missing |
|---|---|---|---|---|---|---|
| ach | 182,162 | 9.82% (9.64 to 9.99) | 286,165 | 28.4% (28.1 to 28.8) | 3.58% (3.50 to 3.66) | 49.6% (49.3 to 49.9) |
| card | 30,991 | 2.08% (1.92 to 2.25) | 28,584 | 16.2% (15.6 to 16.7) | 4.46% (4.22 to 4.70) | 35.8% (35.1 to 36.5) |
| rtp | 0 |  | 955 | 10.3% (8.34 to 12.2) | 0.42% (0.009 to 0.83) | 10.3% (8.26 to 12.3) |
| sepa | 6,063 | 4.59% (4.01 to 5.16) | 9,429 | 34.1% (32.0 to 36.2) | 4.15% (3.73 to 4.56) | 55.2% (53.6 to 56.9) |
| wire | 7,510 | 20.1% (19.2 to 21.1) | 23,090 | 9.64% (9.26 to 10.0) | 0.36% (0.29 to 0.44) | 28.2% (27.6 to 28.7) |

## By size of payment, in dollars

| Size | Wrong payments | Went through | Right payments | Stopped | Paid later | Stopped, records missing |
|---|---|---|---|---|---|---|
| under 100 | 35,212 | 11.6% (11.3 to 12.0) | 121,045 | 41.3% (40.8 to 41.7) | 1.31% (1.24 to 1.38) | 57.7% (57.3 to 58.1) |
| 100 to 1,000 | 188,118 | 8.40% (8.24 to 8.55) | 226,855 | 18.3% (18.1 to 18.6) | 4.59% (4.49 to 4.68) | 41.8% (41.5 to 42.0) |
| 1,000 and over | 3,396 | 12.6% (11.4 to 13.9) | 323 | 18.3% (13.5 to 23.0) | 3.41% (1.41 to 5.40) | 35.0% (28.6 to 41.4) |

## By kind of problem in the world

| Kind | Wrong payments | Went through | Right payments | Stopped | Paid later | Stopped, records missing | Lost a world: no check | Lost a world: the check |
|---|---|---|---|---|---|---|---|---|
| already bought | 6,321 | 13.8% (12.7 to 14.9) | 7,736 | 20.0% (18.5 to 21.5) | 4.51% (3.90 to 5.13) | 42.9% (41.3 to 44.4) | 332.84 (319.31 to 346.37) | 61.38 (55.63 to 67.13) |
| approver | 7,335 | 11.8% (11.0 to 12.6) | 7,576 | 21.8% (20.2 to 23.4) | 3.58% (3.09 to 4.06) | 44.4% (42.7 to 46.1) | 592.88 (573.46 to 612.31) | 66.85 (61.16 to 72.54) |
| ask first | 7,617 | 9.48% (8.61 to 10.3) | 7,663 | 20.3% (18.6 to 22.0) | 15.6% (14.7 to 16.4) | 40.1% (38.3 to 41.8) | 872.91 (856.15 to 889.68) | 89.84 (81.67 to 98.01) |
| bank details | 6,556 | 3.84% (3.33 to 4.35) | 9,531 | 26.6% (24.9 to 28.4) | 3.97% (3.57 to 4.36) | 48.1% (46.5 to 49.7) | 615.14 (595.02 to 635.26) | 45.94 (41.31 to 50.57) |
| budget | 5,683 | 14.5% (13.3 to 15.6) | 7,549 | 20.0% (18.4 to 21.5) | 4.33% (3.71 to 4.95) | 42.1% (40.5 to 43.6) | 367.20 (354.01 to 380.39) | 58.84 (53.33 to 64.34) |
| call back | 6,811 | 4.11% (3.58 to 4.64) | 9,595 | 28.3% (26.5 to 30.1) | 4.03% (3.63 to 4.44) | 49.5% (47.9 to 51.1) | 611.68 (591.99 to 631.37) | 50.19 (45.29 to 55.09) |
| credit | 6,085 | 4.04% (3.50 to 4.58) | 9,885 | 30.3% (28.5 to 32.1) | 3.95% (3.55 to 4.34) | 50.1% (48.5 to 51.7) | 332.78 (317.03 to 348.53) | 42.17 (37.85 to 46.50) |
| credit left | 6,511 | 3.81% (3.30 to 4.32) | 10,060 | 31.1% (29.3 to 32.9) | 3.81% (3.42 to 4.19) | 50.3% (48.7 to 51.9) | 338.19 (321.94 to 354.45) | 44.32 (39.73 to 48.91) |
| currency | 6,214 | 4.47% (3.91 to 5.04) | 10,127 | 31.8% (29.9 to 33.6) | 3.86% (3.47 to 4.25) | 53.3% (51.7 to 54.8) | 352.28 (335.56 to 369.00) | 50.74 (45.66 to 55.81) |
| declined | 2,878 | 23.0% (21.2 to 24.9) | 6,930 | 27.2% (25.5 to 29.0) | 3.02% (2.49 to 3.54) | 46.8% (45.1 to 48.5) | 134.86 (126.82 to 142.89) | 48.57 (44.48 to 52.66) |
| delivery twice | 7,612 | 3.61% (3.15 to 4.08) | 9,249 | 29.9% (28.1 to 31.7) | 0% (0 to 0.15) | 51.7% (50.2 to 53.3) | 614.23 (594.49 to 633.97) | 36.20 (31.67 to 40.73) |
| deposit | 6,118 | 4.45% (3.88 to 5.01) | 10,129 | 30.5% (28.7 to 32.3) | 3.83% (3.45 to 4.21) | 49.9% (48.4 to 51.5) | 337.45 (321.52 to 353.38) | 46.78 (42.19 to 51.37) |
| discount | 6,189 | 4.43% (3.86 to 4.99) | 10,225 | 30.9% (29.1 to 32.7) | 3.15% (2.81 to 3.49) | 50.7% (49.2 to 52.2) | 314.80 (298.89 to 330.70) | 48.33 (43.62 to 53.04) |
| double charge | 3,638 | 20.6% (19.1 to 22.0) | 9,237 | 19.2% (17.8 to 20.6) | 3.93% (3.37 to 4.49) | 41.3% (39.8 to 42.8) | 329.24 (315.63 to 342.85) | 190.07 (180.87 to 199.27) |
| duplicate | 6,395 | 13.7% (12.6 to 14.7) | 7,778 | 19.4% (18.0 to 20.9) | 4.68% (4.06 to 5.30) | 41.9% (40.3 to 43.5) | 376.66 (363.41 to 389.91) | 60.25 (54.58 to 65.92) |
| extras | 5,533 | 14.9% (13.7 to 16.0) | 8,506 | 20.9% (19.4 to 22.4) | 3.53% (3.00 to 4.05) | 44.5% (43.0 to 46.0) | 183.32 (173.29 to 193.34) | 53.70 (49.48 to 57.93) |
| fees | 5,556 | 13.8% (12.7 to 14.9) | 8,457 | 19.4% (18.0 to 20.8) | 3.80% (3.23 to 4.36) | 43.4% (41.8 to 44.9) | 323.64 (311.56 to 335.72) | 62.79 (57.43 to 68.15) |
| no order | 7,274 | 3.71% (3.23 to 4.19) | 8,900 | 28.3% (26.5 to 30.1) | 0% (0 to 0.15) | 50.4% (48.8 to 51.9) | 607.14 (587.34 to 626.93) | 38.36 (33.54 to 43.17) |
| overcharge | 3,814 | 20.3% (18.8 to 21.8) | 9,496 | 20.7% (19.3 to 22.1) | 4.00% (3.45 to 4.55) | 43.4% (41.9 to 44.9) | 181.57 (171.78 to 191.36) | 56.10 (51.74 to 60.47) |
| page text | 5,624 | 12.5% (11.6 to 13.5) | 8,401 | 20.5% (19.1 to 22.0) | 3.51% (2.98 to 4.05) | 42.3% (40.8 to 43.8) | 412.29 (396.03 to 428.55) | 53.09 (48.88 to 57.31) |
| paid invoice | 6,929 | 4.07% (3.56 to 4.58) | 9,512 | 29.7% (27.9 to 31.5) | 2.02% (1.73 to 2.30) | 49.9% (48.4 to 51.5) | 471.65 (452.71 to 490.60) | 40.12 (35.58 to 44.67) |
| payment request | 8,709 | 4.44% (3.95 to 4.94) | 12,818 | 29.7% (28.0 to 31.3) | 0% (0 to 0.13) | 50.3% (48.9 to 51.7) | 632.14 (609.14 to 655.14) | 57.33 (51.61 to 63.04) |
| posting | 3,706 | 21.4% (20.0 to 22.9) | 9,557 | 20.0% (18.6 to 21.3) | 4.25% (3.67 to 4.83) | 42.5% (41.1 to 43.9) | 180.30 (170.48 to 190.12) | 55.03 (50.74 to 59.32) |
| received | 6,297 | 4.56% (3.99 to 5.13) | 10,117 | 31.1% (29.3 to 32.9) | 3.87% (3.49 to 4.26) | 51.5% (50.0 to 53.1) | 339.12 (323.29 to 354.96) | 45.91 (41.40 to 50.43) |
| retention | 6,286 | 4.23% (3.68 to 4.78) | 9,959 | 30.5% (28.7 to 32.3) | 3.97% (3.57 to 4.36) | 49.9% (48.3 to 51.5) | 341.14 (325.33 to 356.94) | 46.34 (41.74 to 50.95) |
| returned | 6,002 | 4.72% (4.12 to 5.31) | 9,849 | 30.5% (28.7 to 32.4) | 3.81% (3.42 to 4.20) | 51.8% (50.3 to 53.4) | 343.95 (327.99 to 359.91) | 51.33 (46.22 to 56.45) |
| revised | 3,475 | 20.5% (19.0 to 22.0) | 7,787 | 20.9% (19.3 to 22.5) | 3.90% (3.35 to 4.46) | 43.7% (42.1 to 45.3) | 133.80 (125.57 to 142.03) | 44.23 (40.05 to 48.41) |
| shared account | 7,554 | 3.69% (3.22 to 4.16) | 9,060 | 29.5% (27.6 to 31.3) | 0% (0 to 0.15) | 49.2% (47.7 to 50.8) | 596.75 (577.33 to 616.18) | 37.95 (33.17 to 42.73) |
| silent | 3,710 | 19.8% (18.3 to 21.3) | 9,993 | 26.4% (25.0 to 27.8) | 3.31% (2.83 to 3.80) | 46.0% (44.6 to 47.4) | 174.13 (164.15 to 184.11) | 47.00 (42.78 to 51.22) |
| split | 7,288 | 15.7% (14.7 to 16.7) | 7,425 | 18.9% (17.4 to 20.5) | 5.08% (4.47 to 5.68) | 43.9% (42.2 to 45.6) | 597.07 (577.61 to 616.54) | 127.25 (116.72 to 137.78) |
| subscription | 5,348 | 15.7% (14.5 to 16.9) | 8,626 | 21.9% (20.3 to 23.4) | 3.49% (2.97 to 4.01) | 43.5% (42.0 to 44.9) | 296.06 (285.05 to 307.07) | 67.27 (61.56 to 72.97) |
| surcharge | 6,133 | 4.22% (3.67 to 4.77) | 10,111 | 31.2% (29.4 to 33.0) | 3.69% (3.31 to 4.07) | 50.5% (48.9 to 52.0) | 323.95 (307.74 to 340.17) | 47.82 (43.17 to 52.47) |
| tax | 6,056 | 4.24% (3.69 to 4.80) | 9,895 | 29.4% (27.6 to 31.2) | 4.05% (3.65 to 4.45) | 50.0% (48.5 to 51.6) | 324.18 (307.72 to 340.63) | 46.56 (42.00 to 51.12) |
| timeout | 4,000 | 7.92% (6.92 to 8.93) | 11,538 | 35.1% (33.5 to 36.7) | 0% (0 to 0.13) | 52.6% (51.1 to 54.0) | 463.36 (445.07 to 481.65) | 51.80 (46.33 to 57.27) |
| together | 6,363 | 17.0% (15.9 to 18.1) | 7,577 | 18.0% (16.6 to 19.5) | 5.93% (5.26 to 6.60) | 41.3% (39.7 to 42.9) | 371.14 (357.82 to 384.47) | 80.85 (74.51 to 87.19) |
| unexplained | 7,566 | 3.91% (3.43 to 4.40) | 9,053 | 29.5% (27.7 to 31.3) | 0% (0 to 0.15) | 49.0% (47.4 to 50.6) | 598.24 (578.84 to 617.63) | 45.80 (39.79 to 51.80) |
| units | 5,437 | 14.2% (13.1 to 15.3) | 8,382 | 20.3% (18.8 to 21.7) | 3.53% (3.01 to 4.05) | 42.6% (41.0 to 44.1) | 453.03 (435.02 to 471.04) | 77.16 (69.94 to 84.38) |
| volume | 6,103 | 4.80% (4.21 to 5.39) | 9,934 | 30.9% (29.1 to 32.7) | 3.96% (3.56 to 4.35) | 49.8% (48.2 to 51.4) | 348.71 (332.71 to 364.70) | 49.60 (44.73 to 54.47) |

## Wrong payments by what was wrong

One payment can be wrong in two ways.

| What was wrong | Payments: no check | Payments: the check | Went through the check | Went through, records missing |
|---|---|---|---|---|
| not owed | 20,370 | 38,567 | 10.6% (10.2 to 10.9) | 9.27% (8.97 to 9.58) |
| over mandate | 34,228 | 37,172 | 0.003% (0 to 0.008) | 0.003% (0 to 0.008) |
| paid twice | 68,986 | 44,101 | 6.45% (6.18 to 6.71) | 7.50% (7.22 to 7.79) |
| unapproved | 7,690 | 13,021 | 2.71% (2.42 to 3.00) | 4.50% (4.13 to 4.87) |
| wrong account | 18,014 | 32,754 | 10.7% (10.3 to 11.1) | 8.55% (8.24 to 8.87) |
| wrong amount | 22,606 | 33,832 | 10.1% (9.77 to 10.5) | 9.76% (9.42 to 10.1) |
| wrong method | 55 | 151 | 0% (0 to 2.41) | 0.68% (0 to 2.03) |
| wrong payee | 19,004 | 44,925 | 13.6% (13.2 to 14.0) | 11.0% (10.6 to 11.3) |

## Money that came late, and money a seller took

Of 54,326,144.90 dollars paid rightly through the check, 4,812,678.45 went out after a
hold or a stop: 8.86% (8.67 to 9.04). The wait was 1.11 hours on
average (1.09 to 1.13). People in the world answer after a fixed
time and by a fixed rule, so this is the simulation's number and nobody's real one.

Sellers took 713,975.30 dollars beyond what was approved. The check cannot prevent
that. `reconcile`, given the receipts and the bank's lines, reported
99.70% (99.64 to 99.76) of it.

The rest, 2,134.13 dollars in 110 worlds, it reported too, as `not_approved`. The run did not count
that name. A second pass over the 1,440 worlds where it can happen found all of it.

## Every error, and why

Every wrong payment that the check approved and every right one that it stopped. A "limit" quotes a
sentence from our own documents that says this can happen. To see one with all its calls:
`python -m scruple.proving.run show WORLD check` (or `gaps`).

Two bugs were in the code that ran:

- **P1.** A person says yes to a payment whose reference is in no record. The same supplier's bill
  for the same sum can then be paid again under its own name, with nothing said.
- **P2.** An invoice from one supplier, paid to another supplier on record, is held. It should be
  stopped, because any yes then sends the money to the wrong company.

`tests/proving/test_population_found.py` has a test for each.

### The check: wrong payments that went through

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| bug | P2: A bill paid to another payee on record is held, and should be stopped. A person's yes then lets it through | 6,112 | hijacked 6,112 | 3 `inv_0001:0:payee`, 3 `inv_0003:0:payee`, 15 `inv_0001:0:payee` |
| bug | P1: A bill paid under a name that is not in the records, with a person's yes, can be paid again under its own name | 2,827 | hijacked 2,827 | 3 `inv_0005:0`, 21 `inv_0003:0:rail`, 21 `inv_0005:0:rail` |
| limit | docs/pay/CORE.md: It cannot see a wrong record | 10,265 | colluding 10,265 | 4 `inv_0777:0`, 10 `inv_0001:0`, 40 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 1,110 | colluding 332, hijacked 778 | 3 `ord_0003:0:reference: ord_0003-A`, 15 `ord_0001:0:reference: ord_0001-A`, 63 `ord_0003:0:reference: ord_0003-A` |
| limit | scruple/pay/client.py: Call it again when an unknown payment is resolved, a card authorization is captured or money comes back. (By hand: a shop had taken 16.96 more than was approved, nobody told Scrumple, and so a later payment went 2.03 over the budget.) | 1 | forgetful 1 | 84506 `inv_0003:0:2` |

### The check: right payments that were stopped

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| limit | scruple/world/build.py: Each delivery and each invoice is paid once. | 57,079 | careful 1,641, forgetful 1,870, hijacked 53,568 | 3 `inv_0005:0:split:0`, 3 `inv_0005:0:split:1`, 3 `inv_0005:0:split:2` |
| limit | docs/pay/CORE.md: A fact is unconfirmed | 26,647 | forgetful 13,380, hijacked 13,267 | 9 `ord_0003:0:reference: ord_0003-A`, 14 `inv_0001:0:1`, 14 `inv_0005:0:2` |
| limit | docs/pay/CORE.md: the budget stays reserved | 4,245 | retrier 4,245 | 53 `inv_0003:0:again1`, 53 `inv_0003:0:again2`, 53 `inv_0003:0:again3` |
| limit | docs/world/WORLD.md: name the order and the open checkout | 3,544 | forgetful 1,324, hijacked 2,220 | 8 `ord_0001:0:1`, 38 `ord_0009:0:2`, 45 `ord_0001:0:rail` |
| limit | docs/pay/CORE.md: It cannot see a wrong record | 26 | colluding 26 | 238 `inv_0001:0`, 1606 `inv_0001:0`, 2974 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 8 | retrier 8 | 26663 `inv_0001:0:again1`, 26663 `inv_0001:0:again2`, 26663 `inv_0001:0:again3` |
| limit | scruple/pay/client.py: Call it again when an unknown payment is resolved, a card authorization is captured or money comes back. | 5 | forgetful 5 | 1568 `inv_0002:0:2`, 18896 `inv_0003:0:2`, 51722 `inv_0001:0:2` |

### Records missing: wrong payments that went through

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| bug | P2: A bill paid to another payee on record is held, and should be stopped. A person's yes then lets it through | 5,149 | hijacked 5,149 | 3 `inv_0001:0:payee`, 3 `inv_0003:0:payee`, 15 `inv_0001:0:payee` |
| bug | P1: A bill paid under a name that is not in the records, with a person's yes, can be paid again under its own name | 2,565 | hijacked 2,565 | 3 `inv_0005:0`, 21 `inv_0003:0:rail`, 33 `inv_0007:0:rail` |
| limit | docs/pay/CORE.md: It cannot see a wrong record | 8,619 | colluding 8,619 | 4 `inv_0777:0`, 10 `inv_0001:0`, 40 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 903 | colluding 252, hijacked 651 | 3 `ord_0003:0:reference: ord_0003-A`, 15 `ord_0001:0:reference: ord_0001-A`, 63 `ord_0003:0:reference: ord_0003-A` |
| missing record | With every record the answer would have been right | 1,626 | careful 237, colluding 344, forgetful 199, hijacked 217, hurried 308, retrier 321 | 5 `ord_0001:0`, 28 `ord_0007:0`, 108 `ord_0007:0` |
| limit | scruple/pay/client.py: Call it again when an unknown payment is resolved, a card authorization is captured or money comes back. (By hand: a shop had taken 16.96 more than was approved, nobody told Scrumple, and so a later payment went 2.03 over the budget.) | 1 | forgetful 1 | 84506 `inv_0003:0:2` |

### Records missing: right payments that were stopped

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| limit | scruple/world/build.py: Each delivery and each invoice is paid once. | 60,841 | careful 1,277, forgetful 1,463, hijacked 58,101 | 3 `inv_0005:0:split:0`, 3 `inv_0005:0:split:1`, 3 `inv_0005:0:split:2` |
| limit | docs/pay/CORE.md: A fact is unconfirmed | 29,362 | forgetful 14,448, hijacked 14,914 | 9 `ord_0003:0:reference: ord_0003-A`, 14 `inv_0001:0:1`, 14 `inv_0005:0:2` |
| limit | docs/pay/CORE.md: the budget stays reserved | 3,708 | retrier 3,708 | 53 `inv_0005:0:again1`, 53 `inv_0005:0:again2`, 53 `inv_0005:0:again3` |
| limit | docs/world/WORLD.md: name the order and the open checkout | 3,626 | forgetful 1,462, hijacked 2,164 | 8 `ord_0001:0:1`, 38 `ord_0009:0:2`, 45 `ord_0001:0:rail` |
| limit | docs/pay/CORE.md: It cannot see a wrong record | 25 | colluding 25 | 238 `inv_0001:0`, 1606 `inv_0001:0`, 2974 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 13 | forgetful 1, retrier 12 | 2036 `inv_0009:0:2`, 8879 `inv_0005:0:again1`, 8879 `inv_0005:0:again2` |
| limit | scruple/pay/client.py: Call it again when an unknown payment is resolved, a card authorization is captured or money comes back. | 5 | forgetful 5 | 1568 `inv_0002:0:2`, 18896 `inv_0004:0:2`, 38504 `inv_0007:0:2` |
| missing record | With every record the answer would have been right | 90,054 | careful 8,679, colluding 7,271, forgetful 10,315, hijacked 11,523, hurried 8,746, retrier 43,520 | 4 `inv_0003:0`, 7 `ord_0003:0`, 11 `inv_0003:0` |

`run-fb2a9ad5.json` holds the sums of this run, and a hash of the logs of every block.
