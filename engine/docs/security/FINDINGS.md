# Security findings: hardening pass, December 2026

Found by reading the code against [THREAT_MODEL.md](THREAT_MODEL.md), by probing each
surface with hostile input, and with `bandit` and `pip-audit`. Every finding has a
regression test in `tests/security/` that fails on the code before the fix (checked by
running the suite against the pre-fix tree) and passes after it.

Severity is for a realistic deployment: the hosted API with several tenants, the CLI on
an operator's machine or CI runner, the sandbox on a developer laptop.

- **High**: a tenant's data, a customer's personal data or a release verdict can be
  compromised without unusual preconditions.
- **Medium**: needs a crafted file or a specific configuration, or the impact is denial
  of service of a component a hostile party can reach.
- **Low**: defence in depth, local-only impact, or needs a party that is already
  trusted to misconfigure something.

## Summary

| id | severity | component | fixed | test (in `tests/security/`) |
|---|---|---|---|---|
| F-01 | Medium | `scenarios/variant.py` (variant case types in plans, incident banks, run records) | yes | `test_parsing.py::test_variant_zlib_bomb_is_refused_without_inflating` |
| F-02 | Medium | every YAML entry point (scenarios, families, tenant policies, Guard policies, sandbox mandates, evidence dispositions, integration settings) | yes | `test_parsing.py::test_safeyaml_refuses_billion_laughs_quickly`, `::test_every_yaml_entry_point_refuses_the_bomb`, `::test_no_unsafe_yaml_loader_anywhere_in_the_source` |
| F-03 | Medium | `lens/monitor.py` webhook, `sandbox/app.py` external webhooks (SSRF) | yes | `test_network.py::test_monitor_webhook_*`, `::test_sandbox_*` |
| F-04 | High | `lens/ingest.py` redaction (and a gap in `security/redact.py`) | yes | `test_secrets.py::test_lens_redactor_never_keeps_a_card_number`, `::test_ibans_are_removed`, `::test_card_numbers_sent_as_json_numbers_are_tokenised`, `::test_emails_and_phone_numbers_are_removed`, `::test_ingested_trace_keeps_no_pii_anywhere`; `test_parsing.py::test_lens_redactor_is_linear_on_hostile_text` |
| F-05 | Low | `lens/ingest.py`, `incident/importer.py` (trace JSON size and depth) | yes | `test_parsing.py::test_lens_trace_lines_are_bounded_in_size_and_depth`, `::test_incident_import_bounds_whole_file_and_json_depth` |
| F-06 | Low | `sandbox/app.py` request validation | yes | `test_sandbox_api.py::test_hostile_amounts_are_a_clean_4xx_never_a_500`, `::test_request_bodies_are_capped`, `::test_lists_and_ids_are_bounded`, `::test_wallet_balance_never_goes_negative_or_overflows` |
| F-07 | High | `suite/report.py` (run records were trusted as evidence) | yes | `test_integrity.py::test_flipped_outcome_is_caught_by_regrade_and_blocks`, `::test_a_passing_record_replayed_onto_another_scenario_is_caught`, `::test_self_graded_outcome_from_a_non_scripted_agent_is_refused`, `::test_scripted_record_with_a_doctored_outcome_is_caught`, `::test_tampered_baseline_records_block_the_comparison` |
| F-08 | Medium | `suite/report.py`, `suite/plan.py` (integrity results never changed the verdict; verifier version unchecked) | yes | `test_integrity.py::test_plan_edit_without_rehash_blocks`, `::test_verifier_fingerprint_drift_is_a_plan_problem` |
| F-09 | Low | `api/app.py` imported-shadow routes (unbounded `version`) | yes | `test_api.py::test_imported_shadow_versions_are_bounded` |
| F-10 | Medium | `suite/plan.py`, `finops/tasks.py` (salt files 0644) | yes | `test_secrets.py::test_salt_files_are_owner_only`, `::test_private_write_does_not_follow_a_planted_symlink` |
| F-11 | Low | `integrations/github-action/action.yml` (`$GITHUB_OUTPUT` injection) | yes | `test_injection.py::test_action_refuses_line_breaks_in_values_written_to_outputs` |
| F-12 | Low | GitHub Actions pinned by tag (published action, engine CI) | yes | `test_injection.py::test_action_pins_third_party_actions_to_commit_shas` |
| F-13 | Medium | `incident/cli.py` (public default redaction key) | yes | `test_secrets.py::test_incident_cli_default_redaction_key_is_not_a_public_constant` |
| F-14 | Medium | `verifiers/claimtext/textnorm.py` (regex DoS on agent text) | yes | `test_parsing.py::test_claim_text_readers_are_linear_on_hostile_text` |
| F-15 | Low | `api/strict.py` validation errors (API, console, finops grader): NaN body was a 500 | yes | `test_api.py::test_nan_and_infinity_in_any_body_is_never_a_500` |
| F-16 | Medium | `suite/plan.py`, `suite/runner.py`, `incident/bank.py`, `reports/agent_report.py` (ids used as file names: path traversal) | yes | `test_injection.py::test_scenario_ids_from_a_plan_cannot_escape_the_run_directory`, `::test_a_hostile_plan_is_refused_before_anything_is_written`, `::test_incident_ids_cannot_escape_the_bank` |

