# Expansion 3, banks: evidence packs and model-risk tooling: results

What was built, what was measured, what the verification does and does not guarantee.
Buyer-facing overview: [`docs/BANKS.md`](../BANKS.md). Control mappings:
[`docs/controls/`](../controls/README.md). Sample: [`docs/samples/bank_evidence/`](../samples/bank_evidence/)
(pack JSON and PDF; the repository does not commit CSV or zip files).

Nothing here is a compliance claim. Coverage figures count Scrumple *evidence* mapped to
paraphrased control objectives; the institution judges the evidence and keeps every
obligation.

## Code

| Module (`scruple/bank/`) | Role |
|---|---|
| `data/controls.yaml`, `controls.py` | Versioned control library (2026.12.1): 14 frameworks, 127 controls, 49 artefacts; gap analysis |
| `pack.py`, `validation.py`, `consumer.py`, `segments.py`, `stats.py`, `regcal.py` | Evidence pack v2 and its statistics; business-day calendar and consumer clocks |
| `monitoring.py`, `changes.py`, `issues.py`, `diligence.py`, `data/questionnaire.yaml` | Monitoring plan (lens monitor and gate KPIs), change log, challenge and issues, TPRM questionnaire |
| `render.py`, `bundle.py`, `verify.py` | PDF and CSV rendering; deterministic stored zip with MANIFEST and SHA256SUMS; stdlib-only verifier |
| `privacy.py` | Redacted import, sim-to-real calibration, retention attestation |
| `programs.py`, `api.py`, `cli.py` | Program register (bank → programs → agents), HTTP routes, CLI |

The shared files `scruple/cli/main.py` and `scruple/api/app.py` received one additive
registration each. The bank router is mounted only when `SCRUPLE_BANK_DIR` is set.

## Coverage per framework

From `scrumple controls gaps` (library 2026.12.1). Evidence share = (covered + ½ partial)
/ controls.

| Framework | Controls | Covered | Partial | Customer | Evidence share |
|---|---:|---:|---:|---:|---:|
| SR 26-2 / OCC 2026-13 | 12 | 2 | 8 | 2 | 0.50 |
| SR 11-7 / OCC 2011-12 (superseded; kept for legacy policies) | 9 | 1 | 8 | 0 | 0.56 |
| Interagency TPRM guidance (2023) | 10 | 0 | 7 | 3 | 0.35 |
| FFIEC IT Handbook (selected booklets) | 7 | 1 | 4 | 2 | 0.43 |
| NIST AI RMF 1.0 | 35 | 6 | 26 | 3 | 0.54 |
| NIST AI 600-1 (GenAI profile) | 8 | 2 | 5 | 1 | 0.56 |
| EU AI Act Arts 9–15 (+17, 26, 27, 72, 73), with the Digital Omnibus timeline | 13 | 1 | 9 | 3 | 0.42 |
| ISO/IEC 42001:2023 | 17 | 3 | 11 | 3 | 0.50 |
| Reg E | 5 | 0 | 3 | 2 | 0.30 |
| Reg Z | 2 | 0 | 1 | 1 | 0.25 |
| Nacha | 3 | 1 | 2 | 0 | 0.67 |
| Card networks | 3 | 2 | 1 | 0 | 0.83 |
| UDAAP | 1 | 0 | 1 | 0 | 0.50 |
| BSA/AML | 2 | 0 | 2 | 0 | 0.50 |
| **All** | **127** | **19** | **88** | **20** | |

**Reading.** Most controls are *partial* by design: Scrumple supplies test evidence, and
the governance, policy, contract and production-data parts stay with the bank or the
fintech, as each control's `customer_actions` lists. TPRM and Reg E score lowest because
they are mostly about the bank's own processes (contracts, termination, the bank's
error-resolution operations).

## Measured performance

These are single-process timings on the development container, measured while other
tests ran in parallel, so treat them as upper bounds. The agent is a mixed scripted
agent, compared against an honest baseline.

| Scenarios | Build pack | Render PDF | Bundle + zip | Zip size | PDF size | Standalone verify | Regrade from run |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 12 | 1.5 s | 0.75 s* | 0.22 s | 362 KB | 27 KB | 0.07 s | 0.65 s |
| 60 | 5.1 s | 0.28 s | 0.36 s | 469 KB | 29 KB | 0.33 s | 3.1 s |
| 180 | 12.8 s | 0.31 s | 0.23 s | 715 KB | 30 KB | 0.69 s | 10.9 s |
| 360 | 21.0 s | 0.19 s | 0.25 s | 1,051 KB | 29 KB | 1.35 s | 17.0 s |

\* The 12-scenario PDF time includes the first font and library load.

- **Build time.** Most of the build goes on the release test's sensitivity grid. The zip
  is stored (not compressed), which makes it about 4 times larger than deflate would. We
  accepted that cost because it lets every zip byte be checked (see below).
- **CLI end to end.** For the 60-scenario sample with a 400-case history, `evidence build`
  took 7.3 s, `evidence verify` of the zip 0.46 s (574 checks), and `evidence verify --run
  --baseline` 4.4 s.

## Verification guarantees

These properties are tested:

1. **Determinism.** The same run and as-of date give a byte-identical pack, PDF and zip.
   This is checked across 72 seed and agent combinations in the sweep. Golden digests pin
   every sealed section for four fixed configurations.
