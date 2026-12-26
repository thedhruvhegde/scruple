# Threat model: the Scrumple engine

Status: written December 2026 before the security hardening pass recorded in
[FINDINGS.md](FINDINGS.md). It covers the code under `engine/` and the composite GitHub
Action in `integrations/github-action/`. It is an engineering document, not an
attestation: nothing here has been reviewed by an outside party (see
[SECURITY.md](SECURITY.md) for what is and is not claimed).

Method: list the assets, the actors who want them and the trust boundaries their data
crosses, then walk each component through STRIDE (Spoofing, Tampering, Repudiation,
Information disclosure, Denial of service, Elevation of privilege). Every mitigation
names the code that implements it; every "gap" was either fixed in this pass (a
FINDINGS.md id) or is accepted with a reason.

## 1. Assets

| id | asset | where it lives | why it matters |
|---|---|---|---|
| A1 | Customer traces and case data (disputes, payments, bank files, external agent traces) | `scruple/ingest/` stores, `scruple/lens/ingest.py` recordings, `scruple/incident/` imports | real PII and card data from a partner; leaking it is the worst outcome |
| A2 | Credentials: API keys, OIDC/SAML config, webhook secrets, provider API keys (`ANTHROPIC_API_KEY`, ...), `GITHUB_TOKEN` | `scruple/auth/keys.py` (scrypt hashes), settings/env, CI secrets | lets an attacker act as a tenant, a model account or the repository |
| A3 | Hidden truth and salts: episode salts, the run secret (`SCRUPLE_EPISODE_SALT`), plan commitment salts (`*.salt`), sealed bench salts | `scruple/agents/keys.py`, `scruple/suite/plan.py`, `scruple/bench/seal.py`, `scruple/finops/tasks.py` | an agent that learns them can rebuild the case and read the answer: every grade it gets is worthless |
| A4 | Grades, release verdicts and audit chains | suite run directories (`items/*.json`, `run.json`), reports, `audit_events` hash chain, Guard evidence chain | a forged RELEASE ships a bad agent; a broken chain hides who changed a rule |
| A5 | The sandbox ledger and its signing keys (sandbox user key, webhook secret) | `scruple/sandbox/state.py` (in memory) | the sandbox grade is only as good as the ledger it is computed from |
| A6 | Service availability | the API process, the job queue, report rendering | a hostile input that pins a CPU or exhausts memory takes the service down for every tenant |

## 2. Actors

| id | actor | capability assumed |
|---|---|---|
| T1 | **Malicious agent under test** | controls every tool argument, every free-text field it writes (evidence text, descriptions, reports), its own HTTP step endpoint; tries to read hidden truth, forge grades, inject into reports, reach the network from the sandbox |
| T2 | **Malicious input file**: trace (JSONL, OTel, MCP log), scenario/family/policy YAML, incident trace, run directory, report input | arbitrary bytes in a file the operator was asked to import or render |
| T3 | **Network attacker** | on-path between Scrumple and its webhooks, model providers, GitHub; can also host a URL a tenant registers as a webhook |
| T4 | **Other tenant** | a valid API key (any role) for tenant B, wants tenant A's rules, decisions, episodes, grades or traces |
| T5 | **Compromised dependency** | a PyPI package or GitHub Action that turns malicious in a later release |
| T6 | **CI attacker via pull request** | opens a PR against a repository that runs the Scrumple Action; controls the PR's code, branch name and title |

Out of scope: an attacker with shell on the host or the database superuser; physical
access; the model providers' own security.

## 3. Trust boundaries

