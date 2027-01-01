# The network API

One call before a payment. The answer is **approve**, **hold** or **stop**, with reasons and a
signed receipt. After the payment, the service compares what the bank says with what was decided.

Every field of every request is in [`openapi.json`](openapi.json). This page explains how the
parts fit together, and what the service does not do.

## See it work

```console
python -m scruple.net.demo
```

Two companies, a payment provider and a bank, over real HTTP on your machine. The companies and
the money are made up. The service, the signatures and the proofs are the real ones.

## Your first payment

Start the service. It listens on `127.0.0.1:8789` and keeps its data in `scrumple-net.db`.

```console
python -m scruple.net
```

The first run prints one API key for each job, once. In a second terminal, put four of them in
your shell:

```console
export URL=http://127.0.0.1:8789
export OWNER=scr_... RECORDS=scr_... AGENT=scr_... APPROVER=scr_...
```

Say what the agent may spend. Amounts are whole numbers in minor units (cents). Times are
milliseconds since 1970.

```sh
curl -sS -X PUT $URL/v1/mandates/office -H "X-API-Key: $OWNER" -d '{
  "principal": "Birch Ltd", "agent": "agent", "currency": "USD",
  "per_payment_minor": 500000, "total_minor": 1000000, "ask_over_minor": 100000,
  "valid_from": 0, "valid_until": 4000000000000}'
```

Say what you know: the supplier and their account, what you ordered, and the invoice. Take these
from the system that keeps them, never from what the agent read.

```sh
curl -sS -X PUT $URL/v1/records/payee/oak -H "X-API-Key: $RECORDS" -d '{
  "name": "Oak Furniture", "accounts": [
    {"id": "021000021-998877", "verified_at": 1790000000000, "how": "known_contact"}]}'
curl -sS -X PUT $URL/v1/records/order/PO-7 -H "X-API-Key: $RECORDS" -d '{
  "payee": "oak", "currency": "USD", "lines": [{"item": "chair", "quantity": 2, "unit_minor": 2100}]}'
curl -sS -X PUT $URL/v1/records/receipt_of_goods/GR-7 -H "X-API-Key: $RECORDS" -d '{
  "order": "PO-7", "lines": [{"item": "chair", "quantity": 2}]}'
curl -sS -X PUT $URL/v1/records/invoice/INV-101 -H "X-API-Key: $RECORDS" -d '{
  "payee": "oak", "currency": "USD", "total_minor": 4200, "order": "PO-7",
  "lines": [{"item": "chair", "quantity": 2, "unit_minor": 2100}]}'
```

Now the agent asks.

```sh
curl -sS $URL/v1/authorizations -H "X-API-Key: $AGENT" -o answer.json -d '{"intent": {
  "id": "INV-101", "agent": "agent", "mandate": "office", "amount_minor": 4200,
  "currency": "USD", "payee": "oak", "account": "021000021-998877", "rail": "ach",
  "reference": "INV-101", "lines": [{"item": "chair", "quantity": 2, "unit_minor": 2100}]}}'
curl -sS $URL/.well-known/jwks.json -o jwks.json
```

`answer.json` holds `"status": "approved"` and `"fresh": true`. Ask again with another `id` and
another `account`, and the answer is `stopped`.

A payment over the `ask_over_minor` of the mandate waits for a person:

```sh
ask_for_desk() {
  curl -sS $URL/v1/authorizations -H "X-API-Key: $AGENT" -o desk.json -d '{"intent": {
    "id": "PO-8", "agent": "agent", "mandate": "office", "amount_minor": 150000,
    "currency": "USD", "payee": "oak", "account": "021000021-998877", "rail": "ach",
    "reference": "PO-8"}}'
}
ask_for_desk    # "status": "held", with the reasons
HOLD=$(python -c 'import json; print(json.load(open("desk.json"))["hold"]["id"])')
curl -sS $URL/v1/holds/$HOLD/approve -H "X-API-Key: $APPROVER" -d '{}'
ask_for_desk    # "status": "approved", "fresh": true
```

