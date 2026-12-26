# Self-serve: from the website to an API key, then a paid plan

A team goes from the website to an API key, and then to a paid plan,
without writing to anyone. Code: `scruple/selfserve/` (signup, mail, abuse controls,
console pages), mounted by `scruple.api.app` with one call. Tables:
`scruple/storage/signups.py` (migration 0020 on PostgreSQL).

## The funnel

1. **Website form.** "Create an account" posts `{email, org_name,
   accepted_terms_version}` to `POST /v1/signup` (docs/SIGNUP_FORM.md has the form).
   The answer is always `202` with the same body, whether or not the address is known.
2. **Verification email.** A single-use link to `/console/signup/verify?token=...`
   (valid for a day by default). Nothing is created yet: an unverified signup is one
   row in `signups`, and nothing in the append-only account tables.
3. **Confirm.** The link opens a confirm page; its button (a POST with the console's
   CSRF token) creates, in one transaction: the tenant (`tenant.created`), the account
   with no subscription, and its first API key (the release gate refuses it until step 5), each audited in the new tenant's own
   chain with the address as the actor, plus `selfserve.signup_verified` (terms version
   and email domain). The page shows the key **once** and signs the browser in to the
   console. API clients can verify with `POST /v1/signup/verify {"token": ...}` instead
   (201, the key in `secret`). `GET /v1/signup/verify?token=` redirects to the confirm
   page.
4. **Console.** `/console/account` (plan, limits, this month's usage per meter with
   bars), `/console/account/keys` (create, list, revoke; a new key is shown once),
   `/console/account/billing`, `/console/account/quickstart` (`scrumple ci init`, the
   GitHub Action, the Guard kit, each with the key placeholder).
5. **Choose a plan.** On the billing page, "Upgrade to Startup" / "Upgrade to Growth" opens
   Stripe Checkout through the same code as `POST /v1/billing/checkout`
   (docs/BILLING.md). An account flagged as a design partner
   (`POST /v1/accounts/{id}/billing {"design_partner": true}`) gets the design-partner
   coupon applied automatically; others see Stripe's promotion-code box. "Manage
   billing" opens the Stripe customer portal. The plan changes when Stripe's webhook
   arrives (docs/ACCOUNTS.md, "Billing").
6. **Coming back.** `/console/signin` emails a sign-in link (15 minutes, single use).
   No passwords. `POST /v1/signin {"email": ...}` does the same for scripts.

Why a confirm page and not a one-click GET: mail scanners (and some link previews)
fetch every link in an email, which would use up a single-use token before the person
clicks it. The confirm button's CSRF check also stops another site from signing a
visitor into the other site's account.