```
           T6 (PR code, branch names)              T3 (network)
                   |                                   |
   +---------------v--------------+        +-----------v------------+
   | GitHub Action (composite)    |  B5    | outbound HTTP           |
   |  inputs -> env -> argv       |------->|  webhooks, Slack, Jira, |
   +---------------+--------------+        |  providers, GitHub API  |
                   | B1 (CLI argv, files)  +-----------^------------+
   +---------------v-----------------------------------|------------+
   | engine process                                    | B4 (SafeHttp)
   |  CLI  ----------------------------------------->  |
   |  API (FastAPI) <--B2-- T4 tenants (API key/OIDC)  |
   |  sandbox (FastAPI, loopback) <--B3-- T1 agent     |
   |  MCP sim server (stdio) <------B3-- T1 agent      |
   |  ingest/lens/incident parsers <--B1-- T2 files    |
   |  report renderers (Jinja/fpdf) --> HTML/PDF read by humans (B6)
   +----------------------+------------------------------------------+
                          | B7 (SQL, parameterised)
                   +------v------+
                   | SQLite / PG |  tenant_id on every row
                   +-------------+
```

- **B1 files and argv**: anything read from disk (traces, YAML, run dirs, plans) is
  untrusted unless the operator wrote it in the same session.
- **B2 API**: every request is authenticated (`scruple/auth/middleware.py`) and every
  route declares a permission (`scruple/auth/deps.py`); the tenant comes from the
  credential, never from the request.
- **B3 agent under test**: tool calls cross into the simulator or sandbox. The agent
  sees observations only; truth stays behind `scruple/agents/keys.py` salts.
- **B4 outbound HTTP**: URLs that a tenant, operator or agent chose leave through
  `scruple/integrations/safehttp.py` (resolve-then-check, pinned address, no
  redirects, timeouts).
- **B5 CI**: action inputs reach shell only through `env:` and quoted expansions.
- **B6 rendered output**: HTML reports are opened in a browser by a reviewer; any
  agent- or trace-controlled string in them is data, never markup.
- **B7 storage**: SQL is parameterised; identifiers come from constants.

## 4. STRIDE per component

Legend: **M** = existing mitigation, **F-nn** = fixed in this pass (FINDINGS.md),
**A** = accepted risk with the reason.

### 4.1 HTTP API and console (`scruple/api/`, `scruple/auth/`, `scruple/console/`, `scruple/tenancy/`)

| | threat | status |
|---|---|---|
| S | forged identity via `X-Actor` or a guessed key | M: actor is the authenticated subject (`actor_of`); keys are scrypt-hashed and compared with `hmac.compare_digest` (`auth/keys.py`); `X-Actor` only with the dev-only setting |
| T | mass assignment (extra JSON fields set server-owned values) | M: `extra="forbid"` models and `reject_unknown_inputs` on every route (`api/strict.py`) |
| R | a change without an attributable actor | M: append-only audit hash chain per tenant (`audit/`) |
| I | tenant B reads tenant A's rules, decisions, episodes, grades (IDOR) | M: `TenantGates` gives each route only the caller's tenant; storage rows carry `tenant_id` in every key and `WHERE`; covered by `tests/test_tenancy_api.py` and `tests/security/test_api.py` |
| I | stack traces / secrets in errors | M: exception handlers return `{"detail": str(exc)}` of domain errors only |
| D | huge bodies, request floods | M: body-size and per-caller rate limits (`auth/limits.py`, `auth/ratelimit*.py`) |
| D | out-of-range path integers reaching the driver (500) | M on most routes (`VersionPath`); F-09 for the imported-shadow routes |
| D | `NaN`/`Infinity` in a JSON body breaking the validation-error response (500) | F-15 |
| E | a read-only role calling a write route | M: `require(Permission.X)` per route, and `tests/test_auth_rbac.py` |
| - | CORS, security headers | M: no CORS middleware (same-origin only); `SecurityHeadersMiddleware` sets CSP, `X-Frame-Options`, `nosniff`, HSTS behind TLS |

### 4.2 Payments sandbox (`scruple/sandbox/`)

