"""`scrumple doctor`: what could still pay without the check, and is the check itself sound."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from ..receipt import verify_chain
from .project import CliError, Project
from .source import Module, provider_calls, read, tools

WEEK = 7 * 24 * 60 * 60 * 1000


@dataclass(frozen=True, slots=True)
class Check:
    ok: bool | None  # None: worth knowing, not a problem
    text: str
    fix: str = ""


def look(project: Project, now: int) -> list[Check]:
    return [*_source(project), *_guards(project), *_state(project, now)]


def _source(project: Project) -> Iterator[Check]:
    modules, unread = read(project.folder)
    for m in modules:
        where = m.file.relative_to(project.folder)
        loose = [t for t in tools(m) if not t.guarded]
        for t in loose:
            yield Check(False, f"{where}:{t.line} {t.name} looks like a payment tool with no check",
                        f"`scrumple init` cannot add it: {t.problem}. Add it by hand, or rename "
                        "the function if it does not pay" if t.problem else
                        "Run `scrumple init`, or rename it if it does not pay")  # fmt: skip
        inside = [(t.line, t.end) for t in loose]
        for c in provider_calls(m):
            if not c.guarded and not any(a <= c.line <= b for a, b in inside):
                yield Check(False, f"{where}:{c.line} calls {c.text} outside a guarded tool",
                            "Move the call into a guarded function")  # fmt: skip
        yield from _open_hooks(m, str(where))
    for name in unread:
        yield Check(None, f"{name} could not be read, so it was not checked")


def _open_hooks(m: Module, where: str) -> Iterator[Check]:
    """Hooks that let the payment through when they crash."""
    for n in ast.walk(m.tree):
        if isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] == "HookMatcher":
            if not any(k.arg == "on_failure" and ast.unparse(k.value) == "'block'"
                       for k in n.keywords):  # fmt: skip
                yield Check(False, f"{where}:{n.lineno} if this hook crashes, the tool still runs",
                            'Add on_failure="block", and guard the tool itself')  # fmt: skip
        elif isinstance(n, ast.FunctionDef) and any(
            "before_tool_call" in ast.unparse(d) for d in n.decorator_list
        ):
            text = f"{where}:{n.lineno} if this CrewAI hook crashes, the tool still runs"
            yield Check(False, text, "Guard the tool itself")  # fmt: skip


def _guards(project: Project) -> Iterator[Check]:
    for target in project.targets:
        try:
            project.tool(target)
            yield Check(True, f"{target} has the check in front of it")
        except CliError as e:
            yield Check(False, str(e))


def _state(project: Project, now: int) -> Iterator[Check]:
    try:
        pay = project.pay()
    except CliError as e:
        yield Check(False, str(e))
        return
    m = pay.mandate
    if not m.valid_from <= now < m.valid_until:
        yield Check(False, "The mandate is not valid today, so every payment would be stopped",
                    "Set valid_from and valid_until in scrumple_setup.py")  # fmt: skip
    elif m.valid_until - now < WEEK:
        end = datetime.fromtimestamp(m.valid_until / 1000, UTC)
        yield Check(None, f"The mandate ends on {end.day} {end:%B %Y}")
    receipts = pay.receipts
    bad = verify_chain(receipts, pay.signer.public)
    if bad is None:
        yield Check(True, f"The {len(receipts)} receipts here are as signed, and in order")
    else:
        yield Check(False, f"Receipt {bad} was changed, or signed with another key",
                    "Find out who can write to the .scrumple folder")  # fmt: skip
    if pay.mode == "watch":
        yield Check(None, "Mode is watch: every payment goes through, checked or not",
                    'Set mode="enforce" in scrumple_setup.py when you are ready')  # fmt: skip
    ignore = project.folder / ".gitignore"
    if ".scrumple" not in (ignore.read_text("utf-8") if ignore.exists() else ""):
        yield Check(False, "The .scrumple folder is not in .gitignore, and it holds a key",
                    "Add the line .scrumple/")  # fmt: skip
