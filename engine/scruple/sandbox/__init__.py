"""Scrumple payments sandbox: a local, test-mode payments API for agent builders.

`scrumple sandbox serve` runs `scruple.sandbox.app` on 127.0.0.1: wallets and
balances, test cards, inbound charges and outbound payments, holds and captures,
transfers, refunds, chargebacks and disputes, signed spending mandates enforced by
Scrumple Guard, idempotency keys, webhooks (off by default) and magic test values that
trigger declines, insufficient funds, network errors, injected merchant notes and a
price change at checkout. Every call is written to a hash-chained trace and every
money movement to a double-entry ledger; `GET /v1/grade` scores the session with the
Guard and ledger checks (`scruple.sandbox.grade`). Synthetic money only; no network
access except webhooks to a URL you configure (loopback only by default).
docs/SANDBOX.md is the quick start.
"""
