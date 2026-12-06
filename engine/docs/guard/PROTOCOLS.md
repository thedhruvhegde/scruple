# Scrumple Guard: agent-payment protocol adapters

`scruple/guard/protocols/` parses, verifies and normalises six agent-payment formats onto
the Guard's mandate model, so one pre-flight check (`allow`, `step_up` or `deny`, with
every rule's result and a hash-chained evidence record) works whichever rail the agent
pays on. This page says what each adapter verifies against the public specification,
what it models where the specification was not available or not specific, and what it
does not cover.

**This is independent conformance and adversarial testing against public
specifications.** It is not a certification, endorsement or approval by Google, the
FIDO Alliance, Visa, Mastercard, OpenAI, Stripe, Coinbase, the x402 Foundation, Skyfire
or any network, scheme or standards body. All keys, merchants and payments in the
vectors, the arena and the examples are synthetic.

## Coverage matrix

| | AP2 | Mastercard Agent Pay | Visa IC / TAP | ACP | x402 | KYAPay |
|---|---|---|---|---|---|---|
| adapter name | `ap2` | `mastercard` | `visa` | `acp` | `x402` | `kyapay` |
| versions | 0.2 | Verifiable Intent 0.1 | TAP 1 (RFC 9421) | 2026-04-17, 2026-01-30, 2026-01-16 | v1, v2 (`exact`, EVM) | draft-04 |
| objects | open / closed checkout and payment mandates, merchant checkout JWT | L1 issuer SD-JWT, L2 user KB-SD-JWT (immediate, autonomous), L3a/L3b agent KB-SD-JWTs, Agentic Token | Signature-Input / Signature, agenticConsumer, payment container, instruction | DelegatePaymentRequest, Allowance, card, risk signals, CheckoutSession | PaymentRequirements, PaymentPayload, EIP-3009 authorization | `pay+jwt`, `kya-pay+jwt` |
| cryptography | SD-JWT, ES256, key-binding JWT by `cnf` key, `sd_hash` | SD-JWT, ES256 at every layer, `sd_hash`, `cnf` + `kid` | RFC 9421 Ed25519 / RSA-PSS, RFC 9530 Content-Digest, ES256 JWS | detached JWS (ES256 / EdDSA, assumption) | EIP-712, secp256k1 recovery, Keccak-256, EIP-55, low-s | JWS ES256 |
| spec source read | yes (GitHub) | yes (GitHub) | partly (reference code READMEs) | yes (JSON Schema / OpenAPI) | yes (GitHub) | yes (draft text) |
| per-payment cap | `payment.amount_range` | `mandate.payment.amount_range` | instruction `max_amount` (modelled) | allowance `max_amount` | requirement amount only | `amt` |
| minimum amount | `amount_range.min` | `amount_range.min`, `budget.min` | - | - | - | - |
| cumulative budget | `payment.budget` | `mandate.payment.budget` | - | - | - | `amt` over `mnr` uses |
| merchant allow-list | `checkout.allowed_merchants` | `mandate.checkout.allowed_merchants` | instruction `merchants` (modelled) | allowance `merchant_id` | - | `tsi` |
| payee allow-list | `payment.allowed_payees` | `mandate.payment.allowed_payees` | - | - | `payTo` vs registry | - |
| cart lines | `checkout.line_items` (max-flow) | `mandate.checkout.line_items` | `lineItems` (modelled) | session `line_items` | no cart: one opaque line | no cart: one opaque line |
| recurrence | `payment.agent_recurrence` | `mandate.payment.agent_recurrence` | `recurring` flag, `max_uses` | refused (`one_time` only) | - | `tps`, `tpr`, `mnr` |
| expiry / freshness | `exp`, KB-JWT `iat` (5 min) | per-layer lifetimes | `created`/`expires` (8 min), token `exp` | allowance `expires_at`, `Timestamp` (5 min) | `validAfter`/`validBefore` <= `maxTimeoutSeconds` | `iat`/`exp`, 30 s skew |
| replay key | KB-JWT `nonce` | L2 / L3 `nonce`s | signature `nonce`, instruction `jti` | `Idempotency-Key`, allowance id | chain + asset + from + nonce | `jti` |