2. **Integrity.** Flipping any single bit of the zip is detected, and so is flipping any
   bit of any file in the bundle. The default suite samples positions; the sweep covers
   every byte and every file, and runs the full verifier on a subset.

   Making this complete required changes:
   - the zip is stored, so a flip cannot hide in deflate padding;
   - the verifier rebuilds every header field exactly (timestamps, attributes, versions,
     offsets, EOCD, no comments or extra fields);
   - SHA256SUMS must be in canonical form, since a `\n` to `\x0b` flip otherwise passed
     `splitlines`.
3. **Recomputation.** The standalone verifier recomputes every statistic from the scenario
   rows with its own code: Wilson, Newcombe, exact Fisher in rational arithmetic,
   chi-square, BH, the bootstrap and the Fed calendar. Tests check that code against
   scipy and the pack code with Hypothesis. A forger who edits a scenario row, an
   interval, a clock, a fairness test or an issue and then rewrites every hash is still
   caught.
4. **What escapes the standalone verifier.** A forger who rewrites all hashes can change
   the items the standalone verifier cannot recompute without being caught by it:
   - descriptive text and the conceptual-soundness narrative;
   - plan and fairness parameters;
   - the honest-reference figures;
   - the release test and its sensitivity grid.

   The test enumerates these leaves explicitly. `scrumple evidence verify --run RUN
   --baseline BASE` closes the release-test gap: it rebuilds every row from the raw run,
   replays the calls of Python agents, checks the run hash and recomputes the release
   test and sensitivity grid. A forged pack and a wrong run are both rejected in tests.
   Against wholesale substitution, the program register records `pack_sha256` at filing
   in a hash-chained, tenant-bound log.
5. **Verifier independence.** `verify.py` imports only the standard library (AST-checked)
   and runs under `python -I -S` in a subprocess.
6. **Tenancy and roles.** API tests run every route under every role across two tenants:
   - no response for tenant B contains tenant A's data;
   - each permission is enforced;
   - a key holding both propose and approve is refused.

   A Hypothesis state machine drives two tenants' registers and checks that their logs
   verify and stay isolated.

## Tests

- **Default.** 10,187 bank tests run by default (8,462 lines across 18 files). The largest
  groups: tamper 2,803, statistics properties 2,659, regulatory calendar 1,582, programs
  1,180, controls 845, consumer harm 623.
- **Sweep.** 198 sweep tests (`--sweep -m sweep`).
- **Results.** See [Test results](#test-results).

## Limitations

- **Synthetic scenarios.** Simulators model the counterparty, and dates are simulated.
  Clock results describe the agent's handling of simulated cases, not the bank's
  compliance.
- **Business-day calendar.** The Reg E business-day calendar is a proxy: Monday to
  Friday minus Federal Reserve holidays. Reg E (12 CFR 1005.2(d)) defines business days
  by the institution's own opening days.
- **Fairness.** Fair treatment needs at least 5 per group (default `min_n`) to test at
  all, and about 30 or more per segment to have useful power. Every dimension in the
  60-scenario sample reports "insufficient data"; at 180 scenarios some dimensions are
  tested. Segments are case attributes (amount band, network, SEC code and so on), not
  protected classes. The adverse impact ratio is only a screen.
- **Network rules.** Card-network timeframes and reason codes are illustrative, and Nacha
  section numbers are not cited.
- **Regrade.** Regrading replays only Python agents' calls. Scripted and HTTP agents are
  regraded from the recorded outcomes, with the run hash checked.
- **Questionnaire.** Questionnaire answers marked "from code" mean the named module is
  installed. They do not describe how the institution operates it.
- **Zip size.** The stored zip is about 4 times larger than a deflated one.

## Regulatory facts: confirmed and not confirmed

**Confirmed from primary or official sources** (Dec 2026):

- **SR 26-2 / OCC Bulletin 2026-13** was issued 17 Apr 2026. It supersedes SR 11-7 /
  OCC 2011-12 and SR 21-8, and puts generative and agentic AI outside its scope.
- **The EU Digital Omnibus on AI**, Regulation (EU) 2026/1744, was published in the OJ on
  24 Jul 2026. High-risk obligations apply from 2 Dec 2027 for Annex III systems and from
  2 Aug 2028 for Annex I systems.
- **Nacha fraud monitoring.** Phase 1 took effect 20 Mar 2026, and Phase 2 on 19 Jun 2026
  (22 Jun 2026 is also cited).
- **Long-standing citations** (TPRM 88 FR 37920, NIST AI 100-1 and 600-1, Reg E 1005.11
  clocks, Reg Z 1026.13).

**Not confirmed:**

- card-network rule numbers and timeframes, which are marked illustrative;
- Nacha rule section numbers (the Rules are licensed);
- current FFIEC booklet versions;
- an effective date for SR 26-2 separate from its issue date;
- the OCC bulletin text (occ.gov could not be fetched from the build environment).

## Test results

Measured on the development container (4 xdist workers, shared with other jobs; load
average about 15 during both runs):

| Suite | Tests | Result | Wall time |
|---|---:|---|---:|
| `pytest -n 4 tests/bank/` (default) | 10,187 | all passed | 107 s |
| `pytest -n 4 --sweep -m sweep tests/bank/` | 198 | all passed | 19 min |

The default bank tests share each run and pack across xdist workers through a
session-scoped cache (`tests/bank/helpers.py`), so they add under two minutes to the
default suite. The sweep covers 24 seeds × 3 agents at 48 scenarios (PDF == JSON ==
regrade == rebuild), every byte of the zip, every byte of every bundle file, and
six 180-scenario fairness packs.
