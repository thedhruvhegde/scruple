"""Bank and sponsor-bank evidence: control mappings, evidence pack v2, program oversight.

Expansion #3 (docs/BANKS.md). Everything here produces test evidence mapped to control
objectives; nothing here is, or claims to be, a regulatory approval, a validation
opinion, a certification or an attestation of compliance. Each mapping says what a
human at the bank must still do.

Modules:

- `controls`: the versioned control library (`data/controls.yaml`), artefact
  references, gap analysis;
- `stats`: interval and disparity statistics (stdlib only);
- `segments`, `regcal`, `consumer`: customer segments, business-day clocks and the
  consumer-harm analysis;
- `validation`, `monitoring`, `changes`, `issues`, `diligence`: the sections of the
  bank-grade evidence pack;
- `pack`, `render`, `bundle`: build, render (PDF, HTML) and package (zip with manifest
  and checksums) evidence pack v2;
- `verify`: the standalone, stdlib-only verifier a bank runs without trusting Scrumple;
- `programs`: one bank, many fintech programs, their agents, attestations;
- `privacy`: redacted import of customer history, sim-to-real calibration, retention
  attestations;
- `cli`, `api`: `scrumple controls|evidence|bank` and the `/bank` routes.
"""