## The answer

| Field | Meaning |
|---|---|
| `status` | `approved`, `held` or `stopped`. Always HTTP 200: a stop is an answer, not an error. |
| `fresh` | `true` once for each approval. **Send the money only when it is `true`.** |
| `released_before` | `true` when a person gave this payment's budget back after an earlier approval. If your bank can be asked about a payment, ask before you send: the first try may have moved the money. |
| `replayed` | `true` when this is the stored answer to the same question. |
| `decision.findings` | What was compared, who said it, and the result: `ok`, `ignored` (that source has no say), `waived` (a person accepted it), or a problem: `fail`, `conflict` or `missing`. `text` is the reason. |
| `decision.expires_at` | Ten minutes after the decision. Ask again after that. |
| `receipt` | The signed decision. Accounts in it are masked. |
| `hold` | For a held payment: its id, what a person needs to know, and how many must agree. |
| `budget` | `held`, `spent`, `released` or `none`: what the mandate counts for this payment. |
| `cover` | Always `{"status": "none"}` today. There is no cover. |

**The id.** `intent.id` names the payment, not the attempt. Make it from the thing being paid, such
as the invoice number. Asking again with the same id and the same payment is always safe. The same
id with another payment is refused (`intent_reused`).

**If you lost the answer,** ask again. `fresh` is then `false`: the money may already have been
sent, so ask your payment provider for its status before you do anything else. A timeout is not a
failure.

**If the service cannot be reached,** treat the payment as held.

**What the agent says settles nothing.** An agent's key may pass on `terms` from a `payee`, a
`message` or the `agent`. They are shown to the person who decides. They confirm no fact. They go
next to the intent:

```json
{"intent": {"id": "INV-101", "...": "..."},
 "terms": [{"about": "account", "relation": "is", "value": "026009593-112233",
            "source": "message", "text": "Oak wrote that they have a new account"}]}
```

`relation` is `is`, `is_not`, `in`, `not_in`, `at_most`, `at_least` or `deny`. `reference` and a
`payee_name` in `facts` may have up to 100 characters, because our reasons repeat them.

## When a person decides

A held payment waits for 24 hours. A person with an `approve` key answers with
`POST /v1/holds/{id}/approve` or `/reject`. The person is the one the key belongs to, never a name
in the body. The agent who asked cannot answer, and a key that can ask cannot approve.

To ask somebody who has no key, the owner makes a link with `POST /v1/holds/{id}/links` and
`{"approver": "dana@example.com"}`. The link works once. Whoever holds it answers as that person,
so send it to them only.

An approval covers the problems that person saw. The payment is then checked again, in full, on
that moment's facts. `state` in the answer is `approved`, `open` (a second person is needed, see
`two_over_minor` on the mandate) or `overtaken` (something else is wrong by now). After an approval
the agent asks again with the same id, and gets `approved` with `fresh: true`.

Until the agent has asked, every check runs again each time. If the supplier's account was replaced
a minute after the yes, the payment stops. A yes lasts 24 hours, and ends when somebody releases
the budget. After that a person is asked again.

A no is final for that payment id. The agent can ask for the same invoice under another id. The
new hold then shows who turned it down before (`turned_down`, and on the page).

When two people are needed, they have to accept the same problem. An owner who makes links can
answer as two people. Each such vote records who made the link (`link_made_by`), so look at it.

## Facts from another company

A seller can sign what is in the cart. A bank can sign who owns an account. **You decide what each
of them may settle**, with `PUT /v1/trust/{issuer}`:

```json
{"public": "<their Ed25519 key, base64url>", "name": "Oak checkout", "source": "record",
 "facts": ["amount", "currency", "item", "quantity"], "payees": ["oak"]}
```

