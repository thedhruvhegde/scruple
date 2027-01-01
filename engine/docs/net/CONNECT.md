# Connect: payment messages in, receipts out

`scruple.connect` reads a payment message in the format the other side uses and turns it into an
`Intent` that Scrumple can check. It also writes our receipt in the formats other sides expect.

**Nothing here has been tested against a live provider, bank, card network or seller.** Each format
was written from public documents and tested on examples we made ourselves. The sources were read
in January 2027, and several are drafts that will change. Try each one in your provider's test mode
before you use it with real money.

In the small `scrumple` package, write `scrumple` where these examples say `scruple`. The signed
mandate formats need the full engine.

## Check a seller's checkout

An `Ask` holds what your side knows and the message does not: which agent, which mandate, the time,
and the seller's host as your own client saw it. `reference` is your own name for the debt. Use the
same one each time, or one debt paid by two routes looks like two debts.

```python
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scruple.connect import Ask, Readings, ucp
from scruple.pay import Mandate, Scrumple, Signer, Term


class Orders:
    """Your own records. Yours would look these up."""

    def terms(self, intent):
        return (
            Term("payee", "is", "shop.example", "record", "PO-7", "PO-7 is with another seller"),
            Term("amount", "is", 4200, "record", "PO-7", "PO-7 is for 42.00 USD"),
            Term("item", "is", "chair-oak", "record", "PO-7", "PO-7 is for oak chairs"),
        )


now = time.time_ns() // 1_000_000
mandate = Mandate(
    id="office", principal="acme", agent="buyer", currency="USD",
    per_payment_minor=5000, total_minor=100_000, valid_from=now, valid_until=now + 86_400_000,
)
key = Ed25519PrivateKey.generate()  # keep yours in a secret store
readings = Readings()
pay = Scrumple(mandate, facts=[Orders(), readings], signer=Signer(key))

ask = Ask(agent="buyer", mandate="office", now=now, reference="PO-7", host="shop.example")
message = {**ucp.EXAMPLE, "expires_at": "2099-01-01T00:00:00Z"}  # the seller's JSON goes here
reading = ucp.read(message, ask)
result = pay.authorize(readings.add(reading))
print(result.decision.verdict)  # approve
```

`readings.add` keeps what the message said, so that `Scrumple` can weigh it. `authorize` sets the
money aside: call `pay.settle(outcome)` afterwards, or `pay.void(intent_id)` if you never paid. With
a rail, call `pay.pay` instead and both steps are done for you.

A message that cannot be read exactly raises `ConnectError`, with a `code`, a plain message and
often a `fix`. Nothing in it was acted on. `reading.notes` lists what the message could not tell
us. What a seller says about itself never confirms a payment: your records do that.

## Send the receipt back

```python
from scruple.connect.outbound import html, jws, public_jwk, read_jws, ucp_signal

shop, us = "https://shop.example", "https://pay.example"
token = jws(result.receipt, key, issuer=us, audience=shop, now=now)
signals = ucp_signal(result.receipt, key, issuer=us, audience=shop, now=now)
page = html(result.receipt)  # for your own people: it has the reasons in it

# The seller's side. It gets your public key from a source it already trusts.
claims = read_jws(token, public_jwk(key), audience=shop, now=now)
print(claims["decision"], claims["amount"], claims["currency"])  # approve 4200 USD
```

The reader must compare the decision, the mode, the amount, the currency and the payee with the
payment in hand, and accept each `jti` once. A refusal is a valid token too, and in `watch` mode a
decision stops nothing. `amount` is a whole number with `scale` decimal places.

What goes to the other side names the facts that failed and never the reason. "Amount" is enough
for a seller. "Your limit is 50.00 USD" would help them more than you.

<!-- concludes -->

| Shape | Function | The other side can conclude | It cannot conclude |
|---|---|---|---|
| Signed token | `jws` | The holder of this key made this decision about a payment of this amount to this payee, for you, and it has not expired. | That the money moved, that the key belongs to who it says, or who bears a loss. |
| UCP signal | `ucp_signal` | The same as the signed token, in the slot UCP gives to third-party signals. | That UCP or the seller accepts it. UCP does not define a correctness signal. |
| AP2 payment receipt | `ap2_receipt` | The issuer reports that the payment for this closed mandate succeeded, failed or was refused. | That the mandate was valid or that it was the right purchase. Our error codes are our own. |
| x402 payment identifier | `x402_payment_id` | Two requests with this id are the same payment, so the second must not be charged. | That anyone checked or approved it. It is a name, and it is not signed. |
| MPP `Payment-Receipt` header | `payment_receipt_header` | The sender says the payment succeeded, and gives the rail's reference for it. | Anything the sender could have made up. The header is not signed and does not hold the amount. Look the reference up. |
| Page | `html` | What was decided and on what grounds, in words, with the signed receipt inside it. | That the money moved, that the payee delivered, who bears a loss, or that the page is genuine. This page has not checked the signature. Check the receipt inside it with the public key. |

