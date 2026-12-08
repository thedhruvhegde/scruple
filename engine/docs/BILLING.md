# Self-serve billing (Stripe)

A team on the free tier can upgrade to Startup or Growth without a sales call, metered
usage (Guard checks; CI cases are recorded) is invoiced through Stripe, and fixed-fee
offers are invoiced by an admin command. Everything talks to the Stripe REST API with
`httpx` (no Stripe SDK). Test mode is the default everywhere: a live key is refused
unless you opt in.

| piece | module | entry point |
|---|---|---|
| price catalogue | `scruple/billing/catalog.py` | `scrumple billing catalog show` |
| catalogue sync | `scruple/billing/sync.py` | `scrumple billing catalog sync [--dry-run]` |
| Checkout and portal | `scruple/billing/checkout.py` | `POST /v1/billing/checkout`, `POST /v1/billing/portal` |
| webhooks | `scruple/billing/webhooks.py` | `POST /v1/billing/webhook` |
| usage reporting | `scruple/billing/usage_sink.py` | `StripeUsageSink.publish(account, events)` |
| fixed-fee offers | `scruple/billing/offers.py` | `scrumple billing offer invoice ...` |
| seams to the accounts module | `scruple/billing/ports.py` | `PlanSink`, `BillingAccounts`, `ProcessedEvents` |
| the accounts side | `scruple/accounts/billing_link.py` | `BillingLink`, `SQLProcessedEvents`, `wire_billing` |

The older `scrumple billing plan|push` (daily gate-usage totals from the usage ledger,
configured by a `billing.toml`) is unchanged; see `scruple/billing/push.py`.

## Setup (test mode)

1. In the Stripe dashboard (test mode), create a restricted or secret test key.
2. Sync the catalogue. Look at the plan first, then apply it:

   ```sh
   export SCRUPLE_STRIPE_SECRET_KEY=sk_test_...
   scrumple billing catalog sync --dry-run    # reads Stripe, prints the plan, changes nothing
   scrumple billing catalog sync              # creates meters, products, prices, the coupon
   scrumple billing catalog sync --dry-run    # now every line says "ok"
   ```

3. Add a webhook endpoint in Stripe pointing at `https://<api host>/v1/billing/webhook`
   with these events: `checkout.session.completed`, `customer.subscription.created`,
   `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`,
   `invoice.payment_failed`. Copy its signing secret.
4. Configure the server and restart it:

   ```sh
   export SCRUPLE_STRIPE_SECRET_KEY=sk_test_...
   export SCRUPLE_STRIPE_WEBHOOK_SECRET=whsec_...   # comma separated while rotating
   ```

5. Configure the customer portal in the Stripe dashboard (Settings, Billing, Customer
   portal): allow switching between the Startup and Growth prices, updating payment
   methods, viewing invoices and cancelling. What the portal allows is set there, not
   in code.

Settings follow the repository's pattern (`scruple/settings.py`): `SCRUPLE_`-prefixed
environment variables. Both secrets are environment-only; putting either in a settings
file is refused. `SCRUPLE_STRIPE_ALLOW_LIVE=1` lets the server use an `sk_live_` key and
accept live-mode webhook events; the CLI commands take `--allow-live` instead.

The webhook secret here is not `SCRUPLE_STRIPE_WEBHOOK_SECRETS` (plural), which belongs
to the dispute-ingest endpoint `/ingest/stripe/webhook`: each Stripe endpoint has its
own signing secret.

Unconfigured is not a startup error. Without the secret key, checkout and portal answer
503; without the webhook secret, the webhook answers 503 (Stripe retries it, so no event
is lost while the secret is being set).

## Catalogue

All in `scruple/billing/catalog.py`. Prices are found by `lookup_key`, never by a
Stripe id, so the same code runs against a test-mode and a live-mode account.

| plan | list price | Stripe price (lookup key) |
|---|---|---|
| Startup | $2,000 a month, annual commitment | `scrumple_startup_monthly` |
| Growth | $6,000 a month, annual commitment | `scrumple_growth_monthly` |

Both prices bill monthly so the subscription and its metered Guard line share one
billing interval. The annual commitment is a contract term recorded in the product
and price metadata (`commitment=annual`); Stripe does not enforce it.

Guard checks (`scrumple_guard_checks_metered`, on meter `scrumple_guard_checks`), on
both plans, graduated per calendar billing month:

| checks in the month | price per check |
|---|---|
| 1 to 10,000 | free |
| 10,001 to 1,000,000 | $0.01 |
| above 1,000,000 | $0.005 |

So 1,000,000 checks cost $9,900 and 2,000,000 cost $14,900. `guard_charge_cents` and
`guard_charge_usd` compute this exactly; the free allowance and the first rate come from
the Guard kit's own plan (`scruple/guard/kit/plans.py`), so the two cannot drift.

