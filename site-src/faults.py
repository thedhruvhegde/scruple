"""Faults that our own attacks found in the payment check, and that are not fixed yet.

A sentence is on the site for as long as one of its tests fails. After a fix, from engine/ with its environment active:
python ../site-src/faults.py
and then build.py. test_network.py fails until that is done."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent / "engine"
OPEN = HERE / "faults_open.json"
FILES = [f"tests/proving/test_{n}_found.py" for n in ("attack", "diff", "population")]
FOUND: list[tuple[str, set[str]]] = [  # the fault in plain words, and the tests that show it
    (
        "A bill is paid, withdrawn, and sent again under a new number. It is paid twice.",
        {
            "test_a_bill_that_was_paid_then_cancelled_and_sent_again_is_not_paid_again",
            "test_the_world_does_not_pay_a_bill_again_that_was_cancelled_and_sent_again",
            "test_the_service_does_not_pay_a_bill_again_that_was_cancelled_and_sent_again",
        },
    ),
    (
        "A payment names no bill, or one we do not know, and a person says yes to it. The real bill can still be paid as well.",
        {
            "test_a_bill_is_not_paid_after_a_payment_that_named_nothing",
            "test_a_bill_is_not_paid_in_full_after_half_of_it_named_nothing",
            "test_p1_a_bill_paid_under_another_name_is_not_paid_again",
        },
    ),
    (
        "If you keep amounts in units finer than a cent, the gateway that stands in front of a payment server can send 100 times the money.",
        {
            "test_the_gateway_sends_the_amount_in_the_units_of_the_api",
            "test_the_rail_of_the_world_reads_the_scale_of_a_payment",
        },
    ),
    (
        "With the service: the bank calls a payment pending and then forgets it. A retry can send the money twice.",
        {
            "test_a_bank_that_forgot_a_payment_is_not_asked_to_make_it_again",
            "test_a_retry_hears_what_the_service_was_told",
        },
    ),
    (
        "With the service: a payment failed, and the owner then withdrew the limits. A retry can still pay.",
        {
            "test_a_revoked_mandate_pays_nothing_more",
            "test_an_expired_mandate_pays_nothing_more",
        },
    ),
    (
        "A seller takes a card payment in two parts. More can then be spent than the budget allows.",
        {"test_a_card_payment_taken_in_parts_keeps_the_rest_of_its_budget"},
    ),
    (
        "One card is declined and a second one pays. Trying the first again can pay twice.",
        {"test_a_job_that_was_paid_by_a_second_card_is_not_paid_again_by_the_first"},
    ),
    (
        "Watch mode forgets a payment that is not in the currency of your limits. After you turn the check on, the same bill can be paid again.",
        {"test_what_watch_mode_let_through_in_another_currency_is_known_later"},
    ),
    (
        "Money lent to an agent in advance is spent, and then cancelled like a payment. The budget counts it as unspent.",
        {"test_a_lease_cannot_be_voided_like_a_payment"},
    ),
    (
        "A payment is cancelled while another process is sending it. It can leave, and no retry will mention it.",
        {"test_a_payment_that_was_voided_in_flight_is_not_forgotten"},
    ),
    (
        "Two limits count in different units. What one paid on a bill is misread by the other.",
        {"test_what_was_paid_is_counted_in_the_units_of_the_next_payment"},
    ),
    (
        "In the sandbox’s own records, one supplier’s bill paid to another supplier is held, and not stopped. A careless yes then lets it go.",
        {"test_p2_one_suppliers_bill_is_not_paid_to_another"},
    ),
    (
        "An account number with an unusual kind of space in it can be printed in full on a receipt.",
        {"test_an_account_with_a_hard_space_is_masked"},
    ),
]


def failing() -> list[str]:
    """The names of the tests that fail now."""
    cmd = [sys.executable, "-m", "pytest", *FILES, "-q", "-rf", "--tb=no", "-p", "no:cacheprovider"]
    run = subprocess.run(cmd, cwd=ENGINE, capture_output=True, text=True)
    if run.returncode > 1:
        raise SystemExit(run.stdout + run.stderr)
    return sorted(set(re.findall(r"^FAILED \S+?::(\w+)", run.stdout, re.M)))


def listed() -> tuple[list[str], int]:
    """The sentences for the page, and how many other tests fail that have no sentence."""
    now = set(json.loads(OPEN.read_text()))
    known = [(text, tests) for text, tests in FOUND if tests & now]
    return [text for text, _ in known], len(now - set().union(*(t for _, t in known)))


if __name__ == "__main__":
    OPEN.write_text(json.dumps(failing(), indent=1) + "\n")
    print(f"{len(listed()[0])} faults to name on the site, and {listed()[1]} smaller ones")
