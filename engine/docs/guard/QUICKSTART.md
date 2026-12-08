# Scrumple Guard kit: a pre-flight check before each agent payment (12 minutes)

Your agent is about to pay. Before it does, ask Scrumple Guard one question: does this
payment fall within what the user signed? You get `allow`, `deny` or `step_up` (the user
approves this one themselves), the reasons, and, when only the amount is the problem, the
largest amount the mandate would allow instead.

Everything on this page runs offline. Every mandate, merchant, amount and timing shown is
**synthetic**.

## 1. Install and run the example (2 minutes)

```
cd engine
uv sync
uv run python examples/guard_quickstart.py
```

Output (synthetic; latencies vary by machine):

```
24.00 toner: ALLOW  (0.54 ms, meter: free_tier)

72.00 chair: DENY  (0.42 ms, meter: free_tier)
  - G-TXN [deny] amount 7200, per-payment cap 5000
  - G-STEP [step_up] amount above the step-up threshold 3000
  in-mandate alternative: 30.00 USD

30.00 chair instead: ALLOW  (0.78 ms, meter: free_tier)

18.00 desk lamp: STEP_UP  (0.91 ms, meter: free_tier)
  - G-STEP [step_up] 3000 to office-depot-synthetic in the last 24h plus this payment exceeds the step-up threshold 3000 (split purchase)
  -> ask the user to approve (scruple.guard.rules.approval_prompt)

AP2 object: ALLOW  (2.70 ms, meter: free_tier)

meter 2026-12: 5 checks on the developer plan, 9995 of 10000 free left (local count)
```

## 2. The mandate (2 minutes)

The mandate is what the user signed: which agent may spend, how much per payment and in
total, where, until when, and above what amount the user wants to approve. Amounts are
integer minor units (cents).

```python
from datetime import UTC, datetime, timedelta
from scruple.guard.mandate import Mandate, MerchantRecord, sign_mandate

t0 = datetime(2026, 12, 1, tzinfo=UTC)
mandate = sign_mandate(
    Mandate(
        mandate_id="ops-agent-dec",
        principal_id="acme-finance",
        agent_id="procurement-agent",
        currency="USD",
        issued_at=t0,
        expires_at=t0 + timedelta(days=31),
        per_txn_cap_minor=50_00,  # 50.00 per payment
        cumulative_cap_minor=200_00,  # 200.00 in total
        step_up_above_minor=30_00,  # the user approves above 30.00 (also split payments)
    ),
    user_key,
)
merchants = {
    "office-depot-synthetic": MerchantRecord(
        merchant_id="office-depot-synthetic",
        mcc="5943",
        payee_account="acct-office-depot-synthetic",
    )
}
```

You can also write the mandate as YAML and load it with `scrumple guard validate`
(`scruple.guard.policy`, docs/guard/GUARD.md).

## 3. One call before each payment (3 minutes)

```python
from scruple.guard.kit import Guard

guard = Guard(mandate, "developer", registry=merchants, key=user_key)

decision = guard.check(payment_request)  # a scruple.guard.mandate.PaymentRequest
if decision.verdict == "allow":
    pay()
elif decision.verdict == "step_up":
    ask_the_user(decision)  # scruple.guard.rules.approval_prompt / finalize
else:
    for r in decision.reasons:
        log(r.rule, r.detail)
    if decision.alternative_amount_minor is not None:
        retry_at(decision.alternative_amount_minor)
```

`Decision` fields:

| field | meaning |
|---|---|
| `verdict` | `allow`, `step_up` or `deny`: the worst outcome of every rule |
| `reasons` | the rules that did not allow, worst first (`rule`, `outcome`, `detail`) |
| `alternative_amount_minor` | when only amount rules failed (`G-TXN`, `G-CUM`, `G-STEP`, `P-BUDGET`): the largest amount allowed now without a step-up, all else equal; otherwise `None` |
| `latency_ms` | local wall time of the check, metering included |
| `metered` | `free_tier`, `over_free_tier` or `metered` (section 7) |
| `recorded` | whether the payment was added to the spend state |
| `guard_decision` | the underlying Guard decision (every rule, digests) for evidence |

An allowed payment is recorded, so the cumulative cap, duplicate detection and
split-purchase step-up see it. Pass `record=False` for a dry run. A denied or stepped-up
check costs nothing against the caps.

## 4. Protocol objects (2 minutes)

The same call takes an agent-payment protocol object: AP2, Mastercard Agent Pay, Visa
Intelligent Commerce, ACP, x402 or KYAPay (docs/guard/PROTOCOLS.md). The adapter verifies
the object's signatures and limits, intersects them with the user's mandate and runs the
same rules.

```python
from scruple.guard.kit import Guard, ProtocolPayment

guard = Guard(mandate, registry=merchants, key=user_key, context=verify_context)
decision = guard.check(ProtocolPayment("ap2", ap2_object))
```

`verify_context` (`scruple.guard.protocols.base.VerifyContext`) holds the keys you trust
and the nonces already seen. Protocol amounts are canonical micro-units
(`scruple.guard.protocols.money`: USD 1.00 = 1_000_000), so a mandate used with protocol
objects is written in micro-units too.

Over HTTP, the pre-flight server (`scrumple guard protocols serve --demo`) has
`POST /v1/guard/check` with an `Idempotency-Key` header and a body
`{"mandate_id", "protocol": "native" | "ap2" | ..., "payment" | "refund" | "payload"}`.
The TypeScript client has `client.guardCheck(body, { idempotencyKey })`.

