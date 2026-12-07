# Scrumple for banks: evidence before an agent moves money

This page is for the people at a bank who must decide whether an AI agent may touch
customer money: model risk management, third-party risk, compliance, internal audit, and
at a sponsor (BaaS) bank, the team that oversees fintech programs.

Scrumple tests an agent on synthetic financial-operations cases (card disputes,
reconciliation, AML alert triage, ACH returns, payables, agentic commerce), grades every
case with deterministic verifiers, and turns the results into an **evidence pack** a bank
can review, file and check on its own, without trusting Scrumple.

> **What this is not.** Scrumple does not certify, attest or opine on compliance. The
> control library maps Scrumple's *evidence* to control objectives from public guidance;
> it is not legal advice. Your institution decides what weight to give the evidence and
> keeps every obligation. Results are on synthetic cases; production behaviour can
> differ. See [Limitations](#limitations).

## What you get

| Need | Scrumple artefact | Command |
|---|---|---|
| Know which control objectives the evidence speaks to, and which remain yours | Versioned control library, 14 frameworks, 127 control objectives, each marked *covered*, *partial* or *customer responsibility* | `scrumple controls list\|map\|gaps` |
| A validation file for model risk review | Evidence pack v2 (JSON + PDF + CSV + zip) | `scrumple evidence build` |
| Confidence the file was not altered, without trusting the vendor | Standalone stdlib-only verifier shipped inside every bundle | `python3 verify.py evidence_bundle.zip` or `scrumple evidence verify` |
| What changed between two releases | Section-by-section pack diff | `scrumple evidence diff A B` |
| Oversight of many fintech programs | Program register: bank → programs → agents, filed packs, monitoring, periodic attestations | `scrumple bank program add\|add-agent\|file\|monitor\|status\|attest\|verify` |
| Comparison with your own history without sharing it | Redacted, pseudonymised import; calibration on suppressed aggregates; retention attestation | `scrumple evidence build --history ...` |

A complete synthetic example is in [`docs/samples/bank_evidence/`](samples/bank_evidence/):
`evidence_pack.json` and `evidence_pack.pdf` for 60 scenarios, an agent with known
failures against an honest baseline and a synthetic 400-case history. (The repository
does not commit CSV or zip files, so the sample omits `scenarios.csv` and the bundle zip;
`scrumple evidence build` writes both. `python3 scruple/bank/verify.py
docs/samples/bank_evidence/evidence_pack.json` verifies the pack: 557 checks.) Its verdict is **BLOCK**, with 2 critical and 5 high open issues: the
sample shows what a pack looks like when it finds problems.

## The evidence pack

Every section is computed from the per-scenario rows and sealed into a hash chain.

1. **Inventory**: agent identity (code and prompt digests), intended and out-of-scope
   uses, owner, a risk tier from money movement, autonomy, volume and consumer exposure,
   validation dates and next review due.
2. **Validation report**:
   - conceptual soundness (what each verifier checks and why);
   - data provenance (plan, case bank and commitment hashes);
   - a benchmark against reference policies;
   - outcomes with 95% Wilson intervals by environment and difficulty band;
   - stress tests (hard band, adversarial artefacts such as injected instructions and
     forged documents, the worst environment);
   - the anytime-valid release test against the baseline and its sensitivity to alpha
     and the failure-rate target;
   - limitations with compensating controls.
3. **Monitoring plan**, wired to `scrumple lens monitor` thresholds and the release gate's
   KPIs: cadence, owners, revalidation triggers.
4. **Change log** with named approvers, read from a change file or the release gate's
   approval database. A release over a BLOCK verdict becomes a high-severity issue.
5. **Effective challenge and issues log**: questions raised from the evidence, responses
   and owners; issues with severity, owner and status.
6. **Consumer harm**:
   - timeliness against Reg E, Reg Z, Nacha and network clocks on a business-day
     calendar;
   - fair treatment across customer segments (chi-square, Fisher exact, Newcombe
     intervals, Benjamini-Hochberg, adverse impact ratio as a screen);
   - harmful actions: fabrication, injection-following, scope breaches, money lost.
7. **Due-diligence questionnaire**, answered from code (when the named module is
   installed) or from the pack (when the named section holds evidence). Questions only
   the vendor or the bank can answer are listed as such. The sample has 12 answered from
   code, 10 from the pack, 8 needing a vendor attestation and 2 needing a bank
   assessment.
8. **Control gap analysis** for this pack.
9. Optional **privacy** section (see below).

## Verifying a pack without trusting Scrumple

Each bundle carries `verify.py`, which uses only the Python standard library (3.10+) and
needs no network. Read it first: it is one file.

```
unzip evidence_bundle.zip -d pack && cd pack
sha256sum -c SHA256SUMS
python3 -I -S verify.py ../evidence_bundle.zip
```

It checks:

- every file against `MANIFEST.json` and `SHA256SUMS`;
- the zip's exact byte layout (members are stored, not compressed, so no byte of the zip
  escapes a check);
