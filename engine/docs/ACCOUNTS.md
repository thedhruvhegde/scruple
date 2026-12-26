# Accounts, API keys, plans and usage metering

`scruple.accounts` is the server side of Scrumple's self-serve plans: accounts
(organisations), the API keys they hold, the plan each is on, and monthly usage
metering. The release gate (`scrumple ci run`) and the Guard developer kit
(`scruple.guard.kit`) are its clients.

| Module | What it does |
| --- | --- |
| `scruple/accounts/plans.py` | The one plan table: CI per-run limits, monthly allowances, list prices |
| `scruple/accounts/service.py` | Accounts, keys (salted hashes), idempotent metering, the `UsageSink` seam |
| `scruple/accounts/api.py` | `/v1/keys` and `/v1/usage`, mounted on the gate API |
| `scruple/accounts/remote.py` | Client side: verification with a cache and a safe fallback; usage reporting |
| `scruple/accounts/cli.py` | `scrumple keys ... --api` and `scrumple usage` |
| `scruple/accounts/billing_link.py` | Stripe billing wiring: plan changes, customer ids, design partners, processed webhook events |
| `scruple/accounts/signing.py` | Ed25519 signatures on key verification answers; the pinned public keys (`verify_keys.json`) |
| `scruple/accounts/statement.py` | Monthly usage statements priced from the billing catalogue |
| `scruple/accounts/alerts.py` | 80% and 100% allowance alerts, the per-account alert webhook |
| `scruple/storage/accounts.py` | Tables (SQLite on first use; PostgreSQL migration 0018) |
| `scruple/storage/account_billing.py` | Billing link tables (SQLite on first use; PostgreSQL migration 0019) |
| `scruple/storage/account_metering.py` | Usage outbox, alert settings and alerts (SQLite on first use; PostgreSQL migration 0021) |

## Plans

One table, `scruple/accounts/plans.py`, defines every plan. `scruple/ci/plans.py` and
`scruple/guard/kit/plans.py` read their numbers from it; their public names and values
are unchanged.

| Plan | List price | CI cases per run | Custom scenarios, partner history, evidence pack | `ci_cases`/month | `guard_checks`/month | `redteam_runs`, `audit_runs`/month | `ratings`/month |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |
| none (stored as `free`) | no subscription | 0 | no | 0 | 10,000 | 0 | 0 |
| startup | $2k/mo | 5,000 | no | 250,000 | 10,000 | 0 | 1 |
| growth | $6k/mo | 100,000 | yes | 2,000,000 | 10,000 | 0 | 10 |
| enterprise | from $120k/yr | 1,000,000 | yes | unlimited | unlimited | unlimited | unlimited |

There is no free plan. A new or cancelled account has no subscription: its key is valid,
but `scrumple ci run` refuses it (exit 2) until the account has a paid plan. The stored
word for that state is still `free`, so old accounts, keys and audit entries keep reading.

The monthly allowances are defaults set in code, not contract terms; a customer
agreement governs. Prices are list prices from the pricing page, for copy and
estimates; Startup ($2,000 a month) and Growth ($6,000 a month) are on an annual
commitment, and are the same figures as the Stripe catalogue
(`scruple.billing.catalog`; a test keeps them equal). Nothing here invoices. Guard checks past the allowance are listed at $0.01
each (`GUARD_PRICE_PER_CHECK_USD`).

An allowance is never a hard stop. Usage past it is recorded and reported as `over`
(metered), and nothing in the engine blocks a CI run or a payment because of it.

## Keys

An account key looks like `scr_<plan>_<16 hex>_<43 url-safe chars>`:

- `scr_<plan>_<16 hex>` is the **key id**: public, the lookup prefix, safe to log.
  `<plan>` is the account's plan when the key was issued, for people reading a config;
  the account record is what counts, so a plan change applies to existing keys at once.
- The rest is a 256-bit secret from `secrets`. It is returned once, by
  `POST /v1/keys`, and never stored: the database keeps only a salted scrypt hash
  (`scrypt$n$r$p$salt$hash`, the same scheme as the gate API's own keys,
  `scruple.auth.keys`), compared with `hmac.compare_digest`.