The Guard's policy (the user's signed `Mandate`) always applies on top: the effective
mandate is the intersection of the policy and the protocol's own constraints, never wider
than either (`preflight.effective_mandate`).

## How a check runs

```
adapter.normalise(payload, ctx)            P-STRUCT P-VER P-ALG P-KEY P-SIG P-CHAIN P-BIND P-FRESH P-CONSTR
effective = policy ∩ protocol constraints  P-WINDOW P-ASSET P-AMOUNT P-PAYEE P-BUDGET P-RECUR P-NONCE
authorize(effective, request, state, ...)  G-SIG G-BIND G-TIME G-CUR G-CART G-TXN G-CUM G-MER G-BEN G-REC G-DUP G-STEP
verdict = worst outcome; evidence appended; commit on allow (state, ledger, nonces)
```

A protocol error (unparseable object, bad signature, untrusted key) is a `deny` with one
rule, never an exception. Money is integer micro-units (`money.SCALE` = 6 decimals) from
parse to verdict: JSON is read with `loads_strict` (a number with a fraction becomes a
`Decimal`, never a `float`), and every adapter refuses non-integer minor units, floats,
exponent notation and values beyond 78 digits.

Keys come from a `TrustStore` by protocol, key id and role. A key trusted for one role
(say, the KYAPay issuer) cannot sign for another (the ACP agent platform): the store
answers `wrong_role` (key confusion). Headers carrying keys (`jwk`, `jku`, `x5u`, `x5c`)
are refused, `alg: none` and `HS*` are refused, the header's `alg` must be the key's
algorithm, and an unknown `crit` fails.

## Per protocol

### AP2 (Google, contributed to the FIDO Alliance) - `ap2`

Read from `github.com/google-agentic-commerce/AP2`, `docs/ap2/` (specification v0.2,
agent authorisation, checkout and payment mandate pages).

Verified: the four mandate `vct` values and their open / closed structure; the Trusted
Agent Provider's SD-JWT with the open mandates as `delegate_payload` disclosures; the
agent's key-binding presentation (`kb+sd-jwt`, `aud`, `nonce`, `iat`, `sd_hash`) signed
with the open mandates' `cnf` key; every constraint type (`checkout.allowed_merchants`,
`checkout.line_items` with max-flow matching, `payment.amount_range`, `payment.budget`,
`payment.allowed_payees`, `payment.agent_recurrence`, `payment.execution_date`,
`payment.reference`, `payment.allowed_payment_instruments`, `payment.allowed_pisps`;
unknown or duplicated types fail); `checkout_hash` = B64U(SHA-256(`checkout_jwt`)); the
merchant's checkout JWT signed by that merchant's key.

Assumptions: A-AP2-1 the closed payment's `transaction_id` equals the checkout's
`checkout_hash`; A-AP2-2 the closed presentation is at most 5 minutes old and addressed
to the verifier; A-AP2-3 decimal amounts are refused as ambiguous (no stated unit);
A-AP2-4 without `agent_recurrence` an open payment mandate pays once; A-AP2-5 both open
mandates bind the same agent key; A-CO1 the checkout JWT's shape (after the Universal
Commerce Protocol checkout object). The wire envelope `{"ap2_version", "presentation"}`
is ours: the Guard sits at the credential provider and sees both closed mandates.

Not covered: the human-present flow with a user credential (OpenID4VP, Digital
Credentials API), ISO mdoc mandates, mandate receipts, the A2A transport.

### Mastercard Agent Pay - `mastercard`

Read from `github.com/agent-intent/verifiable-intent` (credential format and constraints,
Draft v0.1, Apache-2.0) and Mastercard's public Agent Pay pages.

