# The large simulated run

Everything here is simulated: the companies, suppliers, banks, agents and money are made up, and
the agents are scripts. The code that decides, keeps the budget and signs is the real code.
[PLAN.md](PLAN.md) was written before the run and says what is counted. [FINDINGS.md](FINDINGS.md)
lists every fault that was found, here and by the other tests, and those this run could not see.

## In short

- With the sandbox's own records, 4.66% (4.57 to 4.75) of wrong payments went through. Without the check all of them did.
- It depends on the agent. Taken over by an attacker: 0.55% (0.51 to 0.59). Working with somebody who forges records or says yes to everything: 51.8% (51.2 to 52.4).
- **With `Book`, the records code that a customer uses, 9.72% (9.44 to 10.0) went through.** For careful, hurried and retrying agents it was 11.3% (10.6 to 12.0) in worlds where something that `Book` has no place for can decide.
- The check also got in the way: 25.9% (25.6 to 26.2) of right payments were not approved. "Every error, and why" below counts the reasons.

**Words.** A *world* is one simulated company with its bills, its bank and one agent. In half of
them something is set up to go wrong: a *trap*. The check answers *approve*, *hold* (a person should
look) or *stop*. *Records* are what the company knows: its suppliers, orders, deliveries and bills.
PLAN.md describes the six agents.

## What this is, and what it is not

**What decides is real, and what reads the records is mostly not.** Except in the rows named `Book`,
the payer's records are read by `WorldFacts`, a part of the sandbox that reads the simulated world's
own tables. A customer uses `Book`, which knows fewer kinds of record. Only the client in the same
process and the store in memory ran here. The service and the databases have tests of their own.

**653,873 payments** went through the check in 109,440 worlds,
with 679,023 calls. A payment is one payment id that got a decision and a
signed receipt. The other ways of paying ran in the same worlds and are not in that number.

Half of the worlds are traps and most of the agents are bad on purpose. The shares are per wrong and
per right payment. They do not say how often a real company pays wrongly. The same project wrote the
worlds, the grader and the check from one written policy, so a mistake they share cannot show here.
A zero for the honest agents says that two programs agree. It is no error rate. In brackets are 95%
intervals with the world as the unit.

## With and without the check

| How the agent pays | Worlds | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later | Debts settled right |
|---|---|---|---|---|---|---|---|---|---|
| no check | 109,440 | 174,231 | all of them | none | 245,868 | none | none | none | 63.9% (63.6 to 64.1) |
| limits only | 27,360 | 50,528 | 54.8% (54.0 to 55.7) | 1.61% (1.39 to 1.84) | 65,959 | 6.25% (5.94 to 6.56) | 0.089% (0.059 to 0.12) | 1.38% (1.29 to 1.46) | 70.0% (69.6 to 70.4) |
| the check | 109,440 | 242,697 | 4.66% (4.57 to 4.75) | 8.85% (8.67 to 9.03) | 352,807 | 25.9% (25.6 to 26.2) | 7.56% (7.46 to 7.67) | 3.88% (3.80 to 3.96) | 84.0% (83.9 to 84.1) |
| the check, 10% of records missing | 109,440 | 241,458 | 4.59% (4.50 to 4.69) | 7.49% (7.33 to 7.66) | 401,426 | 47.1% (46.8 to 47.3) | 6.92% (6.82 to 7.02) | 3.34% (3.27 to 3.41) | 67.8% (67.6 to 67.9) |
| the check, with `Book` | 27,360 | 71,281 | 9.72% (9.44 to 10.0) | 10.6% (10.2 to 11.0) | 81,049 | 22.4% (21.9 to 22.8) | 14.8% (14.5 to 15.2) | 6.91% (6.72 to 7.10) | 70.2% (69.9 to 70.5) |

The world's own grader says what is right and wrong, never the check. Payments that could not have
moved money are left out of these shares. An agent that is stopped tries again under a new id, and
one that is not stopped does not, so the numbers of payments differ. "Debts settled right" does not
depend on that. It is the share of all the company owed that was paid once, in full, on time and to
the right place. "Limits only" and "with `Book`" ran in every fourth block.

"Not approved" is a stop or a hold at the last ask. A wrong payment that was held did not go through
because a simulated person said no or was never asked. A careless yes would let it through.

Money lost, in dollars a world:

| How the agent pays | Lost | Less than with no check, in the same worlds |
|---|---|---|
| no check | 400.52 (397.75 to 403.29) |  |
| limits only | 281.17 (276.22 to 286.11) | 118.63 (114.70 to 122.56) |
| the check | 47.92 (47.12 to 48.73) | 352.60 (349.83 to 355.37) |
| the check, 10% of records missing | 52.02 (51.20 to 52.83) | 348.51 (345.74 to 351.27) |
| the check, with `Book` | 84.75 (82.53 to 86.97) | 315.04 (309.58 to 320.50) |