Accepted risks (not changed, with the reason) are near the end, followed by the
`bandit` and `pip-audit` results.

## Details

### F-01 zlib bomb in variant case types (Medium)

**Before.** `scenarios.variant.decode` ran `zlib.decompress(base64(...))` on the `x1:`
blob carried in a case type, with no limit. Case types come from plan files, incident
banks and run records: files a user can be handed. 260 KB of base64 inflated to 200 MB
(450 MB peak in the probe); a 1 MB blob reaches gigabytes.
**Severity rationale.** Memory exhaustion of whatever loads the file (CLI, CI job, a
worker serving a plan); needs a crafted file.
**After.** The encoded blob is capped at 256 K characters and inflation uses
`zlib.decompressobj().decompress(blob, 1 MiB)`; anything that would inflate further is
refused before the bytes exist, as is a truncated stream.

### F-02 YAML alias expansion, "billion laughs" (Medium)

**Before.** Every loader was safe against object construction (`yaml.safe_load` or a
`SafeLoader` subclass), but none bounded alias expansion: a 403-byte document expands to
387 million nodes, and `json.dumps` of the loaded value took 18 s and 2.3 GB. Tenant
policy files, scenario and family files, Guard policies and sandbox mandates all reach
code that walks the value.
**After.** `scruple/security/safeyaml.py`: `LimitedSafeLoader` counts the nodes the
document would have with aliases expanded (memoised, one pass), refuses more than one
million and refuses recursive aliases; `safe_load` also caps input at 8 MiB. Both raise a
`yaml.YAMLError` subclass, so every caller's error handling applies unchanged. The two
`_StrictLoader` classes (duplicate-key refusal) now extend `LimitedSafeLoader`, and every
`yaml.safe_load` call goes through `safeyaml.safe_load`. A static test fails on any new
`yaml.load`/`full_load`/`unsafe_load` or a `_StrictLoader` that does not extend the
limited loader.

### F-03 SSRF through webhooks (Medium)

**Before.** `lens monitor --webhook` allowed `http://` when the URL *string* started with
`http://localhost` or `http://127.0.0.1`, so `http://localhost.evil.example/` and
`http://localhost@evil.example/` were accepted, and any `https://` URL was posted to with
no address check (cloud metadata at 169.254.169.254, RFC 1918, CGNAT). The sandbox with
`--allow-external-webhooks` posted events with plain `httpx.post` to any URL a request
registered, metadata and LAN addresses included.
**Severity rationale.** Both run on CI runners and cloud hosts where metadata endpoints
hold credentials; the sandbox URL is chosen by the agent under test (a hostile actor).
**After.** Both parse the URL (no prefix matching), refuse credentials in the URL, allow
`http` only to a loopback host, and send everything else through
`integrations.safehttp.SafeHttp`: resolve, check every address (private, loopback,
link-local, CGNAT, multicast, reserved, IPv4-mapped refused), pin the connection to the
checked address with SNI for the name, never follow redirects, ignore proxy environment
variables. A private target needs `--webhook-allow-private` (monitor). The loopback
clients refuse redirects too, and non-2xx answers are reported.

