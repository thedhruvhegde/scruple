# What the proving ground found

Scrumple checks a payment before an agent sends it. Here we tried to break that check. We looked for payments that are wrong and approved, paid twice, over the budget or forgotten. Everything is simulated, and no model was called.

**In short.** The table has 28 numbers, and K7 and P1 are one fault seen twice. By the end of 1 January 2027 all but one (J-D11, harmless) were repaired. One known limit stays: if one process voids a payment while another is sending it, the budget can be passed. The tables of the large run are in [RESULTS.md](RESULTS.md).

Four words you need:

- The check answers **approve**, **hold** (a person should look) or **stop**.
- A **mandate** is what the owner allows an agent to spend. Its **scale** says how small the units are that it counts in.
- To **void** is to give back the budget of a payment that was never sent.
- A **lease** is a part of the budget that an agent may spend on its own for a short time.

## Look for yourself

```
cd engine
python -m pytest tests/proving -k found --no-cov                     # the tests of the faults
python -m scruple.proving.attack --seed 1 --tries 2000               # a search for new ones
python -m scruple.proving.differential remote 100                    # two parts that must agree
python -m scruple.proving.run show 3 check                           # one world of the large run
```

Almost every fault below has a test that failed when it was found. A test that passes today means that the fault is repaired in this copy of the code.

## Faults

"Seen by" says which search met it: the large **run** of scripted agents, a **pair** of two parts that must agree, an **attack**, or a **review** by reading and trying.

| Number | Severity | What went wrong | Seen by |
|---|---|---|---|
| K1 | critical | A bill was paid, withdrawn, and sent again under a new number for the same goods. It was paid twice. | attack |
| K2 | critical | With a finer `scale` on the mandate, the gateway sent 100 times the approved amount. | attack |
| K3 | high, sandbox | The simulated bank's own connector made the same mistake. | attack |
| K4 | high | A card payment that the seller took in parts gave its budget back too early. | attack |
| K5 | high | Voiding a lease gave its budget back after the money was spent. | attack |
| K6 | high | A job paid with a second card after a decline could be paid again with the first. | review |
| K7, P1 | high | A person said yes to a payment that named no known bill. The bill it was for could then be paid again with nothing said. | attack, run |
| J-D1 | high | Over the service, a payment that was declined could still be made after its mandate was revoked or ran out. | pair |
| J-D2 | high | The remote client could not read what the service knew of a payment, and could send it twice. | pair |
| J-D9 | high | Over the service, a payment that the bank had called pending could be voided once the bank forgot it, and then made again. | pair |
| J-D10 | high | Over the service, a payment whose request was lost could still be made after its mandate ended. | pair |
| V1 | high | The same as J-D2, after a person had released the budget of a payment with no answer. | review |
| P2 | medium | A bill paid to another supplier was held, and should have been stopped. | run |
| P3 | medium | The check suggested an amount that it then stopped. | run |
| J-D3 | medium | A payment voided while it was being sent was not mentioned again. | pair |
| J-D5 | medium | An account number with an unusual space in it went into a signed receipt in full. | pair |
| J-D6 | medium | Voiding a stopped payment made the stop permanent. | pair |
| K8 | medium | Watch mode forgot payments in another currency or unit than the mandate. | review |
| K9 | medium | What was paid on a bill was compared between mandates that count in different units. | review |
| J-D4, J-D7, J-D8 | low | The id of a decision could differ between processes or languages, and half an emoji made the TypeScript version raise an error. | pair |
| J-D11 | low, open | Over the service, a payment that was voided while held and then approved costs one more question to the bank. Nothing is paid twice. | pair |
| P4, P5, P6 | low | Our documents or reasons said too little: about a careless yes, a transfer that the bank sends back, and a payment with no answer yet. | run |
| P7 | low | The sandbox's own careful agent crashed on a transfer that was not settled. | run |

The tests are in `test_attack_found.py` (K), `test_population_found.py` (P1 to P3), `test_diff_found.py` (J-D) and `test_review_found.py` (V1). P4 to P6 were matters of wording. P7 and J-D11 have no test there.

The large run could not have met most of these. It uses one client in one process with the store in memory. So its table is no list of what was wrong.

## Two parts that must agree

Each run is a short list of payments, yeses, voids, restarts and bank failures, made from its number. These are not payments of the large run and are never added to them.

| Pair | Runs | Wrong |
|---|---|---|
| Python and TypeScript, one question each | 150,000 | 0 |
| The store in memory, in SQLite and in the service's SQL | 1,500 | 0 |
| The store in memory and in PostgreSQL | 1,500 | 0 |
| The client in this process and over HTTP, with a bank that fails | 3,601 | 2, harmless (J-D11) |
| One payer and a bad bank, against every rule | 20,000 | 0 |
| A lease and the full decision | 10,000 | 0 |
| Payers at once, some killed, store in memory | 8,000 | 0, and at most 8 known |
| The same, each with the SQLite file open | 2,000 | 0, and at most 2 known |

Measured on 1 January 2027 on the repaired code. The HTTP row also has the repairs of J-D9 and J-D10, which this very pair found in the code that was already repaired once. Before any repair it gave 5 wrong in 800. A last check of 400 more HTTP runs, on the code with every repair in it, met J-D11 once more and nothing else. About half of the questions to Python and TypeScript are refused by both, and the two reasons are not compared. The HTTP runs leave out refunds and anything after the first day.

The rules are: never over the budget, never paid twice, never more for an order than it is for, never without a signed yes, and no money that the store forgot. The rule about orders was added after a review showed that the others miss a bill paid under two ids.

Known and not repaired: if one process voids a payment while another is sending it, the budget can be passed. `Scrumple.void` says so.

## Attacks

On the code before the repairs, up to 22,500 attacks on 75 simulated companies got through 21 times, by K1 to K5 and K7. On the repaired code, up to 36,900 attacks on those 75 companies and 48 more got through 0 times. "Up to", because an attack that repeats a known way in is skipped. K6, K8 and K9 came from reading, and the search has no move for them.

An attack is a short list of moves by an agent, a seller, a careless colleague or bad luck, tried against one simulated company. Finding none says only that these moves did not get through. Not searched: several threads at once, PostgreSQL, real HTTP, x402, UCP, Stripe and bank files.

## Not measured

- **Real companies.** The worlds, the truth and the check come from one written policy, by one project. In a trial of 80 worlds we made every rate a tenth too low, in the worlds and in the check alike. The result came out the same to the last payment, though what was owed had changed in 67 of them. Worlds written by people who have not read the check would be better evidence.
- **Bad records.** With "records missing" a record is gone. None is stale, misspelt, doubled or late.
- **Money saved by rail or by size.** A loss belongs to a whole world, so we have it only by agent, by half and by kind.
- **The service, SQLite and PostgreSQL** in the large run. Only the pairs above use them.