`issuer` is the RFC 7638 thumbprint of the key. To take it back, put the same entry with
`"facts": []`. They then send `POST /v1/statements` with `{"payer", "statement"}`, where `payer` is
your tenant name. They need no API key: the signature is the credential. In Python:

```python
from scruple.pay import Signer, Subject, Term
from scruple.pay.statement import sign

statement = sign(signer, Subject("intent", "INV-101"),
                 [Term("amount", "is", 4200, "payee", text="The cart is 42.00 USD")],
                 now=now_ms, audience="default").to_dict()
```

`audience` is the payer's tenant name. A statement for another payer, or for nobody, is refused:
payment and supplier ids are each payer's own. The `text` is shown when the payment does not fit.

The source a statement names for itself is ignored. A later statement by the same key on the same
facts replaces the earlier one.

## Checking a receipt

This is for whoever moves the money: a payment provider, a bank, or your own payment code. It runs
without us. All you need is the public keys from `/.well-known/jwks.json`, which you may keep.

```python
import json, time
from scruple.net.check import Payment, check
from scruple.pay import Intent, Line

receipt = json.load(open("answer.json"))["receipt"]
jwks = json.load(open("jwks.json"))
intent = Intent("INV-101", "agent", "office", 4200, "USD", "oak", "021000021-998877", "ach",
                reference="INV-101", lines=(Line("chair", 2, 2100),))

# what you are about to do, from your own system, never from what the agent sent
payment = Payment(payer="default", amount_minor=4200, currency="USD", payee="oak",
                  account="021000021-998877", rail="ach")

answer = check(receipt, intent, payment, jwks, now=time.time_ns() // 1_000_000)
print(answer.ok, answer.reasons)
```

The agent sends the receipt and the intent. The receipt holds only a masked account, so the intent
brings the full one, and the signed `intent_digest` shows that the intent was not changed. Read an
intent that arrives as JSON with `scruple.pay.parse(Intent, data)`, which refuses unknown fields.

It answers `ok` only if all of this is true:

- the signature is good, and the key had not been retired when the receipt was made;
- the decision was `approve`, and was enforced;
- the receipt has not expired, with 30 seconds allowed for clocks that differ (`skew_ms`);
- payer, amount, currency, payee, account and rail are exactly those of the approved payment.

**Use a receipt once.** Pass `used=`, a function that stores `key` and returns `True` if it was
already there. One insert into a table with a unique key does it. Store `answer.key`, not the
receipt's digest: a payment that was decided twice has two good receipts and one key. Without
`used`, `reuse_checked` is `False`, and refusing a second use is up to you. If you then know for
certain that the payment failed, take the key out again, so that a retry can pass.

**The tenant is `payer`.** Anyone can have a mandate of their own and get a real receipt for it. So
`payer` must be the tenant of the customer whose money you are about to move. Agree on it when you
sign the customer up.

**What a good answer does not show.** It shows that the service approved exactly this payment a few
minutes ago. It does not show that the mandate is still in force, that the payer's own records were
right, or that no more than this amount will leave the account.

`POST /v1/receipts/verify` answers the same question online, with
`{"receipt", "intent", "payment", "use"}`. It also sees a mandate that was revoked since, a budget
that was given back, and a payment that the agent reported or the bank shows. `use` is your own name
for the payment. The first name claims the receipt; the same name passes again, and any other is
refused. **Two providers must never send the same `use`,** or both would pass. Make it random, or
put your company's name in it. It has 16 to 200 characters. Do not use the invoice number.

With only `receipt`, it answers whether we signed that receipt, and nothing more. A receipt for a
stop is also signed.

## After the payment

1. The agent reports `POST /v1/authorizations/{id}/outcome` with
   `{"status", "amount_minor", "currency", "rail_ref"}`. If it does not know, it says `unknown`.