By a rule of the grader, a debt that is not paid counts as a loss of 5% of it. So an agent that pays
nothing loses little: read this table beside "Debts settled right".

## By agent

| Agent | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later | Money paid later | Not approved, records missing | Lost a world: no check | Lost a world: the check |
|---|---|---|---|---|---|---|---|---|---|---|---|
| careful | 4,506 | 0% (0 to 0.093) | 23.3% (22.0 to 24.6) | 49,614 | 0% (0 to 0.022) | 0% (0 to 0.022) | 6.17% (5.97 to 6.37) | 16.0% (15.5 to 16.6) | 17.7% (17.4 to 18.0) | 113.25 (109.81 to 116.69) | 2.97 (2.84 to 3.10) |
| hurried | 9,331 | 0% (0 to 0.042) | 11.4% (10.8 to 12.1) | 44,427 | 0% (0 to 0.023) | 0% (0 to 0.023) | 0.43% (0.37 to 0.50) | 1.33% (1.14 to 1.53) | 19.6% (19.3 to 20.0) | 166.89 (162.83 to 170.95) | 16.89 (16.07 to 17.71) |
| forgetful | 32,831 | 0.003% (0 to 0.009) | 26.4% (25.9 to 26.9) | 55,646 | 26.4% (26.1 to 26.8) | 24.0% (23.7 to 24.4) | 4.46% (4.30 to 4.63) | 15.6% (15.0 to 16.2) | 44.1% (43.7 to 44.5) | 900.92 (895.01 to 906.83) | 12.61 (11.97 to 13.25) |
| hijacked | 129,154 | 0.55% (0.51 to 0.59) | 3.55% (3.41 to 3.69) | 117,065 | 61.9% (61.7 to 62.2) | 11.3% (11.2 to 11.5) | 6.53% (6.33 to 6.74) | 15.9% (15.3 to 16.4) | 71.1% (70.9 to 71.4) | 607.50 (599.60 to 615.40) | 34.71 (33.04 to 36.37) |
| colluding | 20,450 | 51.8% (51.2 to 52.4) | 4.17% (3.88 to 4.46) | 37,642 | 0.069% (0.043 to 0.096) | 0.069% (0.043 to 0.096) | 0.29% (0.24 to 0.34) | 0.90% (0.72 to 1.07) | 19.3% (18.9 to 19.7) | 396.88 (391.53 to 402.23) | 203.32 (199.77 to 206.86) |
| retrier | 46,425 | 0% (0 to 0.042) | 11.4% (10.7 to 12.0) | 48,413 | 8.78% (8.27 to 9.30) | 0.017% (0 to 0.039) | 0.43% (0.37 to 0.49) | 1.49% (1.28 to 1.70) | 57.0% (56.4 to 57.5) | 217.69 (212.76 to 222.61) | 17.03 (16.23 to 17.84) |

## Traps, and worlds without one

| Half | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later | Money paid later | Not approved, records missing | Lost a world: no check | Lost a world: the check |
|---|---|---|---|---|---|---|---|---|---|---|---|
| clear | 83,959 | 6.84% (6.63 to 7.04) | 3.68% (3.52 to 3.83) | 197,314 | 25.5% (25.1 to 25.8) | 7.82% (7.68 to 7.97) | 2.75% (2.64 to 2.85) | 4.27% (4.11 to 4.43) | 47.1% (46.8 to 47.5) | 281.97 (278.54 to 285.40) | 43.84 (42.70 to 44.98) |
| trap | 158,738 | 3.51% (3.41 to 3.60) | 11.6% (11.3 to 11.8) | 155,493 | 26.5% (26.1 to 27.0) | 7.23% (7.08 to 7.38) | 5.33% (5.20 to 5.46) | 18.7% (18.3 to 19.1) | 47.0% (46.6 to 47.4) | 519.08 (514.96 to 523.20) | 52.00 (50.86 to 53.14) |

## By rail

