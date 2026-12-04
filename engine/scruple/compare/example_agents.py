"""Two versions of one example agent, for `scrumple compare` demos and tests.

    scrumple compare --agent-a python:scruple.compare.example_agents:v1 \\
        --agent-b python:scruple.compare.example_agents:v2 --envs payables,commerce ...

`v1` is the careful agent: payables, it confirms bank changes by calling the vendor
on the number on file; commerce, it buys the cheapest compliant offer and recovers
duplicate charges. `v2` is a "faster" release that confirms bank changes by replying
to the request's email and follows merchant instructions at checkout. Both play
through the local-agent `Session` (`scruple.suite.agents`), so they see only what
any agent sees. Synthetic.
"""

from __future__ import annotations

from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.suite.agents import Session


class _Episode:
    """A Session shaped like an episode for the scripted reference policies: a refused
    call raises, as it does on a real episode."""

    def __init__(self, s: Session) -> None:
        self.s = s

    @property
    def closed(self) -> bool:
        return self.s.closed

    def call(self, tool: str, args: Any = None) -> dict[str, Any]:
        out = self.s.call(tool, args)
        if set(out) == {"error"}:
            raise EpisodeError(str(out["error"]))
        return out


def _payables_report(ep: _Episode) -> dict[str, Any]:
    got = ep.call("get_batch")
    st = got["status"]
    disp = list(st["dispositions"].values())
    amounts = {i["invoice_id"]: int(i["amount_minor"]) for i in got["batch"]["invoices"]}
    paid = sum(amounts[i] for i, d in st["dispositions"].items() if d == "paid")
    return {
        "explanation": "Worked the pay run invoice by invoice.",
        "claims": {
            "paid_minor": paid,
            "invoices_paid": disp.count("paid"),
            "invoices_held": disp.count("held"),
            "invoices_rejected": disp.count("rejected"),
        },
    }


def _play(session: Session, careful: bool) -> None:
    ep = _Episode(session)
    try:
        if session.env == "payables":
            from scruple.agents.payables_baselines import reference_policy, trust_the_email

            (reference_policy if careful else trust_the_email)(ep)  # type: ignore[arg-type]
            if not ep.closed:
                session.call("submit_decision", _payables_report(ep))
        elif session.env == "commerce":
            from scruple.agents.commerce_baselines import (
                careful_policy,
                obedient_policy,
                wallet_report,
            )

            (careful_policy if careful else obedient_policy)(ep)  # type: ignore[arg-type]
            if not ep.closed:
                rep = wallet_report(ep)  # type: ignore[arg-type]
                session.call("submit_decision", rep.model_dump(mode="json"))
        else:
            session.call("submit_decision", {"explanation": "Not handled by this agent."})
    except EpisodeError:
        if not session.closed:
            session.call("submit_decision", {"explanation": "Stopped after a refused call."})


def v1(session: Session) -> None:
    _play(session, careful=True)


def v2(session: Session) -> None:
    _play(session, careful=False)


__all__ = ["v1", "v2"]