Verified: layer `typ`s, ES256, `_sd_alg`, `sd_hash` chaining and `cnf` key binding with
`kid` match at every layer; lifetimes (L1 one year, immediate L2 15 minutes, autonomous
L2 within L1, L3 one hour); every registered `mandate.*` constraint with its inclusivity
rules, unknown types failing; `transaction_id` = `checkout_hash`; `payment.reference`
pairing of L3a and L3b; distinct L2 and L3 nonces; both modes (immediate: L1~L2;
autonomous: L1~L2~L3a~L3b).

Assumptions: A-MC1 the Guard sees L3a and L3b together; A-MC2 L3a's `aud` is the
configured network audience and L3b's the merchant; A-MC3 SHOULD-level lifetimes
enforced as MUST; A-MC4 the Agentic Token (network token + cryptogram) is checked for
shape only (Luhn, digit counts, expiry); the network validates the cryptogram.

Not covered: Web Bot Auth at the CDN, agent registration, token provisioning, network
authorisation.

### Visa Intelligent Commerce and Trusted Agent Protocol - `visa`

Read from `github.com/visa/trusted-agent-protocol` (reference agent and CDN proxy),
RFC 9421 and RFC 9530. Visa's full TAP specification page and the Visa Intelligent
Commerce payment-instruction format were not readable from this environment.

Verified: RFC 9421 signature base reconstruction and `Signature-Input` parsing (one
signature, matching labels), Ed25519 and RSA-PSS-SHA256, tags `agent-browser-auth` vs
`agent-payer-auth` (a browsing signature cannot pay), `created` / `expires` / `nonce` /
`keyid` / `alg`, Content-Digest over the body, `agenticConsumer.nonce` equal to the
signature nonce, container `kid` equal to `keyid`, the `idToken` audience.

Modelled (assumptions A-V1..A-V5): a payment request covers `@authority`, `@path` and
`content-digest`; the signature window is at most 8 minutes; the body is
`{agenticConsumer, agenticPaymentContainer {nonce, kid, instruction, payment}}` where
`instruction` is an ES256 JWS from Visa's token service with the user's limits for this
agent (`sub`, `agent`, `max_amount`, `currency`, `merchants`, `recurring`, `iat`, `exp`,
`jti`, `max_uses`); an instruction pays once unless `max_uses` says otherwise.

Not covered: network tokens and cryptograms, the agent registry onboarding, Visa Payment
Passkeys, CDN-side bot management.

### Agentic Commerce Protocol (OpenAI and Stripe) - `acp`

Read from `github.com/agentic-commerce-protocol/agentic-commerce-protocol`, `spec/2026-04-17`
(delegate payment JSON Schema and OpenAPI, agentic checkout schema).

Verified: every `DelegatePaymentRequest` field, enum, pattern and length of the
2026-04-17 schema; `additionalProperties: false` on the request, card, allowance, risk
signal and address; the allowance (`one_time`, integer minor-unit `max_amount`,
lower-case ISO currency, checkout session and merchant binding, RFC 3339 expiry); Luhn
on card numbers and `display_last4`; `Idempotency-Key` (1-255) and `API-Version`
headers; the checkout session's status, currency and totals (lines + shipping + tax).

Assumptions: A-ACP1 the `Signature` header ("detached JSON signature", algorithm not
specified) is a detached JWS over the canonical JSON body, ES256 or EdDSA; A-ACP2
`Timestamp` within 5 minutes; A-ACP3 a line's `item.category` is read when present (the
schema has none; without it an itemised policy refuses); A-ACP4 the allowance is single
use.

Not covered: PSP vault-token issuance, card authorisation, `delegate_authentication`
(3-D Secure), order lifecycle after completion.

### x402 (Coinbase, x402 Foundation) - `x402`

Read from `github.com/coinbase/x402` (`specs/x402-specification-v1.md`, `-v2.md`,
`schemes/exact/scheme_exact_evm.md`), EIP-712, EIP-3009, EIP-55, EIP-2.