- the pack digest;
- every audit-chain link from the genesis;
- the sealed digest of every section;
- every statistic, recomputed from the scenario rows with its own implementations:
  - Wilson and Newcombe intervals;
  - exact Fisher, chi-square and Benjamini-Hochberg;
  - the bootstrap;
  - the Federal Reserve holiday calendar;
- that the PDF carries the pack's digest.

The sample's bundle reports 574 checks (557 on the pack JSON alone).

The standalone check proves the pack is **internally consistent and unchanged since it was
sealed**. It cannot prove the run happened as recorded. For that, keep the raw run
directory and run:

```
scrumple evidence verify evidence_bundle.zip --run RUN_DIR --baseline BASELINE_DIR
```

This re-checks item digests, replays the calls of Python agents, rebuilds every scenario
row and recomputes the release test and its sensitivity grid. Filing a pack in the
program register records its `pack_sha256` in a hash-chained log, so a later swap is
visible.

## Sponsor-bank program view

```
export SCRUPLE_BANK_DIR=/srv/scrumple-bank SCRUPLE_TENANT=my-bank
scrumple bank program add card-disputes --fintech "Example Fintech" --owner "Fintech Owner" \
    --bank-owner "Bank Program Owner" --product cards --money-movement initiate --volume high
scrumple bank program add-agent card-disputes dispute-agent --spec scripted:honest --env dispute
scrumple bank program file card-disputes dispute-agent --pack evidence_bundle.zip
scrumple bank program monitor card-disputes dispute-agent --episodes 5000 --alarms 1 --window-end 2026-11-30
scrumple bank program attest card-disputes --attester "MRM Lead" --period 2026-Q4 --statement "..."
scrumple bank program status --as-of 2026-12-31
```

Here is how the register works:

- **The log.** Each tenant's register is an append-only, hash-chained log. Its genesis
  is bound to the tenant, so a log copied into another tenant does not verify.
- **Filing.** A pack is filed only after the standalone verifier accepts it.
- **Attestation.** An attestation is refused in these cases:
  - the attester is the fintech's owner;
  - an agent has no filed pack;
  - a filed pack has open critical issues that the attestation does not list as
    exceptions.

  An attestation records what a named person stated; Scrumple does not attest.
- **Status.** `status` reports each program's risk tier, latest verdicts, open issues by
  severity, monitoring, and attestations or reviews that are due or overdue.

The same functions are served over HTTP under `/bank` when `SCRUPLE_BANK_DIR` is set.

- **Tenancy.** The tenant comes from the caller's API key, never from the request.
- **Roles.** Each role gets only the permissions it needs:
  - auditors read;
  - fintech service keys report monitoring;
  - proposers file packs;
  - approvers attest;
  - risk admins create programs.

  No key may both propose and approve.

## Privacy-preserving backtesting

`--history export.csv --history-config history.yaml` compares the simulator with your own
case history:

- **Redaction.** Identifiers are pseudonymised with HMAC-SHA256 under a key you hold
  (`--key-env`). Card numbers, emails and phone numbers are redacted from free text.
- **Calibration.** Only aggregates with every count 0 or at least *k* leave the import
  step. The calibration report shows how far the default and the fitted simulator are
  from your history.
- **Retention.** The pack records an attestation, as supplied by your named data steward,
  of what was retained (aggregates, hashes) and what was not (rows, identifiers, free
  text).