- An unknown key id costs one scrypt too (against a decoy hash), so timing does not say
  which ids exist. A good check is cached in memory for 5 minutes; the record is read
  on every request, so a revocation takes effect immediately.
- Each key records `created_at`, `created_by`, `last_used_at` (written at most once a
  minute) and `revoked_at`. The database refuses deletes and any change other than
  `last_used_at` and one revocation (triggers on both backends).

Account keys are not gate API credentials: `X-API-Key` and `Authorization` on the gate's
routes reject them, and gate keys (`scr_<16 hex>_<43>`) are not account keys.

Creating an account, changing its plan, issuing and revoking a key are appended to the
managing tenant's audit chain (`accounts.*` events).

Abuse controls:

- **Unsubscribed-key cap.** A tenant may hold at most 100 active keys on accounts with no subscription
  (`SCRUPLE_ACCOUNTS_MAX_FREE_KEYS`); `POST /v1/keys` past it answers 409. Revoking a
  key or upgrading an account frees a slot; paid accounts are not capped.
- **Per-key rate limits.** After a key authenticates, it has its own token bucket on
  `POST /v1/keys/verify` and one shared by the usage routes (`GET`/`POST /v1/usage`,
  `GET /v1/usage/statement`): unsubscribed keys 30 a minute (burst 10) on verify and 120 a
  minute (burst 60) on usage; paid keys ten times that (`KEY_LIMITS` in
  `scruple/accounts/api.py`; bursts 60 and 300). An empty bucket answers 429 with
  `Retry-After`. The buckets live in the gate's rate-limit backend, so they are shared
  across processes when `SCRUPLE_RATE_LIMIT_BACKEND=database`. Bad keys are throttled
  before that by the gate's per-address limits.

## Metering

A usage event is `UsageEvent(account_id, meter, quantity, occurred_at,
idempotency_key)`. Meters: `ci_cases`, `guard_checks`, `redteam_runs`, `audit_runs`, `ratings`
(one per agent rating, `scrumple rating run|from` and `POST /v1/ratings`; docs/RATING.md).

- **Idempotent.** `(account_id, idempotency_key)` is unique; a resend is counted as a
  duplicate and changes nothing, so clients can retry freely.
- **Monthly, UTC.** Totals are per calendar month of `occurred_at` in UTC. Events dated
  more than a day ahead of the server clock are refused.
- **Append-only.** Usage rows are never updated or deleted.
- **Limit checks.** `AccountService.check_limit(account, meter, quantity)` returns used,
  included, remaining and whether the quantity fits. It is informational.
- **`UsageSink`.** `AccountService(..., sink=...)` takes any object with
  `publish(account, events)`. It receives each newly recorded batch after commit; the
  default `NullUsageSink` does nothing. A sink that raises is logged and ignored.
  The app subscribes a `MeteringWorker` here (see Billing below).
- **Outbox.** With `AccountService.outbox_meters` set (the app does it when Stripe is
  configured), each new `guard_checks` and `ci_cases` event also gets a pending row in
  `account_usage_outbox` in the same transaction as the event (see Billing below).
- **Alerts.** When an account's usage of a meter in a month reaches 80% and then 100%
  of its plan's allowance, one row per threshold is recorded in
  `account_usage_alerts` (keyed by account, month, meter and threshold, so it fires
  once a month however usage arrives). Meters with no allowance or an unlimited one
  never alert. The metering worker POSTs each to the account's alert webhook, signed
  like the Guard kit's decision webhook (`Scrumple-Event-Id`, `Scrumple-Timestamp`,
  `Scrumple-Signature: v1=<HMAC-SHA256(secret, "{t}.{body}")>`;
  `scruple.guard.kit.notify.verify_signature` checks it), through the SSRF-safe client
  (`scruple.integrations.safehttp`: https only, no private or metadata addresses, no
  redirects). 408/425/429/5xx and transport errors are retried with backoff (8
  attempts); other answers fail the alert. With no webhook configured the alert is
  marked `no_webhook` and not replayed later. The body:
  `{"kind": "scrumple.usage.alert", "version": "1", "account_id", "month", "meter",
  "threshold_percent", "used", "included", "at"}`.