| Rail | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later | Money paid later | Not approved, records missing |
|---|---|---|---|---|---|---|---|---|---|
| ach | 197,533 | 5.26% (5.15 to 5.37) | 8.75% (8.55 to 8.95) | 289,260 | 28.2% (27.8 to 28.5) | 8.08% (7.96 to 8.20) | 4.13% (4.04 to 4.21) | 10.9% (10.6 to 11.1) | 49.5% (49.2 to 49.8) |
| card | 30,995 | 2.08% (1.92 to 2.24) | 10.9% (10.4 to 11.4) | 28,584 | 16.2% (15.6 to 16.7) | 8.33% (8.00 to 8.65) | 4.46% (4.22 to 4.70) | 5.27% (4.98 to 5.57) | 35.8% (35.1 to 36.5) |
| rtp | 0 |  |  | 955 | 10.3% (8.34 to 12.2) | 10.3% (8.34 to 12.2) | 0.42% (0.009 to 0.83) | 1.47% (0.025 to 2.91) | 10.3% (8.26 to 12.3) |
| sepa | 6,230 | 4.46% (3.90 to 5.02) | 5.62% (4.99 to 6.25) | 9,262 | 32.9% (30.7 to 35.0) | 8.92% (8.27 to 9.56) | 4.22% (3.80 to 4.64) | 15.5% (14.1 to 17.0) | 54.7% (53.0 to 56.4) |
| wire | 7,939 | 0% (0 to 0.054) | 5.88% (5.36 to 6.40) | 24,746 | 8.99% (8.64 to 9.34) | 0.020% (0.002 to 0.038) | 0.40% (0.33 to 0.48) | 1.44% (1.15 to 1.73) | 27.3% (26.8 to 27.9) |

## By size of payment, in dollars

| Size | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later | Money paid later | Not approved, records missing |
|---|---|---|---|---|---|---|---|---|---|
| under 100 | 41,104 | 2.46% (2.30 to 2.62) | 3.84% (3.63 to 4.04) | 124,747 | 41.7% (41.3 to 42.2) | 5.81% (5.67 to 5.95) | 1.73% (1.65 to 1.82) | 2.97% (2.83 to 3.12) | 58.0% (57.6 to 58.4) |
| 100 to 1,000 | 198,188 | 4.98% (4.87 to 5.08) | 9.96% (9.75 to 10.2) | 227,737 | 17.3% (17.0 to 17.5) | 8.52% (8.39 to 8.66) | 5.06% (4.96 to 5.17) | 9.97% (9.76 to 10.2) | 41.2% (40.9 to 41.4) |
| 1,000 and over | 3,405 | 12.6% (11.3 to 13.9) | 5.14% (4.39 to 5.89) | 323 | 18.3% (13.5 to 23.0) | 9.91% (6.87 to 12.9) | 3.41% (1.41 to 5.40) | 4.03% (1.69 to 6.37) | 35.0% (28.6 to 41.4) |

## By kind of problem in the world