| | threat | status |
|---|---|---|
| S | agent forges a mandate or approval signature | M: HMAC over the canonical body, `compare_digest` (`guard/mandate.py`, `guard/rules.py`); tests in `tests/security/test_integrity.py` |
| S | forged webhook to the developer's receiver | A: the webhook secret and sandbox user key are derived from the seed so a session log replays byte for byte; the sandbox is test mode with synthetic money, bound to loopback |
| T | negative, zero, NaN, huge or float amounts | M: `int` fields with `gt=0, le=10**10`; F-06 for the unbounded fields (capture/refund amounts, mandate caps, list and string sizes) |
| T | idempotency-key abuse (same key, other body or other route) | M: the fingerprint covers method, path and body; a mismatch is 409 (`state.py`) |
| I | sandbox reachable from the network | M: `serve` refuses a non-loopback `--host` without `--allow-remote` |
| D | unbounded request bodies | F-06 (size cap middleware, bounded models) |
| E | SSRF through `POST /v1/webhook_endpoints` with `--allow-external-webhooks` to cloud metadata or the LAN | F-03 |

### 4.3 MCP servers (`scruple/mcp/`)

| | threat | status |
|---|---|---|
| I | agent reads truth through a tool | M: episodes started over MCP are keyed with a fresh salt (`agents/keys.new_salt`); ids are HMACs, not seed functions |
| D | a tool call with a huge argument | M: pydantic-validated tool arguments; stdio transport only (no listening socket) |

### 4.4 Ingest, Lens and incident import (`scruple/ingest/`, `scruple/lens/ingest.py`, `scruple/incident/`)

| | threat | status |
|---|---|---|
| I | PII or PANs stored unredacted | M: `security/redact.py` (NFKC, format-char stripping, bounded regexes) on the ingest pipeline; F-04 brings Lens's own redactor up to the same detectors (spaced/zero-width PANs, IBANs, integer PANs) |
| D | regex DoS in redaction (quadratic e-mail pattern) | F-04 |
| D | deeply nested or huge JSON lines | F-05 (line size and nesting caps on trace import) |
| D | zlib bomb in a variant case type (`x1:` blobs inside incident banks and plans) | F-01 |
| T | incident trace claims a hidden value it never saw | M: the importer reconstructs only from tool results; levels say "exact" or "approximate" |
| I | redaction tokens under a public key (incident import defaulted to a constant) | F-13 |
| T | an incident id or a plan's scenario id with `../` becomes a file path | F-16 |

### 4.5 Scenario, family, policy and mandate YAML (`scruple/sim/scenario.py`, `scruple/scenarios/`, `scruple/policy/files.py`, `scruple/guard/policy.py`, `scruple/sandbox/cli.py`)

| | threat | status |
|---|---|---|
| E | arbitrary object construction (`!!python/object`) | M: `yaml.safe_load` or a `SafeLoader` subclass everywhere (asserted by `tests/security/test_parsing.py`) |
| D | billion-laughs alias expansion | F-02 (alias count cap; size caps) |

### 4.6 Report rendering (`scruple/reports/`, `scruple/suite/report.py`, `scruple/compare/report.py`, `scruple/lens/report.py`, `scruple/guard/certify.py`)

| | threat | status |
|---|---|---|
| T/E | agent text or trace text executes as script in a reviewer's browser (stored XSS) | M: every Jinja `Environment` has autoescape on; `|safe` only on constants; asserted statically and by rendering hostile strings in `tests/security/test_injection.py` |
| T | CSV/formula injection | A: the engine writes CSV only when rebuilding public CFPB data byte-for-byte (`realdata/`); no CSV export of agent or customer text exists. A test fails if a new CSV writer appears outside `realdata/` without the guard (`tests/security/test_injection.py`) |
| I | salts or secrets copied into reports | M: reports carry only `salt_commitment`; checked by the secret scan (`tests/security/test_secrets.py`) |

### 4.7 Grades and integrity (`scruple/suite/`, `scruple/audit/`, `scruple/guard/evidence.py`)

