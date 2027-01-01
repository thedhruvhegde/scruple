"""`scrumple test`: what the check does with the project's own tools, in simulated cases."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from ..model import Policy
from .cases import CASES, Ran, run
from .project import CliError, Project, Tool


def check(project: Project, names: Sequence[str] = ()) -> list[tuple[Tool, Ran]]:
    known = [c.name for c in CASES]
    for name in names:
        if name not in known:
            raise CliError(f"There is no case called {name}. Cases: {', '.join(known)}")
    if not project.targets:
        raise CliError("scrumple.json names no tools. Run `scrumple init`.")
    out = []
    logging.getLogger("scrumple").addHandler(logging.NullHandler())  # the cases go wrong on purpose
    for target in project.targets:
        tool = project.tool(target)
        policy = getattr(tool.gate.pay, "policy", Policy())
        out += [(tool, run(c, tool.gate.fields, tool.gate.pay.mandate, tool.params, policy))
                for c in CASES if not names or c.name in names]  # fmt: skip
    return out


def as_json(found: Sequence[tuple[Tool, Ran]]) -> list[dict[str, Any]]:
    return [{"tool": t.target, "case": r.case.name, "title": r.case.title,
             "result": {True: "pass", False: "fail", None: "skip"}[r.ok], "detail": r.detail,
             "steps": r.steps} for t, r in found]  # fmt: skip


def table(found: Sequence[tuple[Tool, Ran]], steps: bool) -> str:
    lines: list[str] = []
    target = ""
    for tool, r in found:
        if tool.target != target:
            target = tool.target
            f = tool.gate.fields
            lines += [target, f"  amount from {f.amount} ({f.unit} units), payee from {f.payee}, "
                      f"account from {f.account or 'nothing'}, reference from "
                      f"{f.reference or 'nothing'}, rail {f.rail}",
                      *([f"  not checked: {', '.join(tool.unchecked)}"] if tool.unchecked else ()),
                      ""]  # fmt: skip
        mark = {True: "pass", False: "FAIL", None: "skip"}[r.ok]
        lines += [f"  {mark}  {r.case.name:<16} {r.case.title}", f"        {'':<16} {r.detail}"]
        for n, s in enumerate(r.steps if steps else (), 1):
            if "said" in s:
                args = ", ".join(f"{k}={v}" for k, v in s["args"].items())
                lines += [f"        {n}. call({args})", f"           {s['said']}",
                          f"           payments so far: {s['paid']}"]  # fmt: skip
            else:
                lines.append(f"        {n}. {s['person']}")
        if r.ok is False and not steps:
            lines.append(f"        {'':<16} See each step: scrumple test --case {r.case.name}")
    return "\n".join(lines)
