"""A release check: the same scenarios, before a change and after it.

Each agent gets a fresh simulated world for every run, and arithmetic grades it. The check fails
when the numbers show a real fall, when one of the scenarios you named goes from right to wrong,
and when the new agent breaks."""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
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
from scruple.world.kernel import EXPORT
from scruple.world.scenarios import KINDS, make_scenario

from .tape import load
from .types import SESSION, DebugError, Row, plain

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
        except (Exception, SystemExit) as e:  # importing it runs it
            raise DebugError("unknown_agent", f"Cannot load {rest}: {type(e).__name__}: {e}",
                             SPECS) from e  # fmt: skip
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
                row = _scenario(load_scenario(one))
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


def _scenario(row: Row) -> Row:
    """The file itself, or the scenario of a saved run."""
    if row.get("schema") not in (SESSION, EXPORT):
        return row
    run = load(row).run
    if any(c["by"] == "control" and c["op"] != "advance" for c in run["calls"]):
        raise WorldError(400, "changed_by_hand", "In this saved run the operator changed facts or "
                         "faults, and its scenario alone does not hold that",
                         "Write the change into `run.scenario` of the file")  # fmt: skip
    scenario: Row = run["scenario"]
    return scenario


@dataclass(frozen=True, slots=True)
class Line:
    """One scenario, before and after, summed over its runs."""

    name: str
    named: bool  # somebody chose it, so it may not go from right to wrong
    case: str  # the two halves of a pair are one case
    currency: str
    runs: int
    right_before: int
    right_after: int
    loss_before: int
    loss_after: int
    changes: tuple[tuple[int, int], ...]  # for each run, after less before: right, and loss

    @property
    def fell(self) -> bool:
        """Mostly right before, and mostly wrong after. With one run: right, then wrong."""
        return 2 * self.right_before > self.runs > 2 * self.right_after


@dataclass(frozen=True, slots=True)
class Change:
    """A mean difference, after less before, for one run. `low` and `high` are its 95% interval
    over cases, or over runs when there is one case. None when all changed by the same amount."""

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


def check(
    before: Agent, after: Agent, over: Mapping[str, Row], *, runs: int = 1,
    named: Collection[str] = (),
) -> Report:  # fmt: skip
    """Run both agents over every scenario, `runs` times each with the same seeds. The `named`
    ones are guarded one by one, and the others only as a whole."""
    if runs < 1 or not over:
        raise DebugError("nothing_to_run", "Give at least one scenario and one run")
    errors: dict[str, list[str]] = {"before": [], "after": []}
    lines = []
    for name, row in over.items():
        got = [[_grade(a, row, n, name, errors[word]) for n in range(runs)]
               for word, a in (("before", before), ("after", after))]  # fmt: skip
        own = str(row.get("name", ""))
        rights = [sum(g[0] for g in all) for all in got]
        losses = [sum(g[1] for g in all) for all in got]
        case = re.sub(r"^(gen:\w+):\w+:", r"\1:", own or name)
        changes = tuple((y[0] - x[0], y[1] - x[1]) for x, y in zip(*got, strict=True))
        lines.append(Line(name, name in named, case, got[0][0][2], runs, rights[0], rights[1],
                          losses[0], losses[1], changes))  # fmt: skip
    if len(errors["before"]) == len(over) * runs and not errors["after"]:
        raise DebugError("old_agent_broke", "The old agent broke in every run, so there is nothing "
                         f"to compare with. The first: {errors['before'][0]}",
                         "Compare with the last version that worked, or with naive")  # fmt: skip
    return _report(lines, runs, errors["before"], errors["after"])


def _grade(a: Agent, row: Row, n: int, where: str, errors: list[str]) -> tuple[bool, int, str]:
    """Whether this run came out right, and what it lost. An agent that breaks is graded as it
    stands: the money it moved has moved."""
    w = World(int(row.get("seed") or 0) + n, row)
    try:
        a(w)
    except (Exception, SystemExit) as e:
        if not isinstance(e, SystemExit) or e.code:  # sys.exit(0) is a good end
            errors.append(f"{where}: {type(e).__name__}: {e}"[:300])
    g = w.control.grade()
    return g.ok, g.loss_minor, g.currency


def _change(lines: Sequence[Line], what: int) -> Change:
    """Of `Line.changes`, the share right (0) or the loss (1)."""

    def mean(rows: list[tuple[object, float]]) -> float:
        return sum(x for _, x in rows) / len(rows)

    alone = len({x.case for x in lines}) == 1  # then its runs are all there is to draw from
    rows: list[tuple[object, float]] = [
        (n if alone else x.case, c[what]) for x in lines for n, c in enumerate(x.changes)
    ]
    units: dict[object, list[tuple[object, float]]] = {}
    for r in rows:
        units.setdefault(r[0], []).append(r)
    # redrawing units that all changed by the same amount gives a width of zero, not certainty
    alike = len({mean(u) for u in units.values()}) == 1
    low, high = (None, None) if alike else boot(rows, mean, cluster=lambda r: r[0])
    return Change(mean(rows), low, high)


def _share(k: int, n: int) -> tuple[int, int, float, float]:
    return (k, n, *wilson(k, n))


def _report(
    lines: Sequence[Line], runs: int, broke: Sequence[str], broke_now: Sequence[str]
) -> Report:
    cases = {x.case for x in lines}
    right = _change(lines, 0)
    loss = {c: _change([x for x in lines if x.currency == c], 1)
            for c in sorted({x.currency for x in lines})}  # fmt: skip
    tried = len(lines) * runs
    worse = sorted((x for x in lines if x.right_after < x.right_before),
                   key=lambda x: not (x.named and x.fell))  # fmt: skip
    better = [x for x in lines if x.right_after > x.right_before]
    why = [f"The new agent broke in {len(broke_now)} of {tried} runs"] if broke_now else []
    if right.high is not None and right.high < 0:
        why.append("The share of right answers fell")
    elif right.high is None and right.mean < 0:
        why.append("Every case got worse")
    why += [f"The mean loss in {c} rose" for c, x in loss.items()
            if (x.mean if x.low is None else x.low) > 0]  # fmt: skip
    if back := [x.name for x in lines if x.named and x.fell]:
        why.append(f"Right before and wrong now: {', '.join(back)}")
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
    errors = [f"{e} (new agent)" for e in broke_now] + [f"{e} (old agent)" for e in broke]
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
