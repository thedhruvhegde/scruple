# Security at Scrumple

This page is for customers and their security reviewers. It says how the Scrumple
engine handles your data, how tenants are kept apart, what is encrypted, what has and
has not been independently assessed, and how to report a vulnerability. The engineering
detail behind it is in [THREAT_MODEL.md](THREAT_MODEL.md) and
[FINDINGS.md](FINDINGS.md); operational policies are in [../trust/](../trust/README.md).

## What we do and do not claim

- Scrumple holds **no SOC 2 report, no ISO 27001 certificate and no PCI DSS
  attestation**, and no third-party penetration test has been performed
  ([PENTEST_SCOPE.md](../trust/PENTEST_SCOPE.md) is the scope a tester would get).
  Anything below is a description of how the software is built and tested, not an
  audit result.
- All evaluation data Scrumple generates (scenarios, simulated cases, the payments
  sandbox's money) is **synthetic**. Real data enters only when you import it: trace
  files, processor exports, bank files.

## Your data

**What we process.** Agent traces you import (Lens, incident import), processor and bank
records you ingest (disputes, payments, statements), the rules and policies you
configure, and the grades, reports and audit records the engine produces from them.

**Redaction on the way in.** Imported traces and records are redacted *before* anything
is stored: card numbers (13-19 digits passing the Luhn check, including numbers split
by spaces, dashes or invisible characters, and numbers sent as JSON numbers), e-mail
addresses, phone numbers, IBANs (mod-97 checked), long account and routing numbers, and
the values of name fields. Lens replaces them with keyed tokens (`tok_` + HMAC under a
per-tenant key you hold, so the same value maps to the same token within your tenant and
to different tokens elsewhere); the ingest pipeline replaces them with typed placeholders
and tokenises card numbers under a separate key. Names in free text are only found by
cue ("my name is", titles, "cardholder") or from a list you pass; that limit is
documented, not hidden.

**Hostile input.** Every file and request is treated as hostile: sizes and nesting
depth are bounded before parsing, YAML is loaded without object construction and
without alias expansion bombs, compressed blobs are capped before inflation, and every
regular expression that reads your text is linear-time.

**Reports.** HTML reports escape every string that came from an agent or a trace;
reports carry hashes and commitments, never salts or keys.

**Retention and deletion.** See [DATA_RETENTION.md](../trust/DATA_RETENTION.md):
per-tenant retention windows (`scruple retention set`), each purge recorded in your
audit chain with a hash of what was deleted; tenant offboarding (`scruple tenant
offboard`) revokes the tenant's credentials. Audit history is append-only and is not
deleted row by row, and backups expire on their own schedule.

## Isolation between customers

- Every API request is authenticated (API key, OIDC bearer token or SAML session) and
  every route declares the permission it needs; roles separate proposing, approving,
  administering and auditing, and one credential cannot both propose and approve.
- Your tenant comes from your credential, never from a request field. Every stored row
  carries the tenant id in its key and every query filters on it; another tenant's
  rules, decisions, reports, episodes and grades answer 404 as if they did not exist.
  This is tested on every route with credentials of every role from a second tenant.
- Audit history is an append-only hash chain per tenant; anyone with read access can
  verify it (`GET /audit/verify`).
- Rate and body-size limits apply per caller.

## Integrity of grades

- Hidden ground truth is committed by salted hash in each scenario plan; agents never
  see the salt (salt files are written owner-read-only).
- A report regrades every recorded episode from its call log with the current
  verifiers and checks it against the plan; any edited, copied or self-graded record,
  any plan whose hash does not match, or a plan made with another verifier version
  makes the release verdict BLOCK.
- Spending mandates and step-up approvals are HMAC-signed over their full content and
  compared in constant time; approvals are bound to one request.

## Encryption

- **In transit.** The API is served behind TLS (terminated by your load balancer or
  ours; HSTS is sent when TLS termination is configured). Outbound calls (model
  providers, webhooks, Slack, Jira, GitHub) use HTTPS with certificate verification
  always on; webhook targets are checked so they cannot reach private or cloud-metadata
  addresses.
- **At rest.** Sensitive ingested fields are encrypted with an application-level
  envelope (`scruple/security/crypto.py`, keys from your configuration). Database and
  disk encryption are those of the hosting platform (managed Postgres encrypts at rest);
  a self-hosted deployment is responsible for its own volume encryption.
- **Secrets.** API keys are stored only as scrypt hashes; salts, keys and tokens are
  generated with a cryptographic random source; secrets are never written to logs,
  reports or run records (tested by scanning generated outputs).

## The local sandbox and the CI gate

- `scrumple sandbox serve` is a test-mode payments API with synthetic money. It listens
  on 127.0.0.1 only unless you pass `--allow-remote`, has no authentication, and sends
  webhooks only to loopback unless you allow external ones (never to private or
  metadata addresses).
- The GitHub Action passes inputs to the shell only through environment variables,
  pins third-party actions to commit hashes, and gives the repository token only to the
  step that comments. It runs the candidate agent from the pull request's code: use it
  on `pull_request`, never on `pull_request_target`, and keep plan salts outside
  anything the agent can read.

## Supported versions

Security fixes are made on the latest release of `scruple-engine` (currently the 0.1
series) and on `main`. Older releases do not receive backports; upgrade to the latest
release.

| version | supported |
|---|---|
| 0.1.x (latest) | yes |
| earlier pre-releases | no |

## Reporting a vulnerability

Email **dhegde@umich.edu** with "SECURITY" in the subject. Please include the affected
version or commit, the steps to reproduce, and the impact you observed. Do not open a
public issue for a vulnerability and do not test against deployments that hold another
customer's data.

What to expect: an acknowledgement within 3 business days, an initial assessment within
10 business days, and a fix or mitigation plan agreed with you before any disclosure.
We will credit you in the release notes unless you prefer otherwise. There is no paid
bug bounty.

## For your reviewers

`scripts/security_check.sh` runs the same checks we do: static analysis (bandit),
dependency audit against the locked versions (pip-audit), a secret scan, and the
security test suite (`tests/security/`). `scripts/sbom.sh` produces a CycloneDX software
bill of materials for the runtime dependencies.