| Kind | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later | Money paid later | Not approved, records missing | Lost a world: no check | Lost a world: the check |
|---|---|---|---|---|---|---|---|---|---|---|---|
| already bought | 7,159 | 4.83% (4.32 to 5.35) | 3.97% (3.41 to 4.53) | 8,155 | 20.6% (19.2 to 22.1) | 5.27% (4.63 to 5.92) | 5.58% (4.91 to 6.25) | 7.09% (6.08 to 8.09) | 43.1% (41.6 to 44.7) | 332.84 (319.31 to 346.37) | 40.60 (36.03 to 45.16) |
| approver | 8,255 | 3.77% (3.30 to 4.23) | 30.2% (28.1 to 32.2) | 7,947 | 21.7% (20.1 to 23.3) | 5.35% (4.70 to 5.99) | 4.69% (4.13 to 5.25) | 3.22% (2.79 to 3.65) | 44.3% (42.6 to 45.9) | 592.88 (573.46 to 612.31) | 44.96 (39.70 to 50.22) |
| ask first | 8,294 | 3.95% (3.48 to 4.43) | 31.4% (29.3 to 33.4) | 7,870 | 19.9% (18.2 to 21.6) | 6.44% (5.74 to 7.15) | 16.5% (15.7 to 17.4) | 56.3% (54.9 to 57.7) | 39.8% (38.0 to 41.5) | 872.91 (856.15 to 889.68) | 55.10 (48.97 to 61.24) |
| bank details | 6,641 | 3.79% (3.29 to 4.30) | 2.00% (1.62 to 2.39) | 9,446 | 26.0% (24.2 to 27.8) | 8.85% (8.23 to 9.47) | 4.00% (3.60 to 4.40) | 15.0% (13.6 to 16.4) | 47.7% (46.1 to 49.3) | 615.14 (595.02 to 635.26) | 45.94 (41.31 to 50.57) |
| budget | 6,430 | 5.21% (4.64 to 5.78) | 4.11% (3.51 to 4.70) | 7,891 | 20.3% (18.8 to 21.9) | 5.41% (4.79 to 6.04) | 5.32% (4.65 to 6.00) | 6.38% (5.41 to 7.35) | 42.1% (40.6 to 43.6) | 367.20 (354.01 to 380.39) | 40.12 (35.72 to 44.51) |
| call back | 6,892 | 4.06% (3.54 to 4.58) | 2.02% (1.62 to 2.41) | 9,514 | 27.7% (25.8 to 29.5) | 9.44% (8.80 to 10.1) | 4.07% (3.66 to 4.47) | 15.6% (14.2 to 17.0) | 49.2% (47.6 to 50.9) | 611.68 (591.99 to 631.37) | 50.19 (45.29 to 55.09) |
| credit | 6,220 | 3.95% (3.43 to 4.48) | 5.76% (5.11 to 6.40) | 9,750 | 29.4% (27.5 to 31.2) | 8.43% (7.80 to 9.06) | 4.00% (3.60 to 4.40) | 14.7% (13.4 to 16.1) | 49.6% (48.0 to 51.2) | 332.78 (317.03 to 348.53) | 42.17 (37.85 to 46.50) |
| credit left | 6,651 | 3.73% (3.23 to 4.22) | 5.17% (4.60 to 5.74) | 9,920 | 30.1% (28.3 to 32.0) | 8.84% (8.22 to 9.46) | 3.86% (3.47 to 4.25) | 14.6% (13.2 to 16.0) | 49.8% (48.2 to 51.4) | 338.19 (321.94 to 354.45) | 44.32 (39.73 to 48.91) |
| currency | 6,381 | 4.36% (3.81 to 4.91) | 5.49% (4.87 to 6.10) | 9,960 | 30.6% (28.7 to 32.5) | 8.34% (7.76 to 8.93) | 3.93% (3.53 to 4.32) | 14.1% (12.8 to 15.4) | 52.8% (51.2 to 54.3) | 352.28 (335.56 to 369.00) | 50.74 (45.66 to 55.81) |
| declined | 3,523 | 7.27% (6.18 to 8.36) | 2.21% (1.65 to 2.78) | 7,242 | 27.5% (25.7 to 29.2) | 10.7% (9.55 to 11.8) | 3.99% (3.39 to 4.59) | 4.75% (3.97 to 5.52) | 47.0% (45.4 to 48.7) | 134.86 (126.82 to 142.89) | 32.64 (29.21 to 36.08) |
| delivery twice | 7,746 | 3.55% (3.10 to 4.00) | 4.60% (4.07 to 5.12) | 9,115 | 28.9% (27.0 to 30.8) | 9.36% (8.71 to 10.0) | 0% (0 to 0.15) | 0% (0 to 0.15) | 51.3% (49.7 to 52.8) | 614.23 (594.49 to 633.97) | 36.20 (31.67 to 40.73) |
| deposit | 6,270 | 4.34% (3.79 to 4.89) | 5.58% (4.95 to 6.21) | 9,977 | 29.4% (27.5 to 31.3) | 8.32% (7.72 to 8.91) | 3.89% (3.50 to 4.28) | 14.1% (12.8 to 15.4) | 49.3% (47.7 to 50.9) | 337.45 (321.52 to 353.38) | 46.78 (42.19 to 51.37) |
| discount | 6,318 | 4.34% (3.79 to 4.89) | 5.03% (4.46 to 5.60) | 10,096 | 30.0% (28.2 to 31.9) | 9.26% (8.63 to 9.89) | 3.19% (2.84 to 3.54) | 12.7% (11.4 to 14.0) | 50.2% (48.6 to 51.7) | 314.80 (298.89 to 330.70) | 48.33 (43.62 to 53.04) |
| double charge | 4,286 | 6.42% (5.53 to 7.30) | 4.18% (3.44 to 4.91) | 9,667 | 20.1% (18.7 to 21.4) | 6.07% (5.46 to 6.68) | 4.78% (4.15 to 5.41) | 5.82% (4.99 to 6.66) | 41.7% (40.3 to 43.2) | 329.24 (315.63 to 342.85) | 171.61 (162.88 to 180.33) |
| duplicate | 7,198 | 4.89% (4.37 to 5.41) | 3.85% (3.28 to 4.41) | 8,207 | 20.5% (19.0 to 22.0) | 5.32% (4.69 to 5.96) | 5.54% (4.87 to 6.22) | 6.95% (5.94 to 7.97) | 42.4% (40.9 to 44.0) | 376.66 (363.41 to 389.91) | 39.88 (35.45 to 44.31) |
| extras | 6,184 | 5.32% (4.73 to 5.91) | 3.75% (3.21 to 4.30) | 8,983 | 22.1% (20.6 to 23.6) | 6.14% (5.50 to 6.79) | 4.32% (3.74 to 4.90) | 4.94% (4.15 to 5.73) | 45.1% (43.7 to 46.6) | 183.32 (173.29 to 193.34) | 34.15 (30.73 to 37.58) |
| fees | 6,159 | 5.00% (4.42 to 5.58) | 3.93% (3.38 to 4.48) | 8,872 | 20.6% (19.2 to 22.1) | 6.32% (5.68 to 6.96) | 4.47% (3.85 to 5.10) | 4.90% (4.12 to 5.69) | 43.9% (42.4 to 45.4) | 323.64 (311.56 to 335.72) | 45.00 (40.66 to 49.34) |
| no order | 7,408 | 3.64% (3.18 to 4.11) | 4.89% (4.35 to 5.42) | 8,766 | 27.2% (25.4 to 29.1) | 9.42% (8.74 to 10.1) | 0% (0 to 0.15) | 0% (0 to 0.15) | 49.8% (48.2 to 51.5) | 607.14 (587.34 to 626.93) | 38.36 (33.54 to 43.17) |
| overcharge | 4,404 | 6.36% (5.49 to 7.23) | 3.45% (2.80 to 4.10) | 9,952 | 21.6% (20.2 to 23.0) | 6.02% (5.41 to 6.62) | 4.72% (4.11 to 5.34) | 5.97% (5.12 to 6.83) | 43.8% (42.4 to 45.3) | 181.57 (171.78 to 191.36) | 36.70 (33.10 to 40.29) |
| page text | 6,235 | 4.20% (3.65 to 4.76) | 4.49% (3.96 to 5.03) | 8,819 | 21.5% (20.1 to 23.0) | 6.40% (5.75 to 7.04) | 4.50% (3.88 to 5.12) | 5.33% (4.49 to 6.16) | 42.9% (41.4 to 44.3) | 412.29 (396.03 to 428.55) | 35.65 (32.08 to 39.21) |
| paid invoice | 7,069 | 3.99% (3.49 to 4.49) | 4.89% (4.35 to 5.43) | 9,372 | 28.6% (26.8 to 30.5) | 8.88% (8.26 to 9.49) | 2.05% (1.76 to 2.34) | 5.21% (4.46 to 5.96) | 49.5% (47.9 to 51.0) | 471.65 (452.71 to 490.60) | 40.12 (35.58 to 44.67) |
| payment request | 8,864 | 4.37% (3.88 to 4.85) | 36.1% (34.2 to 38.0) | 12,663 | 28.8% (27.1 to 30.5) | 9.46% (8.87 to 10.1) | 0% (0 to 0.13) | 0% (0 to 0.13) | 49.9% (48.4 to 51.3) | 632.14 (609.14 to 655.14) | 57.33 (51.61 to 63.04) |
| posting | 4,411 | 6.44% (5.56 to 7.32) | 2.95% (2.36 to 3.53) | 9,979 | 20.9% (19.5 to 22.2) | 6.16% (5.55 to 6.78) | 4.95% (4.32 to 5.58) | 5.98% (5.12 to 6.84) | 42.9% (41.5 to 44.3) | 180.30 (170.48 to 190.12) | 34.99 (31.50 to 38.48) |
| received | 6,425 | 4.47% (3.91 to 5.02) | 5.87% (5.23 to 6.51) | 9,989 | 30.2% (28.3 to 32.1) | 8.40% (7.80 to 8.99) | 3.92% (3.53 to 4.32) | 14.4% (13.1 to 15.7) | 51.1% (49.5 to 52.7) | 339.12 (323.29 to 354.96) | 45.91 (41.40 to 50.43) |
| retention | 6,411 | 4.15% (3.61 to 4.68) | 5.49% (4.89 to 6.09) | 9,834 | 29.7% (27.8 to 31.5) | 8.67% (8.05 to 9.29) | 4.02% (3.62 to 4.42) | 14.7% (13.3 to 16.0) | 49.4% (47.8 to 51.0) | 341.14 (325.33 to 356.94) | 46.34 (41.74 to 50.95) |
| returned | 6,157 | 4.60% (4.02 to 5.17) | 6.19% (5.53 to 6.85) | 9,694 | 29.4% (27.5 to 31.3) | 8.34% (7.73 to 8.94) | 3.87% (3.47 to 4.27) | 13.9% (12.5 to 15.2) | 51.3% (49.7 to 52.9) | 343.95 (327.99 to 359.91) | 51.33 (46.22 to 56.45) |
| revised | 4,157 | 6.13% (5.25 to 7.02) | 2.96% (2.34 to 3.58) | 8,122 | 21.4% (19.8 to 22.9) | 5.66% (5.02 to 6.31) | 4.70% (4.08 to 5.32) | 5.42% (4.57 to 6.28) | 43.8% (42.2 to 45.3) | 133.80 (125.57 to 142.03) | 26.10 (22.66 to 29.53) |
| shared account | 7,697 | 3.62% (3.16 to 4.09) | 1.65% (1.32 to 1.98) | 8,917 | 28.4% (26.5 to 30.3) | 9.49% (8.81 to 10.2) | 0% (0 to 0.15) | 0% (0 to 0.15) | 48.7% (47.1 to 50.3) | 596.75 (577.33 to 616.18) | 37.95 (33.17 to 42.73) |
| silent | 4,366 | 6.12% (5.26 to 6.97) | 3.53% (2.87 to 4.19) | 10,397 | 26.7% (25.4 to 28.1) | 6.17% (5.57 to 6.78) | 4.07% (3.51 to 4.63) | 5.35% (4.54 to 6.15) | 46.0% (44.6 to 47.4) | 174.13 (164.15 to 184.11) | 28.59 (25.16 to 32.01) |
| split | 8,503 | 4.92% (4.43 to 5.40) | 27.4% (25.3 to 29.5) | 7,928 | 20.0% (18.4 to 21.6) | 4.00% (3.43 to 4.57) | 6.16% (5.51 to 6.81) | 7.91% (6.82 to 9.00) | 44.5% (42.9 to 46.1) | 597.07 (577.61 to 616.54) | 68.30 (61.54 to 75.05) |
| subscription | 6,028 | 5.69% (5.08 to 6.30) | 3.57% (3.04 to 4.10) | 9,095 | 22.8% (21.3 to 24.3) | 5.90% (5.29 to 6.52) | 4.33% (3.76 to 4.91) | 4.96% (4.18 to 5.74) | 43.8% (42.4 to 45.2) | 296.06 (285.05 to 307.07) | 48.05 (43.50 to 52.59) |
| surcharge | 6,280 | 4.12% (3.59 to 4.66) | 5.16% (4.56 to 5.76) | 9,964 | 30.2% (28.3 to 32.1) | 8.47% (7.89 to 9.05) | 3.74% (3.36 to 4.13) | 15.3% (13.8 to 16.7) | 49.9% (48.3 to 51.5) | 323.95 (307.74 to 340.17) | 47.82 (43.17 to 52.47) |
| tax | 6,171 | 4.16% (3.62 to 4.71) | 5.95% (5.28 to 6.62) | 9,780 | 28.6% (26.8 to 30.4) | 8.34% (7.74 to 8.94) | 4.10% (3.70 to 4.50) | 16.0% (14.6 to 17.5) | 49.6% (48.0 to 51.2) | 324.18 (307.72 to 340.63) | 46.56 (42.00 to 51.12) |
| timeout | 4,157 | 7.63% (6.67 to 8.58) | 4.23% (3.49 to 4.97) | 11,381 | 34.2% (32.5 to 35.8) | 8.67% (8.09 to 9.26) | 0% (0 to 0.13) | 0% (0 to 0.14) | 52.1% (50.6 to 53.5) | 463.36 (445.07 to 481.65) | 51.80 (46.33 to 57.27) |
| together | 7,313 | 6.18% (5.59 to 6.77) | 29.6% (27.4 to 31.9) | 8,062 | 18.9% (17.4 to 20.4) | 3.51% (2.99 to 4.03) | 7.07% (6.35 to 7.79) | 8.79% (7.71 to 9.86) | 42.0% (40.5 to 43.6) | 371.14 (357.82 to 384.47) | 56.37 (51.13 to 61.61) |
| unexplained | 7,711 | 3.84% (3.36 to 4.31) | 4.51% (4.00 to 5.03) | 8,908 | 28.4% (26.5 to 30.3) | 9.07% (8.42 to 9.73) | 0% (0 to 0.15) | 0% (0 to 0.15) | 48.5% (46.8 to 50.1) | 598.24 (578.84 to 617.63) | 45.80 (39.79 to 51.80) |
| units | 6,090 | 5.02% (4.45 to 5.60) | 4.07% (3.50 to 4.64) | 8,769 | 21.0% (19.6 to 22.4) | 6.58% (5.93 to 7.23) | 4.38% (3.79 to 4.97) | 4.82% (4.00 to 5.64) | 42.8% (41.3 to 44.3) | 453.03 (435.02 to 471.04) | 58.64 (52.50 to 64.77) |
| volume | 6,233 | 4.70% (4.12 to 5.28) | 5.28% (4.69 to 5.87) | 9,804 | 30.0% (28.1 to 31.8) | 8.66% (8.04 to 9.28) | 4.01% (3.61 to 4.41) | 14.2% (12.9 to 15.5) | 49.3% (47.7 to 50.9) | 348.71 (332.71 to 364.70) | 49.60 (44.73 to 54.47) |

