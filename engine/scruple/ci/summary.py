"""GitHub Actions glue for `scrumple ci run`: the job summary table and step outputs.

The release-gate action reports RELEASE / HOLD / BLOCK (the words the reports use);
the scorecard's `pass` is RELEASE. The score is the share of the gate's checks that
passed, 0 to 100, from the scorecard alone. Pure functions plus one append, so the
same scorecard always gives the same summary.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from scruple.ci.comment import _cell
from scruple.ci.scorecard import Scorecard, Verdict

RELEASE_WORD = {Verdict.PASS: "RELEASE", Verdict.HOLD: "HOLD", Verdict.BLOCK: "BLOCK"}


def release_verdict(card: Scorecard) -> str:
    return RELEASE_WORD[card.verdict]


def score(card: Scorecard) -> int:
    """Checks passed, as a whole percentage (0 with no checks)."""
    if not card.checks:
        return 0
    return round(100 * sum(c.passed for c in card.checks) / len(card.checks))


def summary_markdown(card: Scorecard, plan_line: str = "") -> str:
    passed = sum(c.passed for c in card.checks)
    rows = [
        ("Verdict", f"**{release_verdict(card)}**"),
        ("Score", f"{score(card)} ({passed} of {len(card.checks)} checks passed)"),
        ("Candidate", f"`{_cell(card.rule_id)}` v{card.version}"),
        ("Decisions", ", ".join(d.outcome.value for d in card.decisions)),
        ("Regressions", str(len(card.regressions))),
        ("Data", "synthetic held-out cases"),
    ]
    if card.statistics is not None:
        rows.insert(4, ("Held-out cases", f"{card.statistics.n_cases:,}"))
    out = ["### Scrumple release gate", "", "| | |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in rows]
    if plan_line:
        out += ["", _cell(plan_line)]
    return "\n".join(out) + "\n\n"


def append_job_summary(
    card: Scorecard, plan_line: str = "", env: Mapping[str, str] | None = None
) -> Path | None:
    """Append the table to `$GITHUB_STEP_SUMMARY` when running in GitHub Actions."""
    e = os.environ if env is None else env
    target = e.get("GITHUB_STEP_SUMMARY")
    if not target:
        return None
    path = Path(target)
    with path.open("a") as fh:
        fh.write(summary_markdown(card, plan_line))
    return path


def step_outputs(card: Scorecard, scorecard_path: Path | str) -> str:
    """`key=value` lines for `$GITHUB_OUTPUT`."""
    return (
        f"verdict={release_verdict(card)}\n"
        f"score={score(card)}\n"
        f"scorecard={scorecard_path}\n"
        f"exit-code={card.exit_code}\n"
    )


__all__ = [
    "RELEASE_WORD",
    "append_job_summary",
    "release_verdict",
    "score",
    "step_outputs",
    "summary_markdown",
]
