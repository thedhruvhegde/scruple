"""What an agent looked at, wrote and did before it paid, and what that could have told it.

Everything here works from what can be observed: tool calls, replies and visible text. None
of it shows what a model was thinking.

    types   the shared records
    steps   a run as a labelled sequence of steps, with the record each one touched
    blind   the same run replayed in a world with one fact changed
    claims  the checkable claims in an agent's own words, compared with the records
    cause   the earliest step after which a mistake was settled, and the record that
            would have shown it
    run     live sessions with timing and visible text
"""

from __future__ import annotations

from .types import Call, Cause, Change, Fact, Record, Run, Step, StepKind

__all__ = ["Call", "Cause", "Change", "Fact", "Record", "Run", "Step", "StepKind"]