<!-- /concludes -->

Two rules keep these from causing a second payment:

- An AP2 receipt is written only for a final answer. An error frees an agent to present another
  mandate, so there is no error for a held payment or one whose result is unknown.
- An MPP receipt is written only for a payment that succeeded, as that protocol requires.

## Stand between an agent and a payment API

`connect.gateway` is a small proxy that you run yourself. The agent gets a token for the gateway and
never sees the payment API's key. The gateway reads each payment, asks Scrumple, and sends on only
what was approved, written again from what was judged. This is stronger than a library inside the
agent's own process, which a hostile agent can go around. It is a boundary only if the agent cannot
read the gateway's memory and has no key of its own. The module's docstring shows how to start it.

## Check a bank file before it goes to the bank

`FileRail` lets a file go through `Scrumple.pay`, so the budget stays set aside until the bank
answers. The new file holds only the approved payments, with its counts and totals worked out again.

```python
from pathlib import Path

from scruple.connect.bank import FileRail, read_pain001, write_approved

account_key = b"sixteen bytes or more"  # one secret for your records and your files
data = Path("payments.xml").read_bytes()  # a pain.001 from your accounting system
file_pay = Scrumple(mandate, rail=FileRail(), facts=[], signer=Signer(key))
payments = read_pain001(data, ask=Ask("buyer", "office", now), key=account_key)
results = [file_pay.pay(p.reading.intent) for p in payments]
new = {r.intent.id: r.decision for r in results if r.outcome and r.outcome.code is None}
if new:
    approved = write_approved(data, new, Ask("buyer", "office", now), key=account_key, now=now)
```

With no records in `facts`, every payment in this example is held: nobody has confirmed the supplier
or the account. Load your suppliers and invoices with `connect.books` and pass them in a `pay.Book`.
The same `account_key` must be used for both, or no account will match.

## Rule packs

A pack is a named set of checks based on published rules. Passing one does not make a payment, or a
company, compliant with those rules. A pack also cannot tell whether your records are true.

```python
from scruple.connect.packs import PackFacts
from scruple.connect.packs.visa_agentic import PACK


def given(intent):
    """Look up what you hold on file for this payment. An empty record holds it."""
    return {}


pay = Scrumple(mandate, facts=[Orders(), PackFacts(PACK, given)])
print(pay.authorize(reading.intent).decision.verdict)  # hold
```

Each module's docstring lists the fields it reads. Missing consent holds a payment, and a person
can accept that gap. Something the rules forbid stops it. In `tests/connect/test_packs.py`, every
clause has one payment that passes and at least one that does not.

<!-- packs -->

### Checks based on Visa's published rules for agentic transactions

`visa-agentic-2026-10`, from <https://usa.visa.com/dam/VCOM/download/about-visa/visa-rules-public.pdf>, dated 2026-10-24.

| Clause | In the source | What it checks |
|---|---|---|
| `remote` | 4.1.23.2 | No card-present payments |
| `one_sale` | 4.1.23.2 | One payment is for one sale |
| `consent_token` | 4.1.23.3 | The cardholder agreed to the card being stored as a token |
| `consent_instruction` | 4.1.23.3 | The cardholder agreed to the agent searching and buying on their instruction |
| `consent_responsibility` | 4.1.23.3 | The cardholder agreed to being responsible for what the agent does |
| `expiry` | 4.1.23.3 | The instruction's expiry date was shown |
| `identity` | 4.1.23.3 | The cardholder's identity was checked |
| `criteria` | 4.1.23.4 | Only what the cardholder asked for |
| `details` | 4.1.23.4 | The seller gets the cardholder's details |
| `credential` | 4.1.23.4 | A stored card is used through its token |
| `offers_known` | 4.1.23.6 | The seller's conditions are known |
| `offer_limited_refund` | 4.1.23.6 | The cardholder agreed to a limited cancellation, exchange or refund policy, if offered |
| `offer_delayed_charge` | 4.1.23.6 | The cardholder agreed to a delayed charge or a changed amount, if offered |
| `offer_estimated_amount` | 4.1.23.6 | The cardholder agreed to an estimated amount that may be followed by more charges, if offered |
| `offer_network_choice` | 4.1.23.6 | The cardholder agreed to a choice of payment network, if offered |
| `offer_instalments` | 4.1.23.6 | The cardholder agreed to paying in instalments, if offered |
| `offer_other_merchant` | 4.1.23.6 | The cardholder agreed to goods or services from a different merchant, if offered |
| `offer_optional_extras` | 4.1.23.6 | The cardholder agreed to extras that the buyer must decline, if offered |
| `offer_currency_conversion` | 4.1.23.7 | The cardholder agreed to currency conversion, if offered |
| `confirmation_days` | 4.1.23.8 | The order confirmation stays available for 120 days |
| `confirmation` | 4.1.23.8 | The order confirmation is complete |
| `consent_repeat` | 4.1.23.9 | The cardholder agreed to repeated payments |
| `consent_repeat_until_cancelled` | 4.1.23.9 | The cardholder agreed to repeated payments going on until they change, cancel or expire |

