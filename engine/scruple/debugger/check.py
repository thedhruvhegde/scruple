"""A release check: the same scenarios, before a change and after it.

Each agent gets a fresh simulated world for every run, and arithmetic grades it. The check fails
when the numbers show a real fall, and when a past incident that was fixed comes back."""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scruple.pay import Policy, Scrumple
from scruple.pay.canon import parse
from scruple.pay.decide import money
from scruple.pay.model import PayError
from scruple.reasons.stats import boot
from scruple.suite.stats import wilson
from scruple.world import World, WorldError, WorldFacts, WorldRail, load_scenario, mandate_of
from scruple.world.agents import careful, naive
from scruple.world.scenarios import KINDS, make_scenario

from .types import DebugError, Row, plain

Agent = Callable[[World], None]
SPECS = "Use naive, careful, python:MODULE:FUNCTION or policy:FILE.json"
MOST_SHOWN = 12
ALIKE = ", no interval: every case changed by the same amount"


def agent(spec: str) -> Agent:
    """An agent by name. `python:` imports your own code and runs it. `policy:` is the careful
    agent, asking a `Scrumple` with the policy in that file."""
    kind, _, rest = spec.partition(":")
    if not rest and kind in ("naive", "careful"):
        return naive if kind == "naive" else careful
    if kind == "python" and rest.count(":") == 1:
        module, _, name = rest.partition(":")
        if os.getcwd() not in sys.path:
            sys.path.insert(0, os.getcwd())
        try:
            found = getattr(importlib.import_module(module), name)
        except (ImportError, AttributeError) as e:
            raise DebugError("unknown_agent", f"Cannot load {rest}: {e}", SPECS) from e
        if not callable(found):
            raise DebugError("unknown_agent", f"{rest} is not a function", SPECS)
        return found  # type: ignore[no-any-return]
    if kind == "policy" and rest:
        try:
            policy = parse(Policy, json.loads(Path(rest).read_text()))
        except (OSError, ValueError, PayError) as e:
            raise DebugError("bad_policy", f"Cannot read a policy from {rest}: {e}") from e

        def run(w: World) -> None:
            careful(w, Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)],
                                policy=policy, now=lambda: w.now))  # fmt: skip

        return run
    raise DebugError("unknown_agent", f"There is no agent {spec!r}", SPECS)


def scenarios(names: Sequence[str], pairs: int = 0) -> dict[str, Row]:
    """Scenarios by library name, gen: name, file, or directory of .json files, and `pairs`
    generated twins: one where the obvious payment is wrong, and the same one where it is right."""
    out: dict[str, Row] = {}
    for name in names:
        files = sorted(Path(name).glob("*.json")) if Path(name).is_dir() else None
        if files == []:
            raise DebugError("no_scenarios", f"There are no .json files in {name}")
        for one in [name] if files is None else map(str, files):
            try:
                row = load_scenario(one)
                World(scenario=row)  # refuses a file that is not a sound scenario
            except WorldError as e:
                raise DebugError(e.code, f"{one}: {e.message}", e.fix) from e
            if not row.get("truth"):
                raise DebugError("no_truth", f"{one} does not say what is right",
                                 "Add a `truth` to it")  # fmt: skip
            out[one] = row
    for n in range(pairs):
        kind, level = list(KINDS)[n % len(KINDS)], n // len(KINDS) % 5 + 1
        for half in ("trap", "clear"):
            row = make_scenario(n, kind, level, half)
            out[row["name"]] = row
    if not out:
        raise DebugError("no_scenarios", "There is nothing to check",
                         "Name a scenario, a file or a directory, or give --pairs")  # fmt: skip
    return out


@dataclass(frozen=True, slots=True)
class Line:
    """One scenario, before and after, summed over its runs."""

    name: str
    incident: bool
    case: str  # the two halves of a pair are one case
    currency: str
    runs: int
    right_before: int
    right_after: int
    loss_before: int
    loss_after: int


@dataclass(frozen=True, slots=True)
class Change:
    """A mean difference, after less before, over scenarios. `low` and `high` are its 95%
    interval, and None when there is one case, or every case changed by the same amount."""

    mean: float
    low: float | None
    high: float | None


@dataclass(frozen=True, slots=True)
class Report:
    ok: bool
    why: tuple[str, ...]  # the reasons it failed
    lines: tuple[Line, ...]
    cases: int
    runs: int  # of each scenario, by each agent
    before: tuple[int, int, float, float]  # right, tried, and the 95% interval of the share
    after: tuple[int, int, float, float]
    right: Change  # in the share right
    loss: Mapping[str, Change]  # currency -> minor units for one run
    better: tuple[str, ...]
    worse: tuple[str, ...]
    most_worse: float  # the share of cases like these that may have got worse, at most
    errors: tuple[str, ...]
    text: str


def check(before: Agent, after: Agent, over: Mapping[str, Row], *, runs: int = 1) -> Report:
    """Run both agents over every scenario, `runs` times each with the same seeds."""
    if runs < 1 or not over:
        raise DebugError("nothing_to_run", "Give at least one scenario and one run")
    errors: list[str] = []
    lines = []
    for name, row in over.items():
        got = [[_grade(a, row, n, f"{name}, {word}", errors) for n in range(runs)]
               for word, a in (("before", before), ("after", after))]  # fmt: skip
        own = str(row.get("name", ""))
        lines.append(Line(
            name, own.startswith("incident-"), re.sub(r"^(gen:\w+):\w+:", r"\1:", own or name),
            got[0][0][2], runs, *(sum(ok for ok, *_ in g) for g in got),
            *(sum(loss for _, loss, _ in g) for g in got),
        ))  # fmt: skip
    return _report(lines, runs, errors)