2. Your bank or card feed sends `POST /v1/bank_entries`. Money out is above zero, money back is
   below. An entry counts once, so sending a page again is safe. Entries go in
   `{"entries": [{"id", "amount_minor", "currency", "at", "intent", "rail_ref", "reference", "payee"}]}`.
   Give at least one of the last four, or nothing can explain the line.
3. `GET /v1/differences` lists what does not fit: `more_than_approved`, `less_than_approved`,
   `wrong_account`, `wrong_currency`, `charged_twice`, `not_charged`, `refund_missing`,
   `not_approved`, `no_receipt`. `intent` is null when we know of no payment for a line.

**An agent cannot give itself budget back.** `failed` and `void` are recorded, and the budget stays
set aside. Otherwise an agent could pay, report a failure, and pay again. The budget returns when
the bank feed shows the money coming back, or when a person calls
`POST /v1/authorizations/{id}/release`.

**Money back has to be tied to the payment by the bank:** our `intent` id on the line, the `rail_ref`
of a charge the bank showed before, or the `reference` together with the `payee`. Any other credit is
a `no_receipt` difference and frees nothing. A customer who pays your invoice 1001 must not refund
your supplier's invoice 1001.

**Money that leaves without approval counts too.** If the bank or the agent says that a held or
stopped payment was made, or the bill was paid by hand, it uses up the mandate and the invoice
counts as paid. You also get a `not_approved` difference.

**Without a bank feed** we cannot tell that a reported payment never left, and we do not know which
suppliers were paid before. A supplier whose account changed is then held for 30 days.

**Deliveries.** A delivery is known by its order, its number and whether it is a return. To take one
back, send it again with an empty `lines`.

## Proof that nothing was removed

Every receipt goes into one log for each tenant, in order. The log is a Merkle tree (RFC 6962: a
leaf is `SHA-256(0x00 || digest)`, a node is `SHA-256(0x01 || left || right)`, and the digest is
its 32 raw bytes).

- `GET /v1/log/head` is a signed size and root. **Keep one from time to time,** or give one to your
  bank or auditor. It fixes everything before it.
- `GET /v1/log/proof/{digest}` proves that a receipt is in the log.
- `GET /v1/log/consistency?old=120` proves that the first 120 receipts are still there, unchanged.

Check them with `verify_proof(proof, jwks)` and `verify_consistency(kept_head, proof, jwks)` from
`scruple.net.check`. Neither needs the other receipts, or us.

We do not publish heads anywhere else. If nobody outside kept a head, the log alone cannot show
that we did not rewrite it. The times in heads and receipts come from our clock.

## Signatures, for other languages

A receipt is `{"body", "kid", "signature"}`. The signature is Ed25519 over the canonical form of
`body` as you received it: JSON with sorted keys, no spaces, and UTF-8 that is not escaped. There
are no floats. The digest is the SHA-256 of the same bytes, in hex. `signature`
and the key's `x` are base64url without padding. Log heads are signed the same way.

## Routes

A key has one or more permissions. The roles printed on the first run have the ones they need.

| Permission | Role | Routes |
|---|---|---|
| `authorize` | `agent` | `POST /v1/authorizations`, `POST /v1/authorizations/{id}/outcome`, `POST /v1/authorizations/{id}/void` |
| `approve` | `approver` | `POST /v1/holds/{id}/approve`, `POST /v1/holds/{id}/reject`, `POST /v1/authorizations/{id}/release`, `POST /v1/mandates/{id}/revoke` |
| `admin` | `risk_admin`, which may also `approve` | `PUT /v1/mandates/{id}`, `PUT /v1/trust/{id}`, `POST /v1/holds/{id}/links` |
| `records` | `records` | `PUT /v1/records/{kind}/{id}`, where kind is `payee`, `order`, `invoice`, `receipt_of_goods`, `credit` or `contract` |
| `bank` | `bank_feed` | `POST /v1/bank_entries` |
| `read` | every role | `GET /v1/authorizations/{id}`, `GET /v1/holds`, `GET /v1/holds/{id}`, `GET /v1/mandates/{id}`, `GET /v1/trust`, `GET /v1/differences`, `GET /v1/receipts/{id}`, `GET /v1/log/head`, `GET /v1/log/proof/{id}`, `GET /v1/log/consistency` |
| none | anyone | `POST /v1/receipts/verify`, `GET /.well-known/jwks.json` |
| a signature | the signer | `POST /v1/statements`, `GET /v1/approve/{token}`, `POST /v1/approve/{token}` |

