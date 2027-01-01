"""CrewAI. Run against `crewai` 1.15.56 with a fake model.

    from crewai.tools import tool
    from scrumple.pay.adapters import crewai

    agent = Agent(..., tools=[crewai.guard_tool(gate, tool(pay_invoice))])

CrewAI has no pause that survives a restart, so there is no `approver`: the model gets the
reason, a person approves, and the same call is made again. We wrap the tool and do not use
CrewAI's hooks, because an error in a hook lets the tool run.

Tests: PYTHONPATH=. <env>/bin/python -m pytest -c /dev/null --rootdir=. --noconftest
tests/test_pay_adapters_crewai.py
"""

# mypy: disable-error-code="import-not-found,import-untyped"
from __future__ import annotations

from typing import Any

from .gate import Gate
from .wrap import wrap


def guard_tool(gate: Gate, tool: Any) -> Any:
    """A CrewAI `Tool` with the check inside it, from a function tool or a `BaseTool`.

    Its answers are not cached: with `Crew(cache=True)` the model would get an old "held" after a
    person has approved. It is always a plain `Tool`, so a saved crew cannot bring the
    unguarded class back. After restoring a crew from a checkpoint, set its tools again."""
    from crewai.tools.base_tool import Tool

    out = Tool(
        func=wrap(gate, tool.func if isinstance(tool, Tool) else tool._run),
        cache_function=lambda *_: False,
        **{
            name: getattr(tool, name)
            for name in (
                "name", "description", "args_schema", "env_vars", "result_as_answer",
                "max_usage_count", "current_usage_count", "keep_across_turns",
                "tool_failure_policy",
            )
        },
    )  # fmt: skip
    object.__setattr__(out, "__scrumple__", gate)
    return out