Sign in with GitHub or Google is **not** built. The engine has OIDC *bearer-token*
verification for API callers and SAML sign-on for the console, but no OAuth login
flow, so email links are the only self-serve sign-in.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SCRUPLE_SIGNUP` | off | `on` turns signup and email sign-in on; off, the routes answer 503 |
| `SCRUPLE_SIGNUP_BASE_URL` | (required when on) | public base URL for links in emails, e.g. `https://api.scrumple.org`; https, or http on localhost |
| `SCRUPLE_SIGNUP_TERMS_VERSION` | `2026-12-03` | the terms version a signup must send in `accepted_terms_version` |
| `SCRUPLE_CONSOLE_SECRET` | (none) | at least 32 characters; signs console sessions after an email link (and the console's CSRF tokens). Without it signup still shows the key, but no one is signed in |
| `SCRUPLE_SIGNUP_VERIFY_TTL_MINUTES` | 1440 | verification link lifetime |
| `SCRUPLE_SIGNUP_SIGNIN_TTL_MINUTES` | 15 | sign-in link lifetime |
| `SCRUPLE_SIGNUP_IP_PER_HOUR` | 5 | signups per client address per hour (sign-in requests: 4x this) |
| `SCRUPLE_SIGNUP_DOMAIN_PER_HOUR` | 20 | signups per email domain per hour |
| `SCRUPLE_SIGNUP_EMAIL_PER_HOUR` | 3 | emails sent to one address per hour |
| `SCRUPLE_SIGNUP_BLOCKED_DOMAINS` | (none) | extra domains to refuse, comma-separated |
| `SCRUPLE_SIGNUP_ALLOWED_ORIGINS` | (none) | origins whose pages may post `/v1/signup` and `/v1/signin` from the browser (CORS, no credentials), e.g. `https://www.scrumple.org`; no other route gets CORS headers |

Links are built from `SCRUPLE_SIGNUP_BASE_URL`, never from the request's `Host`
header, so a forged host cannot put a link to another site, with a live token, into
a real inbox.

### Mail

| Variable | Meaning |
|---|---|
| `SCRUPLE_MAIL_BACKEND` | `log` (default), `smtp`, `postmark` or `resend` |
| `SCRUPLE_MAIL_FROM` | the From address (required except for `log`) |
| `SCRUPLE_SMTP_HOST`, `SCRUPLE_SMTP_PORT` (587), `SCRUPLE_SMTP_USERNAME`, `SCRUPLE_SMTP_PASSWORD`, `SCRUPLE_SMTP_TLS` (`starttls`, `ssl`, `off` for a localhost relay only) | SMTP |
| `SCRUPLE_POSTMARK_TOKEN`, `SCRUPLE_POSTMARK_STREAM` (`outbound`) | Postmark over HTTPS |
| `SCRUPLE_RESEND_API_KEY` | Resend over HTTPS |

`log` writes each email, link included, to the `scruple.selfserve.mail` log at warning
level: development only, since anyone who reads the log can use the links. Postmark
and Resend are called with httpx (no SDK); SMTP uses the standard library. A failed
send answers 502 and names no credential. `Mailer` is a one-method protocol
(`send(Email)`), so another provider is a small class.

## Abuse controls

- **Rate limits** by client address, by email domain and by address (emails sent), as
  token buckets on the API's own backend: in memory per process, or shared through
  the database with `SCRUPLE_RATE_LIMIT_BACKEND=database`. Past a limit: 429 with
  `Retry-After`. The client address is the direct peer, as for the API's anonymous
  limit; behind a proxy that does not preserve it, every visitor shares the proxy's
  bucket (the per-domain and per-address limits still apply).
- **Disposable domains**: a short built-in list (`scruple.selfserve.abuse`), subdomains
  included, plus `SCRUPLE_SIGNUP_BLOCKED_DOMAINS`. 400 "use a work email address".
- **Tokens**: 32 random bytes; only their SHA-256 is stored (`signup_tokens`), single
  use (marked used in the transaction that acts on it, under a row lock on
  PostgreSQL), expiring, and one kind each (`verify` or `signin`). The database refuses
  deleting rows or changing anything but the one-time `used_at` / `verified_at`.
- **No enumeration**: signup and sign-in answer the same for known and unknown
  addresses. A known address that signs up again gets a sign-in link, not a second
  account; a sign-in request for an unknown address sends nothing.
- **Nothing before verification**: tenants, accounts and keys exist only after the
  email is proved.
- **Offboarded tenants** cannot sign in (`scrumple tenant offboard`).

## Who sees what

A self-serve session is a console principal in the new tenant with the `risk_admin`
role (read, approve, admin), so the owner can manage the account's keys and billing.
Every account page reads only accounts whose tenant is the caller's; another
tenant's account answers 404, like one that does not exist. Pages that change things
(create or revoke a key, upgrade, portal) need `admin`; the overview, billing state
and quickstart need `read`. Any console credential works: an email-link session,
SAML, or a gate API key of that tenant.

## Run it locally

```bash
export SCRUPLE_SIGNUP=on SCRUPLE_SIGNUP_BASE_URL=http://localhost:8000
export SCRUPLE_CONSOLE_SECRET=$(python -c "import secrets;print(secrets.token_urlsafe(32))")
uv run scrumple serve --port 8000          # the log mailer prints the link
curl -s localhost:8000/v1/signup -H 'content-type: application/json' \
  -d '{"email":"you@example.com","org_name":"Example","accepted_terms_version":"2026-12-03"}'
```

Open the link from the log, press the button, copy the key.