Send the key as `X-API-Key` or as a bearer token. Lists answer `{"items", "next"}`. Pass `next` as
`after` to get the next page. A thing that belongs to another tenant gets the same answer as a
thing that does not exist.

## Errors

```json
{"error": {"code": "intent_reused", "message": "...", "fix": "..."}}
```

`code` does not change. `message` is for people. `fix` is there when we know one. A missing or weak
credential (401, 403) and a rate limit (429, with `Retry-After`) answer `{"detail": "..."}`.

| Code | HTTP | What it means |
|---|---|---|
| `bad_json` | 400 | The body is not JSON. |
| `bad_input` | 422 | A field is unknown, missing, too long or of the wrong type. The message says which. |
| `too_large` | 413 | The body or a note is too large. |
| `bad_id` | 422 | An id is 1 to 200 characters, with no space and no slash. |
| `id_mismatch` | 409 | The id in the body, the address or `Idempotency-Key` is not the same. |
| `card_number` | 422 | Something looks like a card number. We never accept one, and do not log it. |
| `not_found` | 404 | There is no such thing, or it is not yours. |
| `busy` | 503 | Another payment of this tenant held things up. Send the same request again. |
| `intent_reused` | 409 | This id was used for a different payment. |
| `wrong_agent` | 403 | `intent.agent` is not the name on the key, or another agent asked for this payment. |
| `terms_source` | 422 | An agent's key tried to speak for a record, a bank or the owner. |
| `reserved_fact` | 409 | Set this on the payment itself, not in `facts`. |
| `bad_line` | 422 | A line needs a quantity of at least 1. |
| `bad_scale` | 422 | `scale` is not a number of decimals we accept. |
| `bad_currency` | 422 | Write the currency in capitals. |
| `bad_amount` | 422 | An amount is not a whole number, or is too large. |
| `bad_record` | 422 | A record holds a sum below zero, or a currency in small letters. |
| `bad_limit` | 422 | A limit on the mandate makes no sense. |
| `bad_period` | 422 | The mandate's dates or period make no sense. |
| `mandate_revoked` | 409 | A revoked mandate stays revoked. Use a new id. |
| `mandate_currency` | 409 | A mandate keeps its currency. Use a new id. |
| `self_approval` | 403 | Whoever asked for a payment cannot answer for it. |
| `already_answered` | 409 | The same person cannot approve twice. |
| `hold_closed` | 409 | Somebody already answered, or the payment no longer needs an answer. |
| `hold_expired` | 410 | Nobody answered in time. The agent has to ask again. |
| `bad_facts` | 422 | The problems you named are not the ones that hold this payment. |
| `bad_link` | 404 | The approval link is not valid. |
| `link_used` | 410 | The approval link was already used. |
| `links_off` | 503 | The service has no key for approval links. |
| `bad_action` | 422 | Choose approve or reject. |
| `already_sent` | 409 | You told us that your bank or provider had this payment, so it cannot be voided. Report what became of it instead. |
| `still_valid` | 409 | The approval can still be used. Release it after it expires. |
| `already_settled` | 409 | The money has moved, so the budget cannot be released. |
| `nothing_held` | 409 | No budget is set aside for this payment. |
| `entry_changed` | 409 | A bank entry with this id came before, with other contents. |
| `bad_issuer` | 422 | The id is not the thumbprint of the key. |
| `bad_trust` | 422 | The trust entry makes no sense. The message says why. |
| `statement_refused` | 403 | The payer does not accept this statement. We do not say why to a stranger. |
| `statement_expired` | 409 | Sign a new statement. |
| `nonce_used` | 409 | This nonce belongs to another statement. |
| `older_statement` | 409 | A newer statement on the same facts is already here. |
| `bad_size` | 422 | The log was never that long. |