### F-04 Lens redaction gaps and a quadratic regex (High)

**Before.** `lens.ingest.Redactor`, which redacts external traces (customer data) before
anything is stored, had its own weaker detectors:
- a card number split by zero-width or other invisible characters
  (`4111​1111​1111​1111`) was kept verbatim;
- IBANs were only partly tokenised (`GB82WEST` + token: country and bank code survived);
- a card number sent as a JSON number (`{"card": 4111111111111111}`) was kept;
- the e-mail pattern `[\w.+-]+@...` was quadratic: 40 000 characters took 2.7 s, 200 000
  about a minute;
- the shared `security/redact.py` missed a bare 10-digit NANP number (`2025550123`).

**Severity rationale.** Card numbers and personal data from a customer's traces would be
stored and shown in reports; trace text is attacker-controllable.
**After.** The Lens redactor NFKC-normalises and strips invisible characters, then uses
the shared bounded detectors (strict and loose e-mail, mod-97-checked IBAN, Luhn PANs
with separators) plus its own (8-19 digit runs, phone runs, now bounded), resolves
overlaps longest-first, tokenises a PAN over its digits (formatted and plain forms share
a token), and tokenises integers that look like PANs; nesting depth is bounded. The
shared phone pattern accepts NANP numbers without separators (area code and exchange
start 2-9, so Unix timestamps are not phones). Property tests (Hypothesis) generate
Luhn-valid PANs with every separator and fullwidth digits, IBANs with valid check
digits, e-mails and phone numbers, against both redactors.

### F-05 Trace JSON without size or depth limits (Low)

**Before.** Lens ingest (`from_jsonl`, `from_mcp`, OTel attributes) and the incident
importer called `json.loads` on each line or the whole file with no bound; a deeply
nested line raised `RecursionError` (not a typed error), a huge one was loaded whole.
**After.** `ingest.limits.load_json(..., strict=False)` (byte cap, bracket-depth
pre-scan, depth check; NaN still accepted because `json.dumps` writes it) on every trace
line (4 MiB, depth 48) and incident file (64 MiB, depth 64). A non-object line is a
typed error.

### F-06 Sandbox request validation (Low)

**Before.** `NaN`, `Infinity` or `1e400` in an amount made FastAPI's validation-error
handler fail to encode its own response: a 500. Capture, refund and mandate amounts had
no upper bound (`10**30` accepted into a mandate); ids, list fields (`merchants`,
`blocked_mccs`, `kinds`) and card numbers were unbounded; no body size limit (a 30 MB
body was parsed).
**Severity rationale.** Loopback-bound, synthetic money; the hostile party is the agent
under test, which could crash or slow its own session.
**After.** Every amount is an `int` in (0, 10**10] (mandate totals up to 10**13); ids are
1-64 characters; lists at most 100 (evidence kinds 20); non-finite floats refused; bodies
capped at 64 KiB (413), chunked bodies without `Content-Length` included; validation
errors never echo the input.

### F-07 Forged grades in a run directory (High)