## HTTP API

Mounted on the gate API (`scrumple serve`).

| Route | Auth | What |
| --- | --- | --- |
| `POST /v1/keys` | gate key with `admin` | `{"account", "plan"?, "name"?, "description"?}`: issue a key; the response's `secret` is shown once. A new account is created on `plan` (default: no subscription); for an existing one a different `plan` changes it. |
| `GET /v1/keys?account=` | `admin` | The caller's tenant's account keys, no secrets |
| `DELETE /v1/keys/{key_id}` | `admin` | Revoke |
| `POST /v1/keys/verify` | the account key, in the body `{"key"}` | Plan, plan limits, this month's usage and what remains, and `signature` (below) |
| `GET /v1/keys/jwks` | none | The public key verification answers are signed with (for self-hosting) |
| `POST /v1/usage` | the account key, `X-Scrumple-Key` header | `{"events": [...]}`, up to 1,000; answers `{"accepted", "duplicates"}` |
| `GET /v1/usage?month=YYYY-MM` | `X-Scrumple-Key` | Usage per meter with allowance, remaining and over |
| `GET /v1/usage/statement?month=YYYY-MM` | `X-Scrumple-Key` | The month's usage priced from the billing catalogue (below) |
| `GET /v1/accounts/{account_id}/alerts` | `admin` | The account's usage-alert webhook URL |
| `POST /v1/accounts/{account_id}/alerts` | `admin` | `{"webhook_url": "https://..." \| null, "rotate_secret"?}`: set or clear it; the signing `secret` is only in the answer that generates it (first URL or rotation). Stored sealed (`SCRUPLE_FIELD_KEYS`; 503 without it). Audited as `accounts.alerts_configured` |
| `GET /v1/accounts/{account_id}/billing` | `admin` | Plan, Stripe customer and subscription status as the billing webhook set them, and the `design_partner` flag |
| `POST /v1/accounts/{account_id}/billing` | `admin` | `{"design_partner": true\|false}`: allow (or stop) the design-partner coupon at checkout |

An admin sees and revokes only accounts managed from its own tenant. A bad, unknown or
revoked account key answers 401 `invalid account key`, whatever the reason.

**Statements.** `GET /v1/usage/statement` lists, per meter, the quantity used in the
month, the plan's allowance, the overage, and a list-price estimate: `guard_checks`
with the catalogue's graduated Guard tiers (`guard_charge_usd`: 10,000 a month free,
then $0.01, then $0.005 above 1,000,000), `ci_cases` unpriced (no overage list price
yet), `redteam_runs` and `audit_runs` unpriced (fixed-fee engagements, invoiced
separately); plus the plan fee from the catalogue (Startup $2,000, Growth $6,000,
none without a subscription) and the total. Enterprise is by agreement (no estimate). Accounts without a subscription have no
subscription: their overage is shown, not invoiced. It is an estimate; the Stripe
invoice or the customer agreement is the bill.

The typed Python client has `verify_account_key`, `report_usage`, `account_usage`,
`usage_statement`, `signing_keys`, `create_account_key`, `account_keys`,
`revoke_account_key`, `account_billing`, `set_design_partner`, `account_alerts` and
`set_account_alerts`; the TypeScript types are regenerated from the OpenAPI snapshot.

## Client side and failure behaviour

`scruple.accounts.remote` is what the CI gate and the Guard kit use.

Configuration: `SCRUMPLE_API_KEY` (the account key), `SCRUMPLE_API_URL` (default
`https://api.scrumple.org`), `SCRUMPLE_KEY_CACHE` (default `~/.scrumple/key-cache.json`),
`SCRUMPLE_OFFLINE_KEYS=1` (no network at all), `SCRUMPLE_KEYS_TRUST` (self-hosting:
the server public keys to trust, a JWKS as JSON or a file path; replaces the pinned
set).

### Signed verification