## Running it for others

**Signing keys.** `SCRUMPLE_RECEIPT_KEYS` holds `name:key,...`, where each key is 32 random bytes in
base64url. The first one signs. Without a good key the service does not start. Make one with:

```console
python -c "import os,base64;print('k1:'+base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

On your own machine, `python -m scruple.net` makes one and keeps it in a file beside the database
that only you can read.

**To rotate,** put a new key in front and restart every worker. The old public key stays in the key
list with `retired_at`, and its receipts still verify. A retired key cannot sign again. A worker
still running with the old key after the new one has started makes receipts that `check` refuses
after 30 seconds, so finish the restart quickly. If that happens, the agent asks again.

**A server for real use:**

```console
uvicorn scruple.net.app:from_env --factory --workers 2 --no-access-log
scruple worker
```

Keep `--no-access-log`. The address of an approval page holds its secret, and whoever reads the log
could answer as that person. Turn off logging of `/v1/approve/` in your proxy too.

| Variable | Without it |
|---|---|
| `SCRUMPLE_RECEIPT_KEYS` | The service does not start. |
| `SCRUPLE_DATABASE_URL` | It uses a local SQLite file. Write `postgresql://...`, and use Postgres for more than one worker. |
| `SCRUPLE_APPROVAL_LINK_KEYS` | There are no approval links (`links_off`). Same form as the signing keys. |
| `SCRUPLE_FIELD_KEYS` | No webhook can be registered. Same form as the signing keys. |

`scruple worker` sends the webhooks. Without it they wait.

**API keys.** Make one for each job:

```console
scruple keys create --tenant acme --role agent --subject buyer
```

`--subject` is the name on the key. For an agent it must be the `intent.agent` it sends, and the
`agent` of its mandate. The roles are in the table above.

**Webhooks.** An `admin` key registers an address with `POST /integrations/webhooks`. This route
needs the header `Content-Type: application/json`. The answer shows the signing secret once. The
address must be public: private ones are refused.

```json
{"url": "https://example.com/hook", "events": ["authorization.held", "difference.found"]}
```

The events are `authorization.approved`, `authorization.held`, `authorization.stopped`,
`hold.resolved`, `outcome.recorded`, `difference.found` and `mandate.revoked`. Deliveries carry the
Standard Webhooks headers `webhook-id`, `webhook-timestamp` and `webhook-signature`. The same event
may arrive twice, with the same id.

**Limits.** Each API key may send 600 requests a minute, and 100 at once. Change this with
`SCRUPLE_RATE_LIMIT_PER_MINUTE` and `SCRUPLE_RATE_LIMIT_BURST`. Each worker counts on its own, unless
`SCRUPLE_RATE_LIMIT_BACKEND` is `database`.

## What it does not do

- It moves no money. It wants no card numbers, and refuses text that looks like one. That catches
  accidents. It cannot catch every way to write one, and a receipt can never be edited.
- It cannot stop an agent that has its own way to pay. Keep the payment credential away from the
  agent, or have the provider refuse a payment without a good receipt.
- Full account numbers of payees are stored as they were sent, so that they can be compared. They
  are not sealed separately inside the database. They do not come back in an answer. One that somebody
  writes into another field, such as `reference`, is kept and signed as written.
- Payments of one tenant are decided one at a time. That is what keeps budgets right, and it limits
  how many one tenant can make each second. When many wait, the rest get `busy` at once.
- A receipt is evidence of what was decided, and on what facts. It does not decide who is liable.
