# Five agents that pay

Each file is one complete agent in under 100 lines. The agents are scripts and the world is
simulated, so nothing here calls a model, needs an account or moves money. Each agent makes a
mistake on purpose. The check catches it, and the world then grades what was paid.

| File | The mistake | What the check says |
|---|---|---|
| `invoice_payer.py` | Believes the bank account on an invoice, then pays twice | stop, stop |
| `shopping_agent.py` | Misses a care plan the shop put in the basket | stop |
| `metered_api.py` | Pays a bill that is higher than its own count of use | stop |
| `subscription_manager.py` | Takes the yearly plan when the order is for a monthly one | stop |
| `treasury_transfer.py` | Nothing wrong: the bank does not answer, and a large transfer needs a person | approve, hold |

Run one from `engine/`, without installing anything else:

    PYTHONPATH=packaging/scrumple/src python examples/pay/invoice_payer.py

The exit code is 0 when the grade is clean. `tests/test_pay_adapters_examples.py` runs all five,
then runs them again with `mode="watch"`, where the same agents end with mistakes.

`invoice_payer.py` wraps a payment function with `guard`, which is what `scrumple init` does for
you. The others call `Scrumple.pay` with a rail.