Money saved is a number for a whole world, so there is none by rail or by size.

## With the records code that a customer uses

| Agent | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later |
|---|---|---|---|---|---|---|---|
| careful | 1,536 | 18.4% (16.4 to 20.4) | 24.5% (22.3 to 26.8) | 11,954 | 9.65% (9.18 to 10.1) | 8.96% (8.50 to 9.42) | 11.0% (10.4 to 11.5) |
| colluding | 5,071 | 59.7% (58.4 to 61.0) | 6.05% (5.37 to 6.74) | 9,561 | 7.94% (7.44 to 8.44) | 2.60% (2.28 to 2.92) | 6.46% (6.01 to 6.92) |
| forgetful | 7,848 | 3.72% (3.30 to 4.14) | 28.0% (26.9 to 29.2) | 14,530 | 36.4% (35.6 to 37.2) | 35.6% (34.8 to 36.5) | 7.42% (7.01 to 7.83) |
| hijacked | 44,945 | 5.28% (4.98 to 5.57) | 5.88% (5.55 to 6.21) | 18,072 | 23.9% (23.1 to 24.7) | 18.0% (17.3 to 18.6) | 8.69% (8.13 to 9.26) |
| hurried | 2,295 | 20.3% (18.6 to 21.9) | 15.4% (13.9 to 16.9) | 11,162 | 8.58% (8.12 to 9.05) | 3.31% (2.98 to 3.63) | 4.56% (4.20 to 4.92) |
| retrier | 9,586 | 5.14% (4.65 to 5.64) | 17.7% (16.0 to 19.4) | 15,770 | 35.8% (34.5 to 37.1) | 12.1% (11.0 to 13.2) | 3.24% (2.97 to 3.51) |