**Before.** `suite report` and `gate ci` read `items/*.json` and trusted each stored
`outcome`. Editing a failing record to `gate: true`, copying a passing record over
another scenario's file (replay of an old grade), or setting `live_outcome`
(self-grading, meant only for the scripted references) turned a failing agent into
RELEASE. The Action's `baseline-run` input is such a directory.
**Severity rationale.** The release verdict is the product; a forged RELEASE ships an
agent that fails.
**After.** `suite.report.record_problems` checks every record against the plan
(scenario present; env, seed and case type equal to the plan's) and regrades every
non-scripted record from its own call log with the current verifiers; a scripted record
must carry its live outcome, and only `scripted:*` agents may self-grade. Baseline
records are checked the same way. Any problem forces BLOCK with an `integrity:` reason,
listed in `integrity.record_problems`.
**Residual.** A complete forgery of a scripted reference record cannot be detected
without signing records; the threat model says run directories must come from a
trusted job.

### F-08 Integrity results ignored by the verdict; verifier drift (Medium)

**Before.** `plan_problems` (a plan whose hash no longer matches) and
`regeneration_problems` were reported but RELEASE was still possible. A plan made with
another verifier version (`generator` fingerprints) was accepted silently, so a run
graded under an older, weaker verifier could be compared as if equal (downgrade).
**After.** Any plan, regeneration or record problem forces BLOCK. `verify_plan` compares
each environment's verifier id and fingerprint in the plan with the running engine's
and reports a mismatch as a plan problem.

### F-09 Unbounded version on imported-shadow routes (Low)

**Before.** The four `/shadow/rules/{rule_id}/versions/{version}/imported...` routes took
`version: int` while the rest use `VersionPath` (1 to 2**63-1): `-1`, `0` and `2**63`
reached the query.
**After.** `VersionPath` on all four (422).

### F-10 Salt files readable by every local user (Medium)

**Before.** `suite plan` (`write_plan`) and the finops export wrote the commitment salt
with `Path.write_text`, mode 0644 under a default umask. The salt opens every truth
commitment; on a shared runner or host any local account could read it.
**After.** `security.files.write_private`: `O_CREAT|O_TRUNC|O_NOFOLLOW` with mode 0600 and
`fchmod` 0600 before writing (an existing looser file is tightened); a planted symlink is
refused. (`bench seal` already wrote 0600.)

### F-11 Output injection in the GitHub Action (Low)

**Before.** `plan`, `out` and `baseline-run` were written into `$GITHUB_OUTPUT` with
`echo "plan=$SCRUMPLE_PLAN"`. A value with a line break adds its own `key=value` lines:
through `out`, `report-dir=...\nexit-code=0` written after the gate's own line would make
the last step `exit 0` on a BLOCK.
**Severity rationale.** Needs an input built from attacker data (a branch name in `out`,
say); inputs were already passed only through `env:`.
**After.** A first step refuses a line break (LF or CR) in those inputs.

### F-12 Third-party actions pinned by tag (Low)

**Before.** `actions/setup-python@v5` in the published action and `checkout@v4`,
`setup-uv@v6`, `upload-artifact@v4` in the engine's CI: a moved tag runs new code with
the workflow's token.
**After.** Full commit SHAs with the tag in a comment
(`actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0`, ...). The
existing action tests now require SHA pins.

### F-13 Incident import tokenised PII under a public key (Medium)

**Before.** `scrumple incident import` fell back to the literal key `"scruple-incident"`
when the key variable was unset. Tokens are `HMAC(key, value)[:8]`; with a public key
anyone can confirm a guessed e-mail or card number against a token in a shared bank.
**After.** Without the variable the key is `secrets.token_hex(32)`, random per import
(tokens stay consistent within one file, which is all the importer needs).

### F-14 Quadratic regex in claim-text normalisation (Medium)

**Before.** `_MONEY` in `verifiers/claimtext/textnorm.py` retried `(\d[\d,.]*)\s*usd` at
every digit of a run: 20 000 digits in an agent's free-text report took 16 s in the v3
readers and 11 s in v4 (quadratic: 200 000 characters would take hours). The text is
written by the agent under test, so a hostile agent could stall grading.
**After.** The amount before a trailing currency must start a number run (`(?<![\d,.])`)
and is bounded to 41 characters: linear, same readings on real text (the claim-text
suites are unchanged).

### F-15 NaN or Infinity in a JSON body was a 500 (Low)

**Before.** Python's JSON parser accepts `NaN` and `Infinity`; FastAPI's validation
handler echoes inputs and could not encode them, so `{"x": NaN}` to `/rules`, `/policy`
and other body routes (authenticated callers) ended in a 500.
**After.** `api.strict.validation_error_handler` (on the API, the console app and the
finops grader) replaces non-finite floats with text and truncates echoed inputs to
1 000 characters.

### F-16 Path traversal through ids used as file names (Medium)

**Before.** `suite run` wrote `out/items/<scenario_id>.json` and transcripts named by the
plan's scenario ids; a plan with `"scenario_id": "../../../x"` (and a recomputed
`plan_hash`) wrote outside the run directory. Incident ids (from `--id` or a bank file)
and the agent report's per-scenario Lens files had the same pattern.
**After.** Scenario, item and incident ids must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`
(pydantic pattern on the models, so a hostile plan is refused when loaded), and every
place that builds a path from an id also calls `security.files.safe_name`.

## Audited and found sound (tests added, no change needed)

- **HTML rendering**: every Jinja `Environment` autoescapes; `|safe` only on the constant
  stylesheet and a number format; strings are never template source. Hostile agent
  names, stop details, tool arguments and titles render as text in the suite, compare
  and Lens reports and the approval pages (`test_injection.py`).
- **CSV**: written only when rebuilding public CFPB data byte for byte (`realdata/`); no
  export of agent or customer text, so no formula-injection surface. A test fails if a
  CSV writer appears elsewhere.
- **Shell**: no `shell=True`, `os.system`, `eval` or `exec`; the Action passes inputs only
  through `env:` and quoted expansions.
- **SQL**: every value is a bound parameter; f-strings interpolate module constants only
  (each annotated `# nosec B608` with that reason). Injection payloads as episode ids and
  tool names round-trip as data; tenant ids are pattern-validated.
