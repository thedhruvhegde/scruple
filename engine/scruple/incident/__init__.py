"""Incident to regression scenario: turn a failed episode into a seeded scenario that
recreates its decisive conditions, kept in a versioned regression bank.

- `scruple.incident.importer`: read a Scrumple suite item record, a Lens recording, or
  an external trace (Lens jsonl, OpenTelemetry GenAI spans, MCP JSON-RPC logs), and
  reconstruct the scenario with an honest fidelity report;
- `scruple.incident.bank`: the bank on disk (`bank.json` + `incidents/<id>.json`),
  versioned and hashed, which `scrumple suite plan --include-bank` appends to a plan;
- `scruple.incident.cli`: `scrumple incident import | replay | list`.

docs/INCIDENTS.md describes the formats and what can and cannot be reconstructed.
"""