`POST /v1/keys/verify` answers with `signature`, a compact JWS signed by the server
with Ed25519 (`alg` EdDSA, `typ` `scrumple-key-verification+jws`, the key's `kid` in
the header) over `{"v": 1, "account_id", "key_id", "plan", "remaining", "iat", "exp"}`,
with `exp` 35 days after `iat`. The JWS code is the Guard protocol adapters'
(`scruple.guard.protocols.jose`): `none` and HMAC algorithms are refused and the key is
picked from the client's trust set by `kid`, never from the token.

- **Server key.** `SCRUPLE_KEYS_SIGNING_KEY`: an Ed25519 private key, PEM or 64 hex
  digits of seed (like `SCRUMPLE_CERT_KEY` for Guard certificates);
  `SCRUPLE_KEYS_SIGNING_KID` names it (default: the `kid` the pinned set gives that
  key, else its RFC 7638 thumbprint). Unset, the server signs with a fresh key per process and
  logs a warning; clients pinned to the production keys then treat its answers as
  unverifiable.
- **Client trust.** The package pins the production public keys in
  `scruple/accounts/verify_keys.json` (a JWKS). `SCRUMPLE_KEYS_TRUST` replaces the set
  for a self-hosted server (`GET /v1/keys/jwks` prints its key).
- **Rotation.** The trust set holds several keys. Add the new public key to
  `verify_keys.json` next to the old one and release; switch the server to the new
  private key; drop the old key in a later release. Answers signed by a key still in
  the set stay valid until their `exp`.

Verification (`KeyVerifier`):

1. A string that is not an account key is not a key; no request is made.
2. A cached answer younger than 24 hours is used as is.
3. Otherwise `POST /v1/keys/verify`, 3-second timeout, no retries. The answer counts
   only if its `signature` verifies against a trusted key, names this key's id and has
   not expired; the client then acts on the signed payload, not the unsigned fields.
   The signed token itself is cached under a SHA-256 fingerprint of the key (never the
   key) and re-verified on every read, so editing the cache (to another plan, another
   account, another date) or copying another key's entry gets nothing.
4. 401 from the API: the key is not valid; the cached entry is dropped, and the gate
   refuses to run.
5. Anything else (no network, timeout, 5xx, a malformed or unverifiable answer): the
   cached signed plan until its signature expires (35 days after it was issued), else
   the Startup limits, with a one-line note.

Never blocking:

- `scrumple ci run` verifies the key once before the run (at most ~3 s) and, after the
  run, reports the cases it replayed as `ci_cases` in one bounded attempt keyed by the
  CI run (`GITHUB_RUN_ID`/`GITHUB_RUN_ATTEMPT`), so a retried job is not counted twice.
  A failure is logged and changes neither the verdict nor the exit code.
- The Guard kit checks the key on a background thread and queues one `guard_checks`
  event per check; a background thread sends batches every 10 seconds and at exit.
  Nothing on the check's path waits for the network. Until the API answers, a key of
  the right shape counts as a key; one the API rejects stops counting. Events that
  could not be sent stay queued (up to 10,000) and are retried; their idempotency keys
  make a resend harmless.
- `scrumple redteam payments` and `scrumple audit --agent` report one `redteam_runs`
  or `audit_runs` event per completed run, through the same one-attempt path as the
  CI gate (`remote.report_once`), keyed by a fresh id per run (with the GitHub run
  id when there is one). A failure is logged and never fails the run.

Offline: with `SCRUMPLE_OFFLINE_KEYS=1` the plan is read from the key's shape (the
account key's `<plan>`, or the old stub's `scr_startup_...`/`scr_growth_...`) and no
usage is reported. The test suite runs this way (tests/conftest.py); tests/accounts/
drive the API in process.

## Command line

```bash
export SCRUMPLE_ADMIN_KEY=scr_...           # a gate API key with admin
scrumple keys create --api --account acme --plan growth   # prints the key once
scrumple keys list --api [--account acme] [--json]
scrumple keys revoke --api scr_growth_0123456789abcdef
scrumple keys partner --api acme [--off]   # the design-partner coupon flag

export SCRUMPLE_API_KEY=scr_growth_...      # an account key
scrumple usage [--month 2026-12] [--json]   # this month's usage and allowances
scrumple usage --statement [--month 2026-12] [--json]   # ... priced from the catalogue
```

