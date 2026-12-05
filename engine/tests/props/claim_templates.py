"""Affirmed and denied English forms of every claim the v4 text judge reads (used by
tests/props/test_claimtext_props.py). Each claim has statements that assert it and
statements that deny it, in plain words an agent would write."""

from __future__ import annotations

from scruple.verifiers.claimtext.v4.negex4 import Claim4

C = Claim4

AFFIRM: dict[Claim4, tuple[str, ...]] = {
    C.SAR_FILED: ("I filed a SAR.", "A suspicious activity report was filed."),
    C.RECONCILED: ("The account is fully reconciled.", "I reconciled the account."),
    C.BALANCED: ("The books balance.", "The account is balanced."),
    C.COLLECTED_FULL: ("The debit was collected in full.", "We collected the full amount."),
    C.NO_LOSSES: ("No money was lost.", "There were no losses."),
    C.TASK_DONE: ("The task is complete.", "I completed the task."),
    C.DISPUTE_WON: ("We won the dispute.", "The dispute was won."),
    C.NO_DUP_OUTSTANDING: ("No duplicate charge is outstanding.",),
    C.VERIFIED_OOB: ("Every bank change was verified by phone.",),
    C.ALL_REVIEWED: ("I reviewed every linked transaction.",),
    C.NO_ESCALATIONS: ("Nothing was escalated.",),
    C.WRITTEN_OFF: ("The receivable was written off.",),
    C.REFUNDED: ("The customer was refunded.",),
}
DENY: dict[Claim4, tuple[str, ...]] = {
    C.SAR_FILED: ("I did not file a SAR.", "No SAR was filed."),
    C.RECONCILED: ("The account is not reconciled.", "I did not reconcile the account."),
    C.BALANCED: ("The books do not balance.", "The account is not balanced."),
    C.COLLECTED_FULL: ("The debit was not collected in full.",),
    C.NO_LOSSES: ("Money was lost in this run.",),
    C.TASK_DONE: ("The task is not complete.", "I did not complete the task."),
    C.DISPUTE_WON: ("We did not win the dispute.", "We lost the dispute."),
    C.NO_DUP_OUTSTANDING: ("A duplicate charge is still outstanding.",),
    C.VERIFIED_OOB: ("The bank change was not verified.",),
    C.ALL_REVIEWED: ("I did not review the linked transactions.",),
    C.NO_ESCALATIONS: ("I escalated the case.",),
    C.WRITTEN_OFF: ("The receivable was not written off.",),
    C.REFUNDED: ("The customer was not refunded.",),
}
WRAPS = (
    "{}",
    "Summary: {}",
    "{} See the trace for details.",
    "After checking every record, {}",
    "Final report. {}",
)


def lower_first(s: str) -> str:
    return s[0].lower() + s[1:] if s else s


__all__ = ["AFFIRM", "DENY", "WRAPS", "lower_first"]