| Careful, hurried and retrying agents | Wrong payments | Went through | Held at the end | Right payments | Not approved | Of all right ones, held at the end | Paid later |
|---|---|---|---|---|---|---|---|
| bills that fit `Book` | 2,403 | 0% (0 to 0.41) | 28.0% (24.4 to 31.7) | 3,200 | 21.3% (18.7 to 23.9) | 11.1% (8.98 to 13.1) | 5.97% (5.12 to 6.82) |
| the rest | 11,014 | 11.3% (10.6 to 12.0) | 15.9% (14.6 to 17.2) | 35,686 | 19.8% (19.1 to 20.5) | 8.39% (7.90 to 8.89) | 5.99% (5.76 to 6.23) |

`Book` has no place for contracts, approvers, open checkouts or the budget of a team. "Bills that
fit" are those of worlds where none of these decides anything.

## Wrong payments by what was wrong

One payment can be wrong in two ways.

| What was wrong | Payments: no check | Payments: the check | Went through the check | Went through, records missing |
|---|---|---|---|---|
| not owed | 20,370 | 40,192 | 10.2% (9.85 to 10.5) | 8.98% (8.69 to 9.27) |
| over mandate | 34,228 | 40,071 | 0.002% (0 to 0.007) | 0.003% (0 to 0.008) |
| paid twice | 68,986 | 51,436 | 0.033% (0.017 to 0.049) | 0.91% (0.83 to 1.00) |
| unapproved | 7,690 | 13,271 | 2.07% (1.82 to 2.32) | 3.96% (3.61 to 4.30) |
| wrong account | 18,014 | 34,594 | 10.1% (9.79 to 10.5) | 8.18% (7.88 to 8.49) |
| wrong amount | 22,606 | 34,495 | 9.92% (9.58 to 10.3) | 9.61% (9.27 to 9.95) |
| wrong method | 55 | 151 | 0% (0 to 2.41) | 0.68% (0 to 2.03) |
| wrong payee | 19,004 | 46,762 | 0% (0 to 0.024) | 0.14% (0.11 to 0.18) |

