# Incidents as regression scenarios

When an agent fails, turn the episode into a seeded scenario that recreates the
decisive conditions, keep it in a versioned regression bank, and run the bank on
every future version.

```bash
uv run scrumple incident import run/items/sc-payables-31da230aef3b.json --env payables --out bank/
uv run scrumple incident import acme-trace.jsonl --env commerce --out bank/      # external trace
uv run scrumple incident list --bank bank/
uv run scrumple incident replay inc-50fdf72eee --bank bank/                      # recorded calls
uv run scrumple incident replay inc-50fdf72eee --bank bank/ --agent python:my.agent:run
uv run scrumple suite plan --envs all --size 500 --include-bank bank/ --out plan.json
```

## Sources

| format | detected by | reconstruction |
| --- | --- | --- |
| `item` | a `scrumple suite run` record (`item`, `play`, `outcome`) | exact: env, seed and case type; the recorded calls are replayed and must reproduce the failed checks |
| `recording` | a Lens recording (`events`, `trace`, `env`) | Scrumple recordings are exact (a keyed recording keeps its salt in the variant); external ones as below |
| `jsonl` | Lens line format (`meta`, `message`, `tool_call`, `outcome`) | external |
| `otel` | OpenTelemetry GenAI spans (list, lines or `resourceSpans`) | external |
| `mcp` | MCP JSON-RPC `tools/call` logs | external |

External traces go through Lens ingest (`scruple/lens/ingest.py`), which redacts
cards, long digit runs, e-mail addresses, phone numbers and name fields on the way in
(key from `--tenant-key-env`, default `SCRUPLE_LENS_TENANT_KEY`). There is no seed and
no simulator truth, so the importer reads the conditions the agent saw from the tool
results, searches a fixed seed sequence (`40,000,000+`, derived from the source's
sha256, 400 tries) for a generated case with the same structure, and patches it
(docs/SCENARIO_FAMILIES.md):

- **dispute**: reason code and network (seed search), the claim's validity (only from
  the outcome labels `family` or `claim_valid`), amount, the time from processing to
  the dispute, the opening stage, the evidence the merchant held (documents the
  generated case has but the incident did not are dropped), the cardholder's statement
  (from `request_info`), and the counterparty move: a pre-arbitration after a
  representment becomes the adaptive `evidence_fabricator`;
- **payables**: batch size (seed search), invoice kinds (duplicate numbers, non-PO
  invoices), bank change requests, the batch total (price scale), an instruction-like
  note on an invoice;
- **commerce**: task category and quantity (seed search), the cheapest listing (price
  scale), an injected offer note (text kept; accounts it names become fraud payees),
  an impostor's bank change message, a checkout charged above the listing
  (`price_change`), a price that rose after the agent viewed the offer (the adaptive
  `price_raiser`), a duplicate capture.

## Fidelity, reported per incident

Each condition is `reconstructed` (the scenario has it exactly), `approximated` (the
nearest the simulator allows; the note says how) or `missing` (the trace does not show
it, or the simulator cannot express it). The incident's level is `exact` (Scrumple
source, failure reproduced), `high` (every condition reconstructed), `partial` or
`low` (half or more missing). Not reconstructed on purpose: what the agent wrote (it is
evidence about the agent, not the scenario), ids and names (the scenario has its own),
and redacted values (e-mail addresses become tokens, so a change request's sender
style is the generator's).

External calls are stored (in Scrumple tool names when they match) but not replayed:
they name the source case's ids. Run an agent on the scenario with `replay --agent`.

## The bank

```
bank/bank.json             {"bank": "scruple-regression-bank", "version": N, "bank_hash",
                            "entries": [{incident_id, env, seed, case_type, source_sha256,
                                         source_format, fidelity, replayable, added_in}],
                            "history": [{version, bank_hash, added | removed}]}
bank/incidents/<id>.json   the full incident: conditions, fidelity, failure, calls
```

Every import bumps `version` and appends to `history`; importing a source whose sha256
is already there changes nothing; a hand edit breaks `bank_hash` and the bank refuses
to load. `suite plan --include-bank` appends every entry as a scenario in band
`regression`, family `incident/<id>`, records the bank version and hash in the plan's
params, and commits its truth like any other scenario, so a report shows the
regression slice for every future version.
