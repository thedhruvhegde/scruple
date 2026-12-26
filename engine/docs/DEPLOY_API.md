# Deploying the Scrumple API to api.scrumple.org

A runbook for one person, about 30 minutes end to end. It puts the engine's HTTP API
(accounts and keys, `/v1/keys/verify`, `/v1/usage`, Stripe billing and its webhook, the
gate API and console) on `https://api.scrumple.org`, so `scrumple ci`, the Guard kit and
Stripe have a real server to call.

**Status: not deployed yet.** Everything below was built and checked without a Render
account. The container, migrations, health checks and the smoke test were run locally
(gunicorn against PostgreSQL 16, and `docker compose -f docker-compose.prod.yml`);
the Render and GitHub steps have not been run.

| Piece | File |
| --- | --- |
| Container image | `engine/Dockerfile` (unchanged image; health check now `/healthz`) |
| Render Blueprint (web service + Postgres) | `engine/deploy/render/render.yaml` |
| Any Docker host (VPS, rehearsal) | `engine/docker-compose.prod.yml`, `engine/.env.prod.example`, `engine/deploy/compose/Caddyfile` |
| Deploy workflow (manual only) | `.github/workflows/api-deploy.yml` |
| Smoke test | `engine/scripts/smoke_api.py` |

## Contents