| | threat | status |
|---|---|---|
| T | editing `items/*.json` to flip a failing outcome, or copying a passing record onto another scenario (replay of an old grade) | F-07: the report regrades every record from its call log and checks it against the plan; any mismatch forces BLOCK |
| T | a plan whose hash no longer matches, or a run on a plan made with another verifier version (downgrade) | F-08: plan problems and verifier fingerprint drift force BLOCK |
| T | audit or Guard evidence chain edits, reordering, truncation | M: hash chains with `expected_head` (`audit/log.py`, `guard/evidence.py`); extended tamper tests in `tests/security/test_integrity.py` |
| I | salt files readable by other local users | F-10: salt and commitment files are written 0600 |
| D | agent-written report text stalls the claim-text verifier (regex backtracking) | F-14 |
| E | an in-process `python:module:function` agent monkeypatches the grader | A: in-process agents are trusted code by definition; isolate untrusted agents behind the HTTP step protocol (`suite run --agent http(s)://...`) and run them in a separate process or container |

### 4.8 Storage (`scruple/storage/` and the other SQL stores)

| | threat | status |
|---|---|---|
| T/I | SQL injection | M: every query uses `?` placeholders; f-strings interpolate only module constants (table and column lists). Bandit B608 hits are annotated `# nosec B608` with that reason; `tests/security/test_api.py` feeds injection payloads through episode ids and tool names and checks tenant ids are validated |
| I | cross-tenant rows | M: `tenant_id` leads every primary key and `WHERE` clause |

### 4.9 Outbound HTTP (`scruple/integrations/`, `scruple/lens/monitor.py`, `scruple/ci/github.py`, providers)

| | threat | status |
|---|---|---|
| E | SSRF to metadata/LAN via tenant webhooks | M: `SafeHttp` (resolve, check every address, pin, no redirects, no env proxy) |
| E | SSRF via `lens monitor --webhook` (prefix check let `http://localhost.evil.example` and `http://localhost@evil.example` through) | F-03 |
| I | TLS disabled or no timeout | M: no `verify=False` anywhere; every client sets a timeout (asserted by `tests/security/test_network.py`) |
| I | GitHub API over a non-https or redirected URL | M: `ci/github.py` refuses non-https |

### 4.10 GitHub Action (`integrations/github-action/action.yml`) and supply chain

| | threat | status |
|---|---|---|
| E | script injection: `${{ inputs.x }}` or `${{ github.head_ref }}` expanded inside `run:` | M: inputs reach `run:` only through `env:` and quoted `"$VAR"`; asserted by `tests/security/test_injection.py` |
| T | output injection: an input with a newline writes extra `key=value` lines to `$GITHUB_OUTPUT` (e.g. `exit-code=0`) | F-11 |
| T5 | a third-party action re-tagged to malicious code | F-12: `actions/setup-python` pinned to a commit SHA |
| T5 | a vulnerable or malicious PyPI dependency | M: `uv.lock` pins every version and hash; `scripts/security_check.sh` runs `pip-audit`; `scripts/sbom.sh` emits a CycloneDX SBOM |
| T6 | PR code runs with secrets | A/doc: the action runs the candidate agent from the PR checkout (`PYTHONPATH=github.workspace`). Use it on `pull_request`, never `pull_request_target`; the token is only given to the comment step, and the Scrumple key only to the key check and gate steps |

## 5. Residual risks (accepted)

1. Sandbox secrets are seed-derived (determinism for replay). Mitigated by loopback
   binding and synthetic money.
2. In-process Python agents are trusted. Untrusted agents belong behind the HTTP step
   protocol in their own process.
3. The salt file sits next to the plan; an agent with filesystem access to the run
   directory can read it. Keep `--salt-out` outside anything the agent can read.
4. Names in free text are only detected by cue (documented limit of
   `security/redact.py`).