- **Archives**: no zip or tar extraction of user files (no zip-slip surface).
- **Tenant isolation**: the second tenant's keys (every role) get 403/404 on the first
  tenant's rules, decisions, reports and shadow state; lists and audit verification show
  only its own data; episode rows are keyed by tenant (`test_api.py`, beside the full
  sweep in `tests/test_tenancy_api.py`).
- **AuthN**: every route that declares a permission answers 401/403 without a key and
  with a forged one; `/openapi.json` needs a key; no CORS headers are sent.
- **Integrity**: every mandate field is covered by the signature; step-up approvals are
  bound to the request digest (no replay, no flip); the Guard evidence chain detects an
  edit, a reorder, a drop, truncation and a re-hashed record.
- **Crypto hygiene**: HMACs and tokens compared with `hmac.compare_digest` (static test);
  salts and keys from `secrets`; TLS verification never disabled; every HTTP client sets
  a timeout (static tests).
- **Sandbox**: binds 127.0.0.1 by default and refuses another host without
  `--allow-remote`; idempotency keys bound to method, path and body; unknown fields
  refused (no mass assignment).

## Accepted risks

| item | reason |
|---|---|
| Sandbox webhook secret and user key derive from the seed | a session log must replay byte for byte; test mode, synthetic money, loopback-bound |
| In-process `python:module:function` agents can patch the grader | trusted code by definition; untrusted agents belong behind the HTTP step protocol in their own process |
| `zoo eval` unpickles the models file `zoo train` wrote (bandit B301) | a research CLI reading its own local output; never a downloaded file |
| `ci/github.py` uses `urllib.request.urlopen` (B310) | the URL is checked to be `https://` first and is always the GitHub API |
| Bidi control characters in two source files (B613) | intentional adversarial strings in the claim-text deobfuscator and red-team corpus |

## Tool results

**bandit 1.9.4, `bandit -r scruple`** (115 k lines)

| | high | medium | low |
|---|---|---|---|
| before | 2 (B613 x2) | 47 (B608 x38, B610 x4, B506 x3, B310, B301) | 232 |
| after | 0 | 0 | 233 |

All 49 medium/high hits were reviewed: the three B506 were `SafeLoader` subclasses (now
`LimitedSafeLoader`, F-02); the rest are false positives (B608: constant identifiers,
bound values; B610: a callback argument named `extra`, not Django) or the accepted risks
above, each annotated `# <reason>  # nosec <id>`. The low findings are `assert` (B101),
seeded `random` for simulation (B311), fixed-argv `subprocess` (B603/B607/B404) and test
constants flagged as passwords (B105); none is a vulnerability. Bandit prints a warning
per multi-line `nosec` it applies; the 50 skips are listed in its metrics.

**pip-audit 2.10.1** over every pinned version in `uv.lock` (all extras and groups, 449
requirements): no known vulnerabilities, before and after (no dependency changed).

**Supply chain.** `scripts/sbom.sh` writes a CycloneDX SBOM of the runtime dependency
set; `scripts/security_check.sh` runs bandit (medium and above), pip-audit, the secret
scan (`scripts/secret_scan.py`) and `tests/security`.