CI cases are metered (`scrumple_ci_cases`) so usage shows on the customer in Stripe,
but there is no CI overage price yet: no list price for one exists. Add a `PriceSpec`
to the catalogue when there is one.

Design-partner coupon `scrumple-design-partner-50`: 50% off the Startup or Growth fee
for 6 months (it does not discount metered usage).

Fixed-fee offers (see `OFFERS.md`), invoiced once at the quoted amount:

| offer | key | range |
|---|---|---|
| Agent audit (findings deck) | `audit` | $5,000 to $15,000 |
| Payment-agent red-team pack | `redteam` | $3,000 to $10,000 |
| Environment sample | `environment-sample` | $10,000 to $25,000 |

### What sync does

`scrumple billing catalog sync` compares, then (without `--dry-run`) applies, in order:

- meters by event name: missing ones are created; a meter whose aggregation or payload
  keys differ is a **conflict** (Stripe cannot edit them).
- products by the id the catalogue chooses (`scrumple_startup`, ...): created, or
  updated when the name, description or metadata differ or the product is archived.
- prices by lookup key: created; a different amount, interval, tiers, meter or product
  **replaces** the price (a new price takes the lookup key with `transfer_lookup_key`,
  the old one is archived; existing subscriptions keep the old price until migrated);
  a different nickname or metadata is updated in place.
- the coupon by id: created; a different discount is a **conflict** (coupons cannot be
  edited; give the new one a new id in the catalogue).

A run that has nothing to do writes nothing. Creates carry an `Idempotency-Key` derived
from what they create, so a retried run does not create twice. The exit code is 1 when
there is a conflict.

## Checkout and portal

```http
POST /v1/billing/checkout          (admin)
{"plan": "startup", "account_id": "acme",
 "success_url": "https://app.example.com/billing/done?session={CHECKOUT_SESSION_ID}",
 "cancel_url": "https://app.example.com/billing", "coupon": null}
-> 200 {"url": "https://checkout.stripe.com/...", "session_id": "cs_test_...",
        "customer_id": "cus_...", "livemode": false}
```

The session is in subscription mode with the plan's price (quantity 1) and the metered
Guard price (no quantity). It carries the account in `client_reference_id`, in the
session's metadata and in the subscription's metadata (`account_id`, `plan`), so every
later webhook finds the account. The Stripe customer is the account's existing one
(stored on the account from its first webhook, else a Stripe customer search on
`metadata['scrumple_account_id']`) or a new one, so an account keeps one customer.

- The caller needs the `admin` permission and may act only for an account its own
  tenant manages (an account created with `POST /v1/keys`; docs/ACCOUNTS.md).
- `success_url`, `cancel_url` and `return_url` must be https (http only for localhost).
- `coupon` is applied only for an account with the `design_partner` flag (set by an
  admin: `POST /v1/accounts/{account_id}/billing {"design_partner": true}` or
  `scrumple keys partner --api ACCOUNT`). Without a coupon the Checkout page shows a promotion-code box, so a
  design partner can instead redeem a promotion code made for the coupon in the Stripe
  dashboard.