1. [Choices](#choices): host, the Guard pre-flight server, cost
2. [Runbook](#runbook): the steps, in order
3. [Environment variables](#environment-variables): every one
4. [How it behaves](#how-it-behaves): migrations, health, shutdown, limits, logs
5. [Rolling back](#rolling-back)
6. [Backups](#backups)
7. [Running it elsewhere](#running-it-elsewhere): docker compose, Fly.io

## Choices

### Host: Render

Render, over Fly.io, for one founder running one service:

- **Managed Postgres with backups you do not run.** Render's Postgres is a dashboard
  item with automatic backups and point-in-time recovery on paid instances, restorable
  from the dashboard. On Fly, the cheap option is a Postgres app you operate yourself
  (backups, upgrades, failover are yours); Fly's managed Postgres costs several times
  more than this whole setup.
- **One file creates everything.** `render.yaml` declares the web service, the
  database, the custom domain and every setting; secrets are typed into the dashboard
  once. Nothing to install locally.
- **A deploy is one HTTPS call.** The workflow calls the service's deploy hook (a
  secret URL) with the image digest. No CLI, no long-lived API token with broad scope.
- **Safe deploys and one-click rollback.** Render starts the new version, waits for
  `/readyz`, and only then moves traffic; a version that never gets ready is not
  switched to. Every previous deploy has a Rollback button.
- **TLS for `api.scrumple.org` is automatic** once the DNS record exists.

What Fly would do better: cheaper compute, several regions, and the `Fly-Client-IP`
header. None matters at this stage, and the app supports Fly too
(`SCRUPLE_CLIENT_IP_HEADER=Fly-Client-IP`; see [Running it elsewhere](#running-it-elsewhere)).

### The Guard pre-flight server is not mounted here

`scruple.guard.protocols.api` is a separate FastAPI app, and it stays separate:

- Its state (sessions per mandate, the nonce store, idempotency cache, pending
  step-ups, the evidence chain) lives in process memory. It cannot run behind several
  workers or instances, which the hosted API does.
- Its trust store is the merchant's or agent operator's: their policy key, approval
  key and merchant registries. The command line only serves a synthetic demo trust
  store (`scrumple guard protocols serve --demo`). Hosting it would mean either a
  synthetic trust store on a production domain or Scrumple holding customers' keys.
- The Guard kit already runs in the customer's process and needs only two things from
  this API: `POST /v1/keys/verify` and `POST /v1/usage`, which are here.

So api.scrumple.org serves the accounts, billing and gate API only. If a hosted Guard
demo is wanted later, run it as a second Render web service from the same image with
the start command `guard protocols serve --demo --host 0.0.0.0 --port 8000`, on its own
hostname, one instance.

Guard meter buffers: the Guard kit's usage reporter (`scruple.accounts.remote.UsageReporter`)
batches `guard_checks` in the customer's process and flushes at exit. On this server
the only buffer is the Stripe usage sink, flushed on shutdown (below).

### Cost

Render list prices when this was written; check render.com/pricing before relying on
them. No figures here are from a running deployment.

| Item | Plan | Approx. per month |
| --- | --- | --- |
| Web service `scrumple-api` | Starter (512 MB, 0.5 CPU) | $7 |
| Postgres `scrumple-db` | Basic-256mb | $6 |
| Postgres storage | first few GB | under $1 |
| Workspace | Hobby | $0 |
| GitHub Actions + GHCR | within the free allowances for this use | $0 |
| **Total** | | **about $14** |

When traffic grows: Standard web service (2 GB) and Basic-1gb Postgres, roughly $25 +
$19. The image is about 570 MB unpacked; keep the last few `api-*` tags in GHCR (or make
the package public if the repository is) so package storage stays free.

Memory: locally, the gunicorn master used about 85 MB and each worker about 150 MB, so
2 workers fit in Starter's 512 MB with some room. If Render reports memory pressure,
set `SCRUPLE_WEB_WORKERS=1`.

## Runbook

You need: the GitHub repository (admin), a Render account, a Stripe account (test
mode first), and access to the DNS of scrumple.org.

### 1. Push a first image (5 min)

GitHub: Actions, `api-deploy`, Run workflow, branch `main`, **untick "Deploy"**. This
runs the deploy-facing tests, builds the image, checks the container answers
`/healthz` and `/readyz`, and pushes
`ghcr.io/thedhruvhegde/scruple-engine:api-<commit>` and `:api-latest`.

Then let Render pull it: either make the package public (GitHub, your profile,
Packages, `scruple-engine`, Package settings, Change visibility), or create a classic
GitHub token with only `read:packages` and add it in Render (Workspace settings,
Registry Credentials, name `ghcr-scrumple`, registry GitHub, your username, the token).
If the package is public, delete the `creds:` lines from `render.yaml`.

### 2. Stripe: catalogue and webhook endpoint (5 min)

The webhook URL is known before the server exists, so set Stripe up first (Stripe
retries deliveries until the server answers). In Stripe (test mode), Developers, API
keys: copy the **test** secret key (`sk_test_...`), or create a restricted key with
write access to Customers, Checkout Sessions, Billing Portal, Subscriptions, Billing
Meters and Meter Events, Products, Prices and Coupons.

From a laptop with the engine installed (`uv sync` in `engine/`), once per Stripe mode:

```sh
export SCRUPLE_STRIPE_SECRET_KEY=sk_test_...
uv run scrumple billing catalog sync --dry-run   # what would change
uv run scrumple billing catalog sync             # meters, products, prices, coupon
```

Stripe, Developers, Webhooks, Add endpoint:

- **Endpoint URL: `https://api.scrumple.org/v1/billing/webhook`**
- Events: `checkout.session.completed`, `customer.subscription.created`,
  `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`,
  `invoice.payment_failed`.
- Copy its signing secret (`whsec_...`) for the next step.

Not this endpoint: `/ingest/stripe/webhook` is the dispute-ingest webhook with its own
secret (`SCRUPLE_STRIPE_WEBHOOK_SECRETS`, plural); leave it unset unless you use it.

Then Stripe, Settings, Billing, Customer portal: allow switching between Startup and
Growth, updating payment methods, invoices and cancelling (docs/BILLING.md).

### 3. Create the service and database (5 min)

Render: New, Blueprint, connect the repository, Blueprint path
`engine/deploy/render/render.yaml`, Apply. Render asks for the values marked
`sync: false`: `SCRUPLE_STRIPE_SECRET_KEY` (the `sk_test_` or `rk_test_` key) and
`SCRUPLE_STRIPE_WEBHOOK_SECRET` (the `whsec_`). `SCRUPLE_CONSOLE_SECRET` and
`SCRUPLE_METRICS_TOKEN` are generated.

Render creates `scrumple-db` (Postgres 16, private network only) and `scrumple-api`.
On start the container migrates the database to head, then serves on port 8000. The
deploy turns green once `/readyz` passes; because the Blueprint sets
`SCRUPLE_READY_REQUIRE_STRIPE=true`, a missing or refused Stripe secret keeps it red,
and the deploy log's `/readyz` answer names the problem. Check on the
`*.onrender.com` URL Render shows: `/readyz` has `"stripe": {"ok": true, "detail":
"configured"}`.

### 4. DNS for api.scrumple.org (5 min, then propagation)

In Render, `scrumple-api`, Settings, Custom Domains: `api.scrumple.org` is listed (from
the Blueprint). At the DNS provider for scrumple.org add:

| Type | Name | Value | TTL |
| --- | --- | --- | --- |
| CNAME | `api` | `scrumple-api.onrender.com` (use the exact target Render shows) | 300 |

Do not touch the records for `www` (GitHub Pages). If the zone has CAA records, add the
certificate authorities Render's custom-domain page names. Click Verify in Render; the
certificate is issued automatically. Check: `curl https://api.scrumple.org/healthz`
answers `{"status":"ok"}`, and Stripe's "Send test webhook" on the endpoint from step 2
gets a 200.

### 5. The first admin key (3 min)

Admin keys are gate API keys stored (scrypt-hashed) in the database. Create the first
one on the server itself: Render, `scrumple-api`, Shell, then

```sh
scruple keys create --subject founder --role risk_admin --scope admin \
  --description "founder admin key"
```

It prints the key once (`scr_<16 hex>_<secret>`). Put it in your password manager, and
locally `export SCRUMPLE_ADMIN_KEY=scr_...`. From then on manage account keys from the
laptop:

```sh
scrumple keys create --api --account acme --plan startup  # prints the account key once
scrumple keys list --api
scrumple keys revoke --api scr_startup_0123456789abcdef
```

### 6. The smoke-test key and GitHub secrets (3 min)

Make a second admin key just for CI, so it can be revoked on its own:

```sh
scruple keys create --subject ci-smoke --role risk_admin --scope admin \
  --description "api-deploy smoke test"     # in the Render shell
```

GitHub, Settings, Environments, New environment `production` (add yourself as a
required reviewer if every deploy should wait for a click), then its secrets:

| Secret | Value |
| --- | --- |
| `RENDER_DEPLOY_HOOK_URL` | Render, `scrumple-api`, Settings, Deploy Hook (a secret URL) |
| `SCRUMPLE_SMOKE_ADMIN_KEY` | the `ci-smoke` key |

### 7. Deploy and verify (5 min)

Actions, `api-deploy`, Run workflow, `main`, Deploy ticked. The workflow tests,
builds, pushes, calls the deploy hook with the new image digest, waits until
`/version` reports this commit, then runs the smoke test:

```sh
python3 engine/scripts/smoke_api.py https://api.scrumple.org \
  --cors-origin https://www.scrumple.org     # with SCRUMPLE_ADMIN_KEY set
```

It checks `/healthz` and `/readyz`, CORS, creates a throwaway account with no subscription
(`smoke-...`) and key, verifies the key, posts one `ci_cases` usage event (and the same
batch again, which must count as a duplicate), reads usage back, revokes the key and
checks the key is then refused. Each run leaves one such account with a revoked key and
one usage event; it has no Stripe customer, so nothing reaches Stripe.
Without `RENDER_DEPLOY_HOOK_URL` the deploy job stops with an error naming the secret
(the image is still pushed).

Going live with Stripe later: repeat step 2 in live mode, set
`SCRUPLE_STRIPE_SECRET_KEY=sk_live_...`, the live `whsec_...`, and
`SCRUPLE_STRIPE_ALLOW_LIVE=true`.

## Environment variables

Secrets come only from the environment: the settings loader refuses them in a file.
On Render they are set in the dashboard (or generated by the Blueprint); with compose,
in `.env.prod` (untracked). Names are `SCRUPLE_` plus the setting in capitals
(`scruple/settings.py`).

### Set for the hosted API

| Variable | Secret | Render value | What it does |
| --- | --- | --- | --- |
| `SCRUPLE_DATABASE_URL` | yes (carries the password) | from `scrumple-db` | `postgresql://user:pass@host/db`; SQLite path otherwise |
| `SCRUPLE_DATABASE_PASSWORD` | yes | not needed on Render | merged into a database URL that has no password (compose uses it) |
| `SCRUPLE_STRIPE_SECRET_KEY` | yes | dashboard | `sk_test_...` / `sk_live_...` (or a restricted `rk_`); billing routes answer 503 without it |
| `SCRUPLE_STRIPE_WEBHOOK_SECRET` | yes | dashboard | the `/v1/billing/webhook` endpoint's `whsec_...`; comma separated while rotating |
| `SCRUPLE_STRIPE_ALLOW_LIVE` | no | `false` | accept a live key and live-mode webhook events |
| `SCRUPLE_READY_REQUIRE_STRIPE` | no | `true` | `/readyz` fails until both Stripe secrets are set and accepted |
| `SCRUPLE_CONSOLE_SECRET` | yes | generated | 32+ characters; signs console CSRF tokens. Unset: random per process (console forms then only work with one worker) |
| `SCRUPLE_METRICS_TOKEN` | yes | generated | bearer token for `GET /metrics`; without it `/metrics` is closed |
| `SCRUPLE_CORS_ORIGINS` | no | `https://www.scrumple.org,https://api.scrumple.org` | browser origins allowed to call the API; exact origins, never `*`; empty = no CORS |
| `SCRUPLE_FORWARDED_TRUSTED_HOPS` | no | `1` | proxies in front that append to `X-Forwarded-For`; the client address is that many entries from the right |
| `SCRUPLE_CLIENT_IP_HEADER` | no | unset | instead of the above: one header the proxy sets to the client address (`Fly-Client-IP`, `True-Client-IP`, `CF-Connecting-IP`) |
| `SCRUPLE_TLS_TERMINATED` | no | `true` | send `Strict-Transport-Security` (TLS ends at Render's proxy) |
| `SCRUPLE_RATE_LIMIT_BACKEND` | no | `database` | `database`: rate-limit buckets shared by every worker and instance through Postgres; `memory`: per process |
| `SCRUPLE_RATE_LIMIT_ACCOUNT_PER_MINUTE` | no | `60` | per client address, on `/v1/keys/verify` and on `/v1/usage` (each its own bucket) |
| `SCRUPLE_RATE_LIMIT_ACCOUNT_BURST` | no | `20` | burst for the above |
| `SCRUPLE_MAX_BODY_BYTES` | no | `1048576` | larger request bodies get 413 (default 2 MiB) |
| `SCRUPLE_WEB_WORKERS` | no | `2` | gunicorn (uvicorn) worker processes |
| `SCRUPLE_WEB_GRACEFUL_TIMEOUT` | no | `45` | seconds a worker gets on SIGTERM to finish requests and flush (keep under Render's `maxShutdownDelaySeconds`, 60) |
| `SCRUPLE_LOG_FORMAT` / `SCRUPLE_LOG_LEVEL` | no | `json` / `INFO` | one JSON object per line |
| `SCRUPLE_API_PORT` / `PORT` | no | `8000` | the port gunicorn binds / the port Render routes to |

### Defaults that are right as they are

| Variable | Default | What it does |
| --- | --- | --- |
| `SCRUPLE_API_HOST` | `0.0.0.0` in the image | bind address |
| `SCRUPLE_WEB_TIMEOUT` | `60` | seconds before a silent worker is restarted |
| `SCRUPLE_WEB_KEEPALIVE` | `5` | keep-alive seconds |
| `SCRUPLE_WEB_MAX_REQUESTS` | `0` | recycle a worker after N requests (0 = never) |
| `SCRUPLE_RATE_LIMIT_PER_MINUTE` / `_BURST` | `600` / `100` | per authenticated API key |
| `SCRUPLE_RATE_LIMIT_ANONYMOUS_PER_MINUTE` / `_BURST` | `120` / `30` | per client address without gate credentials (includes the account-key routes) |
| `SCRUPLE_RATE_LIMIT_AUTH_FAILURES_PER_MINUTE` / `_BURST` | `30` / `10` | refused credentials per address (gate keys and account keys); then 429 before any key is checked |
| `SCRUPLE_AUTH_SCRYPT_N` | `16384` | scrypt cost for new keys |
| `SCRUPLE_AUTH_KEY_CACHE_SECONDS` | `300` | how long a checked key skips scrypt |
| `SCRUPLE_AUTH_DEV_ACTOR_HEADER` | `false` | DEVELOPMENT ONLY: trusts `X-Actor`; never in production |
| `SCRUPLE_READY_AUDIT_TTL_SECONDS` | `30` | how long a passing audit-chain check is reused by the readiness probes |
| `SCRUPLE_HSTS_MAX_AGE_SECONDS` | `31536000` | HSTS max-age |
| `SCRUPLE_METRICS_PUBLIC` | `false` | serve `/metrics` without a token (private networks only) |
| `SCRUPLE_OTEL_ENABLED` / `SCRUPLE_OTEL_SERVICE_NAME` | `false` / `scruple-engine` | OpenTelemetry tracing |
| `SCRUPLE_TENANT` | `default` | the tenant the command line acts in |
| `SCRUPLE_HELDOUT_SALT` | unset (secret) | seals the held-out seed namespace for CI held-out cases |
| `SCRUPLE_CONFIG` | unset | a TOML file with non-secret settings |
| `SCRUPLE_MIGRATE_ON_START` | `true` | the entrypoint migrates Postgres before starting |
| `SCRUPLE_BUILD_COMMIT` / `SCRUPLE_BUILD_DATE` | from the build | shown by `/version` |
| `PROMETHEUS_MULTIPROC_DIR` | `/tmp/metrics` in the image | per-worker metric samples |

### Optional features (unset on the hosted API)

| Variable(s) | Feature |
| --- | --- |
| `SCRUPLE_OIDC_ISSUER`, `SCRUPLE_OIDC_AUDIENCE`, `SCRUPLE_OIDC_JWKS_URL`, `SCRUPLE_OIDC_ALGORITHMS`, `SCRUPLE_OIDC_LEEWAY_SECONDS`, `SCRUPLE_OIDC_TENANT_CLAIM`, `SCRUPLE_OIDC_DEFAULT_TENANT`, `SCRUPLE_OIDC_ROLES_CLAIM`, `SCRUPLE_OIDC_SUBJECT_CLAIM` | OIDC bearer tokens as gate credentials |
| `SCRUPLE_SAML_SP_ENTITY_ID`, `SCRUPLE_SAML_ACS_URL`, `SCRUPLE_SAML_IDP_ENTITY_ID`, `SCRUPLE_SAML_IDP_SSO_URL`, `SCRUPLE_SAML_IDP_CERT_FILE`, `SCRUPLE_SAML_SUBJECT_ATTRIBUTE`, `SCRUPLE_SAML_TENANT_ATTRIBUTE`, `SCRUPLE_SAML_DEFAULT_TENANT`, `SCRUPLE_SAML_ROLES_ATTRIBUTE`, `SCRUPLE_SAML_ROLE_MAP`, `SCRUPLE_SAML_SESSION_SECONDS` | SAML sign-on for the console |
| `SCRUPLE_APPROVAL_LINK_KEYS` (secret) | signed approval links (`kid:base64url,...`, 32+ byte keys); checked by `/readyz` |
| `SCRUPLE_FIELD_KEYS` (secret) | field encryption, and sealing integration webhook secrets (`kid:base64url`, 32-byte keys); checked by `/readyz` |
| `SCRUPLE_TOKEN_KEYS` (secret) | card-number tokenisation for ingest; checked by `/readyz` |
| `SCRUPLE_ADYEN_HMAC_KEYS`, `SCRUPLE_STRIPE_WEBHOOK_SECRETS` (secrets) | dispute ingest webhooks (Adyen, Stripe) |
| `SCRUPLE_INTEGRATIONS_ALLOW_HOSTS`, `SCRUPLE_INTEGRATIONS_DEV` | outbound integration webhooks |
| `SCRUPLE_BANK_DIR` | the sponsor-bank program view |
| `SCRUPLE_DEMO`, `SCRUPLE_DEMO_DIR`, `SCRUPLE_DEMO_RESET_UTC_HOUR`, `SCRUPLE_DEMO_CLIENT_IP_HEADER` | the read-only hosted demo (`scruple serve --demo`, docs/DEPLOY.md); never on this service |

Client-side variables (`SCRUMPLE_API_URL`, `SCRUMPLE_API_KEY`, `SCRUMPLE_ADMIN_KEY`,
`SCRUMPLE_OFFLINE_KEYS`, `SCRUMPLE_KEY_CACHE`) are for the CLI, CI and the Guard kit,
not for the server. `SCRUMPLE_API_URL` defaults to `https://api.scrumple.org`.

## How it behaves

**Migrations.** The image's entrypoint runs `python -m scruple.storage.migrate`
(`alembic upgrade head`) before gunicorn, holding a PostgreSQL advisory lock
(`scruple.storage.migrate.upgrade_locked`). Two instances starting together: one
migrates, the other waits (up to 5 minutes), then finds the schema at head. The lock
goes with the connection, so a killed container never leaves it held. Migrations are
forward-only in production; write them so the previous release still works on the new
schema (expand, then contract in a later release).

**Health.** `GET /healthz`: the process is up (no I/O). `GET /readyz`: 200 only when
the database answers, the schema is at the code's migration head, every tenant's
audit chain verifies (cached 30 s), Stripe is configured (when
`SCRUPLE_READY_REQUIRE_STRIPE`; a key Stripe would refuse always fails), and every
signing key ring that is set parses. Each check is named in the answer, with short
fixed details; no hostnames, SQL or key material. `/health` and `/ready` are the older
names and still answer. Probes are never rate limited. Render's health check uses
`/readyz`; the image's Docker `HEALTHCHECK` uses `/healthz`.

**Shutdown.** Render sends SIGTERM; tini passes it to gunicorn, which stops accepting,
lets in-flight requests finish (`SCRUPLE_WEB_GRACEFUL_TIMEOUT`), then each worker runs
the app's shutdown, which sends usage still buffered for Stripe
(`StripeUsageSink.close`; buckets are per customer, meter and hour, de-duplicated by
Stripe on resend). Usage is also recorded in Postgres before it is buffered, so a hard
kill loses at most the not-yet-sent Stripe buckets, never the usage record.

**Limits.** Bodies over `SCRUPLE_MAX_BODY_BYTES` get 413. `/v1/keys/verify` and
`/v1/usage` are authenticated by the account key, not a gate key, so they count
against the per-address anonymous bucket and, in addition, their own per-address
bucket (`SCRUPLE_RATE_LIMIT_ACCOUNT_*`). A refused account key counts as a failed
authentication for that address, so keys cannot be guessed faster than 10 in a burst
and 30 a minute. The client address is taken only from what Render's proxy adds
(`SCRUPLE_FORWARDED_TRUSTED_HOPS=1`): entries a client writes into `X-Forwarded-For`
itself are to the left and ignored. Each request's log line carries `client`, so you
can confirm the address is the visitor's, not Render's proxy. If it shows a proxy
address, set `SCRUPLE_FORWARDED_TRUSTED_HOPS=2`.

**CORS.** Only the origins in `SCRUPLE_CORS_ORIGINS` get CORS headers, credentials are
never allowed cross-origin, and preflights from other origins get 400. The console is
served by the API itself (`https://api.scrumple.org/console/`), so it needs no CORS;
the origin is listed for tools that call the API from that page. Non-browser callers
(CI, the Guard kit, Stripe) are unaffected by CORS.

**Logs.** One JSON line per request (method, path, status, duration, client, request
id) and no request headers or bodies. Every line is scrubbed before it is written:
Stripe secret and restricted keys, webhook secrets, the secret half of account and
gate keys (the key id stays), bearer tokens and passwords in URLs become
`[REDACTED]` (`scruple.logging.redact`). Render keeps logs for a limited time; add a
log stream in Render if you need them longer.

## Rolling back

1. **Render dashboard** (fastest): `scrumple-api`, Events, pick the last good deploy,
   Rollback. Traffic moves once it passes `/readyz`.
2. **From GitHub**: run `api-deploy` on the last good commit (Run workflow, choose the
   branch or tag). It rebuilds that commit and deploys it.
3. **A specific image** without rebuilding:
   `curl -X POST "$RENDER_DEPLOY_HOOK_URL&imgURL=$(python3 -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1],safe=""))' ghcr.io/thedhruvhegde/scruple-engine:api-<good commit>)"`

The database is not rolled back by any of these. If the bad release ran a migration,
the old code runs on the newer schema; that works when migrations are additive (the
rule above). Downgrading the schema (`alembic downgrade`) can drop data: only with a
fresh backup and a reason.

If a deploy never becomes ready, Render keeps the old version serving; read the deploy
log (`/readyz` names the failing check, e.g. `stripe: secret key refused`).

## Backups

- **Render's own**: paid Postgres instances are backed up automatically with
  point-in-time recovery; the retention window depends on the workspace plan (see the
  database's Recovery page). Restoring creates a new database; point
  `SCRUPLE_DATABASE_URL` at it.
- **Your own copy, weekly** (Render's backups live in the same account as the
  database): Render, `scrumple-db`, Connections, External Database URL (and allow your
  IP in Access Control for the duration), then from a laptop:

  ```sh
  export PGPASSWORD=...        # from the external URL; never put it in the URL argument
  engine/deploy/scripts/backup.sh "postgresql://scruple@<external host>:5432/scruple" \
    "$HOME/backups/scrumple-$(date -u +%Y%m%dT%H%M%SZ)"
  ```

  It writes a compressed dump, its checksum, and the audit chain head (store that file
  apart from the dump; `restore.sh` checks the restored chain against it). Keep the
  dumps encrypted (they hold account and usage records) and remove your IP from the
  allow list afterwards. Test a restore into a scratch database once a quarter
  (docs/DEPLOY.md, "Backups and restore").

## Running it elsewhere

**Any Docker host** (`engine/docker-compose.prod.yml`): the same image with Postgres 16
and a read-only root filesystem. Rehearse production locally:

```sh
cd engine
cp .env.prod.example .env.prod          # set POSTGRES_PASSWORD at least
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
docker compose -f docker-compose.prod.yml --env-file .env.prod exec api \
  scruple keys create --subject founder --role risk_admin --scope admin
python3 scripts/smoke_api.py http://127.0.0.1:8000 --admin-key scr_...
```

On a VPS with the DNS record pointing at it, add `--profile tls` (Caddy obtains the
certificate) and set `API_DOMAIN`, `ACME_EMAIL`, `SCRUPLE_FORWARDED_TRUSTED_HOPS=1` and
`SCRUPLE_TLS_TERMINATED=true`. Back up the `pgdata` volume with `backup.sh` as above.

**Fly.io**: `fly launch --no-deploy` with the image, a Postgres URL in
`SCRUPLE_DATABASE_URL` (`fly secrets set`), `SCRUPLE_CLIENT_IP_HEADER=Fly-Client-IP`,
`SCRUPLE_TLS_TERMINATED=true`, the other variables from the first table, and an HTTP
check on `/readyz`. `deploy/demo/fly.toml` is a starting point (it is the demo's; drop
its `[processes]` and `SCRUPLE_DEMO*`).
