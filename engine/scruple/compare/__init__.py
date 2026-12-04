"""Version comparison: two agents (or two versions of one) on identical scenarios.

`scrumple compare --a RUN_A --b RUN_B --out DIR` pairs two suite runs on the same plan
by scenario id; `--agent-a/--agent-b` runs both agents on one plan first. The report
(`scruple.compare.analysis`, rendered by `scruple.compare.report`) gives the verdict
change, paired per-environment and per-case-type deltas with bootstrap intervals,
decisions that flipped (with replay commands), newly failing hard checks, Lens
behaviour shifts where Lens supports the environment, and an anytime-valid paired
test (`scruple.stats.BettingEProcess`). docs/COMPARE.md has the method.
"""