- Errors: 400 bad URL or unknown coupon, 403 not this caller's account or coupon, 422
  invalid body, 502 Stripe failed (the message names Stripe's error type, never the key),
  503 not configured. 502 "run `scrumple billing catalog sync`" means the prices are
  missing in this Stripe account.

```http
POST /v1/billing/portal            (admin)
{"account_id": "acme", "return_url": "https://app.example.com/billing"}
-> 200 {"url": "https://billing.stripe.com/p/session/...", "customer_id": "cus_..."}
```

404 when the account has no Stripe customer yet (it never checked out). Changing plan
and cancelling happen in the portal.

## Webhooks

`POST /v1/billing/webhook` authenticates by Stripe's signature, not an API key. The
verification is the one the dispute-ingest webhook already uses
(`scruple/ingest/stripe/webhook.py`): HMAC-SHA256 of `"{t}.{raw body}"` with the
endpoint secret, any of several `v1` signatures (secret rotation), constant-time
comparison, and a timestamp no more than 300 seconds old or ahead. A captured delivery
replayed later is refused by the timestamp; replayed inside the window, by event id.

| event | plan | status |
|---|---|---|
| `checkout.session.completed` (subscription mode) | the plan bought | active |
| `customer.subscription.created` / `.updated` | from the base price's lookup key | the subscription's |
| `customer.subscription.deleted` | free | canceled |
| `invoice.paid` | unchanged | active |
| `invoice.payment_failed` | unchanged | past_due |

A subscription that is `canceled`, `unpaid` or `incomplete_expired` puts the account on
the free plan; `past_due` keeps the plan (Stripe's dunning runs first).

Each handled event becomes a `PlanChange` (account, plan, status, customer,
subscription, event id and time) given to the `PlanSink`, which sets the account's
plan (audited) and ignores a change older than the last it applied for that account:
Stripe does not deliver in order. Answers: 200 for every verified event (`handled: false` with a note for types or
objects billing does not act on, so Stripe stops retrying them), `duplicate: true` for
an event id already processed, 400 bad signature, 413 body over 512 KiB, 422 not an
event or a live-mode event on a test-mode server, 503 not configured or the sink failed
(the event is not marked processed, so Stripe's retry is applied).

## Usage reporting

`StripeUsageSink` implements the accounts module's `UsageSink`
(`publish(account, events)`, with the accounts module's `UsageEvent(account_id, meter,
quantity, occurred_at, idempotency_key)`); with a Stripe key configured the app makes it
the account service's sink, so every batch newly ingested through `POST /v1/usage`
reaches it. `publish` only buffers (it runs on the request thread); a background
thread sends every `flush_every_s` (60 s) and as soon as a batch is full. It sums
events per (Stripe customer, meter, UTC hour) and sends each sum as one Stripe billing
meter event (`POST /v1/billing/meter_events`, payload `stripe_customer_id` and `value`)
when `flush()` runs, when `batch_size` events are buffered, or when the oldest is
`max_age_s` old. The meter event `identifier` (also the `Idempotency-Key`) is a hash of
the summed events' keys, so a resend is de-duplicated by Stripe.

It never raises into the caller. Duplicate keys, accounts without a Stripe customer
(free tier), meters with no Stripe meter (`redteam_runs`, `audit_runs`: fixed fee) and
events older than 34 days are dropped and counted in `stats`. Network errors, 429 and
5xx are retried with exponential backoff and jitter; a bucket that still fails is kept
with its identifier and retried at the next flush; a 4xx drops the bucket and logs it.
Buffered usage is in memory, flushed at exit: a crash loses at most the unsent buckets.
Every event is in the accounts module's usage table first, so it can be fed to the
sink again (a replayed bucket has the same identifier).

## Fixed-fee offers

```sh
scrumple billing offer invoice --offer audit --customer cus_... --amount-usd 12000 \
    --reference Q-2026-014 --invoice --finalize
```

Creates one invoice item on the offer's product for the quoted amount (refused outside
the offer's range), with the offer and reference in its metadata. Without `--invoice`
the item waits for the customer's next invoice; `--invoice` puts it on a new draft
invoice (send_invoice, due in 30 days) and `--finalize` finalizes it so Stripe emails
it. `--dry-run` prints the steps and calls nothing. Running the same command twice
within 24 hours creates nothing new (the idempotency keys derive from offer, customer,
amount and reference).

## Wiring to the accounts module

`scruple/billing/ports.py` holds the seams; each has a default that works alone (the
billing tests use them). `scruple/api/app.py` wires the accounts module's implementations
with `scruple.accounts.billing_link.wire_billing(settings, accounts)`:

| seam | default (alone) | wired |
|---|---|---|
| `PlanSink` | `NoopPlanSink` | `BillingLink`: sets the account's plan, audited, ordered by event time |
| `BillingAccounts` | `TenantBillingAccounts` | `BillingLink`: the account's managing tenant, its stored customer id, its `design_partner` flag |
| `ProcessedEvents` | in memory, bounded | `SQLProcessedEvents`: the `billing_webhook_events` table |
| `UsageEvent` / `UsageSink` | the accounts module's own (re-exported) | `StripeUsageSink` as `AccountService.sink` when `SCRUPLE_STRIPE_SECRET_KEY` is set |

docs/ACCOUNTS.md ("Billing") describes the accounts side and its tables (migration 0019).

## Testing

No test calls Stripe. `tests/stripe_selfserve_fake.py` is an in-memory Stripe built from
Stripe's own OpenAPI fixtures (`tests/fixtures/stripe_selfserve`, vendored from
stripe/openapi with their sha256 recorded); every request it receives is checked
against the documented parameter names of its operation.

```sh
uv run pytest tests/test_billing_catalog.py tests/test_billing_api.py \
    tests/test_billing_usage_sink.py tests/test_billing_stripe.py \
    tests/accounts/test_billing_link.py   # end to end: key -> checkout -> webhooks -> meters
```

To try the flow by hand in test mode: sync the catalogue, start the server with the two
variables set, `stripe listen --forward-to localhost:8000/v1/billing/webhook` (the
Stripe CLI prints a `whsec_` secret for the forwarded endpoint), call the checkout
route, and pay with Stripe's test card `4242 4242 4242 4242`.
