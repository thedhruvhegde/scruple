"""The project the commands work on: `scrumple.json`, the setup file and the guarded tools."""

from __future__ import annotations

import importlib
import inspect
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..adapters.gate import Gate
    from ..client import Scrumple

CONFIG, SETUP = "scrumple.json", "scrumple_setup"
GOOD, PROBLEM, WRONG_USE, UNREACHABLE = 0, 1, 2, 3  # exit codes, documented in START.md


class CliError(Exception):
    """Ends the command with one sentence for the person, and the exit code."""

    def __init__(self, text: str, exit_code: int = WRONG_USE) -> None:
        self.exit_code = exit_code
        super().__init__(text)


@dataclass(frozen=True, slots=True)
class Tool:
    target: str  # app.tools:pay_invoice
    gate: Gate
    params: dict[str, inspect.Parameter] | None  # None: the tool takes one dict of arguments

    @property
    def unchecked(self) -> list[str]:
        """Arguments that no field names."""
        return [n for n in self.params or () if n not in self.gate.fields.names]


@dataclass(frozen=True, slots=True)
class Project:
    folder: Path
    root: Path  # where Python starts to look for the project's modules
    targets: tuple[str, ...]

    def _load(self, module: str) -> Any:
        sys.dont_write_bytecode = True  # our look at the project leaves nothing behind in it
        if str(self.root) not in sys.path:
            sys.path.insert(0, str(self.root))
        from ..adapters.gate import Gate

        Gate.closed = True  # a module that pays when it is imported must not pay now
        try:
            return importlib.import_module(module)
        except Exception as e:
            raise CliError(f"Could not import {module}: {type(e).__name__}: {e}", PROBLEM) from e
        finally:
            Gate.closed = False

    def pay(self) -> Scrumple:
        found = getattr(self._load(SETUP), "pay", None)
        if found is None:
            raise CliError(f"{SETUP}.py has no `pay`", PROBLEM)
        pay: Scrumple = found
        return pay

    def tool(self, target: str) -> Tool:
        module, _, name = target.partition(":")
        made = getattr(self._load(module), name, None)
        for fn in _inside(made):
            gate = _gate(fn)
            if gate is not None:
                plain = next((f for f in _inside(made) if inspect.isfunction(f)), None)
                params = dict(inspect.signature(plain).parameters) if plain else {}
                return Tool(target, gate, params if gate.fields.amount in params else None)
        raise CliError(f"{target} has no check in front of it. Run `scrumple init` again, or put "
                       "`@scrumple.guard(...)` directly above its `def`.", PROBLEM)  # fmt: skip


def _gate(fn: Any) -> Gate | None:
    """The gate of a guarded function. The Claude Agent SDK's tools have no place to name it,
    so there we look at what the wrapped handler holds on to."""
    from ..adapters.gate import Gate

    held = [c.cell_contents for c in getattr(fn, "__closure__", None) or ()]
    found = [getattr(fn, "__scrumple__", None), *held]
    return next((g for g in found if isinstance(g, Gate)), None)


def _inside(made: Any) -> list[Callable[..., Any]]:
    """The object, and the functions frameworks keep inside a tool object."""
    names = ("func", "coroutine", "handler", "function", "__wrapped__")
    return [x for x in (made, *(getattr(made, n, None) for n in names)) if x is not None]


def load(folder: Path | None = None) -> Project:
    folder = (folder or Path.cwd()).resolve()
    path = folder / CONFIG
    if not path.exists():
        raise CliError(f"There is no {CONFIG} here. Run `scrumple init` in your project first.")
    try:
        doc = json.loads(path.read_text("utf-8"))
        if doc["version"] != 1:
            raise CliError(f"{CONFIG} was written by another version of scrumple")
        return Project(folder, (folder / doc.get("root", ".")).resolve(),
                       tuple(doc.get("tools", ())))  # fmt: skip
    except (ValueError, KeyError, TypeError) as e:
        raise CliError(f"{CONFIG} is not valid: {type(e).__name__}: {e}") from e