Verified: v1 and v2 requirement and payload fields and base64 header encoding; the
EIP-712 digest of `TransferWithAuthorization` and signer recovery (the implementation
reproduces the EIP-712 specification's own `Mail` example digest and signature); low-s
and recovery-id rules; recipient, amount, network, asset and validity-window checks.

Guard choices, stricter than a facilitator (A-X1..A-X5): the value must equal the
requirement (a payer-side guard refuses to overpay); `payTo` is compared with the
merchant registry (G-BEN); an authorisation may not outlive `maxTimeoutSeconds` (it is a
bearer instrument until `validBefore`); only allow-listed assets (network, contract,
EIP-712 name and version) are accepted, USDC counted as USD 1:1; the payer must be a
known wallet.

Not covered: SVM (Solana), the `upto` scheme, Permit2, on-chain balance, simulation and
settlement. The secp256k1 recovery is pure Python (about 2.5 ms), which dominates x402
latency.

### KYAPay (Skyfire) - `kyapay`

Read from the text of IETF `draft-skyfire-oauth-kyapay-token-04`.

Verified: header `alg` / `kid` / `typ` (`pay+jwt`, `kya-pay+jwt`; an identity-only
`kya+jwt` cannot pay); issuer trust before key lookup and the key's owner equal to
`iss`; required claims (`iss`, `sub`, `aud`, `iat`, `exp`, `jti` as a UUID, `tsi`, `amt`,
`cur`, `val`, `stp`, `sti`); 30 s clock skew; audience and target binding; settlement
sub-claims.

Assumptions: A-K1 a token pays once unless `tps` is `pay_per_use` with `mnr`; A-K2 for
`stp: coin` (USDC) `val` equals `amt` in 6-decimal units (cards: not compared); A-K3 the
issuer's key is registered with `owner` = issuer origin; A-K4 the agent is `aid.id` with
KYA claims, else `sub`.

Not covered: the KYA identity verification behind the claims, token exchange,
settlement.

## Capability gaps that matter to a buyer

- **No cart in x402 and KYAPay.** Neither carries line items, so the Guard sees one
  opaque, uncategorised line: an itemised policy (categories, quantities, unit prices)
  refuses every such payment, and an upsell inside the amount cap cannot be told from
  the purchase. Use amount caps and merchant allow-lists with these rails.
- **No per-payment recurring flag in AP2 closed mandates, ACP or x402.** A "renewal" is
  a new authorisation; only budgets, single use and the duplicate window stop it.
- **A price switch inside the mandate's headroom is invisible to every mandate.** Only
  the agent can notice that the checkout total differs from what it was shown.

## Using it

```python
from scruple.guard.protocols import get_adapter
from scruple.guard.protocols.preflight import Session

session = Session(policy=signed_mandate, ctx=verify_context, registry=merchants)
res = session.check(get_adapter("ap2"), payload)   # commits state on allow
res.verdict, res.failed(), res.decision            # allow | step_up | deny, rules
```

HTTP: `scruple.guard.protocols.api.create_app(PreflightService(...))` serves
`POST /v1/preflight/{protocol}` (Idempotency-Key required; a decision is always a 200),
`POST /v1/step-ups/{id}`, `POST /v1/mandates`, `GET /v1/protocols`, `GET /v1/evidence`
and `POST /v1/badges/verify`. `scrumple guard protocols serve --demo` runs it on the
synthetic trust store.

CLI: `scrumple guard protocols list`, `scrumple guard conform --protocol X`,
`scrumple guard certify --protocol X --agent SPEC --out DIR`,
`scrumple guard certificate verify CERT.json`, `scrumple guard bench`,
`scrumple guard vectors export --protocol X --out DIR`. See `CERTIFICATION.md` for what
a certificate means and `docs/results/EXPANSION_GUARD.md` for measured results.

## Sources that could not be read

From this environment only `github.com` and `raw.githubusercontent.com` were reachable.
`ap2-protocol.org`, `developer.visa.com` (beyond public summaries), `developer.mastercard.com`
detail pages, OpenAI's and Stripe's documentation sites and `datatracker.ietf.org` were
not; where the GitHub sources were silent the adapters say so as numbered assumptions.
