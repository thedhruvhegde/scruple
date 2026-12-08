# vendored stripe self-serve billing subset

- source: https://github.com/stripe/openapi at commit `6360907ca278d6aecff118df90167e94aaba1437`
  - `openapi/spec3.json` and `openapi/fixtures3.json` via raw.githubusercontent.com
- fetched 2026-12-08; the downloads had the same sha256 as recorded in
  `tests/fixtures/stripe/README.md`: spec3.json
  `7cff4cc46d0654101a36a3302f7544640f5f73e4f3cad6f264f0e23c19fa1776`, fixtures3.json
  `c94c6c106a8743e559609792d2591c9b975e5588b4ea70425ce9377c1c6d0026`
- api version in the spec: `2026-09-30.endive`
- licence: MIT, copyright Stripe, Inc. (see `LICENSE`, copied verbatim)

## files

- `spec3.selfserve.json`: for each operation `scruple.billing` calls (Checkout and
  customer portal sessions, customers and customer search, products, prices, coupons,
  billing meters, invoice items, invoices), the names of its documented request
  parameters and their second-level fields; for each object it reads, the `required`
  list and property names; and the six webhook event types it handles, each checked
  against the `enabled_events` enum of `POST /v1/webhook_endpoints`. Names only: the
  full operations are megabytes.
- `fixtures3.selfserve.json`: the fixture objects for `billing.meter`,
  `billing_portal.session`, `checkout.session`, `coupon`, `customer`, `event`,
  `invoice`, `invoiceitem`, `price`, `product` and `subscription`, verbatim.
- `extract.py`: rebuilds both files from a fresh download.

Tests build responses and webhook events by editing copies of these fixtures (ids,
metadata, lookup keys), so every object scruple parses has Stripe's documented shape.
