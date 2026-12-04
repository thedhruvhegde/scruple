"""Custom scenario families and scenario variants.

- `scruple.scenarios.variant`: a *variant* is an existing environment's case, changed by
  a patch (amounts, evidence, timelines, counterparty behaviour, adversarial twists),
  optionally with an adaptive adversary and expected-outcome rules. A variant travels
  inside the case type (`x1:<base64>`), so every entry point that rebuilds an episode
  from `(env, seed, case_type)` (suite run, replay, report, verify) handles it.
- `scruple.scenarios.family`: the YAML schema customers write, compiled into seeded,
  deterministic variants with hidden truth committed by hash (`scrumple scenarios`).
"""