`--api-url` overrides `SCRUMPLE_API_URL`. Without `--api`, `scrumple keys` manages the
gate API's own keys in the local database, as before; `scrumple usage sync|report` are
unchanged (the tenant's gate metering).

## Storage

`accounts`, `account_keys` and `account_usage_events` live in the gate database.
`account_usage_outbox`, `account_alert_settings` and `account_usage_alerts`
(`scruple/storage/account_metering.py`) are created on first use on SQLite and by
migration `0021_account_metering` on PostgreSQL; outbox and alert rows are never
deleted, and what they metered (account, idempotency key or month and threshold,
meter, quantity, times) cannot be changed, only their delivery columns (triggers on
both backends; `app_role_grants` grants update on those columns only). On
SQLite they are created on first write (`scruple.storage.lazy`); on PostgreSQL they are
part of the schema and of migration `0018_accounts`, and `app_role_grants` lets the
service role insert and update only the mutable columns (`accounts.plan`,
`accounts.updated_at`, `account_keys.last_used_at`, `account_keys.revoked_at`). The
schema is plain SQL like the rest of the engine (no ORM models).

## Billing (Stripe)

`scruple.accounts.billing_link` connects these accounts to the Stripe billing module
(docs/BILLING.md). `scruple.api.app` wires it with `wire_billing(settings, accounts)`:

- **Plan changes.** `BillingLink` is billing's `PlanSink`. A verified webhook's
  plan becomes the account's plan through `AccountService.set_plan`, so the change
  is in the managing tenant's audit chain (actor `stripe-webhook`, with the Stripe
  event id and type); every applied event is also audited as
  `accounts.billing_event`. Stripe does not deliver in order, so the event time of
  the last plan change and of the last status change are kept per account, and an
  older event never undoes a newer one (a late `subscription.updated` cannot bring
  back a cancelled Growth plan). Status-only events (`invoice.paid`,
  `invoice.payment_failed`) update the subscription status and keep the plan. An
  event for an unknown account is logged and acknowledged.
- **Customers and coupons.** `BillingLink` is also billing's `BillingAccounts`: an
  admin may buy for and manage only accounts its own tenant manages; the Stripe
  customer id is stored from the first webhook that names it and reused by checkout,
  the portal and usage reporting; only an account with `design_partner` set (admin:
  `POST /v1/accounts/{id}/billing` or `scrumple keys partner --api`, audited as
  `accounts.design_partner_set`) may apply the design-partner coupon.
- **Processed events.** `SQLProcessedEvents` keeps webhook event ids in the
  database, so a redelivery after a restart is still a duplicate.
- **Usage.** With `SCRUPLE_STRIPE_SECRET_KEY` set, `guard_checks` and `ci_cases`
  ingested through `POST /v1/usage` are written to the durable outbox in their ingest
  transaction, and a background thread (`MeteringWorker`, the account service's sink,
  woken by each ingest and every minute) sends them to Stripe's meters for the
  account's stored customer (`scruple.billing.outbox`; docs/BILLING.md, "Usage
  reporting"). Accounts without a subscription have no customer and are skipped; `redteam_runs` and
  `audit_runs` are fixed fee and not metered. The same worker delivers usage alerts.
  Nothing it does can fail an ingest. `scrumple billing usage push` sends by hand;
  `scrumple billing usage reconcile --month YYYY-MM` finds usage that never reached
  the outbox and sends it.

Tables: `account_billing` (one row per account billing has touched; updated in
place, never deleted) and `billing_webhook_events` (append-only), on SQLite on first
use and on PostgreSQL in migration `0019_account_billing`; `app_role_grants` gives
the service role insert and update on the first and insert only on the second.

## Not done here

- The hosted endpoint at api.scrumple.org must be deployed for online verification to
  succeed; until then clients fall back as described above.
- The production server must run with the private key whose public half is pinned in
  `scruple/accounts/verify_keys.json` (`SCRUPLE_KEYS_SIGNING_KEY`, from a secret
  manager); with any other key, pinned clients fall back to the Startup limits.
- Usage alerts left pending by a restart are delivered after the next ingest (the
  worker starts with the first one, or at once when Stripe is configured).