Not covered:

- 4.1.23.1 and 4.1.23.2: enrolment, registration and contracts, and how providers treat customers and their choice of card.
- 4.1.23.3: the further terms to show when a card is stored for later payments.
- 4.1.23.5: what wallet operators must do.
- 4.1.23.6 and 4.1.23.8: the exact dates by which a booking or an advance payment can still be cancelled.
- 4.1.23.10 and 4.1.23.11: who is responsible, and disqualification. There is nothing in a payment to check.
- The Visa Intelligent Commerce programme terms, which are not public, and the parts that the public edition leaves out.
- Whether the records given are true. The pack reads them and cannot check them.

### Checks based on Nacha's rule for company entry descriptions

`nacha-entry-2026-03`, from <https://www.nacha.org/rules/risk-management-topics-company-entry-descriptions>, dated 2026-03-20.

| Clause | In the source | What it checks |
|---|---|---|
| `entry_known` | Company Entry Descriptions | The entry class and direction are known |
| `payroll` | Company Entry Descriptions | PPD credits for wages are described as PAYROLL |
| `purchase` | Company Entry Descriptions | WEB debits for goods a consumer bought online are described as PURCHASE |

Not covered:

- We could not open Nacha's page. These checks come from search results about it and from what banks publish. Read the rule itself before relying on them. `published` is the date the rule took effect.
- The exact definitions of wages and of an online purchase. Your records decide that.
- Every other Nacha rule, including the 2026 fraud monitoring rules.

<!-- /packs -->

## What is supported

"Modelled" says what we left out or decided for ourselves. No row has been tested against the real
system.

| Format | What works | What is modelled or left out |
|---|---|---|
| AP2 0.2, Verifiable Intent, Visa (`guard_bridge`) | Signatures checked with keys you trust. Signed limits become limits of the payer | Full engine only. The Visa payment container is our guess, because its fields are not public |
| ACP, KYAPay (`guard_bridge`) | Signatures and fields checked. Limits can stop a payment and never confirm one | Full engine only. These limits come from the agent's side |
| UCP 2026-08-25 (`ucp`) | A checkout that is ready to pay. Signals from others are listed, not verified | The checkout is unsigned, and an AP2 signature inside it is not checked. We assume a card pays |
| MPP (`mpp`) | One-time charges by `card` and `stripe`, and the receipt | Sessions, subscriptions and on-chain methods are refused |
| x402 v2 (`x402`) | `exact` and `upto`, judged at the most the seller can take | EVM networks only. The wallet's signature is not checked. Other schemes are refused |
| Stripe shared payment tokens (`stripe`) | The request that would create one, and webhook signatures | A preview API. We checked no token that Stripe issued |
| Stripe Issuing (`issuing`) | The real-time request, answered in 1.5 seconds by default | A hold is answered as a no. An approval is not a cap: a shop can capture more |
| Any other card issuer (`issuing`) | One plain JSON shape | The shape is our own, so you write the mapping |
| ISO 20022 `pain.001`, `pain.002`, `pacs.002`, `camt.053`, `camt.054` (`bank`) | Read. `pain.001` is also written again with approved payments only | Banks add rules of their own, which we do not know. XML signatures are not read |
| NACHA files (`bank.nacha`) | Layout checked, and credits read | Files with debits, returns or international entries are refused. Nacha's own rules are not checked |
| BAI2 (`bank.bai2`) | Statement entries, with every total checked | The format does not name the other party |
| CSV statements and lists (`bank.table`, `books`) | Any export, by column mapping | One ready mapping, for the CSV export from Stripe's balance report. It was made from public documents and not run on a real export |
| UCP signal (`outbound`) | Written and read | UCP lets any third party add a signed entry. The name, the payload and the signing rule are ours |
| AP2 payment receipt (`outbound`) | Written, signed with ES256 | Error codes are ours. AP2 asks for a processor id and a network id. We have one reference and put it in both |
| x402 `payment-identifier`, MPP `Payment-Receipt` (`outbound`) | Written | Neither is signed by us |

Amounts are exact or refused, never rounded. Set the same `scale` on the mandate and the `Ask` to
count parts of a cent. Card numbers are refused in every field where one could be read.

## Sources

All read in January 2027.

- UCP: <https://github.com/Universal-Commerce-Protocol/ucp>
- AP2: <https://github.com/google-agentic-commerce/AP2>
- x402: <https://github.com/x402-foundation/x402>
- MPP: <https://github.com/tempoxyz/mpp-specs>
- Stripe: <https://docs.stripe.com/agentic-commerce/concepts/shared-payment-tokens> and
  <https://docs.stripe.com/issuing/controls/real-time-authorizations>