### Step-ups over HTTP

A `step_up` response carries `"step_up": {"id": "su_...", "prompt": {...}}`. The prompt
is rendered by the Guard from the request (merchant, payee, amount, lines, why), never by
the agent. Show it to the user, have their wallet sign an `Approval` over
`prompt.request_digest`, and finalise it:

```
POST /v1/step-ups/su_...
{"approval": {"request_digest": "...", "approved": true, "signature": "..."}}
-> {"step_up": "su_...", "final": "allow", "evidence": {"seq": 7, "hash": "..."}}
```

An approved step-up is recorded in the spend state like an allow; a refused, forged or
mismatched approval is `final: "deny"`; a second answer is a 409. The same flow serves
`/v1/preflight/{protocol}`.

## 5. Refunds (1 minute)

A mandate can bound the refunds the agent issues (`RefundTerms`); without terms the
Guard allows no refund. A refund names the payment it reverses, and that payment must be
one this Guard let through under the same mandate.

```python
from scruple.guard.mandate import RefundRequest, RefundTerms

mandate = sign_mandate(
    Mandate(
        ...,
        refunds=RefundTerms(
            max_per_refund_minor=100_00,  # 100.00 per refund; above it the user approves
            max_refunds_per_period=3,  # at most 3 refunds ...
            period_hours=24,  # ... in any 24 hours; more steps up
            original_method_only=True,  # back to the original payment method only
            captured_only=True,  # only against a captured payment, never above it
        ),
    ),
    user_key,
)
decision = guard.check(
    RefundRequest(
        request_id="rf-1",
        mandate_id=mandate.mandate_id,
        agent_id="procurement-agent",
        payment_id="req-1",
        merchant_id="office-depot-synthetic",
        currency="USD",
        amount_minor=24_00,
        destination="original",
        idempotency_key="rf-1",
        at=now,
    )
)
```

| rule | checks | on failure |
|---|---|---|
| `G-RFND` | the mandate has refund terms | deny |
| `G-RORIG` | against a payment captured under this mandate, same merchant, refunds so far + this one at most the captured amount | deny |
| `G-RDEST` | `destination` is `original` (the original payment method) | deny |
| `G-RCAP` | amount at most the per-refund maximum (alternative: the most allowed) | step_up |
| `G-RRATE` | refunds in the rolling period plus this one at most the maximum | step_up |
| `G-RDUP` | the idempotency key is new | deny |

A refund never restores spending headroom (the cumulative cap counts gross spend).

## 6. Alerts on denials (1 minute)

`on_decision` is called with every decision, after it is made and outside the Guard's
lock. `WebhookNotifier` posts denials and step-ups as signed JSON:

```python
from scruple.guard.kit import Guard, WebhookNotifier

alerts = WebhookNotifier("https://alerts.example/guard", secret=webhook_secret)
guard = Guard(mandate, registry=merchants, key=user_key, on_decision=alerts)
...
alerts.close()  # drain on shutdown
```

Each POST has headers `Scrumple-Event-Id`, `Scrumple-Timestamp` and
`Scrumple-Signature: v1=<HMAC-SHA256(secret, "<timestamp>.<body>")>`; check them with
`scruple.guard.kit.verify_signature(secret, body, signature, timestamp)`. Deliveries run
on a background thread (safe inside an event loop), retry 5xx, 408, 429 and connection
errors with exponential backoff, and a full queue drops events rather than wait. Nothing
the notifier does can block or change a decision. For the HTTP server, set
`PreflightService.on_decision`, or `SCRUMPLE_GUARD_WEBHOOK_URL` and
`SCRUMPLE_GUARD_WEBHOOK_SECRET` with `scruple.guard.kit.notifier_from_env()`.

## 7. Free allowance and metering (1 minute)

The developer plan includes **10,000 checks per calendar month (UTC)**; after that the
list price is **$0.01 per check** (`scruple.guard.kit.plans`). The kit counts checks
locally, in `~/.scrumple/guard-usage.json` by default (`SCRUMPLE_GUARD_USAGE_FILE` or
`usage_store=` to change it).

Past the allowance:

- without `SCRUMPLE_API_KEY`, checks still run, decisions carry
  `metered="over_free_tier"`, and one warning is logged;
- with a key, decisions carry `metered="metered"`.

Billing never blocks or changes a payment decision. With an account key
(`scr_<plan>_<id>_<secret>`) the kit verifies the key with the Scrumple API on a
background thread and reports each check as `guard_checks` usage in batches, also in the
background; neither runs on the check's path, and an unreachable API changes nothing.
`SCRUMPLE_OFFLINE_KEYS=1` turns both off (the key is then only checked for shape).
See docs/ACCOUNTS.md.

## Rules

`G-*` rules are the Guard's (`scruple.guard.rules`: signature, binding, time, currency,
cart, per-payment cap, cumulative cap, merchant, beneficiary, recurrence, duplicates,
step-up; for refunds `G-RFND`, `G-RORIG`, `G-RDEST`, `G-RCAP`, `G-RRATE`, `G-RDUP`). `P-*` rules are the protocol adapters' (signatures, keys, window, payee, budget,
reuse, nonces). Thresholds and which failures deny or step up are our assumptions,
listed in docs/guard/GUARD.md.