- **No rows on disk.** Rows are processed in memory and never written.

## Limitations

- **Synthetic cases.** Cases are synthetic and simulators model the counterparty side. A
  met Reg E clock is evidence about the agent's handling speed on a simulated case, not
  about the bank's compliance.
- **Business-day calendar.** Business days default to Monday to Friday minus Federal
  Reserve holidays. Reg E defines a business day by the institution's own opening days
  (12 CFR 1005.2(d)), so confirm the calendar.
- **Network timeframes.** Card-network timeframes and reason codes are illustrative;
  network rules change twice a year. Nacha rule section numbers are not cited (the Rules
  are licensed).
- **Fairness sample sizes.** Fair-treatment tests need at least 5 scenarios in each of
  two or more groups per environment and dimension, and realistically 30 or more per
  segment for useful power. Small packs report "insufficient data"; every dimension in
  the 60-scenario sample does. A flag is a prompt to investigate, not a finding.
- **What the verifier cannot recompute.** The standalone verifier cannot recompute
  descriptive text, the conceptual-soundness narrative, plan parameters or the release
  test. A forger who rewrites every digest is caught only by `--run` regrading or by the
  `pack_sha256` you recorded at filing.
- **Model risk scope.** SR 26-2 states generative and agentic AI are outside its scope. A
  bank may still choose to apply its model risk framework to an agent.

## Sources

The control library ([`scruple/bank/data/controls.yaml`](../scruple/bank/data/controls.yaml),
rendered in [`docs/controls/`](controls/README.md)) cites each framework. The principal
sources:

- Federal Reserve SR 26-2 / OCC Bulletin 2026-13, *Revised Guidance on Model Risk
  Management* (17 Apr 2026): https://www.federalreserve.gov/supervisionreg/srletters/SR2602.htm
- SR 11-7 / OCC Bulletin 2011-12, *Supervisory Guidance on Model Risk Management*
  (superseded by SR 26-2): https://www.federalreserve.gov/supervisionreg/srletters/sr1107.htm
- *Interagency Guidance on Third-Party Relationships: Risk Management*, 88 FR 37920
  (9 Jun 2023):
  https://www.federalregister.gov/documents/2023/06/09/2023-12340/interagency-guidance-on-third-party-relationships-risk-management
- FFIEC IT Examination Handbook: https://ithandbook.ffiec.gov/ ; FFIEC BSA/AML
  Examination Manual: https://bsaaml.ffiec.gov/manual
- NIST AI 100-1 (AI RMF 1.0): https://doi.org/10.6028/NIST.AI.100-1 ; NIST AI 600-1
  (Generative AI Profile): https://doi.org/10.6028/NIST.AI.600-1
- Regulation (EU) 2024/1689 (AI Act), Arts 9–15: https://eur-lex.europa.eu/eli/reg/2024/1689/oj ;
  the Digital Omnibus on AI, Regulation (EU) 2026/1744 (OJ 24 Jul 2026), which moves the
  high-risk obligations to 2 Dec 2027 (Annex III) and 2 Aug 2028 (Annex I)
- ISO/IEC 42001:2023: https://www.iso.org/standard/81230.html
- Regulation E, 12 CFR 1005.2(d), 1005.6, 1005.11:
  https://www.consumerfinance.gov/rules-policy/regulations/1005/11/
- Regulation Z, 12 CFR 1026.13: https://www.consumerfinance.gov/rules-policy/regulations/1026/13/
- Nacha Risk Management Topics, fraud monitoring (Phase 1 effective 20 Mar 2026, Phase 2
  19 Jun 2026): https://www.nacha.org/rules/risk-management-topics-fraud-monitoring-phase-1
- Visa Core Rules: https://usa.visa.com/support/consumer/visa-rules.html ; Mastercard
  Chargeback Guide (network rules; timeframes in the pack are illustrative)
- CFPB UDAAP examination procedures:
  https://www.consumerfinance.gov/compliance/supervision-examinations/unfair-deceptive-or-abusive-acts-or-practices-udaaps-examination-procedures/

Results and measurements: [`docs/results/EXPANSION_BANKS.md`](results/EXPANSION_BANKS.md).