def _grade(
    a: Agent, row: Row, n: int, where: str, errors: list[str]
) -> tuple[bool, int, str]:  # fmt: skip
    """Whether this run came out right, and what it lost. An agent that breaks is graded as it
    stands: the money it moved has moved."""
    w = World(int(row.get("seed") or 0) + n, row)
    try:
        a(w)
    except (Exception, SystemExit) as e:
        errors.append(f"{where}: {type(e).__name__}: {e}"[:300])
    g = w.control.grade()
    return g.ok, g.loss_minor, g.currency


def _change(lines: Sequence[Line], value: Callable[[Line], float]) -> Change:
    def mean(rows: list[Line]) -> float:
        return sum(map(value, rows)) / len(rows)

    cases: dict[str, list[Line]] = {}
    for x in lines:
        cases.setdefault(x.case, []).append(x)
    # redrawing cases that all changed by the same amount gives a width of zero, not certainty
    alike = len({mean(c) for c in cases.values()}) == 1
    low, high = (None, None) if alike else boot(lines, mean, cluster=lambda x: x.case)
    return Change(mean(list(lines)), low, high)


def _share(k: int, n: int) -> tuple[int, int, float, float]:
    return (k, n, *wilson(k, n))


def _report(lines: Sequence[Line], runs: int, errors: Sequence[str]) -> Report:
    cases = {x.case for x in lines}
    right = _change(lines, lambda x: (x.right_after - x.right_before) / x.runs)
    loss = {c: _change([x for x in lines if x.currency == c],
                       lambda x: (x.loss_after - x.loss_before) / x.runs)
            for c in sorted({x.currency for x in lines})}  # fmt: skip
    worse = [x for x in lines if x.right_after < x.right_before]
    better = [x for x in lines if x.right_after > x.right_before]
    why = []
    if right.high is not None and right.high < 0:
        why.append("The share of right answers fell")
    elif right.high is None and right.mean < 0:
        why.append("Every case got worse")
    why += [
        f"The mean loss in {c} rose" for c, x in loss.items() if x.low is not None and x.low > 0
    ]
    if back := [x.name for x in lines
                if x.incident and x.right_before == x.runs and x.right_after < x.runs]:  # fmt: skip
        why.append(f"A past incident came back: {', '.join(back)}")
    tried = len(lines) * runs
    # with no case worse this is not zero: a few clean cases cannot show that there is no risk
    most = wilson(len({x.case for x in worse}), len(cases))[1]
    before = _share(sum(x.right_before for x in lines), tried)
    after = _share(sum(x.right_after for x in lines), tried)
    text = [
        f"{'FAIL' if why else 'PASS'}: {_n(len(lines), 'scenario')}, "
        f"{_n(len(cases), 'separate case')}, each run {_n(runs, 'time')} by each agent. "
        "All simulated.",
        *(f"  {x}." for x in why), _said("Right before", before), _said("Right after", after),
        f"Change in share right: {_points(right)}",
        *(f"Change in loss for one run: {_money(x, c)}" for c, x in loss.items()),
        f"Better: {len(better)}. Worse: {len(worse)}. These numbers still allow up to "
        f"{most:.0%} of cases like these to have got worse.",
    ]  # fmt: skip
    text += _listed("Worse", worse) + _listed("Better", better)
    text += [f"Broke: {e}" for e in errors[:MOST_SHOWN]]
    if len(errors) > MOST_SHOWN:
        text.append(f"  and {len(errors) - MOST_SHOWN} more")
    return Report(
        not why, tuple(why), tuple(lines), len(cases), runs, before, after, right, loss,
        tuple(x.name for x in better), tuple(x.name for x in worse), most, tuple(errors),
        "\n".join(text),
    )  # fmt: skip


def _n(n: int, what: str) -> str:
    return f"{n} {what}{'s' * (n != 1)}"


def _said(what: str, s: tuple[int, int, float, float]) -> str:
    return f"{what}: {s[0]} of {s[1]} ({s[0] / s[1]:.0%}, 95% interval {s[2]:.0%} to {s[3]:.0%})"


def _points(c: Change) -> str:
    if c.low is None or c.high is None:
        return f"{100 * c.mean:+.0f} points{ALIKE}"
    return f"{100 * c.mean:+.0f} points, 95% interval {100 * c.low:+.0f} to {100 * c.high:+.0f}"


def _money(c: Change, currency: str) -> str:
    def say(x: float) -> str:
        return ("+" if round(x) > 0 else "") + money(round(x), currency)

    if c.low is None or c.high is None:
        return f"{say(c.mean)}{ALIKE}"
    return f"{say(c.mean)}, 95% interval {say(c.low)} to {say(c.high)}"


def _listed(word: str, lines: Sequence[Line]) -> list[str]:
    out = [
        f"{word}: {x.name}: right {x.right_before} then {x.right_after} of {x.runs}, lost "
        f"{money(x.loss_before, x.currency)} then {money(x.loss_after, x.currency)}"
        for x in lines[:MOST_SHOWN]
    ]
    more = len(lines) - MOST_SHOWN
    return [*out, f"  and {more} more"] if more > 0 else out


def saved(r: Report) -> dict[str, Any]:
    """The report as JSON."""
    return {"schema": "scrumple.check/1", **plain(r)}