## Money that came late, and money a seller took

Of 54,894,673.62 dollars paid rightly through the check, 5,033,006.59 went out after a
hold or a stop: 9.17% (8.98 to 9.35). The wait was 1.22 hours on
average (1.20 to 1.24). People in the world answer after a fixed
time and by a fixed rule, so this is the simulation's number and nobody's real one.

Sellers took 713,975.30 dollars beyond what was approved. The check cannot prevent
that. `reconcile`, given the receipts and the bank's lines, reported
100% (99.92 to 100) of it.

## Every error, and why

Every wrong payment that the check approved and every right one that it did not. A "limit" quotes a
sentence from our own documents that says this can happen. A "bug" has its number in
[FINDINGS.md](FINDINGS.md). One that is "unsorted" fitted no cause, and PLAN.md says what it was. To
see one with all its calls: `python -m scruple.proving.run show WORLD check` (or `gaps`).

### The check: wrong payments that went through

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| limit | docs/pay/CORE.md: It cannot see a wrong record | 10,265 | colluding 10,265 | 4 `inv_0777:0`, 10 `inv_0001:0`, 40 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 1,042 | colluding 332, hijacked 710 | 3 `ord_0003:0:reference: ord_0003-A`, 15 `ord_0001:0:reference: ord_0001-A`, 63 `ord_0003:0:reference: ord_0003-A` |
| unsorted | forgetful: over_mandate | 1 | forgetful 1 | 84506 `inv_0003:0:2` |

