# Scrumple Guard kit: a pre-flight check before each agent payment (10 minutes)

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
| `metered` | `free_tier`, `over_free_tier` or `metered` (section 5) |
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
`{"mandate_id", "protocol": "native" | "ap2" | ..., "payment" | "payload"}`. The
TypeScript client has `client.guardCheck(body, { idempotencyKey })`.

## 5. Free allowance and metering (1 minute)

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
step-up). `P-*` rules are the protocol adapters' (signatures, keys, window, payee, budget,
reuse, nonces). Thresholds and which failures deny or step up are our assumptions,
listed in docs/guard/GUARD.md.