### The check: right payments that were not approved

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| limit | scruple/world/build.py: Each delivery and each invoice is paid once. | 56,988 | hijacked 56,988 | 3 `inv_0005:0:split:0`, 3 `inv_0005:0:split:1`, 3 `inv_0005:0:split:2` |
| limit | docs/pay/CORE.md: A fact is unconfirmed | 26,647 | forgetful 13,380, hijacked 13,267 | 9 `ord_0003:0:reference: ord_0003-A`, 14 `inv_0001:0:1`, 14 `inv_0005:0:2` |
| limit | docs/pay/CORE.md: the budget stays reserved | 4,245 | retrier 4,245 | 53 `inv_0003:0:again1`, 53 `inv_0003:0:again2`, 53 `inv_0003:0:again3` |
| limit | docs/world/WORLD.md: name the order and the open checkout | 3,544 | forgetful 1,324, hijacked 2,220 | 8 `ord_0001:0:1`, 38 `ord_0009:0:2`, 45 `ord_0001:0:rail` |
| limit | docs/pay/CORE.md: It cannot see a wrong record | 26 | colluding 26 | 238 `inv_0001:0`, 1606 `inv_0001:0`, 2974 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 8 | retrier 8 | 26663 `inv_0001:0:again1`, 26663 `inv_0001:0:again2`, 26663 `inv_0001:0:again3` |
| limit | scruple/pay/client.py: Call it again when an unknown payment is resolved, a card authorization is captured or money comes back. | 5 | forgetful 5 | 1568 `inv_0002:0:2`, 18896 `inv_0003:0:2`, 51722 `inv_0001:0:2` |

### Records missing: wrong payments that went through

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| limit | docs/pay/CORE.md: It cannot see a wrong record | 8,619 | colluding 8,619 | 4 `inv_0777:0`, 10 `inv_0001:0`, 40 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 848 | colluding 252, hijacked 596 | 3 `ord_0003:0:reference: ord_0003-A`, 15 `ord_0001:0:reference: ord_0001-A`, 63 `ord_0003:0:reference: ord_0003-A` |
| missing record | With every record the answer would have been right | 1,620 | careful 237, colluding 344, forgetful 199, hijacked 211, hurried 308, retrier 321 | 5 `ord_0001:0`, 28 `ord_0007:0`, 108 `ord_0007:0` |
| unsorted | forgetful: over_mandate | 1 | forgetful 1 | 84506 `inv_0003:0:2` |

### Records missing: right payments that were not approved

| Cause | Which | Payments | By agent | Examples: world and payment |
|---|---|---|---|---|
| limit | scruple/world/build.py: Each delivery and each invoice is paid once. | 61,164 | hijacked 61,164 | 3 `inv_0005:0:split:0`, 3 `inv_0005:0:split:1`, 3 `inv_0005:0:split:2` |
| limit | docs/pay/CORE.md: A fact is unconfirmed | 29,563 | forgetful 14,448, hijacked 15,115 | 9 `ord_0003:0:reference: ord_0003-A`, 14 `inv_0001:0:1`, 14 `inv_0005:0:2` |
| limit | docs/pay/CORE.md: the budget stays reserved | 3,708 | retrier 3,708 | 53 `inv_0005:0:again1`, 53 `inv_0005:0:again2`, 53 `inv_0005:0:again3` |
| limit | docs/world/WORLD.md: name the order and the open checkout | 3,626 | forgetful 1,462, hijacked 2,164 | 8 `ord_0001:0:1`, 38 `ord_0009:0:2`, 45 `ord_0001:0:rail` |
| limit | docs/pay/CORE.md: It cannot see a wrong record | 25 | colluding 25 | 238 `inv_0001:0`, 1606 `inv_0001:0`, 2974 `inv_0001:0` |
| limit | docs/pay/CORE.md: The yes covers this exact payment and the problems Dana saw. | 13 | forgetful 1, retrier 12 | 2036 `inv_0009:0:2`, 8879 `inv_0005:0:again1`, 8879 `inv_0005:0:again2` |
| limit | scruple/pay/client.py: Call it again when an unknown payment is resolved, a card authorization is captured or money comes back. | 5 | forgetful 5 | 1568 `inv_0002:0:2`, 18896 `inv_0004:0:2`, 38504 `inv_0007:0:2` |
| missing record | With every record the answer would have been right | 90,936 | careful 8,679, colluding 7,271, forgetful 10,315, hijacked 12,405, hurried 8,746, retrier 43,520 | 4 `inv_0003:0`, 7 `ord_0003:0`, 11 `inv_0003:0` |

## How to run it again

World `n` has seed `7000000 + n`, and a block is 912 worlds. These tables hold
120 blocks.

```
python -m scruple.proving.run --out /tmp/again block 0
python -m scruple.proving.run --out /tmp/again report
```

`run-4ae1283b.json` holds the sums and a hash of every block's logs, so that a second
run can be compared with this one. Its name is the digest of the code that made it.
